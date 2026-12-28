"""``comments.ndjson``: each comment thread on the bundle's records (ADR 0378), with every
message's versions and the people it mentions.

A thread goes with its record. For a record the import makes or adds revisions to, its
threads come. For one it skips (here already, as it is), only the threads and messages
that aren't here yet come, by their IDs, and a message here gets the bundle's later
versions only if its versions here are the first of the bundle's: one changed on both
sides stays as it is here. A record in conflict brings none.

Each version names the source's audit event that wrote it, which ``audit.ndjson`` must
carry: here it names that event's :class:`~iki_server.bundles.models.ImportedEvent` (the
first import's row, as every reader shows it) in place of an audit event of this
deployment's. A later reply, edit or resolution here is a new version with its own audit
event, as always. Nobody is notified of what an import brings.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import batched
from typing import TYPE_CHECKING, Any

from django.db.models import Prefetch, prefetch_related_objects

from iki_server.bundles import members
from iki_server.bundles.members import audit
from iki_server.bundles.models import ImportedEvent, ImportEntity
from iki_server.core.postgresql import cursors
from iki_server.entities.models import (
    CommentAnchor,
    CommentMention,
    CommentMessage,
    CommentThread,
    CommentVersion,
    Revision,
)
from iki_spec.bundles import reading

if TYPE_CHECKING:
    from iki_server.accounts.models import User

NAME = "comments"
PATH = f"{NAME}.ndjson"
#: How many threads are read or written at once.
BATCH = 500


# --- Export ------------------------------------------------------------------------------------


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    threads = (
        CommentThread.objects.filter(pin__entity_id__in=list(context.entities))
        .select_related("pin")
        .order_by("pin__entity_id", "created_at", "id")
    )
    messages = Prefetch(
        "messages",
        CommentMessage.objects.order_by("created_at", "id").prefetch_related(
            Prefetch(
                "versions",
                CommentVersion.objects.select_related("imported_event").order_by("number"),
            ),
            Prefetch("mentions", CommentMention.objects.order_by("recipient_id")),
        ),
    )
    with cursors.rows(threads, BATCH) as scan:
        for batch in batched(scan, BATCH):
            prefetch_related_objects(list(batch), messages)
            for thread in batch:
                context.people.add(thread.author_id)
                yield _thread(context, thread)


def _thread(context: members.Exporting, thread: CommentThread) -> dict[str, Any]:
    out = []
    for message in thread.messages.all():
        context.people.add(message.author_id)
        if message.agent_id is not None:
            context.agents.add(message.agent_id)
        mentioned = [m.recipient_id for m in message.mentions.all()]
        context.people.update(mentioned)
        out.append(
            {
                "id": str(message.pk),
                "author": str(message.author_id),
                "agent": str(message.agent_id) if message.agent_id else None,
                "body": message.body,
                "created_at": message.created_at.isoformat(),
                "deleted_at": _time(message.deleted_at),
                "version": message.version,
                "versions": [
                    {
                        "number": v.number,
                        "body": v.body,
                        "deleted": v.deleted,
                        # The source's event: this deployment's, or the one it imported.
                        "event": str(
                            v.event_id if v.imported_event is None else v.imported_event.event_id
                        ),
                    }
                    for v in message.versions.all()
                ],
                "mentions": [str(pk) for pk in mentioned],
            }
        )
    return {
        "id": str(thread.pk),
        "record": str(thread.pin.entity_id),
        "pin": str(thread.pin_id),
        "revision": thread.pin.number,
        "anchor": "record" if thread.anchor == CommentAnchor.ENTITY else thread.anchor,
        "block_id": str(thread.block_id) if thread.block_id else None,
        "row_id": str(thread.row_id) if thread.row_id else None,
        "author": str(thread.author_id),
        "created_at": thread.created_at.isoformat(),
        "resolved_at": _time(thread.resolved_at),
        "version": thread.version,
        "messages": out,
    }


def _time(at: dt.datetime | None) -> str | None:
    return at.isoformat() if at is not None else None


# --- What comes --------------------------------------------------------------------------------


@dataclass
class _Adds:
    """What a thread of the bundle adds here: the thread itself, unless it's here; its
    messages that aren't; the later versions of those that are; and the messages left as
    they are here, changed on both sides."""

    thread: bool = False
    #: Each message that comes or gets later versions, with those versions.
    messages: list[tuple[dict[str, Any], list[dict[str, Any]], bool]] = field(default_factory=list)
    diverged: int = 0

    @property
    def versions(self) -> Iterator[dict[str, Any]]:
        for _, versions, _ in self.messages:
            yield from versions

    @property
    def action(self) -> str:
        if self.thread:
            return "add"
        return "extend" if self.messages else "here"


@dataclass
class _Here:
    """What's here of a batch of the bundle's threads: each thread's record, by its ID, and
    each message's versions, by its ID."""

    threads: dict[str, str]
    versions: dict[str, list[tuple[int, str, bool]]]

    @classmethod
    def of(cls, lines: list[dict[str, Any]]) -> _Here:
        ids = [line["id"] for line in lines]
        threads = {
            str(pk): str(entity)
            for pk, entity in CommentThread.objects.filter(pk__in=ids).values_list(
                "pk", "pin__entity_id"
            )
        }
        versions: dict[str, list[tuple[int, str, bool]]] = {}
        for message, number, body, deleted in (
            CommentVersion.objects.filter(message__thread_id__in=list(threads))
            .order_by("message_id", "number")
            .values_list("message_id", "number", "body", "deleted")
        ):
            versions.setdefault(str(message), []).append((number, body, deleted))
        return cls(threads, versions)

    def adds(self, line: dict[str, Any]) -> _Adds:
        adds = _Adds(thread=line["id"] not in self.threads)
        for message in line["messages"]:
            here = self.versions.get(message["id"])
            if here is None:
                adds.messages.append((message, message["versions"], True))
                continue
            bundle = [(v["number"], v["body"], v["deleted"]) for v in message["versions"]]
            if bundle[: len(here)] != here:
                adds.diverged += 1
            elif len(bundle) > len(here):
                adds.messages.append((message, message["versions"][len(here) :], False))
        return adds


