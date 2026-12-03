# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A new record from a file (ADR 0052), in real browsers: the new-record form runs the type's
importer in place, and the run really executes. A vector's plasmid is imported from pUC19's
GenBank record (NCBI L09137.2) beside its picker; a plasmid is imported from it as itself.

The test plays the backend worker, as test_browser's live run does: it leases the job over
the queue, runs the action's own command on the uploaded file, and completes the job with
what the command wrote, so the server writes the records and the form follows it live. The
browser tests' server has no iki-worker (CI builds it only for the worker shard) and the
fixture plugins, not the shipped ones: the fixture protein plugin's GenBank import stands in
for iki/dna's, as the fixture dna plugin's Vector, whose identity is its plasmid, stands in
for iki/plasmid's Plasmid. Each page passes axe and fits a phone's width."""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, expect
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    tasks,
    world,
)
from test_workers import LOCAL, ROOMY

from iki_server.entities.models import Entity
from iki_server.runs import queue, workers
from iki_server.runs.models import ActionRun, EffectKind, RunEffect, RunStatus

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

ROOT = Path(__file__).resolve().parents[2]
PUC19 = Path(__file__).parent / "data" / "plasmids" / "L09137.2.gb"
PLUGINS = ROOT / "spec" / "tests" / "plugins"
IMPORT = "acme/protein.import_plasmids"
NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"


def work_the_run(world: World, tmp_path: Path) -> ActionRun:
    """Takes the import's job as a backend worker does, runs its command on the file the run
    was given, and reports what it wrote. Returns the run."""
    registration, _ = workers.create_registration(
        label="Pods", tier="backend", by=world.users["admin"], auto_approve=True
    )
    pod = workers.register(
        registration, name="pod-1", version="0.1.0", capacity=ROOMY, plugins=LOCAL
    )
    deadline = time.monotonic() + 60
    while (leased := queue.lease(pod)) is None:
        # Not leasable until the file it reads is found clean (ADR 0234).
        assert time.monotonic() < deadline, "the import's job was never leasable"
        time.sleep(0.2)
    job, given = leased
    assert job.lease_token is not None
    assert job.run.action == IMPORT
    # The file the run reads, as the worker stages it: the bytes uploaded, checked.
    (file_id,) = given["params"].values()
    data = PUC19.read_bytes()
    assert given["files"][file_id]["sha256"] == hashlib.sha256(data).hexdigest()
    staged = tmp_path / "L09137.2.gb"
    staged.write_bytes(data)
    run_input = {**given, "files": {file_id: {**given["files"][file_id], "path": str(staged)}}}
    (tmp_path / "input.json").write_text(json.dumps(run_input), encoding="utf-8")
    command = given["command"]
    assert command == ["python", "./scripts/plasmids.py"]
    done = subprocess.run(  # noqa: S603 - the fixture plugin's own command
        [sys.executable, str(PLUGINS / "protein" / command[1])],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "IKI_INPUT": str(tmp_path / "input.json"),
            "IKI_OUTPUT": str(tmp_path / "output.json"),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    queue.append_log(pod, job.pk, job.lease_token, 0, done.stdout)
    output = json.loads((tmp_path / "output.json").read_text(encoding="utf-8"))
    run = queue.complete(pod, job.pk, job.lease_token, output)
    run.refresh_from_db()
    assert run.status == RunStatus.SUCCEEDED, run.error
    return run


def made_by(run: ActionRun) -> Entity:
    """The one record the run created."""
    return RunEffect.objects.select_related("entity").get(run=run, kind=EffectKind.CREATED).entity


def upload(scope: Locator, field: str, path: Path) -> None:
    """Uploads a file into a file field, as a person picks it, and waits until it's taken."""
    group = scope.get_by_role("group", name=field)
    group.get_by_label("Upload a file").set_input_files(str(path))
    group.get_by_role("button", name=f"Remove {path.name}").wait_for(timeout=60_000)


