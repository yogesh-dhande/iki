"""Find and preview authorized passages and captured values in numbered notebook documents,
and what entries say about their work beside them: deviations from and skips of protocol
steps, amendment reasons and the reasons reviews returned them for correction (ADR 0363)."""

from __future__ import annotations

import contextlib
import datetime as dt
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Context, Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django.core.exceptions import EmptyResultSet
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q, QuerySet, Subquery, UUIDField
from django.db.models.expressions import RawSQL

from iki_plugin_iki__core.models import NotebookEntry, NotebookEntry_body
from iki_server.core.ids import uuid_array
from iki_server.core.snapshots import snapshot
from iki_server.entities import access
from iki_server.entities.models import (
    Entity,
    NotebookCaptureRow,
    NotebookEdit,
    NotebookSearchDocument,
    NotebookSearchNote,
    NotebookSearchPassage,
    NotebookSearchValue,
    ProjectLink,
    RevisionKind,
)
from iki_server.entities.values import shape
from iki_spec import titles, units
from iki_spec.model import entered_unit_field

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence
    from collections.abc import Set as AbstractSet

    from iki_server.accounts.models import User
    from iki_server.entities.pipeline import Plan
    from iki_spec.model import Field

MAX_MATCHES = 5
EXCERPT_CONTEXT = 60
#: Text a phrase is found within, and scalars found by their canonical value. These are
#: the record preview's scalar types, with text (ADR 0363).
TEXTS = frozenset({"enum", "string", "text"})
SCALARS = frozenset({"bool", "date", "datetime", "decimal", "float", "int", "quantity"})
#: The longest text kept whole for an exact match: no query is longer (ADR 0037).
MAX_TERM = 200
#: Phrases shorter than this have no trigram to search by, so they match whole values.
MIN_PHRASE = 3
#: Captured rows read from history at a time.
READ_BATCH = 500
#: Captured values sort after a table block's own heading and caption.
VALUE_PART = 2**31 - 1
#: A step's outcome sorts after its instruction; what's said above the document, before it.
NOTE_PART = 2**30
#: What a note is: what was done in place of a protocol step and why, why one was skipped,
#: why the entry amends a released one, why a review returned it for correction.
NOTE_KINDS = ("deviation", "skip", "amendment", "return")
_DIGITS = Context(prec=1000)
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_BOOLEANS = {"true": "true", "yes": "true", "false": "false", "no": "false"}


#: The projection's layout. A document an older layout built keeps serving searches until
#: deployment rebuilds it before the new pods serve.
VERSION = 4
BATCH = 200


def index(edits: Sequence[NotebookEdit]) -> dict[UUID, int]:
    """Replace the projections under the entries' locks in the checkpoint transaction."""
    documents = {}
    wanted = {}
    for edit in edits:
        if edit.revision is None:
            raise ValueError("Notebook search indexes numbered edits.")
        documents[edit.entity_id] = (edit.sequence, edit.revision)
        wanted[edit.entity_id] = (edit.sequence, edit.body)
    published = _publish(documents, {edit.entity_id: edit.body for edit in edits})
    _refresh_values(wanted)
    return published


def notes_change(plan: Plan) -> bool:
    """Whether a revision can change what an entry's notes say: a step's outcome recorded,
    an amendment begun, a state change such as a return for correction."""
    from iki_server.entities import notebooks, protocols

    return plan.state is not None or bool(
        {protocols.STEPS, notebooks.AMENDMENT} & plan.values.keys()
    )


def noted(entity_id: UUID) -> None:
    """Bring the entry's notes up to date with a revision that left its document alone, in
    that revision's transaction. An entry without a numbered document has none yet: its
    first checkpoint reads them."""
    document = NotebookSearchDocument.objects.filter(entity_id=entity_id).first()
    if document is None:
        return
    body = (
        NotebookEdit.objects.filter(entity_id=entity_id, sequence=document.sequence)
        .values_list("body", flat=True)
        .first()
    )
    _replace_notes({entity_id: body or []})


def _replace_notes(bodies: Mapping[UUID, Sequence[Mapping[str, Any]]]) -> None:
    NotebookSearchNote.objects.filter(document_id__in=list(bodies)).delete()
    NotebookSearchNote.objects.bulk_create(_read_notes(bodies), batch_size=1000)


def _read_notes(bodies: Mapping[UUID, Sequence[Mapping[str, Any]]]) -> list[NotebookSearchNote]:
    """What the entry says about its work as it is now: each protocol step's deviation or
    skip, placed at the step's block in ``body``, its numbered document; why it amends a
    released entry; and each reason a review gave for returning it for correction."""
    from iki_plugin_iki__core.models import (
        NotebookEntry_amendment,
        NotebookEntry_protocol_steps,
    )
    from iki_server.entities import protocols

    # A run's step blocks in the entry name the published steps they were copied from.
    steps: dict[tuple[UUID, str], tuple[UUID, int]] = {}
    for entity_id, body in bodies.items():
        for order, block in enumerate(body, start=1):
            source = block.get(protocols.STEP_LINK)
            if block.get("kind") == "step" and block.get("block_id") and source:
                steps[entity_id, str(source)] = (UUID(str(block["block_id"])), order)
    notes: list[NotebookSearchNote] = []

    def note(
        entity_id: UUID,
        kind: str,
        number: int,
        part: int,
        text: str | None,
        *,
        at: tuple[UUID | None, int] = (None, 0),
        revision: int | None = None,
        source: UUID | None = None,
    ) -> None:
        said = " ".join((text or "").split())
        if said:
            notes.append(
                NotebookSearchNote(
                    document_id=entity_id,
                    kind=kind,
                    number=number,
                    part=part,
                    block_id=at[0],
                    block_order=at[1],
                    revision=revision,
                    source_id=source,
                    text=said,
                )
            )

    for entity_id, position, source, status, performed, reason in (
        NotebookEntry_protocol_steps.objects.filter(entity_id__in=list(bodies))
        .order_by("position")
        .values_list("entity_id", "position", "block_id", "status", "performed", "reason")
    ):
        at = steps.get((entity_id, source), (None, 0))
        if status == "done_with_deviation":
            note(entity_id, "deviation", position, 0, performed, at=at)
            note(entity_id, "deviation", position, 1, reason, at=at)
        elif status == "skipped":
            note(entity_id, "skip", position, 1, reason, at=at)
    for entity_id, record_id, reason in NotebookEntry_amendment.objects.filter(
        entity_id__in=list(bodies)
    ).values_list("entity_id", "record_id_id", "reason"):
        note(entity_id, "amendment", 0, 0, reason, source=record_id)
    with connection.cursor() as cursor:
        # A return for correction is a state change signed with that meaning (ADR 0126).
        cursor.execute(
            """
            SELECT r.entity_id, r.number, r.reason FROM iki_revision r
            WHERE r.entity_id = ANY(%s::uuid[]) AND r.kind = %s AND r.reason <> ''
              AND EXISTS (
                  SELECT 1 FROM iki_signature s
                  WHERE s.id = ANY(r.signatures) AND s.meaning = 'correction_return'
              )
            ORDER BY r.number
            """,
            [uuid_array(bodies), RevisionKind.STATE_CHANGED],
        )
        for entity_id, number, reason in cursor.fetchall():
            note(entity_id, "return", number, 0, reason, revision=number)
    return notes


