"""Many records as one file (ADR 0229): a selection, or every record a table's search finds,
as FASTA, GenBank, SDF, or a plugin's format (ADR 0230).

Asking pins each record at the revision it has then, read in one snapshot, so editing one
afterwards doesn't change what's written. Each must be one its requester can read, of a
type that exports the format. The file is written by the format's writer
(:mod:`iki_server.entities.exports`), one record after another in the order asked for, to
a spool file, and kept in the file store only once it's whole: a writer that refuses a
record fails the export, naming it, so no file holds fewer records than were asked for.
Up to :data:`INLINE` records are written while the request waits; more, by a background
task that says how far it's got.

The file is its requester's, to download as often as they like for :data:`KEPT`, unless a
project of its records is under a legal hold. Each download checks they can still read
every record it holds and what those refer to. Asking, and each download, are in the
audit log: which records at which revisions, the file's SHA-256 and size, what it
couldn't hold of each, and which writer wrote it.

A plugin's format of one record per file (``many: zip``) makes a ZIP of them, one entry
per record, named for it and dated by its revision, stored uncompressed so the same
records make the same bytes. A writer that fails, or a sandbox that can't take the
export, fails it, logged and counted; a background export first tries again a few times
while the sandbox is busy.
"""

from __future__ import annotations

import tempfile
import uuid
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, timedelta
from pathlib import Path
from typing import IO, Any, cast

import structlog
from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError
from django.db import connection, transaction
from django.db.models import Q, QuerySet
from django.tasks import TaskContext
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.core import fence, standby_drain
from iki_server.core.postgresql import clock
from iki_server.core.snapshots import snapshot
from iki_server.entities import access, exports, plugin_writers, registry, search
from iki_server.entities.models import Entity, ProjectLink, RecordExport, RecordExportState
from iki_server.entities.sequence_files import Written
from iki_server.files import storage
from iki_server.files.cleanup import Cleanup, expire_exports
from iki_server.org import holds, permissions
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.tasks import task
from iki_server.tasks.backend import Retry
from iki_server.tasks.maintenance import active_task
from iki_spec.model import CompoundExport, ReportExport

logger = structlog.get_logger("iki.record_exports")

#: The most records one file holds.
MAX_RECORDS = 10_000
#: The largest file written: past it, the export fails, asking for fewer records.
MAX_BYTES = 512 * 1024 * 1024
#: Up to these many are written while the request waits; more, in the background.
INLINE = 100
#: How long a file is kept to download again.
KEPT = timedelta(days=7)
#: Records written between two updates of how far it's got.
PROGRESS_EVERY = 100
#: A search's records are read this many at a time, all in one snapshot.
PAGE = 500
#: Refusals a failed export names, of all its writer refused.
NAMED = 10
#: The most background exports a person may have waiting to be written, or being
#: written, at once; and the most of a project's records. Each spools up to
#: :data:`MAX_BYTES` and holds a writer while it's written, so nobody fills the task
#: runners, the file store or the writers' sandbox for everyone else.
MOST_WAITING = 3
MOST_WAITING_IN_A_PROJECT = 10
#: One still waiting after this long isn't counted: its task gave up on it.
WAITING_FOR = timedelta(days=1)
REPEAT_WITHIN = timedelta(minutes=1)
#: Outside the namespace of built-in formats and qualified plugin writer IDs.
ACTIVITY = "audit:csv"


class NotReadable(Refused):
    """A record picked that isn't one its requester can read: answered as not found."""


class TooMany(Refused):
    """More background exports waiting than may be at once: answered 429, to try again
    once one is written."""


@dataclass(frozen=True)
class Pinned:
    """A record at the revision it had when its export was asked for."""

    id: uuid.UUID
    hrid: str
    revision: int
    type: str
    project: uuid.UUID | None


