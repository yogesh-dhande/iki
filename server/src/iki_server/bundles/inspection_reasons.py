"""Explain the distinct reasons in a notebook revision (ADR 0343)."""

from collections.abc import Container
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from iki_server.bundles import export
from iki_server.core.postgresql import cursors
from iki_server.entities import notebook_references
from iki_server.entities.models import NotebookEdit

RECORD_BYTES = 1024**2
REQUEST_BYTES = 16 * 1024**2

# Sequence and writer must both match the disclosed, frozen autosave event.
Names = dict[tuple[int, UUID | None], tuple[str, str]]


@dataclass
class Budget:
    used: int = 0

    def check(self, hrid: str, size: int) -> None:
        if size > RECORD_BYTES:
            raise export.ExportError(
                f"{hrid}: the edits behind its reasons take more than 1 MiB, the limit for "
                "one notebook entry in an inspection export. Choose an earlier revision."
            )
        if self.used + size > REQUEST_BYTES:
            raise export.ExportError(
                "The edits behind the reasons in these notebook entries take more than 16 MiB, "
                "the limit for one inspection export. Export fewer notebook entries at a time."
            )


class Blocks:
    """The last disclosed version of each block as we walk revisions in order."""

    def __init__(self, history: dict[str, Any]) -> None:
        self.rows = iter(history["history"])
        self.row = next(self.rows, None)
        self.latest: dict[str, dict[str, Any]] = {}

    def through(self, number: int) -> dict[str, dict[str, Any]]:
        while self.row and self.row["revision"] <= number:
            if notebook_references.is_document(body := self.row["values"].get("body")):
                self.latest.update((block["block_id"], block) for block in body)
            self.row = next(self.rows, None)
        return self.latest


def _reference(edit: NotebookEdit, names: Names, allowed: Container[str]) -> dict[str, Any]:
    name, email = names.get((edit.sequence, edit.user_id), ("", ""))
    return {
        "sequence": edit.sequence,
        "user": str(edit.user_id) if edit.user_id else None,
        "user_name": name,
        "user_email": email,
        "via": edit.via,
        "client": edit.client,
        "agent": str(edit.agent_id) if edit.agent_id else None,
        "created_at": edit.created_at.isoformat(),
        "block_ids": list(
            dict.fromkeys(
                change["block_id"] for change in edit.changes if change["block_id"] in allowed
            )
        ),
    }


def _groups(
    hrid: str, step: dict[str, Any], edits: dict[str, list[dict[str, Any]]], supplied: str
) -> list[dict[str, Any]]:
    """Keep the revision byte-for-byte. A newline inside a reason is ordinary text."""
    if supplied:
        edits.setdefault(supplied, [])
    if "\n".join(edits) != step["reason"]:
        raise export.ExportError(
            f"{hrid} revision {step['number']}: its reason doesn't match the reasons saved with "
            "its edits, so Iki can't show who gave each one. Tell your administrator."
        )
    result = []
    start = 0
    for reason, references in edits.items():
        end = start + len(reason)
        result.append(
            {"start": start, "end": end, "edits": references, "checkpoint": reason == supplied}
        )
        start = end + 1
    return result


def include(
    history: dict[str, Any],
    last: int,
    names: Names,
    budget: Budget,
    people: set[UUID],
    agents: set[str],
) -> bool:
    """Only after withholding. No draft body is fetched, even for a permitted writer."""
    rows = NotebookEdit.objects.filter(entity_id=history["id"], sequence__lte=last).order_by(
        "sequence"
    )
    checkpoints = rows.filter(revision__isnull=False).values_list(
        "sequence", "revision", "supplied_reason"
    )
    saves = rows.filter(revision__isnull=True).exclude(reason="").defer("body")
    steps = {step["number"]: step for step in history["revisions"]}
    blocks = Blocks(history)
    size = 0
    with (
        cursors.rows(saves, chunk_size=32) as edits,
        cursors.rows(checkpoints, chunk_size=32) as numbered,
    ):
        edit = next(edits, None)
        for sequence, number, supplied in numbered:
            if number is None:
                continue
            allowed = blocks.through(number)
            reasons: dict[str, list[dict[str, Any]]] = {}
            pending = 0
            while edit and edit.sequence < sequence:
                ref = _reference(edit, names, allowed)
                # Check as we go, even for one reason repeated over a very long draft.
                pending += len(export._line(ref)) - 1
                budget.check(history["hrid"], size + pending)
                reasons.setdefault(edit.reason, []).append(ref)
                if edit.user_id:
                    people.add(edit.user_id)
                if edit.agent_id:
                    agents.add(str(edit.agent_id))
                edit = next(edits, None)
            if reasons or supplied:
                step = steps[number]
                groups = _groups(history["hrid"], step, reasons, supplied)
                # The exact extra bytes in entities.ndjson, including the leading comma.
                size += len(export._line({"edit_reasons": groups})) - 2
                budget.check(history["hrid"], size)
                step["edit_reasons"] = groups
    budget.used += size
    return bool(size)
