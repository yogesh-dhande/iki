"""A copy of the audit log stream reconciles with a bundle or the database, by event ID
(ADR 0423)."""

import argparse
import datetime as dt
import io
import json
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from itertools import permutations
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from django.core.management import CommandError, call_command

from iki_cli import bundle as cli
from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.org.models import Project, ProjectMembership, ProjectRole, Team
from iki_spec.bundles import reading, reconcile

pytestmark = pytest.mark.django_db

TEST_KEY = "ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4"
LONG_AGO = "2000-01-01T00:00:00+00:00"


def logged(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    """The stream's lines so far, as a JSON log copy keeps them, with when each was
    logged."""
    return [
        json.loads(
            json.dumps(
                {
                    **record.msg,  # type: ignore[dict-item]
                    "timestamp": dt.datetime.fromtimestamp(record.created, dt.UTC).isoformat(),
                },
                default=str,
            )
        )
        for record in caplog.records
        if record.name == "iki.audit" and "audit_id" in record.msg
    ]


def kept(path: Path, lines: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def test_a_line_digests_its_event_as_the_database_and_a_bundle_hold_it(
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    ada = User.objects.create_user(email="ada@example.org", name="Ada")
    project = Project.objects.create(team=Team.objects.create(name="Assays"), name="ELISA")
    with django_capture_on_commit_callbacks(execute=True):
        event = audit.record(
            "project.updated",
            actor=ada,
            project=project,
            target=project,
            data={"od450": 0.1, "wells": 96, "note": "plate 3 – re-read"},
        )
    [line] = logged(caplog)
    row = AuditEvent.objects.get(pk=event.pk)
    assert line["occurred_at"] == row.occurred_at.isoformat()
    assert line["event_sha256"] == reconcile.digest(reconcile.document(row.pk, row))
    # Worked out again from the line alone.
    assert reconcile.digest(reconcile.from_log(line)) == line["event_sha256"]
    assert reconcile.from_log(line) == reconcile.document(row.pk, row)


def test_every_copy_of_a_repeated_id_has_to_match_in_any_order(
    caplog: pytest.LogCaptureFixture, django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        event = audit.record("project.updated", actor=None, data={"wells": 96})
    [line] = logged(caplog)
    events = [reconcile.document(event.pk, event)]
    scope = reconcile.Scope(dt.datetime.now(dt.UTC), everything=True)
    with closing(reconcile.compare([line, line], events, scope)) as same:
        assert same.reconciled and same.matched == 1
    partial = {**line, "data": {}}
    for third in (line, {**line, "event_sha256": "0" * 64}):
        for copies in permutations([line, partial, third]):
            with closing(reconcile.compare(copies, events, scope)) as found:
                assert found.matched == 0
                assert found.counts["changed"] == 1


def test_a_copy_reconciles_with_the_database(
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: Callable[..., Any],
    tmp_path: Path,
) -> None:
    project = Project.objects.create(team=Team.objects.create(name="Assays"), name="ELISA")
    with django_capture_on_commit_callbacks(execute=True):
        for n in range(3):
            audit.record("encryption.rotated", data={"secrets": n})
        audit.record("project.updated", project=project, target=project, data={})
    lines = logged(caplog)
    out = io.StringIO()
    call_command("reconcile_audit", str(kept(tmp_path / "copy.ndjson", lines)), stdout=out)
    assert "4 events match the database." in out.getvalue()
    assert "The copy and it reconcile." in out.getvalue()

    # An event the copy lacks, one it has differently, and one the database lacks, logged
    # before it was read.
    changed = {**lines[1], "data": {"secrets": 7}}
    gone = {**lines[2], "audit_id": str(uuid4()), "timestamp": LONG_AGO}
    copy = kept(tmp_path / "tampered.ndjson", [lines[0], changed, gone, lines[3]])
    out = io.StringIO()
    with pytest.raises(CommandError, match="1 changed, 1 missing, 1 not in copy"):
        call_command("reconcile_audit", str(copy), "--json", stdout=out)
    found = json.loads(out.getvalue())
    assert [c["id"] for c in found["changed"]] == [lines[1]["audit_id"]]
    assert found["changed"][0]["detail"] == "its line isn't what its event_sha256 says"
    assert [m["id"] for m in found["missing"]] == [gone["audit_id"]]
    assert [m["id"] for m in found["not_in_copy"]] == [lines[2]["audit_id"]]

    # One project's events alone; an event logged after the database was read isn't missing.
    later = {**lines[3], "audit_id": str(uuid4())}
    out = io.StringIO()
    call_command(
        "reconcile_audit",
        str(kept(tmp_path / "project.ndjson", [lines[3], later])),
        "--project",
        str(project.pk),
        stdout=out,
    )
    assert "1 event matches the database; 1 logged after it was read." in out.getvalue()


@pytest.fixture
def lab() -> dict[str, Any]:
    team = Team.objects.create(name="Structural biology")
    kinases = Project.objects.create(team=team, name="Kinases")
    alice = User.objects.create_user(email="alice@example.org", name="Alice")
    ProjectMembership.objects.create(project=kinases, user=alice, role=ProjectRole.ADMIN)
    return {"kinases": kinases, "alice": alice}


def reconciled(bundle: Path, copy: Path, *trust: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    args = argparse.Namespace(bundle=bundle, copy=copy, trust=list(trust), json=False)
    code = cli.run_reconcile(args, out, err)
    return code, out.getvalue() + err.getvalue()


def test_a_copy_reconciles_with_a_bundle(
    lab: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: Callable[..., Any],
    tmp_path: Path,
) -> None:
    alice, kinases = lab["alice"], lab["kinases"]
    abl1 = services.create(
        alice, "acme/protein.Protein", kinases, {"sequence": "MKT", "name": "ABL1"}
    ).entity
    src = services.create(
        alice, "acme/protein.Protein", kinases, {"sequence": "MAG", "name": "SRC"}
    ).entity
    assert isinstance(abl1, Entity)
    with django_capture_on_commit_callbacks(execute=True):
        audit.record("project.updated", actor=alice, project=kinases, target=kinases)
        for record in (abl1, src):
            audit.record(
                "entity.assigned", actor=alice, project=kinases, target=record, data={"to": []}
            )
    lines = logged(caplog)
    whole = tmp_path / "whole.tar.gz"
    export.write(kinases, None, whole, by=alice, reason="Archive", selection="The whole project")
    manifest = reading.read(whole, {}, limit=1024**3).manifest
    carried = manifest["audit"]["events"]
    assert manifest["audit"]["scope"] == "project"
    assert carried == manifest["counts"]["audit"] == len(lines) == 3
    # What committed before the bundle read the database, by the database's clock.
    through = dt.datetime.fromisoformat(manifest["audit"]["through"])
    assert through <= dt.datetime.fromisoformat(lines[0]["occurred_at"])

    copy = kept(tmp_path / "copy.ndjson", lines)
    code, said = reconciled(whole, copy, f"test={TEST_KEY}")
    assert code == 0, said
    assert f"{carried} events match the bundle." in said
    # Only a key given with --trust makes it check out.
    assert reconciled(whole, copy)[0] == 1

    # An event of the project the copy logged before the bundle read the database, which it
    # hasn't, and one it has that the copy hasn't.
    gone = {**lines[0], "audit_id": str(uuid4()), "timestamp": LONG_AGO}
    code, said = reconciled(
        whole, kept(tmp_path / "short.ndjson", [gone, *lines[1:]]), f"test={TEST_KEY}"
    )
    assert code == 1
    assert f"FAIL {gone['audit_id']} is in the copy but not in the bundle" in said
    assert f"FAIL {lines[0]['audit_id']} is in the bundle but not in the copy" in said

    # A selection carries the events about what goes: another record's aren't missing.
    picked = tmp_path / "picked.tar.gz"
    export.write(kinases, [abl1], picked, by=alice, reason="For QC", selection=abl1.hrid)
    selected = reading.read(picked, {}, limit=1024**3)
    assert selected.manifest["audit"]["scope"] == "selection"
    assert not [e for e in selected.lines("audit.ndjson") if e["target"]["id"] == str(src.pk)]
    assert [line for line in lines if line.get("target_id") == str(src.pk)]
    # Every line logged before it read the database: SRC's would be missing if it were
    # in scope.
    older = [{**line, "timestamp": LONG_AGO} for line in lines]
    code, said = reconciled(picked, kept(tmp_path / "all.ndjson", older), f"test={TEST_KEY}")
    assert code == 0, said
    assert f"{selected.manifest['audit']['events']} event" in said


def test_the_comparison_runs_without_django(tmp_path: Path) -> None:
    """``iki bundle reconcile`` runs anywhere ``iki`` does: without Django or the server."""
    found = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys; import iki_spec.bundles.reconcile, iki_cli.bundle; "
            "print(sorted(m for m in sys.modules if m.split('.')[0] in ('django', 'iki_server')))",
        ],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    )
    assert found.stdout.strip() == "[]"


def test_the_offline_reader_reads_each_member_reconciling_needs() -> None:
    """``iki bundle reconcile`` reads a bundle's audit events, and the lines they're about,
    as the server's members declare them, without the server."""
    from iki_server.bundles import members

    needed = {*reconcile.ABOUT, *reconcile.ABOUT_SELECTION, "audit.ndjson"}
    assert needed <= {*reading._LINES, *reading.OFFLINE}
    assert {path: members.line_of(path) for path in reading.OFFLINE} == reading.OFFLINE
