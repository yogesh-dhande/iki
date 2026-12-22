"""Which saved notebook values an edit replaces (ADR 0392)."""

import json
from collections.abc import Iterator, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

from django.db.models import Q, QuerySet
from django.utils.timezone import now

from iki_server.audit import log
from iki_server.core.postgresql import cursors
from iki_server.entities.corrections import Reasons
from iki_server.entities.models import Entity, NotebookEdit
from iki_server.entities.values import Invalid

DRAFT_WINDOW = timedelta(hours=24)

type Document = Sequence[dict[str, Any]]
type Path = tuple[str, ...]


_MESSAGES = {
    "reopened": "Give a reason for editing this entry after lifting its lock.",
    "pending_signature": "A pending signature will lapse.",
    "recorded_content": "This changes content in the saved revision.",
    "other_author": "This changes another person's draft.",
    "draft_age": "This changes a draft value that has stood for at least 24 hours.",
}


class ReasonRequired(Invalid):
    """Every reason for asking, grouped by the saved blocks it affects."""

    def __init__(self, causes: dict[str, set[str]]) -> None:
        self.causes = [{"cause": key, "block_ids": sorted(ids)} for key, ids in causes.items()]
        super().__init__({"reason": [_MESSAGES[key] for key in causes]})


def _fields(block: dict[str, Any]) -> Iterator[tuple[Path, Any]]:
    """Name editable values independently of block position and row order."""
    for key, value in block.items():
        if value is None or key in (
            "block_id",
            "kind",
            "record_revision",
            "entry_revision",
            "run_snapshot",
            "file_records",
        ):
            continue
        if key in ("table", "working_table"):
            result = key == "table"
            columns = value["columns"]
            names = [c["field" if result else "name"] for c in columns]
            for name, column in zip(names, columns, strict=True):
                yield (key, "columns", name), column
            for field in ("type", "step_id", "decimal"):
                yield (key, field), value.get(field)
            for row in value["rows"]:
                cells = row["cells"]
                items = zip(names, cells, strict=True) if result else cells.items()
                for name, cell in items:
                    yield (key, "rows", row["id"], name), cell
        elif key == "working_values":
            for name, item in value.items():
                for field, data in item.items():
                    yield (key, name, field), data
        elif key == "prose" and not any(span["text"] for span in value):
            continue
        else:
            yield (key,), value


def _content(body: Document) -> dict[Path, str]:
    # JSON keeps false distinct from zero. A blank has no recorded content.
    return {
        (block["block_id"], *path): json.dumps(value, sort_keys=True)
        for block in body
        for path, value in _fields(block)
        if value not in (None, "", [], {})
    }


def replaced(before: Document, after: Document) -> dict[Path, str]:
    saved = _content(after)
    return {k: v for k, v in _content(before).items() if saved.get(k) != v}


def _pending(entry: Entity) -> QuerySet[NotebookEdit]:
    edits = NotebookEdit.objects.filter(entity=entry)
    start = (
        edits.filter(revision__isnull=False)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
    )
    return edits.filter(sequence__gt=start or 0)


def own_reason(edits: QuerySet[NotebookEdit], user_id: UUID) -> str:
    """The latest explanation from this reader, separately for each acting agent."""
    agent = log.current_agent_info()
    given = (
        edits.filter(user_id=user_id)
        .filter(Q(agent__key=agent.key()) if agent else Q(agent__isnull=True))
        .exclude(reason="")
        .order_by("-sequence")
        .values_list("reason", flat=True)
        .first()
    )
    return given or ""


def pending_reason(entry: Entity, user_id: UUID) -> str:
    return own_reason(_pending(entry), user_id)


def entry_causes(rule: Reasons, touched: set[str]) -> dict[str, set[str]]:
    causes = {}
    if rule.reopened:
        causes["reopened"] = touched
    if rule.pending:
        causes["pending_signature"] = touched
    return causes


def check(
    entry: Entity,
    rule: Reasons,
    recorded: Document,
    before: Document,
    after: Document,
    *,
    author: UUID | None = None,
    explained: bool = False,
) -> None:
    """A checkpoint only needs to compare against the numbered document. Draft
    authorship and age apply at the time of the edit, never at the time of filing it."""
    from iki_server.entities.notebooks import block_changes

    causes: dict[str, set[str]] = {}
    if rule.reopened or rule.pending:
        # Only saved IDs can identify a block on retry. New blocks have no ID yet.
        touched = {c["block_id"] for c in block_changes(before, after)}
        if author is not None:
            touched.intersection_update(block["block_id"] for block in before)
        causes = entry_causes(rule, touched)
    if rule.regulated and not explained:
        changes = replaced(before, after)
        if changes:
            baseline = _content(recorded)
            for path in list(changes):
                if baseline.get(path) == changes[path]:
                    causes.setdefault("recorded_content", set()).add(path[0])
                    del changes[path]
            if changes and author is not None:
                _draft_causes(entry, author, changes, causes)
    if causes:
        raise ReasonRequired(causes)


def _draft_causes(
    entry: Entity, author: UUID, changes: dict[Path, str], causes: dict[str, set[str]]
) -> None:
    """Walk back to the last change to each overwritten draft value. An unrelated
    autosave does not restart the clock or transfer authorship."""
    cutoff = now() - DRAFT_WINDOW

    def check_writer(path: Path, edit: NotebookEdit) -> None:
        if edit.user_id != author:
            causes.setdefault("other_author", set()).add(path[0])
        if edit.created_at <= cutoff:
            causes.setdefault("draft_age", set()).add(path[0])

    newer = None
    with cursors.rows(_pending(entry).order_by("-sequence"), chunk_size=2) as edits:
        for edit in edits:
            if newer is not None:
                values = _content(edit.body)
                for path in list(changes):
                    if values.get(path) != changes[path]:
                        check_writer(path, newer)
                        del changes[path]
                if not changes:
                    return
            newer = edit
    if newer is not None:
        for path in changes:
            check_writer(path, newer)


def checkpoint_reason(entry: Entity, supplied: str) -> str:
    """Keep the reasons for this draft together. Each edit keeps its own attribution."""
    reasons = (
        _pending(entry).exclude(reason="").order_by("sequence").values_list("reason", flat=True)
    )
    unique = dict.fromkeys(reasons)
    if supplied.strip():
        unique[supplied.strip()] = None
    return "\n".join(unique)
