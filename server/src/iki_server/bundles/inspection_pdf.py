"""Render a readable inspection copy from canonical evidence with no HTML or network assets.

A copy is PDF/A-2b (ISO 19005-2, level B): every font embedded, an sRGB output intent, and
XMP metadata naming the conformance, with the frozen time as its dates, so the same
evidence gives the same bytes."""

from __future__ import annotations

import io
import json
import unicodedata
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID
from xml.sax.saxutils import escape

from django.core.exceptions import ImproperlyConfigured, ObjectDoesNotExist
from fontTools.ttLib import TTFont  # type: ignore[import-untyped]
from fpdf import FPDF
from fpdf.enums import DocumentCompliance, MethodReturnValue, XPos, YPos
from PIL import Image, ImageOps, UnidentifiedImageError

from iki_server.audit import log as audit
from iki_server.audit.models import Via
from iki_server.bundles import export, inspection_reasons
from iki_server.bundles.inspection_evidence import checked_image
from iki_server.entities import notebook_references, registry
from iki_server.entities.models import RevisionKind
from iki_server.reviews import pins
from iki_server.signatures import proof
from iki_spec import titles

if TYPE_CHECKING:
    from iki_server.bundles.inspection_evidence import Evidence, Record
    from iki_spec.model import Field

FONT = Path(__file__).with_name("fonts") / "NotoSans.ttf"
#: The archival profile every copy conforms to: PDF/A-2b (ISO 19005-2:2011, level B).
COMPLIANCE = DocumentCompliance.PDFA_2B
CREATOR = "Iki inspection copy"
MAX_IMAGE_BYTES = 25 * 1024**2
MAX_IMAGE_PIXELS = 16_000_000
MAX_PAGES = 500
LINE = 5
NOTES = {
    "amendments_withheld": "Amendment links were withheld because access changed.",
    "comment_threads_unavailable": "This request did not freeze comment evidence.",
    "comment_events_limit": "Some comment events exceeded the inspection export limit.",
    "evidence_unavailable": "Some history or signatures that existed when this copy was "
    "requested are missing. They were deleted, or access to them changed, before it was written.",
    "notebook_edits_withheld": "Some notebook reasons are shown without the edits that gave "
    "them, because the exporter can't read the entry's owning project.",
    "files_held": "Some original files were held by the deployment's scan policy.",
    "external_files": "Registered external originals are identified by checksum and location.",
    "image_previews_omitted": "Some images could not be shown inline. See the file list.",
    "image_first_frames": "Multi-frame images are shown as their first frame.",
    "mentions_unreadable": "Some mentioned records, files or runs can't be opened by the "
    "exporter, so they are shown without a name.",
}
UNNAMED = "[not readable by the exporter]"
#: A notebook block's kind as the app names it.
BLOCK_KINDS = {
    "section": "Section",
    "prose": "Text",
    "checklist": "Checklist",
    "image": "Image",
    "file": "File",
    "step": "Protocol step",
    "prompt": "Prompt",
    "table": "Result table",
    "mention": "Record mention",
    "record": "Record",
    "working_table": "Working table",
    "working_values": "Named working values",
}
#: A row pinning a record's revision: read as the record and its revision.
PIN_ROW = ("record_id", "record_revision")


