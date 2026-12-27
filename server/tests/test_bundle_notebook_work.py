"""A notebook entry's result tables and the bench work done from its steps move with it
(ADR 0378), and what its document names in another project is listed as outside.

An IL-6 ELISA: the plate reader's 96 wells captured into the entry's result table, the
capture antibody drawn for the coating step by the scientist, and the 4PL fit launched from
the reading step by their bench assistant (an agent acting for them). The entry's text names
the cytokine core's standard-curve file and its plate-washer run, which stay in the core.
"""

import contextlib
import math
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from api_client import Api, seen
from django.db import transaction
from org_world import World
from scan_fixtures import clean_blob
from test_bundle_imports import (
    SOURCE,
    _UndoError,
    applied,
    bundle_of,
    made_at,
    protein,
    ran,
    upload,
    world,
)
from test_bundle_notebooks import lab
from test_notebook_entries import draft_path, make, response, save

from iki_server.amounts import services as amounts
from iki_server.audit import log as audit
from iki_server.bundles import export, reading
from iki_server.entities import hrids, notebook_steps, services
from iki_server.entities.models import (
    Entity,
    NotebookCapture,
    NotebookCaptureRow,
    NotebookStepWork,
)
from iki_server.files.models import File
from iki_server.org.models import Project, ProjectRole
from iki_server.runs import catalog
from iki_server.runs.models import HRID_SEQUENCE, ActionRun
from iki_spec.model import action_to_dict

pytestmark = pytest.mark.django_db
__all__ = ["lab", "world"]

SAMPLE = "acme/protein.Sample"
TITLE = "IL-6 ELISA, plate 7: THP-1 supernatants after LPS"
#: The bench assistant the scientist works through at the plate reader (ADR 0072).
ASSISTANT = audit.AgentInfo(client_id="bench-assistant", client_name="Bench assistant")
WELLS = [f"{row}{column}" for row in "ABCDEFGH" for column in range(1, 13)]
#: The kit's IL-6 standards, ng/mL, down columns 1 and 2 in duplicate.
STANDARDS = [0.3, 0.15, 0.075, 0.0375, 0.01875, 0.009375, 0.0047, 0.0]
#: LPS doses, ng/mL, across the supernatant wells in duplicate.
DOSES = [0, 1, 10, 100, 1000]


def a450(ng_ml: float) -> float:
    """The absorbance at 450 nm a well of this IL-6 concentration reads: the kit's 4PL."""
    bottom, top, mid, slope = 0.052, 2.61, 0.118, 1.12
    return bottom + (top - bottom) / (1 + (mid / ng_ml) ** slope) if ng_ml else bottom


