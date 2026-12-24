"""Load test (ADR 0056): a run imports 10M entities from a creates file, and goes on from
where it was when it's interrupted halfway. ``make check-scale`` runs it;
``IKI_SCALE_RECORDS`` sets how many (10,000,000 by default)."""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest
import requests
from django.db import connection
from org_world import World
from test_api_entities import api_as
from test_bundle_notebooks import lab
from test_run_imports import IMPORT, stored
from test_run_results import output
from test_runs import launch, world
from test_workers import WorkerClient, keep_connection, worker

from iki_server.entities import notebooks
from iki_server.entities.models import Entity
from iki_server.runs import imports
from iki_server.runs.models import ActionRun, Job, JobState, RunEffect, RunImport

pytestmark = [pytest.mark.scale, pytest.mark.django_db(transaction=True)]

__all__ = ["keep_connection", "lab", "world"]  # the fixtures, used here too

RECORDS = int(os.environ.get("IKI_SCALE_RECORDS", "10000000"))
# Every file waits for a scan (ADR 0216), and one larger than the deployment scans is held.
# A deployment that imports millions of records raises its threshold to what its scanner
# takes: bundled clamd scans up to 2 GiB, and 10M of these lines are 1.7 GiB.
SCANS_UP_TO = 2**31 - 1
AMINO_ACIDS = "ACDEFGHIKLMNPQRSTVWY"
WRITE_TABLE = re.compile(r'^(?:INSERT INTO|UPDATE|CREATE TEMP TABLE|DELETE FROM) ([\w."]+)')


def log_progress(
    phase: str, staged: int, began: float, *, completed: int = 0, write_step: str = ""
) -> None:
    elapsed = time.monotonic() - began
    print(  # noqa: T201 - the load test's report
        f"import {phase}, {staged:,}/{RECORDS:,} lines staged "
        f"({staged / elapsed:,.0f} staged/s overall), "
        f"{completed:,} records committed, {elapsed:.0f}s elapsed{write_step}",
        flush=True,
    )


def sequence(n: int) -> str:
    """A protein sequence of its own for each n: M, then n in base 20."""
    letters = []
    while True:
        n, digit = divmod(n, 20)
        letters.append(AMINO_ACIDS[digit])
        if n == 0:
            break
    return "M" + "".join(reversed(letters)).rjust(8, "A")


def write(path: Path, file_id: str, count: int) -> None:
    with path.open("w", encoding="utf-8") as out:
        for n in range(count):
            seq = sequence(n)
            out.write(
                f'{{"type":"acme/protein.Protein","values":{{"name":"P{n}","sequence":"{seq}"}},'
                f'"origin":{{"source":"FASTA file","id":"P{n}","file":"{file_id}"}}}}\n'
            )