class Words:
    """A record's type, fields, values and states as the app names them ("Review: QA
    released", "Protocol version"), not by the names the pack's JSON keeps them under. A
    name the deployment no longer has reads in words."""

    def __init__(self, type_name: str, values: dict[str, Any]) -> None:
        found = registry.types().get(type_name)
        self.type = (found.label if found is not None else "") or type_name
        try:
            self.fields: dict[str, Field] = dict(registry.effective(type_name).fields)
        except (LookupError, ImproperlyConfigured):
            self.fields = {}
        self.states: dict[str, dict[str, str]] = {
            name: {s.name: s.label for s in f.states.values()}
            for name, f in self.fields.items()
            if f.type == "state"
        }
        self.pins: dict[str, str] = {}
        self._pinned(type_name, values)

    def _pinned(self, type_name: str, values: dict[str, Any]) -> None:
        """Its review field's states and its pins as the flow it's pinned to names them."""
        procedure, flow = values.get("review_procedure"), values.get("review_flow")
        if not isinstance(procedure, str) or not isinstance(flow, str):
            return
        try:
            installed = pins.installed(procedure)
            field = pins.flow_field(type_name, pins.Pin(procedure, flow))
        except (ObjectDoesNotExist, LookupError):
            return  # a procedure or flow gone since: its names read in words
        self.states[field.name] = {s.name: s.label for s in field.states.values()}
        self.pins = {
            "review_procedure": f"{installed.label} (version {installed.version})",
            "review_flow": installed.flows[flow].label if flow in installed.flows else flow,
        }

    def field(self, name: str) -> str:
        found = self.fields.get(name)
        return found.label if found is not None and found.label else _words(name)

    def state(self, field: str, state: str | None) -> str:
        if state is None:
            return "none"
        return self.states.get(field, {}).get(state) or _words(state)

    def value(
        self,
        name: str,
        value: Any,  # noqa: ANN401 - JSON
        labels: dict[str, str],
        units: Mapping[str, str] | None = None,
    ) -> str:
        if name in self.pins:
            return self.pins[name]
        if name in self.states and isinstance(value, str):
            return self.state(name, value)
        return _shown(self.fields.get(name), value, labels, units or {}, name)


def _shown(
    f: Field | None,
    value: Any,  # noqa: ANN401 - JSON
    labels: dict[str, str],
    units: Mapping[str, str] | None = None,
    path: str = "",
) -> str:
    """A value as its field has it read: an enum's by its label, a row's fields by theirs,
    each quantity among them with its unit as ``units`` names it by its path (a signed
    content's), a row pinning a record as that record at its revision."""
    units = units or {}
    if f is None:
        return _value(value, labels)
    if f.type == "enum" and isinstance(value, str):
        return titles.value_label(f, value)
    if f.type == "list" and f.items is not None and isinstance(value, list):
        return "\n".join(_shown(f.items, item, labels, units, f"{path}[]") for item in value)
    if f.type == "row" and isinstance(value, dict):
        parts = []
        if all(value.get(key) is not None for key in PIN_ROW):
            record = _value(str(value["record_id"]), labels)
            parts.append(f"{record}, revision {value['record_revision']}")
        for name, sub in f.fields.items():
            item = value.get(name)
            if (parts and name in PIN_ROW) or item is None or item == []:
                continue
            cell = f"{path}.{name}"
            unit = f" ({units[cell]})" if cell in units else ""
            label = sub.label or _words(name)
            parts.append(f"{label}{unit}: {_shown(sub, item, labels, units, cell)}")
        parts.extend(
            f"{_words(name)}: {_value(value[name], labels)}"
            for name in sorted(set(value) - set(f.fields))
            if value[name] is not None
        )
        return " · ".join(parts)
    return _value(value, labels)


def _words(name: str) -> str:
    """A name the app has no label for, in words: ``done_with_deviation`` reads Done with
    deviation."""
    words = name.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def _when(value: str | None) -> str:
    """A moment as the copy states it, in UTC and saying so: 6 Dec 2026, 10:40:36 UTC."""
    if not value:
        return ""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    moment = moment.astimezone(UTC)
    return f"{moment.day} {moment:%b %Y, %H:%M:%S} UTC"


def _day(value: str) -> str:
    """A section's date as the app shows it: 30 Nov 2026."""
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return value
    return f"{day.day} {day:%b %Y}"


def _clip(text: str, length: int = 48) -> str:
    one = " ".join(text.split())
    return one if len(one) <= length else one[: length - 1].rstrip() + "…"


def _block_label(block: dict[str, Any], labels: dict[str, str]) -> str:
    """A block in a sentence, as the app's discussion names it: Section “Coating”."""
    kind = BLOCK_KINDS.get(block.get("kind", ""), "Block")
    match block.get("kind"):
        case "section":
            text = str(block.get("heading") or "")
        case "prose":
            text = "".join(_span(span, labels) for span in block.get("prose") or [])
        case "checklist":
            steps = block.get("steps") or []
            text = str(steps[0]["text"]) if steps else ""
        case "step":
            text = str(block.get("instruction") or "")
        case "prompt":
            text = str(block.get("prompt_label") or "")
        case "table":
            text = str((block.get("table") or {}).get("type") or "")
            found = registry.types().get(text)
            text = found.label if found is not None and found.label else text
        case _:
            text = str(block.get("caption") or "")
    shown = _clip(text)
    return f"{kind} “{shown}”" if shown else kind