# The caller already knows every numbered key. Joining through the document
# table can scan all the entries imported so far for each batch (ADR 0056).
_PASSAGES = """
    SELECT n.entity_id, p.block_order, p.part, p.block_id, p.passage, p.file_id
    FROM unnest(%s::uuid[], %s::integer[]) AS n(entity_id, sequence)
    CROSS JOIN LATERAL (
        SELECT body FROM iki_notebook_edit
        WHERE entity_id = n.entity_id AND sequence = n.sequence LIMIT 1
    ) e
    CROSS JOIN LATERAL iki_notebook_search_passages(e.body) AS p
"""


def _publish(
    documents: Mapping[UUID, tuple[int, int]],
    bodies: Mapping[UUID, Sequence[Mapping[str, Any]]],
) -> dict[UUID, int]:
    """Publish only the latest numbered edits and return their stored revisions."""
    # Compare RETURNING with the intended checkpoints. Reading the documents
    # back can scan the entire uncommitted import for each key (ADR 0056).
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO iki_notebook_search_document (entity_id, sequence, revision, version)
            SELECT b.id, e.sequence, e.revision, %s
            FROM unnest(%s::uuid[]) AS b(id)
            CROSS JOIN LATERAL (
                SELECT sequence, revision FROM iki_notebook_edit
                WHERE entity_id = b.id AND revision IS NOT NULL
                ORDER BY sequence DESC LIMIT 1
            ) e
            ON CONFLICT (entity_id) DO UPDATE
                SET sequence = excluded.sequence, revision = excluded.revision,
                    version = excluded.version
            RETURNING entity_id, sequence, revision
            """,
            [VERSION, uuid_array(documents)],
        )
        saved = {pk: (sequence, revision) for pk, sequence, revision in cursor}
    for pk, (sequence, revision) in documents.items():
        if saved.get(pk) != (sequence, revision):
            raise RuntimeError(f"Notebook {pk} revision {revision} has no matching numbered edit.")
    NotebookSearchPassage.objects.filter(document_id__in=list(saved)).delete()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO iki_notebook_search_passage
                (document_id, block_order, part, block_id, passage, file_id)
            """
            + _PASSAGES,
            [uuid_array(saved), [sequence for sequence, _ in saved.values()]],
        )
    _replace_notes(bodies)
    return {pk: revision for pk, (_, revision) in saved.items()}


def captured(entry: Entity) -> None:
    """Index rows captured into the already numbered document, in the capture transaction.

    A row captured into a pending draft waits for the checkpoint that numbers it."""
    document = NotebookSearchDocument.objects.filter(entity_id=entry.pk).first()
    if document is None:
        return  # The first checkpoint reads the capture pins.
    body = (
        NotebookEdit.objects.filter(entity_id=entry.pk, sequence=document.sequence)
        .values_list("body", flat=True)
        .get()
    )
    _refresh_values({entry.pk: (document.sequence, body)})


class Outcome(StrEnum):
    """What rebuilding an entry's projection did."""

    INDEXED = "indexed"
    #: Already built from its latest numbered snapshot, by this layout.
    CURRENT = "current"
    #: A checkpoint numbered a later snapshot while this one was read, and indexed it.
    SUPERSEDED = "superseded"
    #: Purged, or never numbered: nothing to search.
    GONE = "gone"


def _latest(ids: Sequence[UUID]) -> dict[UUID, tuple[int, int, list[dict[str, Any]]]]:
    """Each entry's latest numbered edit: its sequence, revision and body."""
    found = (
        NotebookEdit.objects.filter(entity_id__in=ids, revision__isnull=False)
        .order_by("entity_id", "-sequence")
        .distinct("entity_id")
        .values_list("entity_id", "sequence", "revision", "body")
    )
    return {
        entity_id: (sequence, cast("int", revision), body)
        for entity_id, sequence, revision, body in found
    }


def _built(found: Mapping[UUID, tuple[int, int, Any]]) -> set[UUID]:
    """The entries whose projection was built from this latest snapshot, by this layout."""
    return {
        entity_id
        for entity_id, sequence in NotebookSearchDocument.objects.filter(
            entity_id__in=list(found), version=VERSION
        ).values_list("entity_id", "sequence")
        if found[entity_id][0] == sequence
    }


def batches(after: UUID | None = None, size: int = BATCH) -> Iterator[list[UUID]]:
    """Unpurged entries, including subtypes, in the same order as the rebuild locks."""
    entries = NotebookEntry.objects.filter(purged_at__isnull=True)
    while True:
        page = entries.filter(pk__gt=after) if after is not None else entries
        ids = list(page.order_by("pk").values_list("pk", flat=True)[:size])
        if not ids:
            return
        yield ids
        after = ids[-1]


@dataclass(frozen=True)
class Rebuild:
    outcomes: dict[UUID, Outcome]
    published: dict[UUID, int]


def rebuild(entity_id: UUID, *, force: bool = False) -> Outcome:
    """Build an entry's projection from its latest numbered snapshot and capture pins."""
    return rebuild_many([entity_id], force=force).outcomes[entity_id]