def _threads(bundle: reading.Bundle) -> Iterator[list[dict[str, Any]]]:
    for batch in batched(bundle.lines(PATH), BATCH):
        yield list(batch)


# --- Plan --------------------------------------------------------------------------------------


def _plan(context: members.Planning) -> dict[str, Any]:
    counts = dict.fromkeys(
        ("threads", "add", "extend", "here", "conflict", "messages", "versions", "diverged"), 0
    )
    events: set[str] | None = None
    hrids = dict(
        ImportEntity.objects.filter(bundle_import=context.made).values_list("entity_id", "hrid")
    )
    for lines in _threads(context.bundle):
        here = _Here.of(lines)
        for line in lines:
            counts["threads"] += 1
            record = line["record"]
            hrid = hrids.get(uuid.UUID(record), record)
            fate = context.fate(record)
            if fate is None:
                context.problems.append(
                    f"A comment thread in the bundle is on {record}, which it doesn't carry. "
                    "Export it again from Iki."
                )
                continue
            if _misnumbered(line):
                context.problems.append(
                    f"A comment on {hrid} has versions that aren't numbered from 1 to its "
                    "latest. Export it again from Iki."
                )
                continue
            if here.threads.get(line["id"], record) != record:
                context.problems.append(
                    f"A comment thread on {hrid} is on another record here, with the same ID."
                )
                continue
            if fate == "conflict":
                counts["conflict"] += 1
                context.decisions[line["id"]] = _decision(hrid, "leave")
                continue
            adds = here.adds(line)
            if events is None:
                events = {event["id"] for event in context.bundle.lines(audit.PATH)}
            if any(v["event"] not in events for v in adds.versions):
                context.problems.append(
                    f"A comment on {hrid} names an audit event the bundle doesn't carry, so its "
                    "history can't be shown. Export it again from Iki."
                )
            versions = sum(1 for _ in adds.versions)
            counts[adds.action] += 1
            counts["messages"] += sum(1 for _, _, new in adds.messages if new)
            counts["versions"] += versions
            counts["diverged"] += adds.diverged
            context.decisions[line["id"]] = {
                **_decision(hrid, adds.action),
                "messages": len(adds.messages),
                "versions": versions,
            }
    return counts


def _decision(hrid: str, action: str) -> dict[str, Any]:
    return {"label": f"a comment thread on {hrid}", "action": action}