def _anchor(comment: dict[str, Any], body: Any, labels: dict[str, str]) -> str:  # noqa: ANN401
    """Where a thread is, as the app says it: On Section “Coating”, On Row 2 of …"""
    blocks = body if notebook_references.is_document(body) else []
    block = next((b for b in blocks if b.get("block_id") == comment["block"]), None)
    if block is None:
        return "On an observation" if comment["anchor"] == "observation" else "On a block"
    if comment["anchor"] == "observation" and comment["row"] and block.get("kind") == "table":
        rows = (block.get("table") or {}).get("rows") or []
        index = next((i for i, r in enumerate(rows) if r.get("id") == comment["row"]), None)
        if index is None:
            return f"On an observation of {_block_label(block, labels)}"
        cells = [_value(c) for c in rows[index].get("cells") or [] if c not in (None, "", [])]
        first = f": {', '.join(cells[:3])}" if cells else ""
        return f"On Row {index + 1}{first} of {_block_label(block, labels)}"
    return f"On {_block_label(block, labels)}"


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
                        # Opaque on white, so the page needs no transparency.
                        pixels.convert("RGB").save(path, "PNG")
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


def _xmp(label: str, at: datetime) -> str:
    """The copy's XMP metadata: its PDF/A identification, title and creator, and the
    frozen time as its creation, modification and metadata dates."""
    stamp = escape(at.astimezone(UTC).isoformat(timespec="seconds"))
    # XML 1.0 holds no control characters but tab and newlines.
    title = escape("".join(ch for ch in label if ch in "\t\n" or ord(ch) >= 0x20))
    return f"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:dc="http://purl.org/dc/elements/1.1/"
        xmlns:xmp="http://ns.adobe.com/xap/1.0/"
        xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/"
        xmp:CreatorTool="{CREATOR}"
        xmp:CreateDate="{stamp}"
        xmp:ModifyDate="{stamp}"
        xmp:MetadataDate="{stamp}">
      <pdfaid:part>{COMPLIANCE.part}</pdfaid:part>
      <pdfaid:conformance>{COMPLIANCE.conformance}</pdfaid:conformance>
      <dc:format>application/pdf</dc:format>
      <dc:title><rdf:Alt><rdf:li xml:lang="x-default">{title}</rdf:li></rdf:Alt></dc:title>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>"""


class CopyPDF(FPDF):
    def __init__(self, evidence: Evidence, label: str) -> None:
        # fpdf2 refuses what PDF/A-2b forbids (an unembedded font, encryption), and adds
        # the sRGB output intent its colours are read in.
        super().__init__(format="A4", enforce_compliance=COMPLIANCE)
        self.label = label
        with TTFont(FONT, lazy=True) as font:
            self.characters = frozenset(font.getBestCmap())
        self.set_creation_date(evidence.at)
        self.set_title(label)
        self.set_creator(CREATOR)
        self.set_xmp_metadata(_xmp(label, evidence.at))
        self.set_margins(17, 19, 17)
        self.set_auto_page_break(True, margin=18)
        self.add_font("Noto", fname=str(FONT))
        # Record text is drawn exactly as stored, so no string in it stands for the page count:
        # number_pages writes each page's number once the count is known.
        self.alias_nb_pages("")
        self.add_page()
        self.set_font("Noto", size=10)

    def header(self) -> None:
        if self.page_no() > MAX_PAGES:
            raise export.ExportError("A readable copy exceeded the page limit.")
        self.set_font("Noto", size=9)
        self.set_text_color(55, 65, 81)
        self.cell(text=self.label, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(3)

    def number_pages(self) -> None:
        last = self.page
        self.set_auto_page_break(False)
        self.set_font("Noto", size=9)
        self.set_text_color(55, 65, 81)
        for page in range(1, last + 1):
            self.page = page
            self.set_y(-13)
            self.cell(text=f"Page {page} of {last}", align="R")
        self.page = last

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

    def result_table(self, table: dict[str, Any], labels: dict[str, str]) -> None:
        columns = table.get("columns", [])
        if not columns:
            return
        words = Words(table["type"], {})
        self.section(f"Result table · {words.type}")
        for offset in range(0, len(columns), 5):
            group = columns[offset : offset + 5]
            headers = [
                words.field(c["field"]) + (f" ({c['unit']})" if c.get("unit") else "")
                for c in group
            ]
            width = self.epw / (1 + len(group))
            self._table_row(["Row", *headers], width, heading=True)
            for row_number, row in enumerate(table["rows"], 1):
                cells = row["cells"]
                shown = [
                    words.value(columns[i]["field"], cells[i], labels) if i < len(cells) else ""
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
    pdf.paragraph(f"Evidence frozen at {_when(evidence.at.isoformat())}")
    if record is not None and copy is not None:
        _record(pdf, evidence, record, copy, images)
    pdf.section("Completeness")
    if evidence.withheld:
        pdf.paragraph(f"Withheld records or selections: {evidence.withheld}.")
    for note in evidence.notes:
        pdf.paragraph(NOTES[note])
    if not evidence.withheld and not evidence.notes:
        pdf.paragraph("Nothing in this export was withheld or omitted.")
    pdf.number_pages()
    pdf.output(str(path))


def _record(
    pdf: CopyPDF, evidence: Evidence, record: Record, copy: dict[str, Any], images: Images
) -> None:
    revision = copy["revision"]
    content = copy["content"]
    words = Words(record.history["type"], content["values"])
    pdf.paragraph(f"{words.type} · {record.history['id']}")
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
        rendered = words.value(name, value, evidence.labels, units)
        # A list of quantities' unit is its items' (``name[]``).
        unit = units.get(name) or units.get(f"{name}[]")
        suffix = f" ({unit})" if unit else ""
        pdf.paragraph(f"{words.field(name)}{suffix}: {rendered}")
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
            pdf.paragraph(f"Withdrawn by {who} at {_when(withdrawn['at'])}: {withdrawn['reason']}")
    pdf.section("Revision history")
    blocks = inspection_reasons.Blocks(record.history)
    for step in record.history["revisions"]:
        if step["number"] > revision:
            break
        kind = _choice(RevisionKind, step["kind"])
        pdf.paragraph(f"Revision {step['number']} · {kind} · {_when(step['created_at'])}")
        pdf.paragraph(_revision_author(evidence, step))
        if state := step.get("state"):
            field = state["field"]
            pdf.paragraph(
                f"{words.field(field)} changed from {words.state(field, state['from'])} "
                f"to {words.state(field, state['to'])}"
            )
        if step["changed_fields"]:
            pdf.paragraph("Fields: " + ", ".join(map(words.field, step["changed_fields"])))
        if groups := step.get("edit_reasons"):
            disclosed = blocks.through(step["number"])
            for index, group in enumerate(groups, 1):
                pdf.paragraph(f"Reason {index} · " + step["reason"][group["start"] : group["end"]])
                for edit in group["edits"]:
                    pdf.paragraph(
                        f"Edit {edit['sequence']} · {_when(edit['created_at'])} · "
                        + _revision_author(evidence, edit)
                    )
                    if edit["block_ids"]:
                        changed = [
                            _block_label(disclosed[pk], evidence.labels) for pk in edit["block_ids"]
                        ]
                        pdf.paragraph("Blocks changed: " + ", ".join(changed))
                if group["checkpoint"]:
                    pdf.paragraph(
                        f"Checkpoint · {_when(step['created_at'])} · "
                        + _revision_author(evidence, step)
                    )
        elif step["reason"]:
            pdf.paragraph(step["reason"])
    pdf.section("Audit trail")
    for event in copy["audit"]:
        action = audit.ACTIONS.get(event["action"], event["action"])
        pdf.paragraph(f"{_when(event['at'])} · {action}")
        pdf.paragraph(_event_attribution(evidence, event))
    if not copy["audit"]:
        pdf.paragraph("No record audit events in the export.")
    pdf.section("Comments")
    for comment in copy["comments"]:
        label = audit.ACTIONS[comment["action"]]
        pdf.paragraph(f"{_when(comment['at'])} · {label}")
        who = _event_attribution(evidence, comment)
        if where := comment.get("imported_from"):
            who = f"{who} · At {where} (imported)"
        pdf.paragraph(who)
        pdf.paragraph(f"Thread {comment['thread']} · revision {comment['revision']}")
        if comment["action"] == "comment.opened" and comment["anchor"]:
            if comment["anchor"] == "record" or not comment["block"]:
                pdf.paragraph("On the record")
            else:
                pdf.paragraph(_anchor(comment, body, evidence.labels))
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
            when = _day(str(block["date"])) if block.get("date") else ""
            heading = str(block.get("heading") or "")
            pdf.section(" · ".join(part for part in (when, heading) if part))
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
            pdf.result_table(block["table"], evidence.labels)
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
        f"{_words(outcome['status'])} · "
        f"{_person(evidence, outcome.get('by'))} · {_when(outcome.get('at'))}"
    )
    for key in ("performed", "reason"):
        if outcome.get(key):
            pdf.paragraph(outcome[key])


def _choice(choices: type[RevisionKind] | type[Via], value: str) -> str:
    """One of Iki's recorded choices as the app names it: State changed, Web."""
    try:
        return str(choices(value).label)
    except ValueError:
        return _words(value)