def rebuild_many(ids: Sequence[UUID], *, force: bool = False) -> Rebuild:
    """Build each entry's projection from its latest numbered snapshot and capture pins.

    The pinned values are read first, a batch at a time, without the entries' write locks.
    Then lock the batch in ID order and check the snapshots again before anything is
    published: a checkpoint since then has indexed its own snapshot as it committed, so
    this one is dropped. Rows captured meanwhile are read under the lock. Without
    ``force``, a projection already built from the latest snapshot by this layout is left
    alone."""
    found = _latest(ids)
    outcomes = {entity_id: Outcome.GONE for entity_id in ids if entity_id not in found}
    if not force:
        outcomes |= dict.fromkeys(_built(found), Outcome.CURRENT)
    wanted = {e: (sequence, body) for e, (sequence, _, body) in found.items() if e not in outcomes}
    read = _read_values_many(wanted)
    if not read:
        return Rebuild(outcomes, {})
    rebuilt = _publish_checked(found, read, force=force)
    return Rebuild(outcomes | rebuilt.outcomes, rebuilt.published)


@transaction.atomic
def _publish_checked(
    found: Mapping[UUID, tuple[int, int, list[dict[str, Any]]]],
    read: Mapping[UUID, list[NotebookSearchValue]],
    *,
    force: bool,
) -> Rebuild:
    entries = dict(
        Entity.objects.select_for_update(no_key=True)
        .filter(pk__in=list(read))
        .order_by("pk")
        .values_list("pk", "purged_at")
    )
    live = {pk: found[pk] for pk, purged in entries.items() if purged is None}
    outcomes = dict.fromkeys(read.keys() - live.keys(), Outcome.GONE)
    if outcomes:
        NotebookSearchDocument.objects.filter(pk__in=list(outcomes)).delete()
    latest = dict(
        NotebookEdit.objects.filter(entity_id__in=list(live), revision__isnull=False)
        .order_by("entity_id", "-sequence")
        .distinct("entity_id")
        .values_list("entity_id", "sequence")
    )
    current = set() if force else _built(live)
    documents = {}
    wanted = {}
    for pk, (sequence, revision, body) in live.items():
        if latest.get(pk) != sequence:
            outcomes[pk] = Outcome.SUPERSEDED
        elif pk in current:
            outcomes[pk] = Outcome.CURRENT
        else:
            documents[pk] = (sequence, revision)
            wanted[pk] = (sequence, body)
            outcomes[pk] = Outcome.INDEXED
    published = {}
    if wanted:
        published = _publish(documents, {pk: body for pk, (_, body) in wanted.items()})
        NotebookSearchValue.objects.filter(document_id__in=list(wanted)).delete()
        values = [value for pk in wanted for value in read[pk]]
        # Include rows captured into these snapshots since the read.
        seen = {(value.capture_id, value.row_id) for value in values}
        added = _read_values_many(wanted, skip=seen)
        values.extend(value for group in added.values() for value in group)
        NotebookSearchValue.objects.bulk_create(values, batch_size=1000)
    return Rebuild(outcomes, published)


def awaiting(ids: Iterable[UUID]) -> list[UUID]:
    """Of these entries, those whose projection is missing, behind their latest numbered
    snapshot, or built by an older layout, in ID order. Purged entries have none to build."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT e.id FROM iki_entity e
            LEFT JOIN iki_notebook_search_document d ON d.entity_id = e.id
            WHERE e.id = ANY(%s::uuid[]) AND e.purged_at IS NULL
              AND EXISTS (
                  SELECT 1 FROM iki_notebook_edit n
                  WHERE n.entity_id = e.id AND n.revision IS NOT NULL
                    AND n.sequence > COALESCE(d.sequence, 0)
                  UNION ALL
                  SELECT 1 WHERE d.version < %s
              )
            ORDER BY e.id
            """,
            [uuid_array(ids), VERSION],
        )
        return [row[0] for row in cursor]


def _row_key(row: NotebookSearchNote | NotebookSearchValue) -> tuple[Any, ...]:
    return tuple(getattr(row, f.attname) for f in row._meta.concrete_fields)


def verify(entity_id: UUID) -> bool:
    """Compare an entry with its numbered snapshot, capture pins and current notes."""
    return not differences([entity_id])


@snapshot()
def differences(ids: Sequence[UUID]) -> set[UUID]:
    """Check one batch at one read-only snapshot, including missing and extra rows."""
    found = _latest(ids)
    expected = {(pk, seq, rev, VERSION) for pk, (seq, rev, _) in found.items()}
    # Keep the primary-key lookup local to each ID even with stale statistics (ADR 0363).
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT d.entity_id, d.sequence, d.revision, d.version
            FROM unnest(%s::uuid[]) AS b(id)
            CROSS JOIN LATERAL (
                SELECT * FROM iki_notebook_search_document WHERE entity_id = b.id LIMIT 1
            ) d
            """,
            [uuid_array(ids)],
        )
        stored = set(cursor)
    changed = {row[0] for row in expected ^ stored}
    # An entry with just a title or draft has no numbered source. A committed body
    # without one cannot safely be repaired by inventing history.
    changed.update(
        NotebookEntry_body.objects.filter(entity_id__in=set(ids) - found.keys())
        .values_list("entity_id", flat=True)
        .distinct()
    )
    if not found:
        return changed
    documents = uuid_array(found)
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH kept AS (
                SELECT document_id, block_order, part, block_id, passage, file_id
                FROM iki_notebook_search_passage WHERE document_id = ANY(%s::uuid[])
            ), extracted AS ({_PASSAGES})
            SELECT document_id FROM (SELECT * FROM kept EXCEPT ALL SELECT * FROM extracted) extra
            UNION
            SELECT entity_id FROM (SELECT * FROM extracted EXCEPT ALL SELECT * FROM kept) missing
            """,  # noqa: S608 - fixed passage query with bound parameters
            [documents, documents, [seq for seq, _, _ in found.values()]],
        )
        changed.update(row[0] for row in cursor)
    wanted = {pk: (seq, body) for pk, (seq, _, body) in found.items()}
    read = _read_values_many(wanted)
    values = {_row_key(value) for group in read.values() for value in group}
    kept_values = set(map(_row_key, NotebookSearchValue.objects.filter(document_id__in=ids)))
    changed.update(row[0] for row in values ^ kept_values)
    notes = _read_notes({pk: body for pk, (_, body) in wanted.items()})
    kept_notes = set(map(_row_key, NotebookSearchNote.objects.filter(document_id__in=ids)))
    changed.update(row[0] for row in set(map(_row_key, notes)) ^ kept_notes)
    return changed