def start(
    by: User,
    file_format: str,
    *,
    entities: Sequence[str] = (),
    wanted: search.Search | None = None,
    project: Project | None = None,
    data: Sequence[str] | None = None,
    described: str = "",
) -> RecordExport:
    """Asks for records as one ``file_format`` file: ``entities`` (by UUID, or HRID, in
    ``project`` where one names a record in several), or every one ``wanted`` finds, in its
    order. ``data`` names an SDF's fields. Raises :class:`Refused`, or a search's errors."""
    if (wanted is None) == (not entities):
        raise Refused("Pick records, or give a search, to export.", field="entities")
    if wanted is None:
        if len(entities) > MAX_RECORDS:
            raise Refused(f"Pick at most {MAX_RECORDS:,} records for one file.", field="entities")
        with snapshot():
            pinned = [_found(by, ref, project) for ref in dict.fromkeys(entities)]
        pinned = list({p.id: p for p in pinned}.values())
        selection = _listed(pinned)
    else:
        pinned = _searched(by, wanted)
        selection = described or f"{len(pinned):,} found by a search"
    if not pinned:
        raise Refused("There's nothing to export: the search finds no records.", field="search")
    chosen, fields = _checked(pinned, file_format, data)
    projects = Project.objects.filter(pk__in={p.project for p in pinned if p.project})
    read_in = _read_in(by, pinned)
    name = _file_name(pinned, chosen, list(projects))
    records = [[str(p.id), p.hrid, p.revision] for p in pinned]
    with transaction.atomic():
        made = RecordExport(
            requested_by=by,
            agent=audit.current_agent(),
            via=audit.current_via(),
            format=chosen.format,
            selection=selection,
            search=_search_of(wanted),
            records=records,
            fields=fields,
            projects=[p.pk for p in projects],
            read_in=sorted(read_in),
            name=name,
            limits=limits.stored() if (limits := permissions.token_limits(by)) else None,
            background=len(pinned) > INLINE,
        )
        if previous := submit(made, list(projects)):
            return previous
        audit.record(
            "entities.export_requested",
            actor=by,
            target=made,
            project=projects[0] if len(projects) == 1 else None,
            data={
                "export": str(made.pk),
                "format": chosen.format,
                "selection": selection,
                "search": made.search,
                "fields": fields,
                "projects": [str(p.pk) for p in projects],
                "count": len(records),
                "records": [{"id": i, "hrid": h, "revision": r} for i, h, r in records],
            },
        )
    if not made.background:
        _write(made)
        made.refresh_from_db()
    return made


def _waiting() -> QuerySet[RecordExport]:
    """Background exports a task is still to write, or is writing."""
    return RecordExport.objects.filter(
        state__in=(RecordExportState.QUEUED, RecordExportState.WRITING),
        background=True,
        created_at__gte=clock.now() - WAITING_FOR,
    )


def submit(made: RecordExport, projects: list[Project]) -> RecordExport | None:
    """Inside the request transaction, reuse a recent pending request or save this one.
    A new background export and its task commit together with the request event."""
    if made.background and (previous := _room_for(made, projects)):
        return previous
    made.save(force_insert=True)
    if made.background:
        made.writer = {"task": str(write_record_export.enqueue(str(made.pk)).id)}
        made.save(update_fields=["writer"])
    return None