def _person(evidence: Evidence, pk: str | None) -> str:
    """Someone the record's values or a signature's withdrawal names by ID: as the
    directory names them now, which the copy says."""
    if pk is None:
        return "System"
    current = _current(evidence, pk)
    return f"{current} (current name)" if current else pk


def _current(evidence: Evidence, pk: str | None) -> str:
    person = evidence.people.get(pk, {}) if pk else {}
    return str(person.get("name") or person.get("email") or "")


def _who(evidence: Evidence, pk: str | None, name: str, email: str) -> str:
    """Who acted, by the name recorded at the time, then the directory's name for them
    now when it differs, marked current. A person with no recorded name is named only by
    the current one, so the copy never passes today's name off as the one at the time."""
    recorded = name or email
    current = _current(evidence, pk)
    if recorded:
        return (
            f"{recorded} (current name: {current})" if current not in ("", recorded) else recorded
        )
    if current:
        return f"{current} (current name)"
    return f"Person {pk} (no name recorded)" if pk else "System"


def _agent(evidence: Evidence, pk: str | None, client: str) -> str:
    """The agent a person acted through: its registered name, then what it says of
    itself, marked as its own claim."""
    agent = evidence.agents.get(pk or "")
    if agent is None:
        return client
    shown = str(agent["client_name"] or agent["client_id"] or client)
    claims = [str(agent["software"] or ""), f"model {agent['model']}" if agent["model"] else ""]
    if said := ", ".join(claim for claim in claims if claim):
        shown += f" (self-reported: {said})"
    return shown