def upload(pod: WorkerClient, job: dict[str, Any], path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as given:
        for block in iter(lambda: given.read(8 * 1024 * 1024), b""):
            sha.update(block)
    size = path.stat().st_size
    started = pod.report(
        job,
        "uploads",
        name="creates.ndjson",
        media_type="application/x-ndjson",
        size=size,
        sha256=sha.hexdigest(),
    )
    assert started.status_code == 201, started.content
    made: dict[str, Any] = started.json()
    with path.open("rb") as given:
        for part in made["parts"]:
            requests.put(part["url"], data=given.read(part["size"]), timeout=600).raise_for_status()
    for _ in range(600):
        made = pod.report(job, f"uploads/{made['id']}/complete").json()
        if made["state"] == "ready":
            break
        from test_files import run_tasks

        run_tasks()
    assert made["state"] == "ready", made
    return str(made["file"])


def test_a_run_imports_10m_entities_and_goes_on_after_an_interruption(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, s3: Any, settings: Any
) -> None:
    settings.IKI_FILES_SCAN_MAX_BYTES = SCANS_UP_TO
    file_id = stored(world)
    run = launch(api_as(world, "editor"), world.project, {}, IMPORT, params={"file": file_id})
    assert run.status_code == 201, run.content
    pod = worker(world)
    job = pod.lease().json()
    path = tmp_path / "creates.ndjson"
    began = time.monotonic()
    write(path, file_id, RECORDS)
    assert path.stat().st_size <= SCANS_UP_TO, "more lines than bundled clamd scans in one file"
    creates = upload(pod, job, path)
    path.unlink()
    print(  # noqa: T201 - the load test's report
        f"\nwrote and uploaded {RECORDS:,} lines in {time.monotonic() - began:.0f}s", flush=True
    )

    answer = pod.report(job, "complete", output=output(creates_file=creates)).json()
    assert answer["run_status"] == "running", answer
    imported = RunImport.objects.get(run_id=run.json()["id"])

    # Checking stops halfway, as when its runner's pod is evicted…
    real = imports._check_chunk
    write_import = imports._write
    half = RECORDS // 2
    progress = ("checking", 0)
    stopped = Event()
    began = time.monotonic()
    completed = 0
    write_step = ""
    last_write = ""

    def heartbeat() -> None:
        while not stopped.wait(60):
            log_progress(*progress, began, completed=completed, write_step=write_step)

    def check(found: RunImport, *args: Any) -> None:
        nonlocal progress
        if progress[0] == "checking" and found.staged >= half:
            raise RuntimeError("The pod was evicted.")
        real(found, *args)
        progress = (progress[0], found.staged)

    def trace_write(execute: Any, query: str, params: Any, many: bool, context: Any) -> Any:
        nonlocal last_write, write_step
        matched = WRITE_TABLE.match(str(query))
        if matched is None:
            return execute(query, params, many, context)
        table = matched.group(1).strip('"')
        write_step = f", writing {table}{last_write}"
        start = time.monotonic()
        result = execute(query, params, many, context)
        seconds = time.monotonic() - start
        count = context["cursor"].rowcount
        if count > 0:
            last_write = f", last wrote {count:,} rows to {table} ({count / seconds:,.0f} rows/s)"
        write_step = last_write
        return result

    def finish(found: RunImport, *args: Any) -> None:
        nonlocal progress
        progress = ("writing (one transaction)", found.staged)
        log_progress(*progress, began)
        write_began = time.monotonic()
        with connection.execute_wrapper(trace_write):
            write_import(found, *args)
        print(f"import write took {time.monotonic() - write_began:.0f}s", flush=True)  # noqa: T201

    monkeypatch.setattr(imports, "STEP_FOR", 10**9)
    monkeypatch.setattr(imports, "_check_chunk", check)
    monkeypatch.setattr(imports, "_write", finish)
    monitor = Thread(target=heartbeat)
    monitor.start()
    try:
        with pytest.raises(RuntimeError, match=r"The pod was evicted\."):
            imports._advance(imported.pk)
        imported.refresh_from_db()
        assert half <= imported.staged < half + imports.CHUNK_LINES

        # The next step resumes from the committed checkpoint, then writes it all at once.
        progress = ("resuming checks", imported.staged)
        log_progress(*progress, began)
        assert imports._advance(imported.pk) is True
        imported.refresh_from_db()
        completed = imported.created
        write_step = ""
        progress = ("verifying saved records", imported.staged)
        log_progress(*progress, began, completed=completed)
        assert (imported.created, imported.reused) == (RECORDS, 0)
        assert Job.objects.get(pk=imported.job_id).state == JobState.SUCCEEDED
        records = Entity.objects.filter(type="acme/protein.Protein", owner_project__isnull=False)
        assert records.count() == RECORDS
        progress = ("verifying run effects", imported.staged)
        assert RunEffect.objects.filter(run_id=imported.run_id).count() == RECORDS
        progress = ("verifying the first HRID", imported.staged)
        assert records.order_by("hrid").values_list("hrid", flat=True).first() == "PRT-000001"
        log_progress("finished", imported.staged, began, completed=completed)
        if RECORDS >= 500_000:  # each protein has a registry entry
            progress = ("checking verification memory", imported.staged)
            database = {
                k: connection.settings_dict[k] for k in ("HOST", "PORT", "NAME", "USER", "PASSWORD")
            }
            subprocess.run(  # noqa: S603 - same test settings and private database
                [sys.executable, str(Path(__file__).with_name("verify_memory.py"))],
                check=True,
                env={
                    **os.environ,
                    "CHECK_DATABASE": json.dumps(database),
                    "DJANGO_SETTINGS_MODULE": "iki_test_settings",
                },
                timeout=14400,
            )
    finally:
        stopped.set()
        monitor.join()


def _notebook_file(path: Path, size: int) -> int:
    """A full upload of entries with many short blocks per line."""
    from test_notebook_entries import prose, section

    count = 0
    with path.open("wb") as out:
        while True:
            title = f"Purification batch {count + 1}"
            body = [
                section(title),
                *(
                    prose(
                        f"Fraction {n} was collected on ice in sodium phosphate buffer. "
                        "We measured absorbance in triplicate before combining the fractions."
                    )
                    for n in range(1, 9)
                ),
            ]
            create = {
                "type": notebooks.ENTRY,
                "values": {"title": title, "body": body},
                "origin": {"source": "Lab workbook", "id": str(count + 1)},
            }
            line = json.dumps(create).encode()
            remaining = size - out.tell()
            if len(line) + 1 > remaining:
                out.seek(-1, os.SEEK_END)
                out.write(b" " * remaining + b"\n")
                return count
            out.write(line + b"\n")
            count += 1


def test_checking_a_full_upload_fits_the_task_container(
    lab: World, tmp_path: Path, settings: Any, s3: Any
) -> None:
    from capped_tasks import capped_tasks
    from test_run_imports import importing
    from test_run_results import done

    # The import action can also create notebook entries on this deployment.
    size = settings.IKI_FILES_SCAN_MAX_BYTES = 100 * 1024**2
    path = tmp_path / "entries.ndjson"
    count = _notebook_file(path, size)
    assert path.stat().st_size == size
    response = importing(lab, stored(lab))
    assert response.status_code == 201, response.content
    run = ActionRun.objects.get(pk=response.json()["id"])
    run.spec.setdefault("creates", []).append(
        {"type": notebooks.ENTRY, "cardinality": "many", "derived_from": []}
    )
    run.save(update_fields=["spec"])
    pod = worker(lab)
    job = pod.lease().json()
    creates = upload(pod, job, path)
    assert done(pod, job, output(creates_file=creates))["run_status"] == "running"
    with capped_tasks(tmp_path) as runner:
        container = runner.get_wrapped_container()
        deadline = time.monotonic() + 1800
        while Job.objects.get(run=run).state == JobState.COMMITTING:
            container.reload()
            state = container.attrs["State"]
            assert state["Running"], (state["OOMKilled"], state["ExitCode"])
            assert time.monotonic() < deadline, "The capped import did not finish"
            time.sleep(1)
        assert Job.objects.get(run=run).state == JobState.SUCCEEDED
        assert RunImport.objects.get(run=run).created == count
        assert RunEffect.objects.filter(run=run).count() == count
