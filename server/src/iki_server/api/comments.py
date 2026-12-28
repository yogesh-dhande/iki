"""Discussion on the exact record revision a person read (roadmap 62aa)."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Self
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Prefetch, Q, QuerySet, prefetch_related_objects
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema, Status
from pydantic import field_validator, model_validator

from iki_server.accounts.models import Kind, User
from iki_server.api import preconditions
from iki_server.api.common import caller, require_scope
from iki_server.api.entities import _searching
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page, page_by
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.schemas import AgentOut, Page, PersonRef, agent_out
from iki_server.api.work import NameableOut, ranked_people
from iki_server.bundles.members.audit import deployment
from iki_server.entities import access, comments, resolve
from iki_server.entities.models import (
    CommentAnchor,
    CommentMention,
    CommentMessage,
    CommentThread,
    ProjectLink,
    Revision,
)
from iki_server.entities.values import Invalid
from iki_server.notifications import kinds
from iki_server.notifications import services as notifications
from iki_server.org import permissions
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.org.permissions import Action
from iki_server.web.ratelimit import RateLimiter

router = Router(tags=["comments"])


class CommentIn(RequestBody):
    body: str = Field(min_length=1, max_length=comments.BODY_LIMIT)
    mentions: list[UUID] = Field(
        default_factory=list,
        max_length=comments.MENTION_LIMIT,
        description="Explicit IDs of the people mentioned in this message.",
    )

    @field_validator("body")
    @classmethod
    def literal_text(cls, body: str) -> str:
        if not body.strip() or "\x00" in body:
            raise ValueError("Give a comment with text and no null characters.")
        try:
            body.encode()
        except UnicodeEncodeError:
            raise ValueError("Give a comment with valid Unicode.") from None
        return body


class CommentThreadIn(CommentIn):
    revision: int = Field(ge=1, le=2**31 - 1)
    anchor: CommentAnchor = CommentAnchor.ENTITY
    block_id: UUID | None = None
    row_id: UUID | None = None

    @model_validator(mode="after")
    def anchor_shape(self) -> Self:
        shape = (self.block_id is not None, self.row_id is not None)
        if (
            shape
            != {
                CommentAnchor.ENTITY: (False, False),
                CommentAnchor.SECTION: (True, False),
                CommentAnchor.OBSERVATION: (True, True),
            }[self.anchor]
        ):
            raise ValueError("A section needs a block ID and an observation also needs a row ID.")
        return self


class CommentThreadStateIn(RequestBody):
    resolved: bool


class CommentThreadsParams(PageParams):
    project: UUID | None = None
    revision: int | None = Field(None, ge=1, le=2**31 - 1)


class CommentPositionOut(Schema):
    block_index: int = Field(description="Zero-based index in the revision's document.")
    row_index: int | None = Field(description="Zero-based index of the observation in the block.")


class CommentThreadCan(Schema):
    resolve: bool = Field(
        description="Resolve or reopen it: its author, or a manager of the record's project."
    )


class CommentThreadOut(Schema):
    id: UUID
    entity: UUID
    revision: int
    anchor: CommentAnchor
    block_id: UUID | None
    row_id: UUID | None
    original_position: CommentPositionOut | None
    current_revision: int
    current_position: CommentPositionOut | None
    author: PersonRef
    created_at: datetime
    resolved_at: datetime | None
    resolved_by: PersonRef | None = Field(
        description="Who resolved it, while it's resolved: the person of its last resolution."
    )
    message_count: int = Field(description="Its messages, tombstones included.")
    version: int
    can: CommentThreadCan = Field(description="What the caller may do with it.")
    unavailable_mentions: list[UUID] = Field(
        default_factory=list,
        description="On a write, the selected people who could not open the target or be reached.",
    )


class CommentMessageOut(Schema):
    id: UUID
    thread: UUID
    author: PersonRef
    agent: AgentOut | None
    body: str | None
    created_at: datetime
    deleted_at: datetime | None
    version: int
    mentions: list[PersonRef] = Field(
        default_factory=list,
        description="The people it mentions who could open the record when they were named.",
    )
    unavailable_mentions: list[UUID] = Field(
        default_factory=list,
        description="On a write, the selected people who could not open the target or be reached.",
    )


class CommentMessageVersionOut(Schema):
    number: int
    body: str | None
    actor: PersonRef
    agent: AgentOut | None
    at: datetime
    imported_from: str | None = Field(
        None,
        description="For a version an import brought (ADR 0378), the deployment it was "
        "written at; who wrote it is the person they are here.",
    )


def _write(user: User) -> None:
    require_scope(user, "write")
    result = RateLimiter("comments", comments.WRITES_PER_MINUTE).check(str(user.pk))
    if not result.allowed:
        raise Problem(429, headers={"Retry-After": str(result.retry_after)})


def _thread(user: User, thread_id: UUID, *, lock: bool = False) -> CommentThread:
    found = comments.visible(user)
    if lock:
        found = found.select_for_update(of=("self",))
    return found.get(pk=thread_id)


def _messages(thread: CommentThread) -> QuerySet[CommentMessage]:
    return thread.messages.select_related("author", "agent")


#: The people a message mentions, read with it: what :func:`_message_out` lists.
_MENTIONS = Prefetch("mentions", CommentMention.objects.select_related("recipient").order_by("pk"))


def _with_mentions(messages: QuerySet[CommentMessage]) -> QuerySet[CommentMessage]:
    return messages.prefetch_related(_MENTIONS)


def _message_out(message: CommentMessage) -> dict[str, Any]:
    """A message as the API reads it. Its mentions must be read with it (``_MENTIONS``)."""
    return {
        "id": message.pk,
        "thread": message.thread_id,
        "author": message.author,
        "agent": agent_out(message.agent),
        "body": message.body if message.deleted_at is None else None,
        "created_at": message.created_at,
        "deleted_at": message.deleted_at,
        "version": message.version,
        "mentions": [mention.recipient for mention in message.mentions.all()],
    }


def _threads_out(user: User, threads: list[CommentThread]) -> list[dict[str, Any]]:
    if not threads:
        return []
    entity = threads[0].pin.entity
    ids = [thread.pk for thread in threads]
    counts = dict(
        CommentMessage.objects.filter(thread__in=ids)
        .values("thread")
        .annotate(n=Count("pk"))
        .values_list("thread", "n")
    )
    resolvers = comments.resolvers([thread for thread in threads if thread.resolved_at])
    manages = permissions.can(user, Action.PROJECT_MANAGE, entity.owner_project)
    by_revision: dict[int, list[CommentThread]] = defaultdict(list)
    for thread in threads:
        by_revision[thread.pin.number].append(thread)
    current = comments.positions(entity, entity.revision, threads)
    original = {
        thread.pk: current[thread.pk]
        for thread in by_revision.pop(entity.revision, [])
        if thread.pk in current
    }
    for number, pinned in by_revision.items():
        original.update(comments.positions(entity, number, pinned))
    return [
        {
            "id": thread.pk,
            "entity": entity.pk,
            "revision": thread.pin.number,
            "anchor": thread.anchor,
            "block_id": thread.block_id,
            "row_id": thread.row_id,
            "original_position": original.get(thread.pk),
            "current_revision": entity.revision,
            "current_position": current.get(thread.pk),
            "author": thread.author,
            "created_at": thread.created_at,
            "resolved_at": thread.resolved_at,
            "resolved_by": resolvers.get(thread.pk),
            "message_count": counts.get(thread.pk, 0),
            "version": thread.version,
            "can": {"resolve": manages or thread.author_id == user.pk},
        }
        for thread in threads
    ]


def _match(if_match: str | None, version: int) -> None:
    if preconditions.expected(if_match) != version:
        raise preconditions.stale(version)


@router.get("/entities/{ref}/comment-threads", response=Page[CommentThreadOut])
def list_comment_threads(
    request: HttpRequest, ref: str, params: Query[CommentThreadsParams]
) -> dict[str, Any]:
    """Read discussion the caller can see on a record."""
    user = caller(request)
    entity = resolve.find(user, ref, params.project)
    threads = comments.visible(user).filter(pin__entity=entity)
    if params.revision is not None:
        threads = threads.filter(pin__number=params.revision)
    result = page(threads, params)
    return {**result, "items": _threads_out(user, result["items"])}


@router.post(
    "/entities/{ref}/comment-threads",
    response={201: CommentThreadOut},
    openapi_extra=preconditions.reads(201),
)
def open_comment_thread(
    request: HttpRequest,
    ref: str,
    payload: CommentThreadIn,
    response: HttpResponse,
    project: UUID | None = None,
) -> Status[dict[str, Any]]:
    """Open a thread and store its first message on the supplied revision."""
    user = caller(request)
    entity = resolve.find(user, ref, project)
    _write(user)
    pin = Revision.objects.get(entity=entity, number=payload.revision)
    pin.entity = entity
    try:
        with transaction.atomic():
            thread = comments.open_thread(
                pin,
                user,
                anchor=payload.anchor,
                block_id=payload.block_id,
                row_id=payload.row_id,
                body=payload.body,
            )
            unavailable = (
                comments.mention(thread.messages.get(), user, payload.mentions)
                if payload.mentions
                else []
            )
    except Invalid as invalid:
        raise Problem(
            422,
            "Some fields are invalid.",
            errors=[
                {"pointer": f"#/{field}", "detail": " ".join(messages)}
                for field, messages in invalid.errors.items()
            ],
        ) from invalid
    preconditions.tagged(response, thread.version)
    return Status(201, {**_threads_out(user, [thread])[0], "unavailable_mentions": unavailable})


@router.get(
    "/comment-threads/{thread_id}", response=CommentThreadOut, openapi_extra=preconditions.reads()
)
def get_comment_thread(
    request: HttpRequest, thread_id: UUID, response: HttpResponse
) -> dict[str, Any]:
    """Read one thread and its anchor on the current revision."""
    user = caller(request)
    thread = _thread(user, thread_id)
    preconditions.tagged(response, thread.version)
    return _threads_out(user, [thread])[0]


@router.patch(
    "/comment-threads/{thread_id}", response=CommentThreadOut, openapi_extra=preconditions.changes()
)
def set_comment_thread_state(
    request: HttpRequest,
    thread_id: UUID,
    payload: CommentThreadStateIn,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Resolve or reopen a thread using the version the caller read."""
    user = caller(request)
    _thread(user, thread_id)
    _write(user)
    with transaction.atomic():
        thread = _thread(user, thread_id, lock=True)
        _match(if_match, thread.version)
        comments.set_resolved(thread, user, resolved=payload.resolved)
    preconditions.tagged(response, thread.version)
    return _threads_out(user, [thread])[0]