def _canonical(number: Decimal) -> str | None:
    """A number as one exact string: ``1250``, ``0.00125``, never ``1.25E+3`` or ``-0``."""
    if not number.is_finite():
        return None
    if number.is_zero():
        return "0"
    number = number.normalize(_DIGITS)
    _, digits, exponent = number.as_tuple()
    assert isinstance(exponent, int)  # noqa: S101 - finite
    if max(len(digits) + exponent, -exponent) > 400:
        return None
    return format(number, "f")


def _shown_number(value: float | Decimal) -> str:
    """As the grid and its downloads show a number: ``37``, ``11.981``, ``1e-09``."""
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e16:
        return str(int(value))
    return repr(value) if isinstance(value, float) else str(value)


def _quantity(f: Field, value: float, values: Mapping[str, Any]) -> tuple[float, str | None]:
    """A quantity in the unit people read it in: the one it was entered in (ADR 0316), or
    its type's display unit, at twelve significant digits as the record shows it."""
    entered = values.get(entered_unit_field(f) or "")
    shown = entered if isinstance(entered, str) and entered in f.units else f.display_unit
    if shown is None or shown == f.unit or f.unit is None:
        return value, f.unit
    return float(f"{units.convert(float(value), f.unit, shown):.12g}"), shown


def render(
    f: Field,
    value: Any,  # noqa: ANN401 - a model value
    values: Mapping[str, Any],
) -> tuple[bool, str, str | None, str | None] | None:
    """Whether it's a scalar, its displayed text, its exact match term and displayed unit."""
    if value is None:
        return None
    if f.type in TEXTS:
        text = titles.value_label(f, value) if f.type == "enum" else value
        text = " ".join(str(text).split())
        if not text:
            return None
        return False, text, text.casefold() if len(text) <= MAX_TERM else None, None
    if f.type == "bool":
        return True, "Yes" if value else "No", "true" if value else "false", None
    if f.type == "datetime":
        utc = value.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")
        return True, utc, utc, None
    if f.type == "date":
        return True, value.isoformat(), value.isoformat(), None
    unit = None
    if f.type == "quantity":
        value, unit = _quantity(f, value, values)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    term = _canonical(Decimal(repr(value)) if isinstance(value, float) else Decimal(value))
    if term is None:
        return None
    return True, _shown_number(value), term, unit


def terms(phrase: str) -> list[str]:
    """The canonical scalar values a phrase can name: a number, a date, a moment, a Boolean."""
    found = []
    if _NUMBER.fullmatch(phrase):
        try:
            number = _canonical(Decimal(phrase))
        except InvalidOperation:
            number = None
        if number is not None:
            found.append(number)
    if boolean := _BOOLEANS.get(phrase.casefold()):
        found.append(boolean)
    if _DATE.fullmatch(phrase):
        with contextlib.suppress(ValueError):
            found.append(dt.date.fromisoformat(phrase).isoformat())
    elif _DATE.match(phrase) and len(phrase) > 10 and phrase[10] in "Tt ":
        try:
            moment = dt.datetime.fromisoformat(phrase.upper())
        except ValueError:
            moment = None
        if moment is not None:
            # A time without an offset reads as UTC, as Iki stores and shows times.
            moment = moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)
            found.append(moment.astimezone(dt.UTC).isoformat().replace("+00:00", "Z"))
    return found


def _table_positions(
    body: Sequence[Mapping[str, Any]],
) -> tuple[dict[UUID, tuple[int, Mapping[str, Any]]], dict[tuple[UUID, UUID], tuple[int, int]]]:
    tables: dict[UUID, tuple[int, Mapping[str, Any]]] = {}
    rows: dict[tuple[UUID, UUID], tuple[int, int]] = {}
    for block_order, block in enumerate(body, start=1):
        if block.get("kind") != "table" or not block.get("block_id") or not block.get("table"):
            continue
        block_id = UUID(str(block["block_id"]))
        tables[block_id] = (block_order, block["table"])
        for row_order, row in enumerate(block["table"].get("rows") or [], start=1):
            rows[block_id, UUID(str(row["id"]))] = (block_order, row_order)
    return tables, rows


def _indexed_columns(table: Mapping[str, Any]) -> list[tuple[int, str]]:
    """The mapped columns whose field a search can find, by their position."""
    fields = shape(table["type"]).fields(removed=True)
    return [
        (position, name)
        for position, column in enumerate(table.get("columns") or [], start=1)
        if (name := column.get("field")) in fields and fields[name].type in TEXTS | SCALARS
    ]


def _refresh_values(
    wanted: Mapping[UUID, tuple[int, Sequence[Mapping[str, Any]]]],
) -> None:
    """Keep the captured values of each numbered body, each read at its pin.

    A row is eligible once its capture committed and this document includes it from its
    source edit or later. Indexed values keep their pin. Only their order follows the
    document, and a row the document no longer has drops out."""
    positions = {key: _table_positions(body)[1] for key, (_, body) in wanted.items()}
    kept = NotebookSearchValue.objects.filter(document_id__in=list(wanted))
    indexed: set[tuple[UUID, UUID]] = set()
    for entity_id, capture, row_id, block_id, block_order, row_order in (
        kept.values_list(
            "document_id", "capture_id", "row_id", "block_id", "block_order", "row_order"
        )
        .order_by()
        .distinct()
    ):
        now = positions[entity_id].get((block_id, row_id))
        if now is None:
            kept.filter(capture_id=capture, row_id=row_id).delete()
            continue
        indexed.add((capture, row_id))
        if now != (block_order, row_order):
            kept.filter(capture_id=capture, row_id=row_id).update(
                block_order=now[0], row_order=now[1]
            )
    found = _read_values_many(wanted, skip=indexed)
    NotebookSearchValue.objects.bulk_create(
        [value for values in found.values() for value in values], batch_size=1000
    )