def _room_for(made: RecordExport, projects: list[Project]) -> RecordExport | None:
    """Refuses another background export past :data:`MOST_WAITING` of the person's, or past
    :data:`MOST_WAITING_IN_A_PROJECT` with records of one of ``projects``. Holds the
    person's and the projects' locks until the transaction ends, so two at once can't both
    take the last place."""
    by = made.requested_by
    ordered = sorted(projects, key=lambda p: p.pk)
    with connection.cursor() as cursor:
        for key in [f"user:{by.pk}", *(f"project:{p.pk}" for p in ordered)]:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                [f"iki_record_exports:{key}"],
            )
    waiting = _waiting()
    personal = waiting.filter(requested_by=by)
    previous = (
        personal.filter(
            Q(search__isnull=True) if made.search is None else Q(search=made.search),
            Q(limits__isnull=True) if made.limits is None else Q(limits=made.limits),
            format=made.format,
            records=made.records,
            fields=made.fields,
            agent=made.agent,
            via=made.via,
            read_in=made.read_in,
            created_at__gte=clock.now() - REPEAT_WITHIN,
        )
        .order_by("-created_at")
        .first()
    )
    if previous:
        return previous
    if personal.count() >= MOST_WAITING:
        raise TooMany(
            f"You have {MOST_WAITING} exports waiting to be written. Export more once one of "
            "them is ready.",
            field="entities",
        )
    held: dict[uuid.UUID, int] = {}
    for listed in waiting.filter(projects__overlap=[p.pk for p in ordered]).values_list(
        "projects", flat=True
    ):
        for pk in listed:
            held[pk] = held.get(pk, 0) + 1
    for project in ordered:
        if held.get(project.pk, 0) >= MOST_WAITING_IN_A_PROJECT:
            raise TooMany(
                f"{project.name} has {MOST_WAITING_IN_A_PROJECT} exports waiting to be "
                "written. Export more once one of them is ready.",
                field="entities",
            )
    return None


def _found(by: User, ref: str, project: Project | None) -> Pinned:
    readable = access.visible(by).filter(purged_at__isnull=True)
    try:
        matches = list(readable.filter(pk=uuid.UUID(ref)))
    except ValueError:
        matches = list(readable.filter(hrid=ref.strip().upper()))
    if len(matches) > 1:
        held = [m for m in matches if project is not None and m.owner_project_id == project.pk]
        if len(held) != 1:
            raise Refused(
                f"{matches[0].hrid} names a record in each of several projects: pick it by "
                "its UUID, or say which project's.",
                field="entities",
            )
        matches = held
    if not matches:
        raise NotReadable(f"There's no entity {ref} you can read.", field="entities")
    found = matches[0]
    return Pinned(found.pk, found.hrid, found.revision, found.type, found.owner_project_id)


def _read_in(by: User, pinned: list[Pinned]) -> set[uuid.UUID]:
    """For each record, a project its reader reads it through: its own project where they
    can, or one it's linked into."""
    readable = set(access.readable_projects(by).values_list("pk", flat=True))
    through: dict[uuid.UUID, uuid.UUID] = {
        p.id: p.project for p in pinned if p.project is not None and p.project in readable
    }
    if rest := [p.id for p in pinned if p.id not in through]:
        for entity, project in ProjectLink.objects.filter(
            entity_id__in=rest, project_id__in=readable
        ).values_list("entity_id", "project_id"):
            through.setdefault(entity, project)
    return set(through.values())


def _searched(by: User, wanted: search.Search) -> list[Pinned]:
    """Every record the search finds, in its order, each at its revision then: all of them
    read in one snapshot, each page under a search's time limit."""
    found: list[Pinned] = []
    with snapshot():
        records = search.queryset(by, wanted)
        cursor: str | None = None
        while True:
            with search.time_limit():
                rows, cursor = search.page(records, wanted, cursor, PAGE)
            found += [Pinned(e.pk, e.hrid, e.revision, e.type, e.owner_project_id) for e in rows]
            if len(found) > MAX_RECORDS:
                raise Refused(
                    f"The search finds more than {MAX_RECORDS:,} records, the most one file "
                    "holds: narrow it first.",
                    field="search",
                )
            if cursor is None:
                return found