def fits_a_phone(page: Page) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    page.set_viewport_size({"width": 1280, "height": 900})


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_vectors_plasmid_is_imported_from_its_genbank_record_in_its_form(
    open_as: Any, world: World, tasks: Server, tmp_path: Path, color_scheme: str
) -> None:
    page: Page = open_as(
        "admin", "/projects/kinase-atlas/entities/new/?type=acme/dna.Vector", color_scheme
    )
    page.get_by_role("heading", level=2, name="New vector").wait_for()
    page.get_by_role("textbox", name=re.compile("^Description")).fill("Our pUC19 stock")
    page.get_by_role("button", name="Import from a file").click()
    dialog = page.get_by_role("dialog", name="Import a plasmid from a file")
    dialog.get_by_text("Registers each record of a GenBank file as a plasmid").wait_for()
    upload(dialog, "GenBank file", PUC19)
    assert_clean(page)
    fits_a_phone(page)
    dialog.get_by_role("textbox", name=re.compile("^Reason")).fill("pUC19 from NCBI")
    dialog.get_by_role("button", name="Import file").click()

    # The run waits for a worker, and the dialog says so, with a link to it.
    status = dialog.get_by_role("status").filter(has_text="Queued")
    status.wait_for()
    run_link = status.get_by_role("link", name=re.compile(r"^RUN-\d+$"))
    expect(run_link).to_be_visible()
    assert_clean(page)

    run = work_the_run(world, tmp_path)
    assert run.reason == "pUC19 from NCBI"
    # Done, the dialog closes and the plasmid the run made is picked; blank fields take its
    # values, and what was typed is kept.
    expect(dialog).to_be_hidden()
    plasmid = made_by(run)
    expect(page.get_by_role("combobox", name=re.compile("^Plasmid"))).to_have_value(
        f"SYNPUC19CV ({plasmid.hrid})"
    )
    expect(page.get_by_role("textbox", name=re.compile("^Name"))).to_have_value("SYNPUC19CV")
    expect(page.get_by_role("textbox", name=re.compile("^Description"))).to_have_value(
        "Our pUC19 stock"
    )
    page.get_by_text(
        f"Picked {plasmid.hrid} ({run.hrid} imported it), and filled in Name from it. "
        "Check the form, then create the vector."
    ).wait_for()
    assert_clean(page)
    fits_a_phone(page)

    page.get_by_role("textbox", name=re.compile("^Name")).fill("pUC19 stock 7")
    page.get_by_role("button", name="Create vector").click()
    page.wait_for_url(re.compile(r"/entities/VEC-\d+/"))
    vector = re.search(r"/entities/(VEC-\d+)/", page.url)
    assert vector, page.url
    page.get_by_role("status").get_by_text(re.compile(rf"^Registered {vector[1]}")).wait_for()
    expect(page.get_by_role("heading", level=1)).to_contain_text("pUC19 stock 7")
    assert_clean(page)


def test_a_plasmid_is_imported_from_its_genbank_record_instead_of_typed_in(
    open_as: Any, world: World, tasks: Server, tmp_path: Path
) -> None:
    page: Page = open_as("admin", "/projects/kinase-atlas/entities/new/?type=acme/dna.Plasmid")
    page.get_by_role("heading", level=2, name="New plasmid").wait_for()
    page.get_by_role("radio", name="Import from a file").check()
    # Its fields go: the file fills them.
    expect(page.get_by_role("button", name="Create plasmid")).to_have_count(0)
    form = page.get_by_role("main")
    upload(form, "GenBank file", PUC19)
    assert_clean(page)
    fits_a_phone(page)
    page.get_by_role("button", name="Import file").click()
    page.get_by_role("status").filter(has_text="Queued").wait_for()

    run = work_the_run(world, tmp_path)
    plasmid = made_by(run)
    page.wait_for_url(re.compile(rf"/entities/{plasmid.hrid}/"))
    page.get_by_text(f"Imported {plasmid.hrid} with {run.hrid}.").wait_for()
    expect(page.get_by_role("heading", level=1)).to_contain_text("SYNPUC19CV")
    assert_clean(page)
