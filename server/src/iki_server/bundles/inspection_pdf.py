"""Render a readable inspection copy from canonical evidence with no HTML or network assets."""

from __future__ import annotations

import io
import json
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from fontTools.ttLib import TTFont  # type: ignore[import-untyped]
from fpdf import FPDF
from fpdf.enums import MethodReturnValue, XPos, YPos
from PIL import Image, ImageOps, UnidentifiedImageError

from iki_server.audit import log as audit
from iki_server.bundles import export
from iki_server.bundles.inspection_evidence import checked_image
from iki_server.entities import notebook_references
from iki_server.signatures import proof

if TYPE_CHECKING:
    from iki_server.bundles.inspection_evidence import Evidence, Record

FONT = Path(__file__).with_name("fonts") / "NotoSans.ttf"
MAX_IMAGE_BYTES = 25 * 1024**2
MAX_IMAGE_PIXELS = 16_000_000
MAX_PAGES = 500
LINE = 5
NOTES = {
    "amendments_withheld": "Amendment links were withheld because access changed.",
    "comment_threads_unavailable": "This request did not freeze comment evidence.",
    "comment_events_limit": "Some comment events exceeded the inspection export limit.",
    "files_held": "Some original files were held by the deployment's scan policy.",
    "external_files": "Registered external originals are identified by checksum and location.",
    "image_previews_omitted": "Some images could not be shown inline. See the file list.",
    "image_first_frames": "Multi-frame images are shown as their first frame.",
    "mentions_unreadable": "Some mentioned records, files or runs can't be opened by the "
    "exporter, so they are shown without a name.",
}
UNNAMED = "[not readable by the exporter]"


class Images:
    def __init__(self, evidence: Evidence) -> None:
        self.evidence = evidence
        self._ready: dict[str, tuple[Path, int, int] | str] = {}

    def prepare(self, work: Path) -> None:
        for record in self.evidence.records:
            for copy in record.copies:
                body = copy["content"]["values"].get("body")
                if not notebook_references.is_document(body):
                    continue
                for block in body:
                    if block.get("kind") != "image" or not (file_id := block.get("image")):
                        continue
                    if file_id not in self._ready:
                        self._ready[file_id] = self._decode(file_id, work)
                    preview = self._ready[file_id]
                    copy.setdefault("image_previews", {})[file_id] = (
                        "shown" if isinstance(preview, tuple) else preview
                    )

    def _decode(self, file_id: str, work: Path) -> tuple[Path, int, int] | str:
        file = self.evidence.files.get(UUID(file_id))
        if file is None or file.blob_id not in self.evidence.included_blobs:
            return "Inline image withheld by the file scan policy."
        data = checked_image(file, MAX_IMAGE_BYTES)
        if data is not None:
            try:
                with Image.open(
                    io.BytesIO(data), formats=["PNG", "JPEG", "TIFF", "WEBP", "GIF"]
                ) as original:
                    if original.width * original.height <= MAX_IMAGE_PIXELS:
                        if getattr(original, "is_animated", False):
                            _note(self.evidence, "image_first_frames")
                        oriented = ImageOps.exif_transpose(original)
                        # New pixels carry no metadata, scripts, original profiles or attachments.
                        pixels = Image.new("RGBA", oriented.size, "white")
                        pixels.alpha_composite(oriented.convert("RGBA"))
                        pixels.thumbnail((1200, 1200))
                        path = work / f"image-{file_id}.png"
                        pixels.save(path, "PNG")
                        return path, pixels.width, pixels.height
            except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
                pass
        _note(self.evidence, "image_previews_omitted")
        return "Inline image unavailable. See the file list for the original's checksum."

    def draw(self, pdf: CopyPDF, file_id: str) -> None:
        preview = self._ready[file_id]
        if isinstance(preview, str):
            pdf.paragraph(preview)
            return
        path, width, height = preview
        scale = min(pdf.epw / width, 126 / height)
        if pdf.will_page_break(height * scale + 4):
            pdf.add_page()
        pdf.image(str(path), w=width * scale, h=height * scale)
        pdf.ln(4)


def _note(evidence: Evidence, key: str) -> None:
    evidence.notes[key] = evidence.notes.get(key, 0) + 1