def _checked(
    pinned: list[Pinned], file_format: str, data: Sequence[str] | None
) -> tuple[exports.Format, list[str]]:
    """The format, which each record's type must export for many records, and the fields
    an SDF carries: those asked for, or every one all its types can carry."""
    chosen: exports.Format | None = None
    compound: dict[str, CompoundExport] = {}
    unexported: dict[str, list[str]] = {}
    for one in pinned:
        match = exports.format_of(one.type, file_format)
        if match is None or match[1].many == "one":
            unexported.setdefault(one.type, []).append(one.hrid)
            continue
        export_, chosen = match
        if isinstance(export_, CompoundExport):
            compound[one.type] = export_
    if unexported or chosen is None:
        named = "; ".join(
            f"{_plural(t)} ({', '.join(h[:3])}{' and more' if len(h) > 3 else ''})"
            for t, h in unexported.items()
        )
        raise Refused(
            f"Not every record exports as one {file_format} file of many: {named} don't.",
            field="format",
        )
    if data is not None and chosen.format != "sdf":
        raise Refused(f"{chosen.label} holds no fields as data.", field="fields")
    if chosen.format != "sdf":
        return chosen, []
    if data is None:
        offered = [exports.data_fields(t, e) for t, e in compound.items()]
        return chosen, [f for f in offered[0] if all(f in o for o in offered[1:])]
    for type_name, export_ in compound.items():
        try:
            exports.check_data_fields(type_name, export_, data)
        except exports.Unexportable as why:
            raise Refused(str(why), field="fields") from None
    return chosen, list(dict.fromkeys(data))


def _plural(type_name: str) -> str:
    found = registry.types().get(type_name)
    if found is None:
        return type_name
    return found.label_plural or f"{found.label or found.name}s"


def _listed(pinned: list[Pinned]) -> str:
    shown = ", ".join(p.hrid for p in pinned[:5])
    more = f" and {len(pinned) - 5:,} more" if len(pinned) > 5 else ""
    return f"{shown}{more}"


#: What a download's name may not hold: path separators, and what some systems refuse.
_NOT_IN_A_NAME = str.maketrans(dict.fromkeys('\\/:*?"<>|', "_"))


def _file_name(pinned: list[Pinned], chosen: exports.Format, projects: list[Project]) -> str:
    """``Kinase Atlas Proteins (12).fasta``: the project's name where they're all one's,
    what they are, and how many."""
    kinds = {p.type for p in pinned}
    what = _plural(next(iter(kinds))) if len(kinds) == 1 else "Records"
    words = f"{projects[0].name} {what}" if len(projects) == 1 else what
    safe = " ".join("".join(c for c in words if c.isprintable()).translate(_NOT_IN_A_NAME).split())
    extension = "zip" if chosen.many == "zip" else chosen.extension
    return f"{safe[:150]} ({len(pinned):,}).{extension}"


def _search_of(wanted: search.Search | None) -> dict[str, Any] | None:
    if wanted is None:
        return None
    return {
        "type": wanted.type,
        "exact_type": wanted.exact_type,
        "project": str(wanted.project) if wanted.project else None,
        "archived": wanted.archived,
        "q": wanted.q,
        "collection": wanted.collection,
        "run": wanted.run,
        "where": dict(wanted.where) if wanted.where else None,
        "sort": wanted.sort,
        "descending": wanted.descending,
        "then": search.then_json(wanted.then),
    }


# --- Writing ------------------------------------------------------------------------------------


#: Attempts at a background export while the sandbox is busy or away.
ATTEMPTS = 4
#: Between them.
RETRY_AFTER = timedelta(seconds=30)


@task(takes_context=True, max_attempts=ATTEMPTS)
def write_record_export(context: TaskContext[Any, Any], export_id: str) -> str:
    """Writes an export's file and keeps it in the file store."""
    # A worker whose lease expired may still be running. Serialize only attempts
    # for this file, without holding a transaction between batches or during upload.
    with connection.cursor() as cursor:
        cursor.execute("SELECT hashtextextended(%s, 0)", [f"iki-export:{export_id}"])
        lock = cursor.fetchone()[0]
    with fence.background(lock, exclusive=True):
        return _attempt(export_id, last=context.attempt >= ATTEMPTS)