def _read_values_many(
    wanted: Mapping[UUID, tuple[int, Sequence[Mapping[str, Any]]]],
    *,
    skip: AbstractSet[tuple[UUID, UUID]] = frozenset(),
) -> dict[UUID, list[NotebookSearchValue]]:
    """Read each eligible captured value at its pin for the numbered bodies in ``wanted``. Each
    history table is read once for a few hundred rows, whichever entries they're in."""
    plans: dict[UUID, tuple[dict[UUID, list[tuple[int, str]]], Any]] = {}
    for entity_id, (_, body) in wanted.items():
        tables, positions = _table_positions(body)
        columns = {block_id: _indexed_columns(table) for block_id, (_, table) in tables.items()}
        plans[entity_id] = (columns, positions)
    waiting = []
    for row in (
        NotebookCaptureRow.objects.filter(capture__entity_id__in=list(wanted))
        .select_related("capture", "entity")
        .order_by("capture__entity_id", "capture_id", "row_id")
    ):
        entity_id = row.capture.entity_id
        columns, positions = plans[entity_id]
        if (
            row.edit <= wanted[entity_id][0]
            and (row.capture_id, row.row_id) not in skip
            and (row.capture.block_id, row.row_id) in positions
            and columns.get(row.capture.block_id)
        ):
            waiting.append(row)
    found: dict[UUID, list[NotebookSearchValue]] = {entity_id: [] for entity_id in wanted}
    for start in range(0, len(waiting), READ_BATCH):
        for value in _values_of(waiting[start : start + READ_BATCH], plans):
            found[value.document_id].append(value)
    return found


def _values_of(
    rows: Sequence[NotebookCaptureRow],
    plans: Mapping[UUID, tuple[Mapping[UUID, list[tuple[int, str]]], Any]],
) -> list[NotebookSearchValue]:
    from iki_server.entities import services

    # The same typed history reader as reading a revision, at the row's pinned result and
    # registry entry revisions.
    read = services.values_and_entries_at(
        [(row.entity, row.revision, row.entry_revision) for row in rows], removed=True
    )
    found = []
    for row, (values, entry) in zip(rows, read, strict=True):
        columns, positions = plans[row.capture.entity_id]
        form = shape(row.entity.type)
        fields = form.fields(removed=True)
        block_order, row_order = positions[row.capture.block_id, row.row_id]
        for position, name in columns[row.capture.block_id]:
            f = fields.get(name)
            shown = render(f, values.get(name), values) if f is not None else None
            if shown is None:
                continue
            scalar, text, term, unit = shown
            held = form.part_of(name).entry and row.entity.registry_id is None
            found.append(
                NotebookSearchValue(
                    document_id=row.capture.entity_id,
                    capture_id=row.capture_id,
                    row_id=row.row_id,
                    field=name,
                    block_id=row.capture.block_id,
                    block_order=block_order,
                    row_order=row_order,
                    field_order=position,
                    entity_id=row.entity_id,
                    revision=row.revision,
                    entry_revision=row.entry_revision,
                    entry_id=entry[0] if held and entry is not None else None,
                    scalar=scalar,
                    value=text,
                    term=term,
                    unit=unit,
                )
            )
    return found


def _entries(user: User, project: UUID | None, ids: set[UUID] | None) -> QuerySet[NotebookEntry]:
    if ids is not None:
        # Excerpts check the returned entries' own links. A project filter also
        # requires access to that project, even for an entry shared elsewhere.
        if project is not None and project not in (access.resolved_projects(user) or ()):
            return NotebookEntry.objects.none()
        return access.visible_of(user, NotebookEntry, by_key=tuple(ids), project=project)
    found = access.visible_of(user, NotebookEntry)
    if project is not None:
        found = found.filter(
            Exists(access.readable_projects(user).filter(pk=project)),
            Exists(ProjectLink.objects.filter(entity_id=OuterRef("pk"), project_id=project)),
        )
    return found


def _sql(queryset: QuerySet[Any], empty: str) -> tuple[str, tuple[Any, ...]]:
    try:
        return queryset.order_by().query.sql_with_params()
    except EmptyResultSet:
        return empty, ()


def _values_where(phrase: str) -> tuple[str, tuple[Any, ...]]:
    """Captured text holding the phrase, and scalars whose canonical value it names."""
    if len(phrase) >= MIN_PHRASE:
        text = "NOT v.scalar AND v.value ILIKE %s"
        text_params: tuple[Any, ...] = (f"%{connection.ops.prep_for_like_query(phrase)}%",)
    else:
        text, text_params = "NOT v.scalar AND v.term = %s", (phrase.casefold(),)
    return (
        f"""
            SELECT v.* FROM iki_notebook_search_value v WHERE {text}
            UNION ALL
            SELECT v.* FROM iki_notebook_search_value v WHERE v.scalar AND v.term = ANY(%s)
        """,  # noqa: S608 - one of two fixed predicates, with bound parameters
        (*text_params, terms(phrase)),
    )


def _matches(
    user: User,
    phrase: str,
    project: UUID | None,
    ids: set[UUID] | None = None,
    *,
    texts: bool = True,
) -> tuple[str, tuple[Any, ...]]:
    """The same scoped relation supplies membership, counts and returned excerpts. Without
    ``texts``, the matched text is left out, for membership and counts."""
    with access.projects_read_now(user):
        return _scoped(user, phrase, project, ids, texts=texts)


@dataclass(frozen=True)
class DocumentPage:
    """Candidate keys for a page which checks entry access before cutting it.

    Only a UUID order can apply the cursor directly to the document indexes.
    A short phrase can search passages within a readable project. ``window``
    limits the hits to those entries too, and leaves checking that each hit's
    document is current to the page's batches, as a wide page does.
    """

    by_hrid: bool
    descending: bool
    cursor: UUID | None
    links: QuerySet[Any] | None
    window: QuerySet[Any] | None = None


