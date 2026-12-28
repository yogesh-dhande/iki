"""Inspection copies are PDF/A-2b: what a copy carries for it, and veraPDF's verdict on a
one-page and a multi-page copy with tables and images (``make check-pdfa``)."""

import io
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from org_world import World
from PIL import Image
from pypdf import PdfReader
from pypdf.generic import DictionaryObject, IndirectObject
from test_inspection_exports import _file, _text, download, start
from test_notebook_capture import row, table
from test_notebook_capture import world as world
from test_notebook_entries import make, prose, section

from iki_server.bundles import inspection_pdf

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("s3")]
__all__ = ["world"]


def _png(image: Image.Image) -> bytes:
    data = io.BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


def copy_of(world: World, s3: Any, *, pages: str) -> tuple[bytes, dict[str, Any]]:
    """A notebook entry's readable copy, with a result table and an image, text outside
    Latin script and a character the font lacks. A multi-page one also has a translucent
    image, a working table, a file, a checklist, a step and paragraphs enough to run on."""
    # Wide strips: an image is drawn the page's width.
    gel = _png(Image.new("RGB", (600, 40), "royalblue"))
    blocks: list[dict[str, Any]] = [
        section(),
        prose("Diluted to 5 µL in PBS at 25 °C; Δ absorbance noted. Ταυτότητα ελέγχου 😀."),
        {
            "kind": "image",
            "image": str(_file(world, s3, gel, "gel.png", "image/png").pk),
            "caption": "SDS-PAGE, lane 3",
        },
        {"kind": "table", "table": table(row(1250, "Original sample", None, 98.5, None))},
    ]
    if pages == "multi-page":
        overlay = _png(Image.new("RGBA", (600, 30), (220, 38, 38, 96)))
        csv = b"well,signal\nA1,0.82\n"
        blocks += [
            *[prose("Seeded 2e5 cells per well in DMEM with 10% FBS. " * 12)] * 12,
            {
                "kind": "image",
                "image": str(_file(world, s3, overlay, "overlay.png", "image/png").pk),
                "caption": "Overlay",
            },
            {
                "kind": "file",
                "file": str(_file(world, s3, csv, "plate.csv", "text/csv").pk),
                "caption": "Plate reader export",
            },
            {
                "kind": "table",
                "table": table(
                    row(1250, "Original sample", None, 98.5, None),
                    row(310.5, "Diluted 1:4", None, 97.25, None),
                ),
            },
            {
                "kind": "working_table",
                "working_table": {
                    "columns": [
                        {"name": "replicate", "label": "Replicate"},
                        {"name": "volume", "label": "Volume", "unit": "uL"},
                    ],
                    "rows": [
                        {"id": str(uuid4()), "cells": {"replicate": 1, "volume": 50}},
                        {"id": str(uuid4()), "cells": {"replicate": 2, "volume": 25.5}},
                    ],
                },
            },
            {"kind": "checklist", "steps": [{"text": "Balance calibrated", "checked": True}]},
            {"kind": "step", "instruction": "Record the A280 reading", "required": True},
        ]
    entry = make(world, title="Lot {nb} purity check", body=blocks)
    api, url = start(world, [{"entity": entry["id"]}], "copy", user="viewer")
    content, _ = download(api, url)
    shown = PdfReader(io.BytesIO(content)).pages
    assert (len(shown) == 1) is (pages == "one-page")
    images = sum(len(page.images) for page in shown)
    assert images == (1 if pages == "one-page" else 2)
    text = _text(content)
    for literal in ("Lot {nb} purity check", "5 µL", "Ταυτότητα", "Original sample", "U+1F600"):
        assert literal in text, literal
    return content, entry


def _fonts(resources: Any) -> list[DictionaryObject]:
    resources = resources.get_object() if isinstance(resources, IndirectObject) else resources
    fonts = resources.get("/Font", {})
    return [font.get_object() for font in fonts.get_object().values()]


def test_a_copy_is_pdf_a_2b_and_the_same_evidence_gives_the_same_bytes(
    world: World, s3: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[bytes] = []
    original = inspection_pdf.write

    def twice(*args: Any, **kwargs: Any) -> None:
        # The same frozen evidence, rendered twice.
        for _ in range(2):
            original(*args, **kwargs)
            written.append(args[-1].read_bytes())

    monkeypatch.setattr(inspection_pdf, "write", twice)
    content, entry = copy_of(world, s3, pages="multi-page")
    assert written[0] == written[1] == content

    reader = PdfReader(io.BytesIO(content))
    xmp = reader.xmp_metadata
    assert xmp is not None
    assert (xmp.pdfaid_part, xmp.pdfaid_conformance) == ("2", "B")
    assert xmp.dc_title == {"x-default": f"{entry['hrid']} · Revision 1"}
    assert xmp.xmp_create_date == xmp.xmp_modify_date == xmp.xmp_metadata_date
    root: Any = reader.trailer["/Root"]
    (listed,) = root["/OutputIntents"]
    intent: Any = listed.get_object()
    assert intent["/S"] == "/GTS_PDFA1"
    assert intent["/OutputConditionIdentifier"] == "sRGB"
    assert intent["/DestOutputProfile"].get_object()["/N"] == 3
    fonts = [font for page in reader.pages for font in _fonts(page["/Resources"])]
    assert fonts
    for font in fonts:
        # A composite font's glyphs are its descendant's: each embedded as TrueType.
        for descendant in font.get("/DescendantFonts", [font]):
            descriptor = descendant.get_object()["/FontDescriptor"].get_object()
            assert "/FontFile2" in descriptor, font["/BaseFont"]


def _verapdf() -> str:
    found = shutil.which("verapdf")
    if found is None:
        pytest.fail("Install veraPDF with scripts/ci/install-tools.sh verapdf.")
    return found


@pytest.mark.verapdf
@pytest.mark.parametrize("pages", ["one-page", "multi-page"])
def test_verapdf_validates_a_copy_as_pdf_a_2b(
    world: World, s3: Any, tmp_path: Path, pages: str
) -> None:
    path = tmp_path / "copy.pdf"
    path.write_bytes(copy_of(world, s3, pages=pages)[0])
    ran = subprocess.run(  # noqa: S603 - the installed validator, on a file this test wrote
        [_verapdf(), "--flavour", "2b", "--format", "json", str(path)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    report = json.loads(ran.stdout)["report"]
    (job,) = report["jobs"]
    (result,) = job["validationResult"]
    failed = [
        f"{rule['clause']}-{rule['testNumber']}: {rule['description']}"
        for rule in result["details"]["ruleSummaries"]
        if rule.get("ruleStatus") == "FAILED" or rule.get("status") == "failed"
    ]
    assert result["profileName"] == "PDF/A-2b validation profile"
    assert result["compliant"], failed
    assert failed == []
    assert ran.returncode == 0, ran.stderr