def _attempt(export_id: str, *, last: bool) -> str:
    made = RecordExport.objects.select_related("requested_by").defer("references").get(pk=export_id)
    # Again if a runner stopped partway: the file is written afresh, to the same key.
    if made.state not in (RecordExportState.QUEUED, RecordExportState.WRITING):
        return str(made.state)
    # Redelivery after process loss. The store may already have aborted this ID.
    try:
        _abort(made)
    except Exception as error:
        if not last or standby_drain.refusal(error):
            raise
        logger.exception("record_export_restart_failed", export=str(made.pk))
        return failed(made, storage_failure(error))
    # It reads as the request would have: within the token's projects, scopes and agent.
    if made.limits is not None:
        limits = permissions.TokenLimits.restored(made.limits)
        if limits is None:
            return failed(
                made, "The app it was asked for through can no longer read records. Export again."
            )
        permissions.limit_to(made.requested_by, limits)
    if made.format == ACTIVITY:
        from iki_server.audit import exports as activity_exports

        return activity_exports.write(made, last=last)
    return _write(made, background=True, last=last)


def _abort(made: RecordExport) -> None:
    if upload := made.writer.get("upload"):
        key = storage.record_export_key(made.pk)
        storage.abort_multipart(key, upload)
        # The store can finish before the final access check or a process loss.
        # Only unpublished attempts have an upload receipt.
        if storage.exists(key):
            storage.delete_for_good(key)
        made.writer.pop("upload")
        made.save(update_fields=["writer"])


def upload(made: RecordExport, chunks: Iterable[bytes], media_type: str) -> tuple[str, int]:
    """Save the upload ID before the first read, independently of the selection snapshot."""

    def remember(upload_id: str) -> None:
        made.writer["upload"] = upload_id
        made.save(update_fields=["writer"])

    return storage.upload_stream(
        storage.record_export_key(made.pk), chunks, started=remember, media_type=media_type
    )


def storage_failure(
    error: Exception, *, fallback: str = "The file could not be written. Ask for the export again."
) -> str:
    if isinstance(error, (TimeoutError, ReadTimeoutError, ConnectTimeoutError)) or (
        isinstance(error, storage.StorageError) and error.code == "unreachable"
    ):
        return "The file store did not respond in time. Ask for the export again."
    return fallback


class _TooBig(Exception):  # noqa: N818 - caught here, never raised beyond
    pass