def page_candidates(
    user: User, query: str, project: UUID | None, page: DocumentPage
) -> tuple[str, tuple[Any, ...]] | None:
    """Internal to the ordered page. These IDs still require the entry's read policy."""
    if project is not None and project not in (access.resolved_projects(user) or ()):
        return None
    return _scoped(user, " ".join(query.split()), project, None, texts=False, page=page)


_CURRENT = """
    NOT EXISTS (
        SELECT 1 FROM LATERAL (SELECT 1 FROM iki_notebook_edit n
        WHERE n.entity_id = d.entity_id AND n.revision IS NOT NULL
          AND n.sequence > d.sequence LIMIT 1) newer
    )
"""

# Keep this lookup correlated with the linked key. Checking all documents before
# the page cut reads the edit index once per hit even for a one-page request.
CURRENT_IN_BATCH = f"""EXISTS (
    SELECT 1 FROM LATERAL (
        SELECT 1 FROM iki_notebook_search_document d
        WHERE d.entity_id = links.entity_id AND {_CURRENT} LIMIT 1
    ) current_document
)"""  # noqa: S608 - fixed freshness predicate


def _scoped(
    user: User,
    phrase: str,
    project: UUID | None,
    ids: set[UUID] | None,
    *,
    texts: bool,
    page: DocumentPage | None = None,
) -> tuple[str, tuple[Any, ...]]:
    pattern = f"%{connection.ops.prep_for_like_query(phrase)}%"
    # Only the ordered wide page checks freshness as it consumes batches of hits.
    # Other callers use these matches directly, including for counts and excerpts.
    deferred = page is not None and page.links is None
    revision = "NULL::integer" if deferred else "d.revision"

    def document(alias: str) -> str:
        if deferred:
            return ""
        return f"""JOIN iki_notebook_search_document d
            ON d.entity_id = {alias}.document_id AND {_CURRENT}"""

    short = len(phrase) < MIN_PHRASE and project is None
    # A project's or a page's search starts from the entries in scope, the reader's own:
    # a project holds a small share of a deployment's entries. A search of every project
    # starts from the hits, and checks access only for the entries they name: a phrase in
    # a few entries doesn't read the thousands the reader can open. A phrase too short for
    # a trigram reads sections only within a scope; across every project it finds whole
    # captured values, titles and IDs, as search everything does.
    scoped = page is None and (project is not None or ids is not None)
    ctes: list[tuple[str, str, tuple[Any, ...]]] = []
    if scoped:
        scope_sql, scope_params = (
            _entries(user, project, ids).order_by().values("pk", "hrid").query.sql_with_params()
        )
        ctes.append(("scope(entity_id, hrid) AS MATERIALIZED", scope_sql, scope_params))
    entries = None
    if page is not None:
        entries = page.links if page.links is not None else page.window
    if entries is not None:
        scope_sql, scope_params = entries.query.sql_with_params()
        ctes.append(("scope(entity_id) AS MATERIALIZED", scope_sql, scope_params))

    def within(alias: str) -> str:
        clauses = []
        if scoped or entries is not None:
            clauses.append(f"{alias}.document_id = ANY(ARRAY(SELECT entity_id FROM scope))")  # noqa: S608
        if page and not page.by_hrid and page.cursor is not None:
            op = "<" if page.descending else ">"
            clauses.append(f"{alias}.document_id {op} %s")
        return "".join(f" AND {clause}" for clause in clauses)

    position = (page.cursor,) if page and not page.by_hrid and page.cursor is not None else ()
    files_sql, file_params = _sql(
        access.readable_files(user).filter(name__containing=phrase).values("pk", "name"),
        "SELECT NULL::uuid, NULL::text WHERE false",
    )
    ctes.append(("filenames(file_id, name) AS MATERIALIZED", files_sql, file_params))
    passage = (
        "p.file_id IS NULL AND p.passage ILIKE %s"
        if scoped or not short
        else "false AND %s::text IS NOT NULL"
    )
    ctes.append(
        (
            "passage_hits AS MATERIALIZED",
            f"""SELECT p.document_id AS entity_id, {revision} AS revision,
                   p.block_id, p.block_order, p.part,
                   {"p.passage" if texts else "NULL::text AS passage"}
            FROM iki_notebook_search_passage p
            {document("p")}
            WHERE {passage}{within("p")}""",  # noqa: S608 - fixed predicates
            (pattern, *position),
        )
    )
    ctes.append(
        (
            "file_hits AS MATERIALIZED",
            f"""SELECT p.document_id AS entity_id, {revision} AS revision,
                   p.block_id, p.block_order, p.part,
                   {"f.name" if texts else "NULL::text AS name"}
            FROM filenames f
            JOIN iki_notebook_search_passage p ON p.file_id = f.file_id
            {document("p")}
            WHERE true{within("p")}""",  # noqa: S608 - fixed joins and predicates
            position,
        )
    )
    # What the entry says beside its document is the entry's as it is now: no snapshot to
    # be current with.
    if scoped or not short:
        notes = """
            FROM iki_notebook_search_note n
            WHERE n.text ILIKE %s"""
    else:
        notes = """
            FROM iki_notebook_search_note n
            WHERE false AND %s::text IS NOT NULL"""
    ctes.append(
        (
            "note_hits AS MATERIALIZED",
            f"""SELECT n.document_id AS entity_id, n.revision, n.block_id, n.block_order,
                   n.kind, n.number, n.part, {"n.text" if texts else "NULL::text AS text"},
                   n.source_id
            {notes}{within("n")}""",
            (pattern, *position),
        )
    )
    values_sql, value_params = _values_where(phrase)
    # Apply the scope before joining documents, even when the planner
    # thinks almost none of the captured values are committed.
    ctes.append(
        (
            "filtered_values AS MATERIALIZED",
            f"SELECT * FROM ({values_sql}) v WHERE true{within('v')}",  # noqa: S608
            (*value_params, *position),
        )
    )
    ctes.append(
        (
            "value_hits AS MATERIALIZED",
            f"""SELECT v.document_id AS entity_id, {revision} AS revision,
                   v.block_id, v.block_order, v.row_order,
                   v.field_order, {"v.value" if texts else "NULL::text AS value"}, v.scalar,
                   v.row_id, v.field, v.unit, v.entity_id AS result_id,
                   v.revision AS result_revision, v.entry_revision, v.entry_id
            FROM filtered_values v
            {document("v")}""",  # noqa: S608 - fixed joins and predicates, bound parameters
            (),
        )
    )
    # Then what the reader may open: within a scope, its entries; otherwise only the
    # entries the hits name. Results and registry entries are checked for the hits alone,
    # with the same read policy as opening them.
    if page is None:
        if scoped:
            entries_sql, entry_params = "SELECT entity_id, hrid FROM scope", ()
        else:
            entries_sql, entry_params = (
                _entries(user, project, ids)
                .filter(
                    pk__in=RawSQL(
                        "SELECT entity_id FROM passage_hits UNION ALL "
                        "SELECT entity_id FROM file_hits UNION ALL "
                        "SELECT entity_id FROM value_hits "
                        "UNION ALL SELECT entity_id FROM note_hits",
                        (),
                    )
                )
                .order_by()
                .values("pk", "hrid")
                .query.sql_with_params()
            )
        ctes.append(
            ("readable_entries(entity_id, hrid) AS MATERIALIZED", entries_sql, entry_params)
        )
    keys = RawSQL("SELECT result_id FROM value_hits", ())
    projects = access.resolved_projects(user)
    if projects is None:
        raise RuntimeError("Notebook matches require the reader's projects.")
    checked = access.page_candidates(user, Entity).filter(
        access.PageLinks(projects, None).check(keys)
    )
    results_sql, result_params = _sql(
        checked.filter(pk__in=keys).values("pk"), "SELECT NULL::uuid WHERE false"
    )
    ctes.append(("readable_results(result_id) AS MATERIALIZED", results_sql, result_params))
    sources_sql, source_params = _sql(
        access.readable(user)
        .filter(pk__in=RawSQL("SELECT entry_id FROM value_hits", ()))
        .values("pk"),
        "SELECT NULL::uuid WHERE false",
    )
    ctes.append(("readable_sources(entry_id) AS MATERIALIZED", sources_sql, source_params))
    # An amendment's reason is part of its link to the entry it amends, which only whoever
    # may read that entry sees (ADR 0361).
    amended_sql, amended_params = _sql(
        access.visible(user)
        .filter(
            pk__in=RawSQL(
                "SELECT source_id FROM note_hits WHERE source_id IS NOT NULL",
                (),
            )
        )
        .values("pk"),
        "SELECT NULL::uuid WHERE false",
    )
    ctes.append(("readable_amended(source_id) AS MATERIALIZED", amended_sql, amended_params))
    # Each CTE is planned on its own. In particular, the many joins of file and record
    # access aren't pulled into the indexed lookups.
    head = ",\n".join(f"{name} ({body})" for name, body, _ in ctes)
    params = tuple(p for _, _, cte_params in ctes for p in cte_params)
    # Keep a membership check here. A join can rescan the readable results for each value.
    readable_value = """
        CASE WHEN h.result_id IN (SELECT result_id FROM readable_results) THEN true ELSE false END
        AND (h.entry_id IS NULL OR EXISTS (
            SELECT 1 FROM readable_sources s WHERE s.entry_id = h.entry_id))"""
    readable_note = """h.source_id IS NULL OR EXISTS (
        SELECT 1 FROM readable_amended a WHERE a.source_id = h.source_id)"""
    if page is not None:
        # Only the page's key lookup may check the entry itself. All the
        # independent checks on its evidence still precede that lookup.
        hrid = (
            "(SELECT hrid FROM iki_entity WHERE id = hit.entity_id)"
            if page.by_hrid
            else "NULL::text"
        )
        return (
            f"""WITH {head}, matches AS (
            SELECT entity_id, {hrid} AS hrid, note FROM (
                SELECT entity_id, false AS note FROM passage_hits
                UNION ALL SELECT entity_id, false FROM file_hits
                UNION ALL SELECT entity_id, false FROM value_hits h WHERE {readable_value}
                UNION ALL SELECT entity_id, true FROM note_hits h WHERE {readable_note}
            ) hit
        ) """,  # noqa: S608 - bound parameters and fixed source predicates
            params,
        )
    sql = f"""
        WITH {head},
             matches AS (
            SELECT h.entity_id, e.hrid, h.revision, h.block_id, h.block_order, h.part,
                   0 AS row_order, 0 AS field_order, h.passage AS text, false AS scalar,
                   NULL::uuid AS row_id, NULL::text AS field, NULL::text AS unit,
                   NULL::uuid AS result_id, NULL::integer AS result_revision,
                   NULL::integer AS entry_revision, NULL::text AS note
            FROM passage_hits h
            JOIN readable_entries e ON e.entity_id = h.entity_id
            UNION ALL
            SELECT h.entity_id, e.hrid, h.revision, h.block_id, h.block_order, h.part, 0, 0, h.name,
                   false, NULL, NULL, NULL, NULL, NULL, NULL, NULL
            FROM file_hits h
            JOIN readable_entries e ON e.entity_id = h.entity_id
            UNION ALL
            SELECT h.entity_id, e.hrid, h.revision, h.block_id, h.block_order, {VALUE_PART},
                   h.row_order, h.field_order, h.value, h.scalar, h.row_id, h.field, h.unit,
                   h.result_id, h.result_revision, h.entry_revision, NULL
            FROM value_hits h
            JOIN readable_entries e ON e.entity_id = h.entity_id
            WHERE {readable_value}
            UNION ALL
            SELECT h.entity_id, e.hrid, COALESCE(h.revision, x.revision), h.block_id, h.block_order,
                   {NOTE_PART} + h.part, h.number, 0, h.text, false, NULL, NULL, NULL, NULL,
                   NULL, NULL, h.kind
            FROM note_hits h
            JOIN readable_entries e ON e.entity_id = h.entity_id
            JOIN iki_entity x ON x.id = h.entity_id
            WHERE {readable_note}
        )
    """  # noqa: S608 - compiled permission queries and bound phrase parameters
    return sql, params


