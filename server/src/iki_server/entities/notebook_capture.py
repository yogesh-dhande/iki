"""Result tables in notebook entries (ADR 0335)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from iki_server.audit import log
from iki_server.entities import (
    access,
    notebook_library,
    notebook_search,
    notebooks,
    registry,
    services,
    unique,
)
from iki_server.entities.models import Entity, NotebookCapture, NotebookCaptureRow
from iki_server.entities.values import Invalid, RowProblems, shape
from iki_server.org import permissions
from iki_server.org.models import registry_of
from iki_server.org.services import Refused
from iki_server.spreadsheets import cells, mapping
from iki_server.spreadsheets import services as spreadsheets

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.org.models import Project


def _tables(body: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {block["block_id"]: block["table"] for block in body if block["kind"] == "table"}


def _columns(table: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [{"index": index, **column} for index, column in enumerate(table["columns"])]


def _layout(table: Mapping[str, Any]) -> dict[str, list[str]]:
    problems: dict[str, list[str]] = {}
    seen = set()
    for index, row in enumerate(table["rows"]):
        if row["id"] in seen:
            problems[f"rows/{index}/id"] = ["Each row needs a different ID."]
        seen.add(row["id"])
        if len(row["cells"]) != len(table["columns"]):
            problems[f"rows/{index}/cells"] = ["Give one cell per column, using null for blanks."]
    try:
        # Encoding with ensure_ascii=False leaves actual non-ASCII text intact.
        raw = json.dumps(table, ensure_ascii=False, allow_nan=False).encode()
        if b"\\u0000" in raw and _contains_nul(table):
            problems[""] = ["Remove null characters from the table."]
        if len(raw) > notebooks.MAX_BODY_BYTES:
            problems[""] = ["Use at most 2 MiB of table data."]
    except ValueError:
        problems[""] = ["Use valid text and finite numbers in the table."]
    return problems


def _contains_nul(value: Any) -> bool:  # noqa: ANN401 - JSON
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, list):
        return any(_contains_nul(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_nul(item) for item in value.values())
    return False


def _mapping(table: Mapping[str, Any]) -> dict[str, list[str]]:
    type_name = table["type"]
    if not mapping.is_type(type_name) or shape(type_name).entity_type.is_lab_list:
        return {"type": ["Choose a concrete record type."]}
    return mapping.check(type_name, _columns(table), len(table["columns"]))


def _binding(table: Mapping[str, Any]) -> tuple[Any, ...]:
    # A missing optional property and explicit null mean the same thing.
    columns = tuple((col["field"], col.get("unit")) for col in table["columns"])
    return table["type"], table.get("step_id"), columns, table.get("decimal")


def validate_document(
    type_name: str, body: list[dict[str, Any]], before: Sequence[dict[str, Any]] = ()
) -> None:
    """Check table structure, mapping and its optional step in document order."""
    steps = set()
    prior = _tables(before)
    problems = {}
    for index, block in enumerate(body):
        if block["kind"] == "step":
            steps.add(block["block_id"])
        if block["kind"] != "table":
            continue
        table = block["table"]
        if not (
            notebooks.is_entry(type_name) or registry.is_a(type_name, notebook_library.TEMPLATE)
        ):
            problems[str(index)] = ["Result tables belong to notebook entries and templates."]
            continue
        found = _layout(table)
        if table.get("step_id") is not None and table["step_id"] not in steps:
            found["step_id"] = ["Choose an earlier step block in this entry."]
        old = prior.get(block["block_id"])
        if old is None or _binding(table) != _binding(old):
            found.update(_mapping(table))
        problems.update(
            {f"{index}/table/{key}".rstrip("/"): messages for key, messages in found.items()}
        )
    if problems:
        raise RowProblems(problems)


def _same_row(left: dict[str, Any], right: dict[str, Any]) -> bool:
    # JSON booleans and numbers are different cells, even where Python equates them.
    return json.dumps(left["cells"], allow_nan=False) == json.dumps(right["cells"], allow_nan=False)


def protect_submitted(
    entity: Entity, before: Sequence[dict[str, Any]], after: list[dict[str, Any]]
) -> None:
    """Protect submitted rows through autosave and ordinary entity writes."""
    old, new = _tables(before), _tables(after)
    if not old:
        return
    captures = NotebookCapture.objects.filter(entity=entity, block_id__in=old).prefetch_related(
        "rows"
    )
    for capture in captures:
        block_id = str(capture.block_id)
        was, now = old[block_id], new.get(block_id)
        if now is not None and was["type"] != now["type"]:
            raise Refused("Use a new table to capture a different record type.")
        submitted = {str(row.row_id) for row in capture.rows.all()}
        if not submitted:
            continue
        if now is None or _binding(was) != _binding(now):
            raise Refused("Keep the submitted table and its type, columns, decimal mark and step.")
        old_rows = {row["id"]: row for row in was["rows"]}
        new_rows = {row["id"]: row for row in now["rows"]}
        if not submitted <= new_rows.keys() or any(
            not _same_row(old_rows[key], new_rows[key]) for key in submitted
        ):
            raise Refused("Correct a submitted result on its record. Keep its source row as saved.")
        if capture.completed_at is not None and list(new_rows) != list(old_rows):
            raise Refused(
                "Keep the rows in their submitted order. Use a new table for more results."
            )


def _table(body: Sequence[dict[str, Any]], block_id: UUID) -> dict[str, Any]:
    table = _tables(body).get(str(block_id))
    if table is None:
        raise Http404("No such result table in this notebook entry.")
    return table


def _may_capture(user: User, entry: Entity, type_name: str) -> Project:
    project = services.owner_of(entry)
    if not access.can_edit(user, entry) or not permissions.can(
        user, access.edit_action(type_name), project
    ):
        raise PermissionDenied
    if project.is_archived:
        raise Refused("Restore the project before capturing results.")
    return project


def _links(capture: NotebookCapture | None) -> dict[UUID, NotebookCaptureRow]:
    return (
        {row.row_id: row for row in capture.rows.select_related("record")}
        if capture is not None
        else {}
    )


def _identity_matches(project: Project, type_name: str, digests: set[str]) -> set[str]:
    if not digests:
        return set()
    entries = Entity.objects.filter(registry_id=registry_of(project), identity_hash__in=digests)
    existing = Entity.objects.filter(owner_project=project, entry_id__in=entries).values("entry_id")
    matching = entries.filter(
        Q(pk__in=existing) | ~Q(type=type_name) | Q(superseded_by__isnull=False)
    ).values_list("identity_hash", flat=True)
    return {digest for digest in matching if digest is not None}


def _duplicates(
    project: Project,
    type_name: str,
    columns: Mapping[str, int],
    prepared: Mapping[int, dict[str, Any]],
    problems: dict[int, list[dict[str, Any]]],
    positions: Sequence[int],
) -> None:
    """Use the import's claims and registry identity for the rows in this table."""
    form = shape(type_name)
    keys = {
        unique.key(part.model, name): name
        for part in form.parts
        for name, field in part.fields.items()
        if field.unique
    }
    identities = (
        {
            index: services.identity_digest(form, values)
            for index, values in prepared.items()
            if not problems[index]
        }
        if form.has_entries
        else {}
    )
    matches = _identity_matches(project, type_name, set(identities.values()))
    seen: dict[str, int] = {}
    claims: dict[tuple[str, str], int] = {}
    for index, values in prepared.items():
        if problems[index]:
            continue
        digest = identities.get(index)
        if digest in matches:
            problems[index].append(
                spreadsheets.row_problem(
                    form, columns, "", "This identity already has a conflicting record."
                )
            )
        elif digest is not None and digest in seen:
            problems[index].append(
                spreadsheets.row_problem(
                    form, columns, "", f"This is the same identity as row {seen[digest]}."
                )
            )
        unique_values = spreadsheets.unique_values(form, values)
        for key, value in unique_values.items():
            if (key, value) in claims:
                problems[index].append(
                    spreadsheets.duplicate_cell(form, columns, keys[key], value, claims[key, value])
                )
        if not problems[index]:
            if digest is not None:
                seen[digest] = positions[index]
            claims.update(dict.fromkeys(unique_values.items(), positions[index]))