class _Spool:
    """The file as it's written, counted and refused past :data:`MAX_BYTES`."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._out = path.open("wb")
        self.size = 0

    def add(self, content: bytes) -> None:
        self.size += len(content)
        if self.size > MAX_BYTES:
            raise _TooBig
        self._out.write(content)

    def close(self) -> None:
        self._out.close()


def _zip_entry(gathered: exports.Gathered, taken: set[str]) -> zipfile.ZipInfo:
    """A record's place in a ZIP: its file's name, unique there, dated by its revision."""
    name = gathered.name
    if name in taken:
        stem, dot, extension = name.rpartition(".")
        name = f"{stem} ({gathered.record.hrid}){dot}{extension}"
    taken.add(name)
    when = (
        gathered.record.revised_at
        if isinstance(gathered.record, plugin_writers.PluginRecord)
        else None
    )
    stamp = when.astimezone(UTC).timetuple()[:6] if when is not None else (1980, 1, 1, 0, 0, 0)
    entry = zipfile.ZipInfo(name, date_time=max(stamp, (1980, 1, 1, 0, 0, 0)))
    entry.compress_type = zipfile.ZIP_STORED
    entry.create_system = 3  # Unix, so the permissions below mean what they say
    entry.external_attr = 0o100644 << 16
    return entry


def _write(made: RecordExport, *, background: bool = False, last: bool = True) -> str:
    made.state = RecordExportState.WRITING
    made.save(update_fields=["state"])
    by = made.requested_by
    chosen = exports.find_format(made.format)
    if chosen is None:
        return failed(made, f"{made.format} is no longer installed, so it can't be written.")
    notes: dict[str, list[str]] = {}
    refused: dict[str, str] = {}
    read: set[uuid.UUID] = set()
    identity: dict[str, str] = {}
    try:
        with tempfile.TemporaryDirectory(prefix="iki-record-export-") as tmp:
            spool = _Spool(Path(tmp) / "file")
            try:
                identity = _written_out(made, by, chosen, spool, notes, refused, read, background)
            finally:
                spool.close()
            if refused:
                return failed(made, _refusal(refused), refused=refused)
            if chosen.plugin is not None and chosen.many != "zip":
                with spool.path.open("rb") as written:
                    exports.check_signature(chosen, written.read(4096), "a file")
            media_type = "application/zip" if chosen.many == "zip" else chosen.media_type
            with spool.path.open("rb") as source:
                sha256, size = upload(
                    made, iter(lambda: source.read(storage.READ_CHUNK), b""), media_type
                )
    except _TooBig:
        return failed(
            made,
            f"The file would be over {MAX_BYTES // 1024 // 1024:,} MB: export fewer records "
            "at a time.",
        )
    except exports.Unexportable as why:
        logger.warning("record_export_writer_failed", export=str(made.pk), error=str(why))
        return failed(made, str(why))
    except plugin_writers.WriterBroke as error:
        return failed(made, f"{error} No file was made: try again, or tell your administrator.")
    except plugin_writers.SandboxUnavailable as error:
        if not last:
            made.state = RecordExportState.QUEUED
            made.save(update_fields=["state"])
            raise Retry(str(error), after=RETRY_AFTER) from None
        return failed(made, f"{error} No file was made: export again.")
    except Exception as error:
        if standby_drain.refusal(error):
            raise
        logger.exception("record_export_failed", export=str(made.pk))
        failed(made, storage_failure(error))
        raise
    now = timezone.now()
    made.state = RecordExportState.READY
    made.done = len(made.records)
    made.sha256 = sha256
    made.size = size
    made.notes = notes
    made.references = sorted(read)
    made.writer = identity
    made.finished_at = now
    made.expires_at = now + KEPT
    made.save(
        update_fields=[
            "state",
            "done",
            "sha256",
            "size",
            "notes",
            "references",
            "writer",
            "finished_at",
            "expires_at",
        ]
    )
    return str(made.state)


def _written_out(
    made: RecordExport,
    by: User,
    chosen: exports.Format,
    spool: _Spool,
    notes: dict[str, list[str]],
    refused: dict[str, str],
    read: set[uuid.UUID],
    background: bool,
) -> dict[str, str]:
    """Writes the file to ``spool``: one of the format's files of all the records, or a ZIP
    of one each. Returns which code wrote it. A writer that refuses a record is asked for
    the rest, so the failure names every one; nothing more is kept once one is refused."""
    each = chosen.many == "zip"
    file_writer = exports.writer(made.format, background=background)
    try:
        if each:
            archive = zipfile.ZipFile(cast("IO[bytes]", _Appending(spool.add)), "w")
            taken: set[str] = set()
        else:
            spool.add(exports.edges(file_writer, "begin", len(made.records)))
        for done, (key, hrid, revision) in enumerate(made.records, start=1):
            gathered = _gathered(by, key, hrid, revision, chosen, made.fields, refused)
            if gathered is not None:
                head = exports.edges(file_writer, "begin", 1) if each else b""
                written = _written(file_writer, gathered, refused)
                tail = exports.edges(file_writer, "end") if each else Written(b"", [])
                if written is not None and not refused:
                    read |= gathered.read
                    if written.left_out or tail.left_out:
                        notes[hrid] = [*written.left_out, *tail.left_out]
                    if each:
                        content = head + written.content + tail.content
                        exports.check_signature(chosen, content, f"{hrid}'s file")
                        archive.writestr(_zip_entry(gathered, taken), content)
                    else:
                        spool.add(written.content)
            if done % PROGRESS_EVERY == 0:
                RecordExport.objects.filter(pk=made.pk).update(done=done)
        if each:
            if not refused:
                archive.close()
        else:
            tail = exports.edges(file_writer, "end")
            if tail.left_out:
                # What the file as a whole couldn't hold, under no record's HRID.
                notes[""] = tail.left_out
            spool.add(tail.content)
    finally:
        exports.closed(file_writer)
    return dict(file_writer.identity)


class _Appending:
    """A write-only stream into the spool, for :mod:`zipfile`, which then writes the ZIP
    in one pass: each entry's sizes after it, in a data descriptor."""

    def __init__(self, add: Callable[[bytes], None]) -> None:
        self._add = add
        self._at = 0

    def write(self, data: bytes) -> int:
        self._add(bytes(data))
        self._at += len(data)
        return len(data)

    def tell(self) -> int:
        return self._at

    def flush(self) -> None:
        pass