def document_hits(
    user: User, query: str, *, project: UUID | None = None, ids: set[UUID] | None = None
) -> tuple[str, tuple[Any, ...]] | None:
    """Authorized notebook hits with both ordering keys, without rejoining Entity."""
    phrase = " ".join(query.split())
    if not phrase:
        return None
    try:
        return _matches(user, phrase, project, ids, texts=False)
    except EmptyResultSet:
        return None


def matching(
    user: User, query: str, *, project: UUID | None = None, ids: set[UUID] | None = None
) -> QuerySet[Entity]:
    """Entry IDs with an authorized passage or captured value in their numbered document."""
    entries = Entity.objects.all()
    hits = document_hits(user, query, project=project, ids=ids)
    if hits is None:
        return entries.none()
    sql, params = hits
    matches = RawSQL(sql + "SELECT entity_id FROM matches", params, output_field=UUIDField())  # noqa: S608, S611
    return entries.filter(pk__in=matches)


def _excerpt(text: str, phrase: re.Pattern[str]) -> dict[str, str] | None:
    match = phrase.search(text)
    if match is None:
        return None
    start, end = match.span()
    left = max(0, start - EXCERPT_CONTEXT)
    right = min(len(text), end + EXCERPT_CONTEXT)
    return {
        "before": ("…" if left else "") + text[left:start],
        "match": text[start:end],
        "after": text[end:right] + ("…" if right < len(text) else ""),
    }