def plate(step: str) -> dict[str, Any]:
    """The plate reader's export as a result table: a well a row, as Samples."""
    rows = []
    for index, well in enumerate(WELLS):
        column = index % 12 + 1
        if column <= 2:
            ng_ml = STANDARDS[index // 12]
            what = f"standard {ng_ml * 1000:g} pg/mL"
        else:
            dose = DOSES[(column - 3) // 2 % len(DOSES)]
            ng_ml = round(0.004 + 0.21 * math.log10(1 + dose) * (1 + 0.03 * (index // 12)), 4)
            what = f"THP-1 supernatant, LPS {dose} ng/mL, 6 h"
        rows.append(
            {
                "id": str(uuid.uuid4()),
                "cells": [f"IL-6 plate 7 {well}", ng_ml, f"A450 {a450(ng_ml):.3f}; {what}"],
            }
        )
    return {
        "type": SAMPLE,
        "step_id": step,
        "columns": [
            {"field": "label"},
            {"field": "concentration", "unit": "ng/mL"},
            {"field": "notes"},
        ],
        "rows": rows,
    }


def core(world: World) -> Project:
    """The cytokine core, where the scientist is an Editor and the exporter reads."""
    project = Project.objects.create(team=world.project.team, name="Cytokine Core")
    project.memberships.create(user=world.users["editor"], role=ProjectRole.EDITOR)
    project.memberships.create(user=world.users["admin"], role=ProjectRole.VIEWER)
    return project


def washer_run(world: World, project: Project) -> ActionRun:
    """The core's plate-washer run for plate 7."""
    run = ActionRun.objects.create(
        hrid="RUN-008812",
        action="acme/protein.compute_properties",
        plugin_version="1.0.0",
        plugin_sha="a" * 40,
        spec=action_to_dict(catalog.actions()["acme/protein.compute_properties"]),
        project=project,
        requested_by=world.users["editor"],
        via="web",
        reason="Wash plate 7, 4 x 300 uL PBS-T",
        tier="backend",
        environment="python",
        params={},
        seed=7,
        status="succeeded",
        timeout=600,
        max_attempts=1,
    )
    hrids.settle(HRID_SEQUENCE, 8812)
    return run


def stock(world: World, label: str, project: Project | None = None) -> Entity:
    made = services.create(
        world.users["editor"],
        SAMPLE,
        project or world.project,
        {"label": label},
        amount={"value": 500, "unit": "uL"},
        amount_reason="Received from the vendor",
    ).entity
    return Entity.objects.get(pk=made.pk)


def elisa_entry(world: World, *named: Any) -> tuple[dict[str, Any], str, str]:
    """The entry, its coating and reading steps, with a sentence naming ``named``: it, and
    its steps' block IDs."""
    spans: list[dict[str, Any]] = [{"text": "Standard curve and wash as the core ran them: "}]
    for thing in named:
        spans.extend([{"text": "@", "mention": str(thing.pk)}, {"text": " "}])
    entry = make(
        world,
        title=TITLE,
        body=[
            {
                "kind": "step",
                "instruction": "Coat with capture antibody, 1:500 in PBS, 4 C overnight.",
                "required": False,
            },
            {
                "kind": "step",
                "instruction": "Read absorbance at 450 nm, 570 nm reference.",
                "required": False,
            },
            {"kind": "prose", "prose": spans},
        ],
    )
    steps = [b["block_id"] for b in entry["values"]["body"] if b["kind"] == "step"]
    return entry, steps[0], steps[1]


def drew(world: World, entry: Entity, step: str, record: Entity, ul: int) -> None:
    """The scientist draws ``ul`` µL of ``record`` for the step, at the bench, in the web app."""
    editor = world.users["editor"]
    with audit.using(audit.Context(via="web")):
        notebook_steps.draw(
            editor,
            notebook_steps.Step(entry, uuid.UUID(step), uuid.uuid4()),
            record,
            lambda into: amounts.draw(
                editor,
                record,
                amounts.Given.of({"value": ul, "unit": "uL"}),
                reason="Capture antibody to coat plate 7",
                used_in=into,
                step=uuid.UUID(step),
            ),
        )


def launched(world: World, entry: Entity, step: str, run: ActionRun) -> None:
    """The bench assistant launches ``run`` from the step, for the scientist."""
    with audit.using(audit.Context(via="mcp", oauth_client="Bench assistant", agent=ASSISTANT)):
        notebook_steps.launch(
            world.users["editor"],
            notebook_steps.Step(entry, uuid.UUID(step), uuid.uuid4()),
            world.project.pk,
            lambda: run,
        )


def captured(world: World, entry: dict[str, Any], step: str) -> str:
    """The plate's 96 wells saved into the entry and submitted: the table's block ID."""
    api = Api(world.browser("editor"))
    url = draft_path(entry)
    draft = response(api.get(url + "/draft"))
    body = [*draft["body"], {"kind": "table", "table": plate(step)}]
    draft = response(save(api, url, draft, body))
    block = draft["body"][-1]["block_id"]
    submitted = response(
        api.post(
            f"{url}/result-tables/{block}/submit",
            {"idempotency_key": str(uuid.uuid4()), "edit": draft["edit"]},
            headers=seen(draft["revision"]),
        )
    )
    assert submitted["complete"], submitted
    return str(block)


def work_of(entry: Any) -> list[dict[str, Any]]:
    rows = NotebookStepWork.objects.filter(entity_id=entry).order_by("created_at", "pk")
    return [
        {
            **{k: v for k, v in row.items() if k not in ("agent_id", "imported")},
            "agent": (w.agent.client_id, w.agent.client_name) if w.agent is not None else None,
        }
        for w, row in zip(rows.select_related("agent"), rows.values(), strict=True)
    ]


def captures_of(entry: Any) -> list[dict[str, Any]]:
    return [
        {
            **capture,
            "rows": sorted(
                NotebookCaptureRow.objects.filter(capture_id=capture["id"]).values(
                    "row_id", "edit", "record_id", "revision", "entry_revision"
                ),
                key=lambda r: str(r["row_id"]),
            ),
        }
        for capture in NotebookCapture.objects.filter(entity_id=entry).values()
    ]


@pytest.mark.usefixtures("lab")
def test_an_elisa_entry_arrives_with_its_plate_capture_and_step_work(
    world: World, tmp_path: Path
) -> None:
    there: dict[str, Any] = {}

    def at_the_bench() -> list[Any]:
        cytokines = core(world)
        curve = File.objects.create(
            blob=clean_blob(sha256="c" * 64, size=2048, storage_uri="s3://iki/cccc"),
            name="IL-6_standard_curve_lot_B2231.csv",
            media_type="text/csv",
            project=cytokines,
        )
        washed = washer_run(world, cytokines)
        made, coat, read = elisa_entry(world, curve, washed)
        entry = Entity.objects.get(pk=made["id"])
        antibody = stock(world, "Anti-human IL-6 capture antibody, clone MQ2-13A5, lot 4471")
        drew(world, entry, coat, antibody, 24)
        fit = ran(
            world,
            protein(world, "VPPGEDSKDVAAPHRQPLTSSERIDKQIRYILDGISALRKETC", name="IL-6 fit"),
            protein(world, "VPPGEDSKDVAAPHRQPLTSSERIDKQIRYILDGISALRKETCNK", name="IL-6 std"),
            hrid="RUN-009101",
        )
        launched(world, entry, read, fit)
        block = captured(world, made, read)
        api = Api(world.browser("editor"))
        there.update(
            entry=entry.pk,
            curve=curve.pk,
            washed=(washed.pk, washed.hrid),
            fit=fit.pk,
            antibody=antibody.pk,
            block=block,
            work=work_of(entry.pk),
            captures=captures_of(entry.pk),
            shown=api.every(f"/notebook-entries/{entry.pk}/step-work"),
            table=response(api.get(f"/notebook-entries/{entry.pk}/result-tables/{block}")),
        )
        # Only the entry is picked: its results, stock and run go because its work names them.
        return [Entity.objects.get(pk=entry.pk)]

    path = bundle_of(world, tmp_path, at_the_bench, source=SOURCE)
    bundle = reading.read(path, {}, limit=1024**3)
    assert bundle.manifest["counts"]["captures"] == 1
    assert bundle.manifest["counts"]["steps"] == 2
    going = {line["id"] for line in bundle.records("entities.ndjson")}
    results = {str(row["record_id"]) for row in there["captures"][0]["rows"]}
    assert len(results) == 96
    assert results | {str(there["entry"]), str(there["antibody"])} <= going
    assert str(there["fit"]) in {line["id"] for line in bundle.lines("runs.ndjson")}
    outside = {line["id"]: line for line in bundle.lines("outside.ndjson")}
    assert outside[str(there["curve"])] == {
        "id": str(there["curve"]),
        "kind": "file",
        "hrid": None,
        "name": "IL-6_standard_curve_lot_B2231.csv",
        "type": None,
        "revision": None,
        "why": "another-project",
    }
    run_id, run_hrid = there["washed"]
    assert outside[str(run_id)]["kind"] == "run"
    assert (outside[str(run_id)]["hrid"], outside[str(run_id)]["why"]) == (
        run_hrid,
        "another-project",
    )

    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    plan = made["plan"]
    # The core's file and run aren't here: the plan lists them, and they don't stop it.
    assert plan["applicable"], plan["problems"]
    listed = {
        o["id"]: (o["kind"], o["name"] or o["hrid"], o["here"]) for o in plan["outside"]["first"]
    }
    assert listed[str(there["curve"])] == ("file", "IL-6_standard_curve_lot_B2231.csv", False)
    assert listed[str(run_id)] == ("run", run_hrid, False)
    assert plan["sections"]["captures"] == {
        "captures": 1,
        "add": 1,
        "here": 0,
        "left": 0,
        "diverged": 0,
        "rows": 96,
    }
    work = plan["sections"]["steps"]
    assert (work["work"], work["add"], work["kept_as_facts"]) == (2, 2, 0)
    assert plan["waiting"]["count"] == 0
    assert applied(api, made)["state"] == "applied"

    # The capture, row by row, with the records and revisions each made.
    assert captures_of(there["entry"]) == there["captures"]
    # The work, as it was done: whom by, through which agent and means, and when.
    assert work_of(there["entry"]) == there["work"]
    (by_hand, by_agent) = there["work"]
    assert (by_hand["kind"], by_hand["via"], by_hand["agent"]) == ("draw", "web", None)
    assert (by_agent["kind"], by_agent["via"]) == ("run", "mcp")
    assert by_agent["agent"] == ("bench-assistant", "Bench assistant")
    assert by_hand["user_id"] == by_agent["user_id"] == world.users["editor"].pk
    imported = NotebookStepWork.objects.filter(entity_id=there["entry"])
    assert {tuple(w.imported) for w in imported} == {("import",)}
    # Its readers see the same work and the same submitted table.
    editor = Api(world.browser("editor"))
    assert editor.every(f"/notebook-entries/{there['entry']}/step-work") == there["shown"]
    table = response(
        editor.get(f"/notebook-entries/{there['entry']}/result-tables/{there['block']}")
    )
    assert table["rows"] == there["table"]["rows"] and table["complete"]


@pytest.mark.usefixtures("lab")
def test_a_draw_from_another_projects_stock_waits_for_that_projects_bundle(
    world: World, tmp_path: Path
) -> None:
    """The entry is the lab's; the capture antibody is the reagent inventory's. Each
    project's bundle carries the draw, which is written once both are here."""
    there: dict[str, Any] = {}
    one, two = tmp_path / "elisa.tar.gz", tmp_path / "inventory.tar.gz"

    def at_the_bench() -> None:
        inventory = Project.objects.create(team=world.project.team, name="Reagent Inventory")
        inventory.memberships.create(user=world.users["editor"], role=ProjectRole.EDITOR)
        inventory.memberships.create(user=world.users["admin"], role=ProjectRole.ADMIN)
        made, coat, _ = elisa_entry(world)
        entry = Entity.objects.get(pk=made["id"])
        antibody = stock(world, "Anti-human IL-6 capture antibody, lot 4471", inventory)
        drew(world, entry, coat, antibody, 24)
        there.update(inventory=(str(inventory.pk), inventory.slug), entry=entry.pk)
        there["work"] = work_of(entry.pk)
        for out, project, picked in ((one, world.project, entry), (two, inventory, antibody)):
            export.write(
                project,
                [Entity.objects.get(pk=picked.pk)],
                out,
                by=world.users["admin"],
                reason="Moving the IL-6 work",
                selection="IL-6",
            )

    with (
        contextlib.suppress(_UndoError),
        transaction.atomic(),
        made_at(SOURCE),
    ):
        at_the_bench()
        raise _UndoError

    api = Api(world.browser("admin"))
    made = upload(api, world.project, one)
    work = made["plan"]["sections"]["steps"]
    assert made["plan"]["applicable"], made["plan"]["problems"]
    inventory_id, slug = there["inventory"]
    assert work["add"] == 0
    (waits,) = made["plan"]["waiting"]["first"]
    assert waits["member"] == "steps"
    assert waits["project"] == {"id": inventory_id, "slug": slug, "name": "Reagent Inventory"}
    assert applied(api, made)["state"] == "applied"
    assert not NotebookStepWork.objects.exists()

    # Later, the inventory moves here too, into a project of its own: the draw is written,
    # and what the entry's import left waiting is complete.
    reagents = Project.objects.create(team=world.project.team, name="Reagent Inventory")
    reagents.memberships.create(user=world.users["admin"], role=ProjectRole.ADMIN)
    made = upload(api, reagents, two)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    assert made["plan"]["sections"]["steps"]["add"] == 1
    assert made["plan"]["completes"]["count"] == 1
    assert applied(api, made)["state"] == "applied"
    assert work_of(there["entry"]) == there["work"]
    (draw,) = NotebookStepWork.objects.filter(entity_id=there["entry"])
    assert draw.movement is not None and draw.movement.change == Decimal(-24)

    # The same bundle again adds nothing.
    again = upload(api, reagents, two)
    assert again["plan"]["sections"]["steps"]["here"] == 1
    assert NotebookStepWork.objects.count() == 1


@pytest.mark.usefixtures("lab")
def test_a_run_that_hadnt_finished_is_kept_on_the_step_as_it_was(
    world: World, tmp_path: Path
) -> None:
    there: dict[str, Any] = {}

    def at_the_bench() -> list[Any]:
        made, _, read = elisa_entry(world)
        entry = Entity.objects.get(pk=made["id"])
        fit = ran(
            world,
            protein(world, "VPPGEDSKDVAAPHRQPLTSSERIDKQIRYILDGISALRKETC", name="IL-6 fit"),
            protein(world, "VPPGEDSKDVAAPHRQPLTSSERIDKQIRYILDGISALRKETCNK", name="IL-6 std"),
            hrid="RUN-009102",
        )
        ActionRun.objects.filter(pk=fit.pk).update(status="running", finished_at=None)
        fit.jobs.update(state="running", finished_at=None)
        launched(world, entry, read, ActionRun.objects.get(pk=fit.pk))
        there.update(entry=entry.pk, fit=(str(fit.pk), fit.hrid))
        return [entry]

    path = bundle_of(world, tmp_path, at_the_bench, source=SOURCE)
    (line,) = reading.read(path, {}, limit=1024**3).lines("steps.ndjson")
    assert line["run"]["carried"] is False
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["sections"]["steps"]["kept_as_facts"] == 1
    assert applied(api, made)["state"] == "applied"
    run_id, hrid = there["fit"]
    (work,) = Api(world.browser("editor")).every(f"/notebook-entries/{there['entry']}/step-work")
    assert work["run"] == {
        "id": run_id,
        "hrid": hrid,
        "action": "acme/protein.compute_properties",
        "status": "running",
        "at": SOURCE,
    }
    assert not ActionRun.objects.filter(pk=run_id).exists()