def _gathered(
    by: User,
    key: str,
    hrid: str,
    revision: int,
    chosen: exports.Format,
    fields: list[str],
    refused: dict[str, str],
) -> exports.Gathered | None:
    """What a pinned record is written from; or None, saying why it can't be."""
    entity = Entity.objects.filter(pk=key, purged_at__isnull=True).first()
    if entity is None:
        refused[hrid] = "it was purged after the export was asked for."
        return None
    match = exports.format_of(entity.type, chosen.format)
    if match is None or isinstance(match[0], ReportExport):
        refused[hrid] = f"its type no longer exports {chosen.label}."
        return None
    try:
        return exports.gather(
            by, entity, revision, match[0], chosen, data=fields if chosen.format == "sdf" else None
        )
    except exports.Unexportable as why:
        refused[hrid] = str(why)
        return None


def _written(
    file_writer: exports.Writer, gathered: exports.Gathered, refused: dict[str, str]
) -> Written | None:
    """The record as the file's writer writes it; or None, saying why it refused."""
    try:
        return exports.written_by(file_writer, gathered)
    except exports.Unexportable as why:
        refused[gathered.record.hrid] = str(why)
        return None


def _refusal(refused: dict[str, str]) -> str:
    shown = [f"{hrid}: {why}" for hrid, why in list(refused.items())[:NAMED]]
    more = len(refused) - NAMED
    rest = f" And {more:,} more." if more > 0 else ""
    count = len(refused)
    return (
        f"{count:,} record{'s' if count > 1 else ''} can't be written, so no file was made: "
        "export again without "
        f"{'them' if count > 1 else 'it'}. " + " ".join(shown) + rest
    )


def failed(made: RecordExport, message: str, *, refused: dict[str, str] | None = None) -> str:
    _mark_failed(made, message, refused=refused)
    _clean_failed(made)
    return str(made.state)


def _mark_failed(
    made: RecordExport, message: str, *, refused: dict[str, str] | None = None
) -> None:
    made.state = RecordExportState.FAILED
    made.error = message
    made.refused = refused or {}
    made.finished_at = timezone.now()
    made.save(update_fields=["state", "error", "refused", "finished_at"])
    if made.format == ACTIVITY:
        from iki_server.audit.models import ActivityBatch

        ActivityBatch.objects.filter(export=made).delete()


def _clean_failed(made: RecordExport) -> None:
    """Keep the receipt for maintenance until all storage cleanup succeeds."""
    try:
        _abort(made)
    except Exception as error:
        if standby_drain.refusal(error):
            raise
        logger.exception("record_export_cleanup_failed", export=str(made.pk))


# --- Downloading ---------------------------------------------------------------------------------