def previews(
    user: User, query: str, entities: Iterable[Entity], *, project: UUID | None = None
) -> dict[UUID, list[dict[str, Any]]]:
    """A bounded batch of matching passages, authorized again for the returned page."""
    from iki_server.entities import notebooks

    phrase = " ".join(query.split())
    ids = {entity.pk for entity in entities if notebooks.is_entry(entity.type)}
    if not phrase or not ids:
        return {}
    try:
        sql, params = _matches(user, phrase, project, ids)
    except EmptyResultSet:
        return {}
    pattern = re.compile(re.escape(phrase), flags=re.IGNORECASE)
    with connection.cursor() as cursor:
        cursor.execute(
            sql  # noqa: S608 - compiled permission queries and bound parameters
            + """
            SELECT m.entity_id, m.revision, m.block_id, m.text, m.scalar, m.row_id, m.field,
                   m.unit, m.result_id, r.hrid, r.type, m.result_revision, m.entry_revision,
                   m.note
            FROM (
                SELECT *, row_number() OVER (
                    PARTITION BY entity_id ORDER BY block_order, part, row_order, field_order
                ) AS n
                FROM matches
            ) m
            LEFT JOIN iki_entity r ON r.id = m.result_id
            WHERE m.n <= %s ORDER BY m.entity_id, m.n
            """,
            (*params, MAX_MATCHES),
        )
        found: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
        for (
            entry_id,
            revision,
            block,
            text,
            scalar,
            row_id,
            field,
            unit,
            result_id,
            hrid,
            type_name,
            result_revision,
            entry_revision,
            note,
        ) in cursor:
            match: dict[str, Any] = {
                "revision": revision,
                "block_id": block,
                "excerpt": _value_excerpt(text, unit) if scalar else _excerpt(text, pattern),
                "block_kind": None,
                "section": None,
                "note": note,
            }
            if result_id is not None:
                match |= {
                    "row_id": row_id,
                    "field": field,
                    "unit": unit,
                    "result": {
                        "id": result_id,
                        "hrid": hrid,
                        "type": type_name,
                        "revision": result_revision,
                        "entry_revision": entry_revision,
                    },
                }
            found[entry_id].append(match)
    _place(found)
    return dict(found)


def _place(found: Mapping[UUID, list[dict[str, Any]]]) -> None:
    """Name where each match is: its block's kind, and the heading of the section it's in,
    read from the numbered document it was found in, or for a step's outcome, the one its
    notes were placed by. Both are the entry's own text, which whoever was shown the match
    can read; nothing else in the document is returned."""
    pairs = {
        (entry_id, m["revision"]) for entry_id, ms in found.items() for m in ms if not m["note"]
    }
    noted = {entry_id for entry_id, ms in found.items() for m in ms if m["note"] and m["block_id"]}
    wanted = Q()
    for entry_id, revision in pairs:
        wanted |= Q(entity_id=entry_id, revision=revision)
    places: dict[Any, dict[str, tuple[str | None, str | None]]] = (
        {
            (entry_id, revision): _sections(body)
            for entry_id, revision, body in NotebookEdit.objects.filter(wanted)
            .order_by("entity_id", "revision", "-sequence")
            .distinct("entity_id", "revision")
            .values_list("entity_id", "revision", "body")
        }
        if pairs
        else {}
    )
    if noted:
        indexed = NotebookSearchDocument.objects.filter(entity_id=OuterRef("entity_id"))
        for entry_id, body in NotebookEdit.objects.filter(
            entity_id__in=noted, sequence=Subquery(indexed.values("sequence")[:1])
        ).values_list("entity_id", "body"):
            places[entry_id, None] = _sections(body)
    for entry_id, matches in found.items():
        for match in matches:
            key = (entry_id, None if match["note"] else match["revision"])
            place = places.get(key, {}).get(str(match["block_id"]))
            if place is not None:
                match["block_kind"], match["section"] = place


def _sections(body: Any) -> dict[str, tuple[str | None, str | None]]:  # noqa: ANN401 - JSON
    """Each block's kind and its section's heading: a section begins at its heading block
    and runs to the next one, as the entry shows it."""
    found: dict[str, tuple[str | None, str | None]] = {}
    heading: str | None = None
    for block in body if isinstance(body, list) else ():
        if not isinstance(block, dict):
            continue
        kind = block.get("kind")
        if kind == "section":
            text = block.get("heading")
            heading = (" ".join(text.split()) or None) if isinstance(text, str) else None
        if isinstance(block.get("block_id"), str):
            found[block["block_id"]] = (kind if isinstance(kind, str) else None, heading)
    return found


def _value_excerpt(text: str, unit: str | None) -> dict[str, str]:
    """A scalar matches whole, followed by the unit it's shown in."""
    return {"before": "", "match": text, "after": f" {units.symbol(unit)}" if unit else ""}
