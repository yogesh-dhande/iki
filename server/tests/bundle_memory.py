"""What writing, checking and planning a project's bundle hold (ADR 0401), measured.

A project of tubes, each relabelled as it moves through the lab, is copied in bulk as the
performance seed copies its records. Its whole project is exported, the bundle checked as
``iki bundle verify`` checks it, and its import planned into another project: each in a
process of its own, forked from the test's, whose peak resident memory Linux resets as it
begins (proc(5), ``clear_refs``). So each step's rise is its own, from what the process
held as it began.

The tests' span exporter keeps every span a test makes, to read back; a deployment's sends
them on in batches of a bounded queue. So each step's process stops it first, and what it
holds is what a deployment's would.
"""

import datetime as dt
import hashlib
import json
import os
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import connection, connections, transaction
from django.utils import timezone
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from org_world import World, build_world
from psycopg import sql

from iki_server.bundles import export, imports
from iki_server.entities import services
from iki_server.entities.models import Entity, Folder, FolderPlacement, ProjectLink
from iki_server.org.models import (
    OrgRole,
    OrgRoleAssignment,
    Project,
    ProjectMembership,
    ProjectRole,
)
from iki_server.runs.models import ProjectTrigger, TriggerFiring
from iki_server.samples import performance
from iki_spec.bundles import offline, reading

TUBE = "acme/protein.Tube"
#: The test deployment's bundle signing key, which it trusts its own bundles by.
PUBLIC = "ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4"


def _status(name: str) -> int:
    """A line of /proc/self/status, in bytes."""
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(f"{name}:"):
            return int(line.split()[1]) * 1024
    raise KeyError(name)


def _peak_from_now() -> int:
    """Resets the process's peak resident memory to what it holds now, and gives that."""
    Path("/proc/self/clear_refs").write_text("5")
    return _status("VmRSS")


def _forked(step: Callable[[], dict[str, Any]], spans: InMemorySpanExporter) -> dict[str, Any]:
    """What ``step`` gives, run in a process of its own."""
    connections.close_all()
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - the child reports through the pipe
        os.close(read)
        spans.shutdown()
        code = 0
        try:
            made = step()
        except BaseException:
            made = {"error": traceback.format_exc()}
            code = 1
        with os.fdopen(write, "w") as out:
            json.dump(made, out, default=str)
        os._exit(code)
    os.close(write)
    with os.fdopen(read) as given:
        report: dict[str, Any] = json.load(given)
    os.waitpid(pid, 0)
    assert "error" not in report, report["error"]
    return report


def _timed(step: Callable[[], Any]) -> dict[str, Any]:
    start = _peak_from_now()
    began = time.perf_counter()
    result = step()
    return {
        "seconds": time.perf_counter() - began,
        "rise": _status("VmHWM") - start,
        "result": result,
    }


def fill(world: World, records: int, revisions: int) -> None:
    """``records`` tubes of ``revisions`` revisions each in the world's project."""
    admin = world.users["admin"]
    made = services.create(admin, TUBE, world.project, {"barcode": "RT-1"}).entity
    for number in range(2, revisions + 1):
        made = services.update(
            admin,
            Entity.objects.get(pk=made.pk),
            {"barcode": f"RT-1-{number}"},
            expected_revision=number - 1,
            reason="Relabelled after the move.",
        ).entity
    performance._record_copies(
        Entity.objects.get(pk=made.pk),
        performance.Cohort(5, "Retains", records),
        1,
        records,
        {"barcode": sql.SQL("'RT-' || n")},
    )


#: A scheduled trigger of the acme plugin.
NIGHTLY = "acme/protein.fetch_hemoglobin_nightly"


def filed(world: World) -> Folder:
    """Every record of the world's project placed in one folder: a freezer's contents, say."""
    project = world.project
    folder = Folder.objects.create(project=project, name="Freezer B214, shelf 2", position=0)
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL(
                "INSERT INTO {placements} (id, project_id, folder_id, membership_id) "
                "SELECT gen_random_uuid(), %(project)s, %(folder)s, id FROM {links} "
                "WHERE project_id = %(project)s"
            ).format(
                placements=sql.Identifier(FolderPlacement._meta.db_table),
                links=sql.Identifier(ProjectLink._meta.db_table),
            ),
            {"project": project.pk, "folder": folder.pk},
        )
    return folder