@router.get("/comment-threads/{thread_id}/messages", response=Page[CommentMessageOut])
def list_comment_messages(
    request: HttpRequest, thread_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Read the current messages and tombstones in a thread."""
    thread = _thread(caller(request), thread_id)
    result = page(_with_mentions(_messages(thread)), params)
    return {**result, "items": [_message_out(message) for message in result["items"]]}


@router.post(
    "/comment-threads/{thread_id}/messages",
    response={201: CommentMessageOut},
    openapi_extra=preconditions.reads(201),
)
def reply_to_comment_thread(
    request: HttpRequest, thread_id: UUID, payload: CommentIn, response: HttpResponse
) -> Status[dict[str, Any]]:
    """Reply on the revision this thread discusses."""
    return _reply(caller(request), thread_id, payload, response)


@router.post(
    "/notifications/{notification_id}/reply",
    response={201: CommentMessageOut},
    openapi_extra=preconditions.reads(201),
)
def reply_from_comment_notification(
    request: HttpRequest, notification_id: UUID, payload: CommentIn, response: HttpResponse
) -> Status[dict[str, Any]]:
    """Reply to the pinned thread in one of the caller's visible mention notifications."""
    user = caller(request)
    note = notifications.inbox(user).get(pk=notification_id, kind=kinds.COMMENT_MENTION.key)
    thread_id = note.comment_thread_id
    if thread_id is None:
        raise Problem(404, "No such comment notification.")
    return _reply(user, thread_id, payload, response)


def _reply(
    user: User, thread_id: UUID, payload: CommentIn, response: HttpResponse
) -> Status[dict[str, Any]]:
    _thread(user, thread_id)
    _write(user)
    with transaction.atomic():
        message = comments.reply(_thread(user, thread_id, lock=True), user, payload.body)
        unavailable = comments.mention(message, user, payload.mentions)
    prefetch_related_objects([message], _MENTIONS)
    preconditions.tagged(response, message.version)
    return Status(201, {**_message_out(message), "unavailable_mentions": unavailable})


def _change_message(
    request: HttpRequest,
    thread_id: UUID,
    message_id: UUID,
    response: HttpResponse,
    if_match: str | None,
    body: str | None,
    mentions: Sequence[UUID] = (),
) -> dict[str, Any]:
    user = caller(request)
    _thread(user, thread_id)
    _write(user)
    with transaction.atomic():
        thread = _thread(user, thread_id, lock=True)
        message = _messages(thread).get(pk=message_id)
        _match(if_match, message.version)
        comments.change_message(message, user, body)
        unavailable = comments.mention(message, user, mentions)
    prefetch_related_objects([message], _MENTIONS)
    preconditions.tagged(response, message.version)
    return {**_message_out(message), "unavailable_mentions": unavailable}


@router.patch(
    "/comment-threads/{thread_id}/messages/{message_id}",
    response=CommentMessageOut,
    openapi_extra=preconditions.changes(),
)
def edit_comment_message(
    request: HttpRequest,
    thread_id: UUID,
    message_id: UUID,
    payload: CommentIn,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Replace a message's text and preserve the previous version."""
    return _change_message(
        request, thread_id, message_id, response, if_match, payload.body, payload.mentions
    )


@router.delete(
    "/comment-threads/{thread_id}/messages/{message_id}",
    response=CommentMessageOut,
    openapi_extra=preconditions.changes(),
)
def delete_comment_message(
    request: HttpRequest,
    thread_id: UUID,
    message_id: UUID,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Replace a message with a tombstone, keeping it in history."""
    return _change_message(request, thread_id, message_id, response, if_match, None)


@router.get(
    "/comment-threads/{thread_id}/messages/{message_id}/history",
    response=Page[CommentMessageVersionOut],
)
def list_comment_message_history(
    request: HttpRequest, thread_id: UUID, message_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Read the attributed versions and tombstone of a message."""
    thread = _thread(caller(request), thread_id)
    message = _messages(thread).get(pk=message_id)
    result = page(
        message.versions.select_related(
            "event__actor",
            "event__agent",
            "imported_event__actor",
            "imported_event__agent",
            "imported_event__bundle_import",
        ),
        params,
        key="number",
    )
    return {
        **result,
        "items": [
            {
                "number": version.number,
                "body": None if version.deleted else version.body,
                "actor": version.recorded.actor,
                "agent": agent_out(version.recorded.agent),
                "at": version.recorded.occurred_at,
                "imported_from": deployment(version.imported_event)
                if version.imported_event is not None
                else None,
            }
            for version in result["items"]
        ],
    }


class CommentPeopleParams(PageParams):
    q: str = Field("", max_length=200, description="Part of their name or email address.")
    project: UUID | None = None


@router.get(
    "/entities/{ref}/comment-people",
    response=Page[NameableOut],
    summary="Whom discussion on a record can mention",
)
def list_comment_people(
    request: HttpRequest, ref: str, params: Query[CommentPeopleParams]
) -> dict[str, Any]:
    """Active people, other than you, who read the record through a project you can read
    too, for mentioning: best matches first, as ``GET /projects/{id}/people`` orders them.
    Nobody is listed from a project you can't read, so the list reveals no one you couldn't
    see on its Members page."""
    user = caller(request)
    entity = resolve.find(user, ref, params.project)
    projects = access.readable_projects(user).filter(
        pk__in=ProjectLink.objects.filter(entity=entity).values("project")
    )
    grants = ProjectMembership.objects.filter(project__in=projects, role__gte=ProjectRole.VIEWER)
    candidates = (
        User.objects.filter(
            Q(pk__in=grants.filter(user__isnull=False).values("user"))
            | Q(team_memberships__team__in=grants.filter(team__isnull=False).values("team")),
            is_active=True,
            kind=Kind.PERSON,
            imported_from="",
        )
        .exclude(pk=user.pk)
        .distinct()
    )
    return ranked_people(candidates, params.q, params)


class CommentSearchParams(PageParams):
    q: str = Field(min_length=3, max_length=200, description="A phrase in current comment text.")
    project: UUID | None = Field(None, description="Limit the search to records in this project.")


class CommentSearchOut(CommentMessageOut):
    entity: UUID
    revision: int


class CommentAuditParams(PageParams):
    project: UUID | None = None
    person: UUID | None = Field(None, description="Only discussion events by this person.")


class CommentAuditOut(Schema):
    id: UUID
    at: datetime
    action: str = Field(description="The audit action, such as comment.opened or comment.edited.")
    actor_id: UUID | None
    actor_name: str
    actor_email: str = Field(description="The actor's email address when they acted.")
    agent: AgentOut | None = Field(description="The agent that acted for the person, if one did.")
    via: str
    revision: int = Field(description="The record revision the thread is pinned to.")
    thread: UUID
    message: UUID | None
    version: int | None = Field(description="The message version this event wrote.")
    anchor: CommentAnchor | None
    block: UUID | None
    row: UUID | None
    body: str | None = Field(
        description="The message text of this version, or null for a tombstone or thread state."
    )


@router.get("/comment-messages/search", response=Page[CommentSearchOut])
def search_comments(request: HttpRequest, params: Query[CommentSearchParams]) -> dict[str, Any]:
    """Search current message text on records the caller can read."""
    user = caller(request)
    threads = comments.visible(user)
    if params.project is not None:
        threads = threads.filter(
            pin__entity__links__project__in=access.readable_projects(user).filter(pk=params.project)
        )
    query = params.q.strip()
    if len(query) < 3:
        raise Problem(
            422,
            "Some fields are invalid.",
            errors=[{"parameter": "q", "detail": "Search for at least three characters."}],
        )
    with _searching():
        matches = CommentMessage.objects.filter(
            thread__in=threads,
            deleted_at__isnull=True,
            body__icontains=query,
        ).select_related("thread__pin", "author", "agent")
        matches = _with_mentions(matches)
        result = page(matches, params, newest_first=True)
    return {
        **result,
        "items": [
            {
                **_message_out(message),
                "entity": message.thread.pin.entity_id,
                "revision": message.thread.pin.number,
            }
            for message in result["items"]
        ],
    }


@router.get(
    "/entities/{ref}/comment-audit",
    response=Page[CommentAuditOut],
    summary="List a record's discussion events",
)
def list_comment_audit(
    request: HttpRequest, ref: str, params: Query[CommentAuditParams]
) -> dict[str, Any]:
    """Discussion events, newest first, for the record's audit trail. Each carries the person
    who acted and any agent acting for them, and the message text of the version it wrote."""
    user = caller(request)
    entity = resolve.find(user, ref, params.project)
    found = comments.audit_events(user, [entity.pk])
    if params.person is not None:
        found = found.filter(actor_id=params.person)
    result = page_by(comments.audit_details(found), params, by=("-occurred_at", "-id"))
    return {
        **result,
        "items": [
            {
                **comments.event_out(event),
                "actor_id": event.actor_id,
                "actor_name": event.actor_name,
                "actor_email": event.actor_label,
                "agent": agent_out(event.agent),
            }
            for event in result["items"]
        ],
    }
