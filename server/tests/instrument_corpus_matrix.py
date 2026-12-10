# ruff: noqa: F811 - imported fixtures are test parameters.
"""Generate the instrument support matrix against a disposable Iki deployment."""

import hashlib
import os
import runpy
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from iki_test_plugins import ensure_built
from org_world import World
from playwright.sync_api import Page, expect
from real_server import Server
from scripts.instrument_corpus import ROOT, Seeded, repo_file, samples, seed
from test_browser import (  # noqa: F401 - pytest fixtures
    _orm_beside_playwright,
    browser,
    open_as,
    playwright,
    serving,
    tasks,
    world,
)
from test_browser_previews import no_errors
from test_token_reach import token_for

from iki import Client, Invalid
from iki.schema import PageInstalledFormatOut

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]
OUTPUT = ROOT / "docs/guides/instrument-file-support.md"
TYPE = "acme/protein.Sample"  # Its text label can hold the source's well or sample identifier.
PREVIEWS = {
    ".preview-grid .data-grid-body [role=row]": "Table",
    ".preview-chromatogram [role=img], .preview-chromatogram canvas": "Chromatogram",
    ".preview-plot[role=img]": "Spectrum plot",
    ".preview-tiff [role=img]": "TIFF image",
}
# These headers are stable identifiers in exports with a usable tabular structure.
RECORD_KEYS = {
    "biorad-cfx.csv": "Well",
    "Demultiplex_Stats.csv": "SampleID",
}


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Server]:
    """Install the proteomics format declarations alongside the normal fixture records."""
    manifest = (ROOT / "plugins/proteomics/plugin.yaml").read_bytes()

    def add_formats(plugins: Path) -> None:
        fixture = plugins / "protein/plugin.yaml"
        plugin = yaml.safe_load(fixture.read_text(encoding="utf-8"))
        plugin.setdefault("formats", {}).update(yaml.safe_load(manifest)["formats"])
        fixture.write_text(yaml.safe_dump(plugin, sort_keys=False), encoding="utf-8")

    with django_db_blocker.unblock():
        build = ensure_built(f"instrument-{hashlib.sha256(manifest).hexdigest()[:12]}", add_formats)
        with serving(tmp_path_factory, _s3_endpoint, _s3_bucket, build) as running:
            yield running


def format_labels(client: Client) -> dict[str, str]:
    """The labels the browser shows after it loads the file format catalogue."""
    labels: dict[str, str] = {}
    cursor = None
    while True:
        page: PageInstalledFormatOut = client.request("GET", "/formats", params={"cursor": cursor})
        # Follow MediaFormats.get when multiple declarations share an alias.
        for item in page["items"]:
            labels.update(dict.fromkeys(item["media_types"], item["label"]))
        cursor = page["next_cursor"]
        if cursor is None:
            return labels


def file_preview(page: Page, *, media_type: str, labels: dict[str, str]) -> str:
    # The page names the format once the format catalogue loads; the preview waits for it.
    label = labels.get(media_type, "Not recognised")
    expect(page.locator('.file-facts dt:text-is("Format") + dd')).to_have_text(
        f"{label} {media_type}", timeout=35_000
    )
    section = page.locator("section.preview")
    ready = section.locator(", ".join([*PREVIEWS, ".preview-none p"]))
    expect(ready.first).to_be_visible(timeout=35_000)
    no_errors(page)
    for selector, label in PREVIEWS.items():
        if section.locator(selector).first.is_visible():
            return label
    text = section.locator(".preview-none p").first.inner_text()
    fallback = (
        "preview isn’t available yet" in text or "doesn’t recognise this file’s format" in text
    )
    return "Download only" if fallback else f"Download only. {text}"


