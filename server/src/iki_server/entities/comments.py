"""Revision-pinned discussion, independent of the record's content and review state."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import reduce
from operator import or_
from typing import Any
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import CharField, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Cast
from django.utils import timezone

from iki_server.accounts.models import Kind, User
from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.bundles.members.audit import deployment, first
from iki_server.bundles.models import ImportedEvent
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
        data={
            "thread": str(thread.pk),
            "revision": thread.pin.number,
            "anchor": thread.anchor,
            "block": str(thread.block_id) if thread.block_id is not None else None,
            "row": str(thread.row_id) if thread.row_id is not None else None,
            **data,
        },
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
    title = f"You were mentioned on {services.named(entity)}" if new else ""
    for person in new:
        if person.pk == actor.pk or choices[person.pk] == Delivery.OFF:
            continue
        notifications.told(
            person,
            kind,
            choices[person.pk],
            title=title,
            path=f"/entities/{entity.pk}?comment_thread={thread.pk}",
            actor=actor,
            agent=audit.current_agent(),
            about=[entity],
            comment_thread=thread,
            comment_message=message,
        )
    return [pk for pk in dict.fromkeys(requested) if pk not in readable]


#: How much of a comment a notification quotes, as GitHub's and Slack's do.
EXCERPT = 200


def excerpt(body: str) -> str:
    """The start of a comment, quoted, on one line: what a notification shows of it."""
    words = " ".join(body.split())
    if len(words) > EXCERPT:
        cut = words[:EXCERPT]
        # At a word's end, where there's one to cut at.
        if words[EXCERPT] != " " and " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        words = cut.rstrip(" ,.;:") + "…"
    return f"“{words}”" if words else ""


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


def resolvers(threads: Sequence[CommentThread]) -> dict[UUID, User]:
    """Who resolved each of the resolved ``threads``: the person of its latest resolution,
    as its audit trail records it, or for one resolved where an import brought it from, as
    the import keeps the source's events (ADR 0378)."""
    if not threads:
        return {}
    resolved = {
        "action": "comment.resolved",
        "target_type": "entity",
        "target_id__in": {str(thread.pin.entity_id) for thread in threads},
        "data__thread__in": [str(thread.pk) for thread in threads],
        "actor__isnull": False,
    }
    there = first(ImportedEvent.objects.filter(**resolved)).select_related("actor")
    here = AuditEvent.objects.filter(**resolved).select_related("actor")
    # Oldest first, so each thread keeps its latest: what happened here came after.
    return {
        UUID(event.data["thread"]): event.actor
        for found in (there, here)
        for event in found.order_by("occurred_at", "pk")
        if event.actor
    }


def audit_events(user: User, records: Collection[UUID | str]) -> QuerySet[AuditEvent]:
    """The discussion events on those of ``records`` the user can read now.

    Naming the records keeps the access check to them, not every record the user can read.
    """
    targets = (
        access.visible(user)
        .filter(pk__in=[UUID(str(record)) for record in records])
        .values_list(Cast("pk", CharField()), flat=True)
    )
    return AuditEvent.objects.filter(
        action__startswith="comment.", target_type="entity", target_id__in=targets
    )


def imported_events(user: User, records: Collection[UUID | str]) -> QuerySet[ImportedEvent]:
    """The discussion events an import brought from where those of ``records`` the user can
    read now were discussed before (ADR 0378): each source event once."""
    targets = (
        access.visible(user)
        .filter(pk__in=[UUID(str(record)) for record in records])
        .values_list(Cast("pk", CharField()), flat=True)
    )
    return first(
        ImportedEvent.objects.filter(
            action__startswith="comment.", target_type="entity", target_id__in=targets
        )
    )


def frozen_event_ids(
    user: User, revisions: Mapping[str, set[int]], at: datetime, limit: int
) -> list[UUID]:
    """Only committed actions visible inside the inspection request's database snapshot:
    this deployment's, and those an import brought, by their source's event IDs."""
    selected = reduce(
        or_,
        (
            Q(target_id=record, data__revision__in=sorted(numbers))
            for record, numbers in revisions.items()
        ),
        Q(pk__in=[]),
    )
    here = (
        audit_events(user, revisions.keys())
        .filter(selected, occurred_at__lte=at)
        .order_by("occurred_at", "pk")
        .values_list("occurred_at", "pk")[:limit]
    )
    there = (
        imported_events(user, revisions.keys())
        .filter(selected, occurred_at__lte=at)
        .order_by("occurred_at", "event_id")
        .values_list("occurred_at", "event_id")[:limit]
    )
    found = sorted([*there, *here], key=lambda event: (event[0], str(event[1])))
    return [pk for _, pk in found[:limit]]


def audit_details(found: QuerySet[AuditEvent]) -> QuerySet[AuditEvent]:
    version = CommentVersion.objects.filter(event=OuterRef("pk"))
    return found.select_related("actor", "agent").annotate(
        comment_body=Subquery(version.values("body")),
        comment_deleted=Subquery(version.values("deleted")),
    )


def imported_details(found: QuerySet[ImportedEvent]) -> QuerySet[ImportedEvent]:
    """:func:`audit_details` of the events an import brought (:func:`imported_events`)."""
    version = CommentVersion.objects.filter(imported_event=OuterRef("pk"))
    return found.select_related("actor", "agent", "bundle_import").annotate(
        comment_body=Subquery(version.values("body")),
        comment_deleted=Subquery(version.values("deleted")),
    )


def imported_out(event: ImportedEvent) -> dict[str, Any]:
    """:func:`event_out` of an event an import brought: by its source's event ID, saying
    which deployment it happened at."""
    return {**event_out(event), "id": str(event.event_id), "imported_from": deployment(event)}


def event_out(event: AuditEvent | ImportedEvent) -> dict[str, Any]:
    return {
        "id": str(event.pk),
        "at": event.occurred_at.isoformat(),
        "actor": event.actor_label,
        "agent": audit.agent_data(event.agent),
        "via": event.via,
        "action": event.action,
        "thread": event.data["thread"],
        "revision": event.data["revision"],
        "message": event.data.get("message"),
        "anchor": event.data.get("anchor"),
        "block": event.data.get("block"),
        "row": event.data.get("row"),
        "version": event.data.get("version"),
        "body": getattr(event, "comment_body", None)
        if not getattr(event, "comment_deleted", False)
        else None,
    }