def _attribution(
    evidence: Evidence,
    *,
    person: str | None,
    name: str,
    email: str,
    agent: str | None,
    client: str,
    via: str,
    project: str,
) -> str:
    """By Ana Ruiz, through Lab Assistant · Via MCP · Project Kinase Atlas."""
    who = _who(evidence, person, name, email)
    if through := _agent(evidence, agent, client):
        who = f"{who}, through {through}"
    parts = [who if who == "System" else f"By {who}"]
    if via != Via.SYSTEM or who != "System":
        parts.append(f"Via {_choice(Via, via)}")
    if project:
        parts.append(f"Project {project}")
    return " · ".join(parts)


def _revision_author(evidence: Evidence, step: dict[str, Any]) -> str:
    return _attribution(
        evidence,
        person=step["user"],
        name=step.get("user_name", ""),
        email=step.get("user_email", ""),
        agent=step["agent"],
        client=step["client"],
        via=step["via"],
        project=step.get("project_name", ""),
    )


def _event_attribution(evidence: Evidence, event: dict[str, Any]) -> str:
    """An audit or discussion event's :func:`_attribution`: its actor's email address at
    the time is its recorded ``actor``."""
    return _attribution(
        evidence,
        person=event.get("actor_id"),
        name=event.get("actor_name") or "",
        email=event.get("actor") or "",
        agent=event.get("agent_id"),
        client=event.get("client") or "",
        via=event["via"],
        project=event.get("project_name") or "",
    )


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