def record_import(client: Client, project: str, item: Seeded) -> str:
    try:
        imported = client.spreadsheets.start(type=TYPE, project=project, file=item.id, timeout=90)
    except Invalid as error:
        assert len(error.errors) == 1 and error.errors[0].pointer == "#/file"
        return error.errors[0].detail
    if imported["state"] == "failed":
        return imported["error"]
    key = RECORD_KEYS.get(item.sample.name)
    if key is None:
        if imported["kind"] == "csv":
            count = len(imported["columns"])
            return f"Opens as delimited text ({count} column{'s' if count != 1 else ''})"
        count = len(imported["sheets"])
        return f"Opens workbook ({count} sheet{'s' if count != 1 else ''}). Needs mapping."
    column = next(c["index"] for c in imported["columns"] if c["header"] == key)
    # Demonstrate a commit with two source rows. Only the identifier maps to the test type.
    # Persona projects choose their own typed measurement mapping.
    imported = client.spreadsheets.change(
        imported,
        columns=[{"index": column, "field": "label"}],
        last_row=imported["first_row"] + 1,
    )
    checked = client.spreadsheets.preview(imported, timeout=90)
    assert checked["preview"] is not None
    assert checked["preview"]["counts"].get("create") == 2, checked
    committed = client.spreadsheets.commit(checked, timeout=90)
    assert committed["state"] == "imported", committed
    return f"Imports 2 records (mapped {key})"