def _check_rows(
    user: User, project: Project, table: Mapping[str, Any], links: Mapping[UUID, NotebookCaptureRow]
) -> tuple[dict[UUID, dict[str, Any]], dict[UUID, list[dict[str, Any]]]]:
    type_name = table["type"]
    fields = shape(type_name).fields()
    # The table's decimal mark is its locale, as a sheet's is (ADR 0178): typed cells read as
    # the author says they're written, and until then a number that reads two ways is
    # ambiguous.
    locale = cells.Locale(decimal=table.get("decimal"))
    columns = [column.under(locale) for column in mapping.columns_from_json(_columns(table))]
    positions = {column.field: column.index for column in columns if column.field}
    row_ids: list[UUID] = []
    parsed: list[spreadsheets.ParsedRow] = []
    for number, row in enumerate(table["rows"], start=1):
        row_id = UUID(row["id"])
        if row_id not in links:
            row_ids.append(row_id)
            read = spreadsheets.read_row(number, row["cells"], columns, fields)
            parsed.append(read or spreadsheets.ParsedRow(number, {}, []))
    if not parsed:
        return {}, {}
    spreadsheets.resolve_cells(parsed, spreadsheets.Resolver(user, project), fields, positions)
    prepared, problems, held = spreadsheets.check_rows(
        user,
        project,
        type_name,
        positions,
        [{"values": row.values, "problems": row.problems} for row in parsed],
    )
    form = shape(type_name)
    for index, found in held.items():
        problems[index].extend(
            spreadsheets.row_problem(form, positions, "", each["message"]) for each in found
        )
    _duplicates(project, type_name, positions, prepared, problems, [row.number for row in parsed])
    return (
        {key: row.values for key, row in zip(row_ids, parsed, strict=True)},
        {key: problems[index] for index, key in enumerate(row_ids) if problems[index]},
    )