def _misnumbered(line: dict[str, Any]) -> bool:
    return any(
        [v["number"] for v in m["versions"]] != list(range(1, m["version"] + 1))
        for m in line["messages"]
    )


# --- Apply -------------------------------------------------------------------------------------


def _apply(context: members.Applying) -> dict[str, int]:
    written = dict.fromkeys(("threads", "messages", "versions"), 0)
    for lines in _threads(context.bundle):
        here = _Here.of(lines)
        coming = [
            (line, here.adds(line))
            for line in lines
            if context.decisions.get(line["id"], {}).get("action") in ("add", "extend")
        ]
        if not coming:
            continue
        pins = _pins(line for line, _ in coming)
        firsts = _events(v["event"] for _, adds in coming for v in adds.versions)
        threads: list[CommentThread] = []
        messages: list[CommentMessage] = []
        changed: list[CommentMessage] = []
        versions: list[CommentVersion] = []
        mentions: list[CommentMention] = []
        for line, adds in coming:
            if adds.thread:
                threads.append(
                    CommentThread(
                        id=line["id"],
                        pin_id=pins[line["record"], line["revision"]],
                        anchor=CommentAnchor.ENTITY
                        if line["anchor"] == "record"
                        else line["anchor"],
                        block_id=line["block_id"],
                        row_id=line["row_id"],
                        author=_who(context, line["author"]),
                        created_at=line["created_at"],
                        resolved_at=line["resolved_at"],
                        version=line["version"],
                    )
                )
            for message, added, new in adds.messages:
                kept = CommentMessage(
                    id=message["id"],
                    thread_id=line["id"],
                    author=_who(context, message["author"]),
                    agent=context.agent(message["agent"]),
                    body=message["body"],
                    created_at=message["created_at"],
                    deleted_at=message["deleted_at"],
                    version=message["version"],
                )
                (messages if new else changed).append(kept)
                versions.extend(
                    CommentVersion(
                        message_id=message["id"],
                        number=v["number"],
                        body=v["body"],
                        deleted=v["deleted"],
                        imported_event_id=firsts[v["event"]],
                    )
                    for v in added
                )
                mentions.extend(
                    CommentMention(message_id=message["id"], recipient=person)
                    for recipient in message["mentions"]
                    if (person := context.user(recipient)) is not None
                )
        CommentThread.objects.bulk_create(threads)
        CommentMessage.objects.bulk_create(messages)
        # A message here gets its later versions, and is what its latest says.
        CommentMessage.objects.bulk_update(changed, ["body", "deleted_at", "version"])
        CommentVersion.objects.bulk_create(versions)
        # Mentions only: nobody is notified of what was said elsewhere, before it came.
        CommentMention.objects.bulk_create(mentions, ignore_conflicts=True)
        written["threads"] += len(threads)
        written["messages"] += len(messages)
        written["versions"] += len(versions)
    return written


def _who(context: members.Applying, person: str) -> User:
    user = context.user(person)
    if user is None:
        raise reading.BundleError(
            "A comment's author isn't among the bundle's people. Export it again from Iki."
        )
    return user


def _pins(lines: Iterable[dict[str, Any]]) -> dict[tuple[str, int], uuid.UUID]:
    """The revision each thread is pinned to, here, by its record and number."""
    wanted = {(line["record"], line["revision"]) for line in lines}
    found = {
        (str(entity), number): pk
        for pk, entity, number in Revision.objects.filter(
            entity_id__in={record for record, _ in wanted}
        ).values_list("pk", "entity_id", "number")
    }
    if missing := wanted - found.keys():
        record, number = min(missing)
        raise reading.BundleError(
            f"A comment thread is pinned to revision {number} of {record}, which isn't here."
        )
    return found


def _events(ids: Iterable[str]) -> dict[str, int]:
    """The row each source event is read from here: its first import's, which may be this
    import's or an earlier one's."""
    wanted = set(ids)
    found = {
        str(event): pk
        for event, pk in audit.first(ImportedEvent.objects.filter(event_id__in=wanted)).values_list(
            "event_id", "pk"
        )
    }
    if missing := wanted - found.keys():
        raise reading.BundleError(
            f"A comment names audit event {min(missing)}, which the bundle doesn't carry."
        )
    return found


members.register(
    members.Member(name=NAME, line="commentThread", export=_export, plan=_plan, apply=_apply)
)