class CopyPDF(FPDF):
    def __init__(self, evidence: Evidence, label: str) -> None:
        super().__init__(format="A4")
        self.label = label
        with TTFont(FONT, lazy=True) as font:
            self.characters = frozenset(font.getBestCmap())
        self.set_creation_date(evidence.at)
        self.set_title(label)
        self.set_creator("Iki inspection copy")
        self.set_margins(17, 19, 17)
        self.set_auto_page_break(True, margin=18)
        self.add_font("Noto", fname=str(FONT))
        self.alias_nb_pages()
        self.add_page()
        self.set_font("Noto", size=10)

    def header(self) -> None:
        if self.page_no() > MAX_PAGES:
            raise export.ExportError("A readable copy exceeded the page limit.")
        self.set_font("Noto", size=9)
        self.set_text_color(55, 65, 81)
        self.cell(text=self.label, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(3)

    def footer(self) -> None:
        self.set_y(-13)
        self.set_font("Noto", size=9)
        self.cell(text=f"Page {self.page_no()} of {{nb}}", align="R")

    def literal(self, text: str) -> str:
        return "".join(
            ch
            if ch == "\n" or ord(ch) in self.characters
            else (
                "    " if ch == "\t" else f"[U+{ord(ch):04X} {unicodedata.name(ch, 'character')}]"
            )
            for ch in text.replace("\r\n", "\n").replace("\r", "\n")
        )

    def paragraph(self, text: str, *, size: int = 10) -> None:
        self.set_text_color(18, 26, 38)
        self.set_font("Noto", size=size)
        self.multi_cell(
            w=0,
            h=max(LINE, size / 2.5),
            text=self.literal(text),
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )
        self.ln(1)

    def section(self, label: str) -> None:
        if self.will_page_break(3 * LINE):
            self.add_page()
        self.ln(3)
        self.paragraph(label, size=14)

    def result_table(self, table: dict[str, Any]) -> None:
        columns = table.get("columns", [])
        if not columns:
            return
        self.section(f"Result table · {table['type']}")
        for offset in range(0, len(columns), 5):
            group = columns[offset : offset + 5]
            headers = [c["field"] + (f" ({c['unit']})" if c.get("unit") else "") for c in group]
            width = self.epw / (1 + len(group))
            self._table_row(["Row", *headers], width, heading=True)
            for row_number, row in enumerate(table["rows"], 1):
                cells = row["cells"]
                shown = [
                    _value(cells[i]) if i < len(cells) else ""
                    for i in range(offset, offset + len(group))
                ]
                self._table_row([str(row_number), *shown], width, headers=headers)

    def working_table(self, table: dict[str, Any], labels: dict[str, str]) -> None:
        columns = table.get("columns", [])
        if not columns:
            return
        self.section("Working table")
        for offset in range(0, len(columns), 5):
            group = columns[offset : offset + 5]
            headers = [c["label"] + (f" ({c['unit']})" if c.get("unit") else "") for c in group]
            width = self.epw / (1 + len(group))
            self._table_row(["Row", *headers], width, heading=True)
            for row_number, row in enumerate(table.get("rows", []), 1):
                cells = row.get("cells") or {}
                pins = row.get("pins") or {}
                shown = []
                for column in group:
                    cell = cells.get(column["name"])
                    if isinstance(cell, dict):
                        text = _named(str(cell["record_id"]), labels)
                        if pin := pins.get(column["name"]):
                            text += f" · revision {pin['record_revision']}"
                    else:
                        text = "" if cell is None else _value(cell)
                    shown.append(text)
                self._table_row([str(row_number), *shown], width, headers=headers)

    def _table_row(
        self,
        cells: list[str],
        width: float,
        *,
        heading: bool = False,
        headers: list[str] | None = None,
    ) -> None:
        self.set_font("Noto", size=9)
        columns: list[list[str]] = [
            cast(
                "list[str]",
                self.multi_cell(
                    w=width,
                    h=LINE,
                    text=self.literal(value),
                    dry_run=True,
                    output=MethodReturnValue.LINES,
                ),
            )
            for value in cells
        ]
        total = max(1, *(len(column) for column in columns))
        offset = 0
        while offset < total:
            available = int((self.page_break_trigger - self.y) / LINE)
            if available < 1:
                self.add_page()
                if headers:
                    self._table_row(["Row", *headers], width, heading=True)
                available = int((self.page_break_trigger - self.y) / LINE)
            count = min(available, total - offset)
            self.set_fill_color(233, 239, 246) if heading else self.set_fill_color(255, 255, 255)
            for row in range(offset, offset + count):
                for column in columns:
                    self.cell(
                        w=width,
                        h=LINE,
                        text=column[row] if row < len(column) else "",
                        fill=True,
                    )
                self.ln(LINE)
            offset += count


def write(
    evidence: Evidence,
    record: Record | None,
    copy: dict[str, Any] | None,
    images: Images,
    path: Path,
) -> None:
    label = (
        f"{record.history['hrid']} · Revision {copy['revision']}"
        if record is not None and copy is not None
        else "Inspection copy"
    )
    pdf = CopyPDF(evidence, label)
    pdf.paragraph(label, size=19)
    pdf.paragraph(f"Evidence frozen at {evidence.at.isoformat()}")
    if record is not None and copy is not None:
        _record(pdf, evidence, record, copy, images)
    pdf.section("Completeness")
    if evidence.withheld:
        pdf.paragraph(f"Withheld records or selections: {evidence.withheld}.")
    for note in evidence.notes:
        pdf.paragraph(NOTES[note])
    if not evidence.withheld and not evidence.notes:
        pdf.paragraph("Nothing in this export was withheld or omitted.")
    pdf.output(str(path))


def _record(
    pdf: CopyPDF, evidence: Evidence, record: Record, copy: dict[str, Any], images: Images
) -> None:
    revision = copy["revision"]
    content = copy["content"]
    pdf.paragraph(f"{record.history['type']} · {record.history['id']}")
    if entry := content.get("entry"):
        pdf.paragraph(f"Registry entry {entry['id']} · Revision {entry['revision']}")
    if chain := copy.get("amendment_chain"):
        pdf.section("Amendments")
        for key, label in (
            ("amends", "Amends"),
            ("amended_by", "Amended by"),
            ("pending", "Amendment in review"),
            ("current", "Current conclusion"),
        ):
            if version := chain.get(key):
                record_id = version["id"]
                name = evidence.labels.get(record_id, record_id)
                pdf.paragraph(f"{label} · {name} · Revision {version['revision']}")
        if chain["reason"]:
            pdf.paragraph(f"Reason for amending · {chain['reason']}")
    pdf.section("Record content")
    values, units = content["values"], content["units"]
    body = values.get("body")
    notebook = notebook_references.is_document(body)
    for name, value in sorted(values.items()):
        if value is None or value == [] or (notebook and name in {"body", "protocol_steps"}):
            continue
        rendered = _value(value, evidence.labels)
        suffix = f" ({units[name]})" if name in units else ""
        pdf.paragraph(f"{name.replace('_', ' ')}{suffix}: {rendered}")
    if notebook:
        outcomes = {item["block_id"]: item for item in (values.get("protocol_steps") or [])}
        for block in body:
            source = block.get("source_block_id") or block["block_id"]
            outcome = outcomes.pop(source, None) if block["kind"] == "step" else None
            _block(pdf, evidence, block, outcome, images)
        if outcomes:
            pdf.section("Additional protocol outcomes")
            for outcome in outcomes.values():
                pdf.paragraph(f"Step {outcome['block_id']}")
                _outcome(pdf, evidence, outcome)
    current_files = content["files"]
    if current_files:
        pdf.section("Files")
        for file_id, sha256 in sorted(current_files.items()):
            file = evidence.files[UUID(file_id)]
            shown = f"{file.name} · {file.size} bytes\nSHA-256 {sha256}"
            status = copy.get("file_statuses", {}).get(file_id)
            if status == "held":
                shown += "\nOriginal withheld by the deployment's scan policy."
            elif status == "external":
                shown += "\nOriginal registered at its external location."
            pdf.paragraph(shown)
    pdf.section("Electronic signatures")
    signatures = [sig for sig in record.signatures if sig["revision"] <= revision]
    if not signatures:
        pdf.paragraph("No signatures for this revision or its history.")
    for sig in signatures:
        document = json.loads(sig["document"])
        pdf.paragraph(proof.manifestation(document))
        pdf.paragraph(f"Signed revision {sig['revision']} · {sig['id']}")
        if reason := document.get("reason"):
            pdf.paragraph(reason)
        for group in document.get("evidence", {}).values():
            pdf.paragraph(group["label"])
            for pin in group["records"]:
                pdf.paragraph(
                    f"{pin['hrid']} · Revision {pin['revision']}\n"
                    f"Signed content SHA-256 {pin['content_sha256']}"
                )
            if group["unseen"]:
                pdf.paragraph(f"Withheld when signing: {group['unseen']}.")
        if withdrawn := sig["withdrawn"]:
            who = _person(evidence, withdrawn["by"])
            pdf.paragraph(f"Withdrawn by {who} at {withdrawn['at']}: {withdrawn['reason']}")
    pdf.section("Revision history")
    for step in record.history["revisions"]:
        if step["number"] > revision:
            break
        user = _person(evidence, step["user"])
        pdf.paragraph(f"Revision {step['number']} · {step['kind']} · {user} · {step['created_at']}")
        if state := step.get("state"):
            pdf.paragraph(f"{state['field']}: {state['from']} → {state['to']}")
        if step["changed_fields"]:
            pdf.paragraph("Fields: " + ", ".join(step["changed_fields"]))
        if step["reason"]:
            pdf.paragraph(step["reason"])
    pdf.section("Audit trail")
    for event in copy["audit"]:
        pdf.paragraph(
            f"{event['at']} · {event['action']} · {event['actor'] or 'System'} · {event['via']}"
        )
    if not copy["audit"]:
        pdf.paragraph("No record audit events in the export.")
    pdf.section("Comments")
    for comment in copy["comments"]:
        label = audit.ACTIONS[comment["action"]]
        who = comment["actor"] or "System"
        if agent := comment["agent"]:
            who = f"{who}, through {agent['name']}"
        pdf.paragraph(f"{comment['at']} · {label} · {who}")
        pdf.paragraph(f"Thread {comment['thread']} · revision {comment['revision']}")
        if comment["action"] == "comment.opened" and comment["anchor"]:
            anchor = [str(comment[key]) for key in ("anchor", "block", "row") if comment[key]]
            pdf.paragraph(" · ".join(anchor))
        if comment["body"] is not None:
            pdf.paragraph(comment["body"])
    if not copy["comments"]:
        pdf.paragraph("No comment events are included for this revision.")


def _block(
    pdf: CopyPDF,
    evidence: Evidence,
    block: dict[str, Any],
    outcome: dict[str, Any] | None,
    images: Images,
) -> None:
    match block["kind"]:
        case "section":
            pdf.section(
                " · ".join(str(block[key]) for key in ("date", "heading") if block.get(key))
            )
        case "prose":
            pdf.paragraph("".join(_span(span, evidence.labels) for span in block["prose"]))
        case "mention" | "record":
            pdf.paragraph(_reference(block, evidence.labels))
        case "working_values":
            for name, quantity in sorted((block.get("working_values") or {}).items()):
                unit = f" {quantity['unit']}" if quantity.get("unit") else ""
                pdf.paragraph(f"{name} = {_value(quantity['value'])}{unit}")
        case "working_table":
            pdf.working_table(block["working_table"], evidence.labels)
        case "checklist":
            for item in block["steps"]:
                pdf.paragraph(f"[{'x' if item['checked'] else ' '}] {item['text']}")
        case "step":
            pdf.section("Protocol step")
            pdf.paragraph(block["instruction"])
            if outcome:
                _outcome(pdf, evidence, outcome)
            elif block.get("required"):
                pdf.paragraph("Required outcome not recorded.")
        case "table":
            pdf.result_table(block["table"])
        case "prompt":
            pdf.paragraph(block["prompt_label"], size=12)
            for name in ("prompt_hint", "prompt_answer"):
                if block.get(name):
                    pdf.paragraph(block[name])
        case "image" | "file":
            file_id = block[block["kind"]]
            file = evidence.files[UUID(file_id)]
            pdf.paragraph(f"{file.name}\nSHA-256 {file.blob.sha256}")
            if block.get("caption"):
                pdf.paragraph(block["caption"])
            if block["kind"] == "image":
                images.draw(pdf, file_id)
        case _:
            pdf.paragraph(_value(block, evidence.labels))


def _named(target: str, labels: dict[str, str]) -> str:
    return labels.get(target, UNNAMED)


def _span(span: dict[str, Any], labels: dict[str, str]) -> str:
    if target := span.get("mention"):
        return f"@{_named(target, labels)}"
    return str(span["text"])


def _reference(block: dict[str, Any], labels: dict[str, str]) -> str:
    """A mention or record block: what it names and the revision its checkpoint pinned."""
    shown = f"{'Record' if block['kind'] == 'record' else 'Mention'} · "
    shown += _named(block["record_id"], labels)
    if revision := block.get("record_revision"):
        shown += f" · pinned at revision {revision}"
        if entry := block.get("entry_revision"):
            shown += f", registry entry revision {entry}"
    elif snapshot := block.get("run_snapshot"):
        shown += f" · pinned run snapshot SHA-256 {snapshot}"
    else:
        shown += " · not pinned"
    return shown


def _outcome(pdf: CopyPDF, evidence: Evidence, outcome: dict[str, Any]) -> None:
    pdf.paragraph(
        f"{outcome['status'].replace('_', ' ')} · "
        f"{_person(evidence, outcome.get('by'))} · {outcome.get('at') or ''}"
    )
    for key in ("performed", "reason"):
        if outcome.get(key):
            pdf.paragraph(outcome[key])


def _person(evidence: Evidence, pk: str | None) -> str:
    if pk is None:
        return "System"
    person = evidence.people.get(pk, {})
    return person.get("name") or person.get("email") or pk


def _value(value: Any, labels: dict[str, str] | None = None) -> str:  # noqa: ANN401 - JSON
    if isinstance(value, str):
        if labels is not None and (label := labels.get(value)):
            return f"{label} ({value})"
        return value
    if isinstance(value, dict):
        return "\n".join(f"{k}: {_value(v, labels)}" for k, v in sorted(value.items()))
    if isinstance(value, list):
        return "\n".join(_value(item, labels) for item in value)
    return json.dumps(value, ensure_ascii=False)