def _out(
    user: User,
    table: Mapping[str, Any],
    capture: NotebookCapture | None,
    links: Mapping[UUID, NotebookCaptureRow],
    problems: Mapping[UUID, list[dict[str, Any]]],
    *,
    checked: bool = False,
    edit: int,
) -> dict[str, Any]:
    readable = set(
        access.visible(user)
        .filter(pk__in=[link.record_id for link in links.values()])
        .values_list("pk", flat=True)
    )
    rows = []
    for row in table["rows"]:
        key = UUID(row["id"])
        link = links.get(key)
        found = problems.get(key, [])
        rows.append(
            {
                "id": key,
                "status": "submitted"
                if link
                else "invalid"
                if found
                else "ready"
                if checked
                else "pending",
                "record": (
                    {
                        "id": link.record_id,
                        "hrid": link.record.hrid,
                        "revision": link.revision,
                        "entry_revision": link.entry_revision,
                        "source_edit": link.edit,
                    }
                    if link is not None and link.record_id in readable
                    else None
                ),
                "problems": found,
            }
        )
    return {
        "submission_id": capture.pk if capture is not None else None,
        "idempotency_key": capture.key if capture is not None else None,
        "complete": capture is not None and capture.completed_at is not None,
        "edit": edit,
        "rows": rows,
    }


def _capture(entry: Entity, block_id: UUID) -> NotebookCapture | None:
    return NotebookCapture.objects.filter(entity=entry, block_id=block_id).first()


def check(
    user: User, entry: Entity, table: dict[str, Any], block_id: UUID | None
) -> dict[str, Any]:
    # Snapshot the draft and links together, then release the lock before checking cells.
    with transaction.atomic():
        locked = Entity.objects.select_for_update(no_key=True).get(pk=entry.pk)
        project = _may_capture(user, locked, table["type"])
        edit, body, _ = notebooks.draft(locked)
        capture = _capture(locked, block_id) if block_id else None
        links = _links(capture)
    problems = {**_layout(table), **_mapping(table)}
    if table.get("step_id") is not None and not any(
        block["kind"] == "step" and block["block_id"] == table["step_id"] for block in body
    ):
        problems["step_id"] = ["Choose a step block in this entry."]
    if problems:
        raise Invalid(problems)
    if capture is not None and links:
        before = _table(body, capture.block_id)
        if _binding(table) != _binding(before):
            raise Refused("Keep the submitted table's type, columns and step.")
        old = {row["id"]: row for row in before["rows"]}
        for row in table["rows"]:
            if UUID(row["id"]) in links and not _same_row(old[row["id"]], row):
                raise Refused("Correct a submitted result on its record.")
    _, issues = _check_rows(user, project, table, links)
    return _out(user, table, capture, links, issues, checked=True, edit=edit)


@transaction.atomic
def status(user: User, entry: Entity, block_id: UUID) -> dict[str, Any]:
    locked = Entity.objects.select_for_update(no_key=True).get(pk=entry.pk)
    edit, body, _ = notebooks.draft(locked)
    table = _table(body, block_id)
    capture = _capture(locked, block_id)
    return _out(user, table, capture, _links(capture), {}, edit=edit)


@transaction.atomic
def _write_row(
    user: User,
    project: Project,
    type_name: str,
    capture: NotebookCapture,
    row_id: UUID,
    edit: int,
    values: Mapping[str, Any],
    reason: str,
) -> NotebookCaptureRow:
    saved = services.create(user, type_name, project, values, reason=reason)
    if saved.reused:
        # Roll back any registry fills too. A reused record has its own provenance.
        raise Refused("This project already has a record of this identity.")
    assert saved.revision is not None  # noqa: S101 - a new result has its own revision
    record = Entity.objects.get(pk=saved.entity.pk)
    entry_revision = (
        saved.entry_revision.number if saved.entry_revision else services.entry_revision(record)
    )
    return NotebookCaptureRow.objects.create(
        capture=capture,
        row_id=row_id,
        edit=edit,
        record=record,
        revision=saved.revision.number,
        entry_revision=entry_revision,
    )