def theirs(by: User) -> QuerySet[RecordExport]:
    """The exports ``by`` asked for whose records are all in projects they can read now, as
    a token given some projects reads them (ADR 0152)."""
    readable = list(access.readable_projects(by).values_list("pk", flat=True))
    return RecordExport.objects.filter(requested_by=by, read_in__contained_by=readable).exclude(
        format=ACTIVITY
    )


def download_url(by: User, made: RecordExport) -> str:
    """A short-lived URL for the file, for its requester while they can read all of it.
    Each one is in the audit log."""
    if made.state != RecordExportState.READY:
        raise Refused(
            "It expired: its file was deleted. Export again."
            if made.state == RecordExportState.EXPIRED
            else "It failed: there's no file to download."
            if made.state == RecordExportState.FAILED
            else "It isn't ready yet."
        )
    if made.references is None or not access.all_references_readable(by, made.references):
        raise Refused("It holds a record you can no longer read, so it can't be downloaded.")
    chosen = exports.find_format(made.format)
    media_type = (
        "application/octet-stream"
        if chosen is None
        else "application/zip"
        if chosen.many == "zip"
        else chosen.media_type
    )
    projects = list(Project.objects.filter(pk__in=made.projects))
    audit.record(
        "entities.exported",
        actor=by,
        target=made,
        project=projects[0] if len(projects) == 1 else None,
        data={
            "export": str(made.pk),
            "format": made.format,
            "file": made.name,
            "sha256": made.sha256,
            "size": made.size,
            "projects": [str(p) for p in made.projects],
            "count": len(made.records),
            "records": [{"id": i, "hrid": h, "revision": r} for i, h, r in made.records],
            # What the file couldn't hold of each record, as it says it where it can.
            "left_out": made.notes,
            "fields": made.fields,
            "writer": made.writer,
        },
    )
    return storage.download_url(
        storage.uri(storage.record_export_key(made.pk)), "", made.name, media_type
    )


#: How long past its writer's deadline an export written while its request waits is taken
#: as interrupted: well past any request's, too.
INTERRUPTED_AFTER = timedelta(minutes=15)


def interrupted() -> int:
    """Release interrupted inline requests and exports whose tasks have ended."""
    from iki_server.audit.models import ActivityBatch

    inline = Q(
        background=False,
        created_at__lte=timezone.now()
        - timedelta(seconds=plugin_writers.inline_deadline())
        - INTERRUPTED_AFTER,
    )
    ended = Q(background=True, writer__has_key="task") & ~active_task("writer")
    stale = RecordExport.objects.filter(
        inline | ended,
        state__in=(RecordExportState.QUEUED, RecordExportState.WRITING),
    )
    ActivityBatch.objects.exclude(
        export__state__in=(RecordExportState.QUEUED, RecordExportState.WRITING)
    ).delete()
    count = 0
    for pk in stale.values_list("pk", flat=True):
        with transaction.atomic():
            made = stale.select_for_update(skip_locked=True).filter(pk=pk).first()
            if made is None:
                continue
            _mark_failed(made, "Writing it was interrupted, so no file was made: export again.")
            logger.warning("record_export_interrupted", export=str(made.pk))
            count += 1
    # No running writer owns these attempts. A failed abort leaves its receipt
    # intact and cannot delay the state change of another interrupted request.
    pending = RecordExport.objects.filter(
        ~active_task("writer"), state=RecordExportState.FAILED, writer__has_key="upload"
    )
    for made in pending.only("id", "writer").iterator():
        _clean_failed(made)
    return count


def expire(*, cleanup: Cleanup | None = None) -> int:
    """Delete expired exports outside legal holds."""
    due = RecordExport.objects.filter(
        state=RecordExportState.READY, expires_at__lte=timezone.now()
    ).only("projects")
    return expire_exports(
        cleanup or Cleanup(),
        due,
        Q(projects__overlap=holds.on().values("project_id")),
        lambda made: made.projects,
        storage.record_export_key,
        RecordExportState.EXPIRED,
    )