def plugin_results(
    entries: list[Seeded], scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """Exercise the workers' own import functions with staged files and representative bindings."""
    files = {
        row.sample.name: {
            "path": str(repo_file(row.sample.path)),
            "name": row.sample.name,
            "sha256": row.sample.sha256,
        }
        for row in entries
    }
    fastq = runpy.run_path(str(ROOT / "plugins/sequencing/scripts/fastq.py"))
    first, second = "SRR8690267_1.fastq", "SRR8690267_2.fastq"
    output = fastq["summarize"](
        {
            "inputs": {
                "reads": [
                    {
                        "id": "reads",
                        "revision": 1,
                        "values": {"read_1": first, "read_2": second},
                        "included": {"library": [{"revision": 1, "values": {"sample": "s"}}]},
                    }
                ]
            },
            "files": files,
        }
    )
    statistics = output["creates"][0]["values"]["statistics"]
    results = {
        name: f"FASTQSummary (mate {stat['mate']}, {stat['reads']} reads)"
        for name, stat in zip((first, second), statistics, strict=True)
    }
    proteomics = runpy.run_path(str(ROOT / "plugins/proteomics/scripts/import_search.py"))
    report = "proteinGroups.txt"
    output = proteomics["result"](
        {
            "params": {"format": "maxquant_txt", "reports": [report], "version": "1.6.17.0"},
            "inputs": {"dataset": [{"id": "dataset", "revision": 1, "values": {}}]},
            "files": files,
        },
        scratch / "identifications.jsonl",
    )
    results[report] = output["creates"][0]["type"].split(".")[-1] + " and identifications artifact"

    qpcr = "qs7-flex-rnasep-relative-standard-curve.txt"
    quantstudio = runpy.run_path(
        str(ROOT / "examples/plugins/instrument_intake/scripts/quantstudio.py")
    )
    output = quantstudio["run_output"](
        {
            "inputs": {
                "run": [
                    {
                        "id": "qpcr",
                        "values": {"results_file": qpcr, "source_sha256": files[qpcr]["sha256"]},
                    }
                ]
            },
            "files": files,
        }
    )
    results[qpcr] = f"QuantStudio run update ({output['metrics']['wells']} wells)"

    monkeypatch.syspath_prepend(str(ROOT / "plugins/plate_assays/scripts"))
    assays = runpy.run_path(str(ROOT / "plugins/plate_assays/scripts/assays.py"))
    # The public 384-well QC plate's measured coordinates, from the existing reader test.
    assignments = [
        {"well": f"{row}{col}", "control": "QC fixture", "replicate": col}
        for row in "ABCDEFGHIJKLMNOP"
        for col in range(1, 25)
        if (row in "ABOP" and (col <= 7 or col >= 18))
        or (row in "CDEFGH" and col <= 6)
        or (row == "I" and col <= 7)
    ]
    plate = "mars-384-qc.csv"
    values = {
        "name": "PHERAstar quality control",
        "size": "plate_384",
        "reader_format": "bmg_mars_absorbance",
        "reader_file": plate,
        "assignments": assignments,
    }
    run = {
        "files": files,
        "inputs": {
            "plate": [
                {"id": "00000000-0000-0000-0000-000000000001", "revision": 1, "values": values}
            ]
        },
    }
    preview = assays["reader_output"](run, commit=False)
    values.update(preview["updates"]["plate"][0]["values"])
    output = assays["reader_output"](run, commit=True)
    results[plate] = f"PlateRead and {len(assignments)} WellMeasurement records in worker output"
    assert any(row["type"].endswith(".PlateRead") for row in output["creates"])
    return results


def browser_upload(page: Page, project: str, client: Client, source: Seeded) -> Seeded:
    """Repeat the RAW upload with the media type Chromium can get from the host OS."""
    name = f"browser-{source.sample.name}"
    page.goto(f"/projects/{project}/files/")
    page.get_by_label("Upload files", exact=True).set_input_files(
        {
            "name": name,
            "mimeType": "image/x-panasonic-rw",
            "buffer": repo_file(source.sample.path).read_bytes(),
        }
    )
    with page.expect_request(
        lambda request: request.method == "POST" and request.url.endswith("/api/v1/uploads")
    ) as posted:
        page.get_by_role("button", name="Upload it").click()
    payload = posted.value.post_data_json
    assert isinstance(payload, dict) and payload["media_type"] == "application/x-thermo-raw"
    page.get_by_text(f"Added {name}.", exact=True).wait_for(timeout=60_000)
    (stored,) = client.files.list(project=project, q=name)
    assert stored["sha256"] == source.sample.sha256
    return Seeded(source.sample, stored["id"], reused=False)


@pytest.mark.usefixtures("tasks")
def test_generate_instrument_file_support(
    open_as: Callable[[str, str], Page],
    server: Server,
    world: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = []
    project = world.project.slug
    token = token_for(
        world.users["editor"], projects=[world.project], scopes=["read", "write", "run"]
    )
    with Client(
        server.url,
        token=token,
        sleep=lambda delay: time.sleep(min(delay, 0.2)),
    ) as client:
        labels = format_labels(client)
        entries = list(seed(client, project, samples()))
        specialized = plugin_results(entries, tmp_path, monkeypatch)
        page = open_as("editor", f"/files/{entries[0].id}/")
        raw = next(row for row in entries if row.sample.name == "BSA-FT-HCD.raw")
        browser_raw = browser_upload(page, project, client, raw)
        entries.insert(entries.index(raw) + 1, browser_raw)
        for row in entries:
            details = client.files.get(row.id)
            stored_facts = details["facts"]
            facts = [
                key.replace("_", " ")
                for key, value in stored_facts.items()
                if value and key not in {"event_count", "parameter_count", "event_data"}
            ]
            for label, fact in (
                ("event count", stored_facts.get("event_count")),
                ("parameter count", stored_facts.get("parameter_count")),
                ("event data", stored_facts.get("event_data")),
            ):
                if fact is not None:
                    facts.append(f"{label} {fact['value'].lower()}")
            if details["acquired"] is not None:
                facts.append("acquired")
            if details["read_groups"]:
                facts.append("read groups")
            page.goto(f"/files/{row.id}/")
            preview = file_preview(page, media_type=details["media_type"], labels=labels)
            imported = record_import(client, project, row)
            worker = specialized.get(row.sample.name, "—")
            cells = [
                f"`{row.sample.name}`" + (" (browser upload)" if row is browser_raw else ""),
                row.sample.instrument,
                details["media_type"],
                ", ".join(facts) or "—",
                preview,
                imported,
                worker,
            ]
            rows.append(
                "| " + " | ".join(" ".join(c.split()).replace("|", r"\|") for c in cells) + " |"
            )
    header, separator = (
        "| File | Instrument | Stored media type | Metadata read | File preview |"
        " Spreadsheet import | Plugin worker output |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    )
    report = "\n".join(
        [
            "# Instrument file support",
            "",
            "Generated with the [instrument corpus](../../testdata/instruments/MANIFEST.json) on a",
            "disposable Iki server. Every row was uploaded through signed storage and",
            "accepted by the test scanner. The RAW browser row repeats the API upload with",
            "Chromium reporting `image/x-panasonic-rw`.",
            "",
            "Chromium opened each Files page. The spreadsheet API tried each original file and",
            "committed the first two rows where the generator supplies a mapping. These commits",
            "test the record importer with a text identifier. They preserve the source file and",
            "require a lab-specific mapping to capture the other measurements as typed fields.",
            "The plugin column shows the worker action outputs on the stated files with staged",
            "inputs from the corpus. Worker checks end when the action returns its output.",
            "",
            "<!-- prettier-ignore -->",
            header,
            separator,
            *rows,
            "",
        ]
    )
    if os.environ.get("IKI_WRITE_INSTRUMENT_MATRIX") == "1":
        OUTPUT.write_text(report, encoding="utf-8")
    else:
        assert OUTPUT.read_text(encoding="utf-8") == report
