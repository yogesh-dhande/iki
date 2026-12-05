"""Revision-pinned discussion, independent of the record's content and review state."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from iki_server.accounts.models import Kind, User
from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.entities import access, notebooks, services
from iki_server.entities.models import (
    CommentAnchor,
    CommentMention,
    CommentMessage,
    CommentThread,
    CommentVersion,
    Entity,
    Revision,
)
from iki_server.entities.values import Invalid
from iki_server.notifications import kinds
from iki_server.notifications import services as notifications
from iki_server.notifications.models import Delivery
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.realtime import events

BODY_LIMIT = 4000
MENTION_LIMIT = 20
WRITES_PER_MINUTE = 60


@dataclass(frozen=True)
class Position:
    block_index: int
    row_index: int | None = None


def visible(user: User) -> QuerySet[CommentThread]:
    """The same records as the record API, with pins resolved through their own revisions."""
    return CommentThread.objects.filter(pin__entity__in=access.visible(user)).select_related(
        "pin__entity__owner_project", "author"
    )


def positions(
    entity: Entity, number: int, threads: Sequence[CommentThread]
) -> dict[UUID, Position]:
    """Find stable IDs at a revision. A missing ID has no position at that revision."""
    anchored = [thread for thread in threads if thread.block_id is not None]
    if not anchored or not notebooks.is_entry(entity.type):
        return {}
    body = services.revision_values(entity, number, {notebooks.BODY: notebooks.body_field()})
    blocks = {
        str(block["block_id"]): (index, block)
        for index, block in enumerate(body.get(notebooks.BODY) or ())
    }
    found = {}
    for thread in anchored:
        block = blocks.get(str(thread.block_id))
        if block is None:
            continue
        index, content = block
        if thread.row_id is None:
            found[thread.pk] = Position(index)
            continue
        rows = (content.get("table") or {}).get("rows") or ()
        for row_index, row in enumerate(rows):
            if str(row["id"]) == str(thread.row_id):
                found[thread.pk] = Position(index, row_index)
                break
    return found


def _event(thread: CommentThread, user: User, action: str, **data: int | str) -> AuditEvent:
    entity = thread.pin.entity
    event = audit.record(
        action,
        actor=user,
        target=entity,
        project=entity.owner_project,
        data={"thread": str(thread.pk), "revision": thread.pin.number, **data},
    )
    events.publish_to(topic(entity.pk), "comments")
    return event


def topic(record_id: UUID) -> str:
    return f"comments:{record_id}"


def mention(message: CommentMessage, actor: User, requested: Sequence[UUID]) -> list[UUID]:
    """Tell each newly named person who can read the pinned record. Return refused IDs."""
    if not requested:
        return []
    thread = message.thread
    entity = thread.pin.entity
    people = User.objects.filter(
        pk__in=requested, is_active=True, kind=Kind.PERSON, imported_from=""
    )
    readable = {
        person.pk: person
        for person in people
        if access.visible(person).filter(pk=entity.pk).exists()
    }
    known = set(
        message.mentions.filter(recipient_id__in=readable).values_list("recipient_id", flat=True)
    )
    new = [person for pk, person in readable.items() if pk not in known]
    CommentMention.objects.bulk_create(
        CommentMention(message=message, recipient=person) for person in new
    )
    kind = kinds.COMMENT_MENTION
    choices = notifications.deliveries(new, kind, None)
    for person in new:
        if person.pk == actor.pk or choices[person.pk] == Delivery.OFF:
            continue
        notifications.told(
            person,
            kind,
            choices[person.pk],
            title="You were mentioned in a comment",
            path=f"/entities/{entity.pk}?comment_thread={thread.pk}",
            actor=actor,
            agent=audit.current_agent(),
            about=[entity],
            comment_thread=thread,
        )
    return [pk for pk in dict.fromkeys(requested) if pk not in readable]


def _snapshot(message: CommentMessage, user: User, action: str) -> None:
    event = _event(message.thread, user, action, message=str(message.pk), version=message.version)
    CommentVersion.objects.create(
        message=message,
        number=message.version,
        body=message.body,
        event=event,
        deleted=message.deleted_at is not None,
    )


def _post(thread: CommentThread, user: User, body: str, action: str) -> CommentMessage:
    message = CommentMessage.objects.create(
        thread=thread, author=user, agent=audit.current_agent(), body=body
    )
    _snapshot(message, user, action)
    return message


@transaction.atomic
def open_thread(
    pin: Revision,
    user: User,
    *,
    anchor: CommentAnchor,
    block_id: UUID | None,
    row_id: UUID | None,
    body: str,
) -> CommentThread:
    thread = CommentThread(pin=pin, author=user, anchor=anchor, block_id=block_id, row_id=row_id)
    if anchor != CommentAnchor.RECORD and not positions(pin.entity, pin.number, [thread]):
        raise Invalid({"anchor": ["This anchor does not exist on the selected revision."]})
    thread.save(force_insert=True)
    _post(thread, user, body, "comment.opened")
    return thread


def reply(locked: CommentThread, user: User, body: str) -> CommentMessage:
    if locked.resolved_at is not None:
        raise Refused("Reopen this thread before replying.")
    return _post(locked, user, body, "comment.replied")


def change_message(message: CommentMessage, user: User, body: str | None) -> CommentMessage:
    if message.author_id != user.pk:
        raise PermissionDenied
    if message.deleted_at is not None:
        raise Refused("This message was deleted.")
    message.version += 1
    message.body = body or ""
    if body is None:
        message.deleted_at = timezone.now()
    message.save(update_fields=["version", "body", "deleted_at"])
    _snapshot(message, user, "comment.deleted" if body is None else "comment.edited")
    return message


def set_resolved(locked: CommentThread, user: User, *, resolved: bool) -> CommentThread:
    project = locked.pin.entity.owner_project
    if locked.author_id != user.pk and not permissions.can(user, Action.PROJECT_MANAGE, project):
        raise PermissionDenied
    if (locked.resolved_at is not None) == resolved:
        return locked
    locked.resolved_at = timezone.now() if resolved else None
    locked.version += 1
    locked.save(update_fields=["resolved_at", "version"])
    _event(
        locked,
        user,
        "comment.resolved" if resolved else "comment.reopened",
        version=locked.version,
    )
    return locked