@transaction.atomic
def submit(
    user: User,
    entry: Entity,
    block_id: UUID,
    *,
    key: UUID,
    revision: int,
    edit: int,
    reason: str,
) -> dict[str, Any]:
    """Commit each valid row and its provenance together, then return the remaining failures."""
    locked = Entity.objects.select_for_update(no_key=True).get(pk=entry.pk)
    sequence, body, _ = notebooks.draft(locked)
    table = _table(body, block_id)
    type_name = table["type"]
    project = _may_capture(user, locked, type_name)
    capture = _capture(locked, block_id)
    if capture is not None and capture.key != key:
        raise Refused("Resume this table with the idempotency key of its existing submission.")
    links = _links(capture)
    if capture is not None and capture.completed_at is not None:
        return _out(user, table, capture, links, {}, edit=sequence)
    notebooks._locked(user, locked, revision)
    if sequence != edit:
        raise notebooks.StaleDraft(sequence)
    if not table["rows"]:
        raise Refused("Add at least one row before submitting the table.")
    if invalid := _mapping(table):
        raise Invalid(invalid)
    if capture is None:
        if NotebookCapture.objects.filter(entity=locked, key=key).exists():
            raise Refused("Use a different idempotency key for each table submission.")
        capture = NotebookCapture.objects.create(entity=locked, block_id=block_id, key=key)
        log.record(
            "notebook.results_submitted",
            actor=user,
            target=locked,
            project=project,
            data={
                "submission": str(capture.pk),
                "block": str(block_id),
                "edit": edit,
                "type": type_name,
                "rows": len(table["rows"]),
                "reason": reason,
            },
        )
    values, problems = _check_rows(user, project, table, links)
    form = shape(type_name)
    positions = {column["field"]: index for index, column in enumerate(table["columns"])}
    for row_id, row in values.items():
        if row_id in problems:
            continue
        try:
            links[row_id] = _write_row(user, project, type_name, capture, row_id, edit, row, reason)
        except Invalid as error:
            problems[row_id] = [
                spreadsheets.row_problem(form, positions, name.split("/", 1)[0], " ".join(messages))
                for name, messages in error.errors.items()
            ]
        except Refused as error:
            problems[row_id] = [spreadsheets.row_problem(form, positions, "", str(error))]
    if not problems:
        capture.completed_at = timezone.now()
        capture.save(update_fields=["completed_at"])
    # A row captured into the numbered document is searchable as this commits.
    notebook_search.captured(locked)
    return _out(user, table, capture, links, problems, checked=True, edit=sequence)


def review_blockers(
    user: User, entries: Mapping[UUID, Sequence[dict[str, Any]]]
) -> dict[UUID, str]:
    """A signed or locking review includes all results from the checkpointed document."""
    wanted = {
        (pk, block_id)
        for pk, body in entries.items()
        for block_id, table in _tables(body).items()
        if table["rows"]
    }
    if not wanted:
        return {}
    complete = {
        (pk, str(block_id))
        for pk, block_id in NotebookCapture.objects.filter(
            entity_id__in=entries, completed_at__isnull=False
        ).values_list("entity_id", "block_id")
    }
    out = {
        pk: "Submit every result table before signing or locking the entry."
        for pk, _ in wanted - complete
    }
    readable = access.visible(user).values("pk")
    for pk in (
        NotebookCaptureRow.objects.filter(capture__entity_id__in=entries)
        .exclude(record_id__in=readable)
        .values_list("capture__entity_id", flat=True)
        .distinct()
    ):
        out.setdefault(pk, "You need access to all captured results before signing or locking.")
    return out


def source(user: User, record: Entity) -> dict[str, Any]:
    found = (
        NotebookCaptureRow.objects.select_related("capture__entity")
        .filter(record=record, capture__entity__owner_project_id__in=access.readable_projects(user))
        .first()
    )
    if found is None or not access.can_read(user, found.capture.entity):
        raise Http404("No notebook source for this record.")
    return {
        "entry_id": found.capture.entity_id,
        "entry_hrid": found.capture.entity.hrid,
        "block_id": found.capture.block_id,
        "row_id": found.row_id,
        "submission_id": found.capture_id,
        "source_edit": found.edit,
        "revision": found.revision,
        "entry_revision": found.entry_revision,
    }