def fired(world: World, times: int) -> ProjectTrigger:
    """A schedule of the world's project that came round ``times`` times, a night apart, and
    was skipped each time, as one is while its source is down."""
    started = timezone.now() - dt.timedelta(days=times + 1)
    trigger = ProjectTrigger.objects.create(
        project=world.project,
        trigger=NIGHTLY,
        enabled=False,
        enabled_by=world.users["admin"],
        enabled_at=started,
        disabled_by=world.users["admin"],
        disabled_at=timezone.now(),
    )
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL(
                "INSERT INTO {firings} (id, trigger_id, event, scheduled_for, state, error, "
                "failures, created_at, fired_at) "
                "SELECT gen_random_uuid(), %(trigger)s, 'schedule', at, 'skipped', %(error)s, "
                "0, at, at + interval '2 minutes' "
                "FROM (SELECT %(started)s::timestamptz + n * interval '1 day' AS at "
                "FROM generate_series(1, %(times)s) AS n) AS nights"
            ).format(firings=sql.Identifier(TriggerFiring._meta.db_table)),
            {
                "trigger": trigger.pk,
                "error": json.dumps(
                    {"code": "source_unavailable", "message": "UniProt didn't answer in time."}
                ),
                "started": started,
                "times": times,
            },
        )
    return trigger


@dataclass(frozen=True)
class Step:
    name: str
    seconds: float
    #: How far its peak resident memory rose above what its process held as it began.
    rise: int
    statements: int = 0


def measure(records: int, revisions: int, out: Path, spans: InMemorySpanExporter) -> list[Step]:
    """Export, verify and plan the import of a project of ``records`` tubes of
    ``revisions`` revisions each: each step's time and rise. Its records are made and
    undone in the export's own transaction, so the plan's project hasn't any of them, as
    a project moving to another deployment finds it."""
    world = build_world(prefix=f"m{records}x{revisions}-")
    admin = world.users["admin"]
    OrgRoleAssignment.objects.create(user=admin, role=OrgRole.ORG_ADMIN)

    def exported() -> dict[str, Any]:
        with transaction.atomic():
            fill(world, records, revisions)
            # The children that grow without bound, a line each (ADR 0397): every tube in
            # one folder, and a schedule that fired twice for each.
            filed(world)
            fired(world, 2 * records)
            # A deployment's database knows how large its tables are. Told nothing of the
            # records just made, PostgreSQL would plan the export's queries for empty ones.
            with connection.cursor() as cursor:
                cursor.execute("ANALYZE")
            written = _timed(
                lambda: (
                    export.write(
                        world.project, None, out, by=admin, reason="Moving", selection="All"
                    ).counts
                )
            )
            transaction.set_rollback(True)
        return written

    wrote = _forked(exported, spans)
    assert wrote["result"]["revisions"] == records * revisions, wrote["result"]
    assert wrote["result"]["folder-placements"] == records, wrote["result"]
    assert wrote["result"]["trigger-firings"] == 2 * records, wrote["result"]

    def verified() -> dict[str, Any]:
        bundle = reading.read(out, settings.IKI_BUNDLE_TRUSTED_KEYS, limit=2**40)
        return _timed(lambda: len(offline.verify(bundle)))

    checked = _forked(verified, spans)
    there = Project.objects.create(team=world.team, name="Moved retains", created_by=admin)
    ProjectMembership.objects.create(
        project=there, user=admin, role=ProjectRole.ADMIN, added_by=admin
    )
    sha = hashlib.sha256()
    with out.open("rb") as archive:
        for chunk in iter(lambda: archive.read(1024 * 1024), b""):
            sha.update(chunk)
    made = imports.start(
        admin, there, name=out.name, size=out.stat().st_size, sha256=sha.hexdigest()
    )

    def planned() -> dict[str, Any]:
        bundle = reading.read(out, settings.IKI_BUNDLE_TRUSTED_KEYS, limit=2**40)

        def plan() -> dict[str, Any]:
            with transaction.atomic():
                found = imports._Planner(made, bundle).plan()
                transaction.set_rollback(True)
            return dict(found["counts"])

        statements = 0

        def count(execute: Any, *args: Any) -> Any:
            nonlocal statements
            statements += 1
            return execute(*args)

        # Keep only a count, even for a plan with a million revisions.
        with connection.execute_wrapper(count):
            result = _timed(plan)
        return {**result, "statements": statements}

    plan = _forked(planned, spans)
    assert plan["result"]["new"] == records, plan["result"]
    return [
        Step("export", wrote["seconds"], wrote["rise"]),
        Step("verify offline", checked["seconds"], checked["rise"]),
        Step("plan the import", plan["seconds"], plan["rise"], plan["statements"]),
    ]


def mib(n: float) -> str:
    return f"{n / 1024 / 1024:,.1f} MiB"
