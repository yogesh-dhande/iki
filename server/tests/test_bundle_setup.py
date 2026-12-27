"""A whole project's own setup moves in its bundle (ADR 0378): the searches its people saved,
the dashboard its page opens with, the calculations its Admin turned off, its triggers with
what they fired, and its spreadsheet imports with their saved mappings.

At Lab A, the cloning bench saved "Plasmids awaiting sequencing", made "Cloning bench" the
project's dashboard, turned off weighing while the balance was out for calibration, weighed
each new protein by trigger, and imported a 24-primer order sheet with its mapping. Nothing
the import writes fires a trigger, and a trigger that can't run here arrives paused, saying
why.
"""

import contextlib
import datetime as dt
import random
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from api_client import Api
from django.db import transaction
from django.utils import timezone
from org_world import World
from test_bundle_history import plasmid
from test_bundle_imports import SOURCE, applied, made_at, run_tasks, same_people, upload, world
from test_oauth import bearer, signed_in_token
from test_spreadsheet_imports import change, previewed, seen, settle, started
from workbook_files import xlsx

from iki_server.accounts import service_accounts
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export, reading
from iki_server.bundles.models import BundleImport, ImportedEvent
from iki_server.entities import dashboards, hrids, search
from iki_server.entities import services as entity_services
from iki_server.entities.models import AppDraft, Entity, ProjectDashboard
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.runs import calculations, catalog, triggers
from iki_server.runs.models import (
    HRID_SEQUENCE,
    ActionRun,
    FiringState,
    Job,
    ProjectCalculation,
    ProjectTrigger,
    RunInput,
    RunOutput,
    TriggerFiring,
)
from iki_server.searches.models import SavedSearch
from iki_server.spreadsheets.models import SavedMapping, SpreadsheetImport
from iki_spec.model import Keeps, action_to_dict

pytestmark = [pytest.mark.django_db, pytest.mark.wasm]


@pytest.fixture(autouse=True)
def _same_people(world: World) -> None:
    same_people(world)


__all__ = ["world"]

COMPUTE = "acme/protein.compute_properties"
WEIGH_NEW = "acme/protein.weigh_new_proteins"
NIGHTLY = "acme/protein.fetch_hemoglobin_nightly"
#: A trigger of a plugin Lab A runs and this deployment hasn't installed.
SANGER = "acme/sanger.check_new_reads"
PRIMER = "acme/dna.DNASequence"
AWAITING = "Plasmids awaiting sequencing"
CALIBRATION = (
    "The B214 balance is out for calibration until 15 January: weights are entered by hand."
)
KINASES = {
    "ABL1 kinase": "GPSGVSPNYDKWEMERTDITMKHKLGGGQYGEVYEGVWKKYSLTVAVKTLKEDTMEVEEFLKEAAVMKEIKH",
    "EGFR kinase": "GSGEAPNQALLRILKETEFKKIKVLGSGAFGTVYKGLWIPEGEKVKIPVAIKELREATSPKANKEILDEAYV",
    "SRC SH2 domain": "AEEWYFGKITRRESERLLLNAENPRGTFLVRESETTKGAYCLSVSDFDNAKGLNVKHYKIRKLDSGGFYITS",
}


class _UndoError(Exception):
    pass


@pytest.fixture(autouse=True)
def weighing(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    """Computing a protein's properties keeps its weight (a calculation, ADR 0310), at both
    deployments; and the nightly fetch reaches UniProt through the proxy."""
    actions = catalog.actions

    def kept() -> dict[str, Any]:
        found = dict(actions())
        found[COMPUTE] = replace(found[COMPUTE], keeps=Keeps(input="protein", reads=("sequence",)))
        return found

    monkeypatch.setattr(catalog, "actions", kept)
    settings.IKI_EGRESS_PROXY_URL = "http://egress-proxy:3128"


def at_lab_a(world: World, tmp_path: Path, make: Callable[[], dict[str, Any]]) -> tuple[Path, Any]:
    """The whole project's bundle, made at Lab A after ``make``, which is then undone, as if
    it was all done there; with what ``make`` gave."""
    path = tmp_path / f"project-{len(list(tmp_path.iterdir()))}.tar.gz"
    made: dict[str, Any] = {}
    with (
        contextlib.suppress(_UndoError),
        transaction.atomic(),
        made_at(SOURCE),
    ):
        made.update(make())
        export.write(
            world.project,
            None,
            path,
            by=world.users["admin"],
            reason="Moving the cloning bench to the institute's Iki",
            selection="The whole project",
        )
        raise _UndoError
    return path, made


def primers() -> list[list[Any]]:
    """The order sheet: 24 sequencing and cloning primers, a forward and a reverse for each
    target."""
    rng = random.Random(24)  # noqa: S311 - made-up test data, not secrets
    targets = [
        "EGFP",
        "mCherry",
        "AmpR",
        "KanR",
        "lacZ-alpha",
        "pUC-ori",
        "CMV",
        "T7",
        "SV40",
        "bGH",
        "His6-TEV",
        "attB1",
    ]
    rows: list[list[Any]] = [["Name", "Sequence (5'-3')"]]
    for target in targets:
        for strand in ("F", "R"):
            bases = "".join(rng.choice("ACGT") for _ in range(22))
            rows.append([f"oCB-{len(rows):03d} {target}-{strand}", bases])
    return rows


def primer_order(world: World) -> dict[str, Any]:
    """The 24 primers, imported from the order sheet as DNA sequences, mapped as "IDT order
    sheet" for next time."""
    imported = started(world, xlsx(("Primers", primers())), PRIMER, "primer-order-2026-11.xlsx")
    mapped = change(
        world,
        imported,
        {"columns": [{"index": 0, "field": "name"}, {"index": 1, "field": "bases"}]},
    ).json()
    saved = Api(world.browser("editor")).post(
        f"/spreadsheet-imports/{imported['id']}/mappings",
        {"name": "IDT order sheet"},
        headers=seen(mapped),
    )
    assert saved.status_code == 201, saved.content
    fresh = Api(world.browser("editor")).get(f"/spreadsheet-imports/{imported['id']}").json()
    preview = previewed(world, fresh)
    # The editor starts on the web, then confirms through an app.
    _, tokens = signed_in_token(world)
    path = f"/spreadsheet-imports/{imported['id']}"
    asked = bearer(
        tokens["access_token"],
        "POST",
        path + "/commit",
        {"reason": "Primers for the pKD46 rebuild"},
        seen(preview),
    )
    assert asked.status_code == 202, asked.content
    settle()
    done: dict[str, Any] = Api(world.browser("editor")).get(path).json()
    assert done["state"] == "imported", done
    return done


def weighed(world: World, protein: Entity, firing: TriggerFiring, number: int) -> ActionRun:
    """The run the trigger launched for ``protein``, as a worker leaves it: it weighed the
    protein, and changed nothing."""
    now = timezone.now()
    run = ActionRun.objects.create(
        hrid=f"RUN-{number:06d}",
        action=COMPUTE,
        plugin_version="1.0.0",
        plugin_sha="a" * 40,
        spec=action_to_dict(catalog.actions()["acme/protein.compute_properties"]),
        project=world.project,
        requested_by=world.users["admin"],
        via="trigger",
        reason=f"Trigger “Weigh new proteins”: {protein.hrid} was created.",
        tier="backend",
        environment="python",
        params={},
        seed=7,
        status="succeeded",
        started_at=now,
        finished_at=now,
        timeout=600,
        max_attempts=1,
    )
    hrids.settle(HRID_SEQUENCE, number)
    job = Job.objects.create(
        run=run,
        attempt=1,
        state="succeeded",
        project=world.project,
        tier="backend",
        environment="acme/protein.python",
        started_at=now,
        finished_at=now,
    )
    RunOutput.objects.create(run=run, job=job, document={"creates": []})
    RunInput.objects.create(run=run, name="protein", position=0, entity_id=protein.pk, revision=1)
    TriggerFiring.objects.filter(pk=firing.pk).update(
        state=FiringState.LAUNCHED, run=run, fired_at=now
    )
    return run


def cloning_bench(world: World) -> dict[str, Any]:
    """Lab A's project, as its people set it up."""
    admin, editor = world.users["admin"], world.users["editor"]
    project = world.project
    # The primers first: their import's run writes records, which fire nothing.
    imported = primer_order(world)
    search = Api(world.browser("editor")).post(
        "/saved-searches",
        {
            "project": str(project.pk),
            "name": AWAITING,
            "query": {
                "type": "acme/dna.Plasmid",
                "q": "awaiting sequencing",
                "sort": {"field": "name", "descending": False},
            },
            "shared": True,
        },
    )
    assert search.status_code == 201, search.content
    bench = entity_services.create(
        editor,
        "iki/core.App",
        project,
        {
            "name": "Cloning bench",
            "spec": {
                "version": 1,
                "panels": [
                    {
                        "id": "plasmids",
                        "title": "Plasmids",
                        "component": "iki.entities",
                        "props": {
                            "type": "acme/dna.Plasmid",
                            "sort": "name",
                            "columns": [{"field": "name"}],
                        },
                    }
                ],
            },
        },
    ).entity
    dashboards.choose(project, str(Entity.objects.get(pk=bench.pk).hrid), by=admin)
    # An agent's draft of another app, for the editor to look at today: it stays.
    AppDraft.objects.create(
        project=project,
        created_by=editor,
        name="Primer stock levels",
        spec={"version": 1, "panels": []},
        expires_at=timezone.now() + dt.timedelta(hours=20),
    )
    calculations.disable(admin, project, COMPUTE, reason=CALIBRATION, expected=None)
    triggers.enable(admin, project, WEIGH_NEW)
    made = [
        Entity.objects.get(
            pk=entity_services.create(
                editor, "acme/protein.Protein", project, {"name": name, "sequence": sequence}
            ).entity.pk
        )
        for name, sequence in KINASES.items()
    ]
    fired = {f.entity_id: f for f in TriggerFiring.objects.filter(trigger__project=project)}
    # Two weighed; the SRC domain's firing hasn't launched its run yet.
    runs = [weighed(world, p, fired[p.pk], 9101 + i) for i, p in enumerate(made[:2])]
    return {
        "search": search.json()["id"],
        "bench": bench.pk,
        "import": imported,
        "proteins": [p.pk for p in made],
        "runs": [r.pk for r in runs],
        "firings": [str(fired[p.pk].pk) for p in made],
    }


def test_a_whole_projects_setup_arrives_as_its_people_left_it(world: World, tmp_path: Path) -> None:
    path, source = at_lab_a(world, tmp_path, lambda: cloning_bench(world))
    bundle = reading.read(path, {}, limit=1024**3)
    counts = bundle.manifest["counts"]
    assert {k: counts[k] for k in ("searches", "dashboard", "calculations", "triggers")} == {
        "searches": 1,
        "dashboard": 1,
        "calculations": 1,
        "triggers": 1,
    }
    assert (counts["mappings"], counts["spreadsheets"]) == (1, 1)
    # Nothing of these is left behind, but the draft, which is the editor's preview here.
    assert not set(bundle.manifest["not_carried"]) & {
        "iki_searches.SavedSearch",
        "iki_runs.ProjectTrigger",
        "iki_runs.TriggerFiring",
        "iki_spreadsheets.SpreadsheetImport",
    }
    (trigger,) = bundle.lines("triggers.ndjson")
    # The SRC domain's firing is still at work at Lab A: it stays there.
    fired = list(bundle.lines("trigger-firings.ndjson"))
    assert [(f["trigger"], f["ordinal"], f["id"]) for f in fired] == [
        (trigger["id"], 1, source["firings"][0]),
        (trigger["id"], 2, source["firings"][1]),
    ]
    assert counts["trigger-firings"] == 2
    # Their runs come, though they changed nothing.
    carried = {r["id"] for r in bundle.lines("runs.ndjson")}
    assert {str(r) for r in source["runs"]} <= carried
    assert source["import"]["run"]["id"] in carried
    (workbook,) = bundle.lines("spreadsheets.ndjson")
    assert workbook["via"] == "api" and workbook["client"]
    assert workbook["agent"] is None  # started on the web
    (confirmation,) = [
        e for e in bundle.lines("audit.ndjson") if e["action"] == "spreadsheet.confirmed"
    ]
    assert confirmation["agent"] and confirmation["target"]["id"] == workbook["id"]

    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    plan = made["plan"]
    assert plan["applicable"], plan["problems"]
    sections = plan["sections"]
    assert sections["searches"] == {
        "searches": 1,
        "add": 1,
        "renamed": 0,
        "here": 0,
        "kept": 0,
        "unresolved": [],
    }
    assert sections["dashboard"] == {"dashboards": 1, "set": 1, "here": 0, "kept": 0, "left": 0}
    assert sections["calculations"] == {
        "settings": 1,
        "add": 1,
        "here": 0,
        "kept": 0,
        "not_installed": [],
    }
    assert sections["triggers"] == {"triggers": 1, "add": 1, "here": 0, "kept": 0, "paused": []}
    assert sections["trigger-firings"] == {"firings": 2, "here": 0}
    assert sections["mappings"]["add"] == 1
    assert sections["spreadsheets"] == {
        "imports": 1,
        "add": 1,
        "here": 0,
        "left": 0,
        "why_left": [],
    }

    runs_before = ActionRun.objects.count()
    assert applied(api, made)["state"] == "applied"
    editor, admin = world.users["editor"], world.users["admin"]
    project = world.project

    saved = SavedSearch.objects.get(pk=source["search"])
    assert (saved.project, saved.name, saved.created_by, saved.shared) == (
        project,
        AWAITING,
        editor,
        True,
    )
    assert saved.query["q"] == "awaiting sequencing"
    dashboard = ProjectDashboard.objects.get(project=project)
    assert (dashboard.app_id, dashboard.set_by) == (source["bench"], admin)
    setting = ProjectCalculation.objects.get(project=project, action=COMPUTE)
    assert (setting.enabled, setting.reason, setting.changed_by) == (False, CALIBRATION, admin)
    row = ProjectTrigger.objects.get(project=project, trigger=WEIGH_NEW)
    assert (row.enabled, row.enabled_by, row.disabled_reason) == (True, admin, "")
    firings = list(TriggerFiring.objects.filter(trigger=row).order_by("pk"))
    assert [(str(f.pk), f.state, f.entity_id) for f in firings] == [
        (source["firings"][0], "launched", source["proteins"][0]),
        (source["firings"][1], "launched", source["proteins"][1]),
    ]
    assert [f.run_id for f in firings] == source["runs"]
    mapping = SavedMapping.objects.get(project=project)
    assert (mapping.name, mapping.type, mapping.created_by) == ("IDT order sheet", PRIMER, editor)
    sheet = SpreadsheetImport.objects.get(project=project)
    assert str(sheet.pk) == source["import"]["id"]
    assert (sheet.state, sheet.requested_by, sheet.reason) == (
        "committed",
        editor,
        "Primers for the pKD46 rebuild",
    )
    assert str(sheet.file_id) == source["import"]["file"]["id"]
    assert str(sheet.run_id) == source["import"]["run"]["id"]
    # The source's confirmation is evidence. It cannot authorize work here.
    assert sheet.confirmation_id is None and sheet.agent_id is None
    evidence = ImportedEvent.objects.get(event_id=confirmation["id"])
    assert sheet.run and sheet.run.agent and sheet.run.agent == evidence.agent
    assert sheet.run.requested_by == evidence.actor == editor
    assert (sheet.run.via, sheet.run.client) == (workbook["via"], workbook["client"])
    assert sheet.applied_mapping is not None and sheet.rows_cleared
    assert Entity.objects.filter(type=PRIMER, owner_project=project).count() == 24
    # The draft was the editor's preview at Lab A, and stayed there.
    assert not AppDraft.objects.exists()

    # Nothing fired: not as the import made the proteins and primers, not since.
    assert TriggerFiring.objects.filter(trigger=row).count() == 2
    run_tasks()
    triggers.recover()
    triggers.tick(timezone.now() + dt.timedelta(minutes=5))
    assert TriggerFiring.objects.filter(trigger=row).count() == 2
    assert not TriggerFiring.objects.filter(state=FiringState.PENDING).exists()
    imported_runs = len(carried)
    assert ActionRun.objects.count() == runs_before + imported_runs

    # Importing it again adds nothing: each row is here already.
    again = upload(api, world.project, path)["plan"]["sections"]
    assert (again["searches"]["here"], again["searches"]["add"]) == (1, 0)
    assert again["dashboard"]["here"] == 1
    assert again["calculations"]["here"] == 1
    assert again["triggers"]["here"] == 1
    assert again["trigger-firings"] == {"firings": 0, "here": 2}
    assert again["mappings"]["here"] == 1
    assert again["spreadsheets"]["here"] == 1


def test_a_trigger_that_cant_run_here_arrives_paused_saying_why(
    world: World, tmp_path: Path
) -> None:
    admin = world.users["admin"]
    project = world.project

    def automated() -> dict[str, Any]:
        plasmid(world)  # a project's bundle holds at least a record
        # Lab A runs a Sanger QC plugin this deployment hasn't, and a nightly UniProt sync as
        # a service account that has no account here.
        sanger = ProjectTrigger.objects.create(
            project=project, trigger=SANGER, enabled_by=admin, enabled_at=timezone.now()
        )
        account = service_accounts.create("UniProt nightly sync", "", by=world.users["org_admin"])
        ProjectMembership.objects.create(project=project, user=account, role=ProjectRole.EDITOR)
        nightly = triggers.enable(admin, project, NIGHTLY, run_as=account)
        return {"sanger": sanger.pk, "nightly": nightly.pk}

    path, source = at_lab_a(world, tmp_path, automated)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    plan = made["plan"]
    # Paused, not refused: the rest of the project comes.
    assert plan["applicable"], plan["problems"]
    paused = {p["trigger"]: p["why"] for p in plan["sections"]["triggers"]["paused"]}
    assert paused == {
        SANGER: f"It was on in {SOURCE}, and {SANGER} isn't installed here: deploy a release of "
        "acme/sanger that declares it, then an Admin can turn it on.",
        NIGHTLY: f"It was on in {SOURCE}, running as UniProt nightly sync, who has no account "
        "here yet: once they have, an Admin who can run it turns it on.",
    }
    assert applied(api, made)["state"] == "applied"
    rows = {r.trigger: r for r in ProjectTrigger.objects.filter(project=project)}
    for name, why in paused.items():
        row = rows[name]
        # Off as Iki turns one off: by nobody, saying why; who turned it on there is kept.
        assert (row.enabled, row.disabled_by, row.disabled_reason) == (False, None, why)
        assert row.enabled_by == admin
        assert row.next_run_at is None
        event = AuditEvent.objects.get(action="trigger.disabled", target_id=str(row.pk))
        assert (event.actor, event.data["reason"]) == (admin, why)
    assert {str(r.pk) for r in rows.values()} == {str(source["sanger"]), str(source["nightly"])}
    # Paused, it runs on no schedule.
    assert triggers.tick(timezone.now() + dt.timedelta(days=2)) == 0


def test_the_plan_lists_each_invalid_field_in_a_saved_search(world: World, tmp_path: Path) -> None:
    editor = world.users["editor"]
    here = SavedSearch.objects.create(
        project=world.project, name="Lab A", query={"q": "primers"}, created_by=editor
    )

    def saved() -> dict[str, Any]:
        plasmid(world)
        # Even a search the destination already has by ID needs valid text.
        SavedSearch.objects.filter(pk=here.pk).update(query={"q": False})
        SavedSearch.objects.create(
            project=world.project,
            name="Lab B",
            query={"q": "é" * 201, "then": [{"field": "hrid"}] * 4},
            created_by=editor,
        )
        return {}

    path, _ = at_lab_a(world, tmp_path, saved)
    made = upload(Api(world.browser("admin")), world.project, path)
    assert made["state"] == "planned", made
    assert not made["plan"]["applicable"]
    problems = made["plan"]["problems"]
    assert len(problems) == 3
    for name, field in (("Lab A", "q"), ("Lab B", "q"), ("Lab B", "then")):
        assert any(f"“{field}” in the saved search “{name}”" in reason for reason in problems)


def test_a_saved_search_can_omit_text_or_use_all_200_characters(
    world: World, tmp_path: Path
) -> None:
    queries = {
        "Absent": {},
        "Null": {"q": None},
        "Empty": {"q": ""},
        "Full": {"q": "é" * 200},
        "Sorted": {
            "sort": "created_at",
            "descending": True,
            "then": [{"field": "hrid", "descending": False}],
        },
    }

    def saved() -> dict[str, Any]:
        plasmid(world)
        for name, query in queries.items():
            SavedSearch.objects.create(
                project=world.project, name=name, query=query, created_by=world.users["editor"]
            )
        return {}

    path, _ = at_lab_a(world, tmp_path, saved)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    assert applied(api, made)["state"] == "applied"
    assert (
        dict(SavedSearch.objects.filter(project=world.project).values_list("name", "query"))
        == queries
    )


def test_a_search_arrives_saying_what_it_cant_find_and_beside_one_of_its_name(
    world: World, tmp_path: Path
) -> None:
    editor = world.users["editor"]
    project = world.project

    def saved() -> dict[str, Any]:
        plasmid(world)  # a project's bundle holds at least a record
        # The editor's searches at Lab A: one of reads from its Sanger plugin.
        SavedSearch.objects.create(
            project=project,
            name="Sanger reads to review",
            query={
                "type": "acme/sanger.Read",
                "where": {"field": "quality", "op": "lt", "value": 30},
            },
            created_by=editor,
        )
        SavedSearch.objects.create(
            project=project,
            name=AWAITING,
            query={"type": "acme/dna.Plasmid", "q": "awaiting sequencing"},
            created_by=editor,
        )
        return {}

    path, _ = at_lab_a(world, tmp_path, saved)
    # Here, the editor keeps a search of that name already, of the bench's own plasmids.
    SavedSearch.objects.create(
        project=project,
        name=AWAITING,
        query={"type": "acme/dna.Plasmid", "q": "pending Sanger"},
        created_by=editor,
    )
    api = Api(world.browser("admin"))
    with patch.object(search, "matching", wraps=search.matching) as lookup:
        made = upload(api, world.project, path)
        lookup.assert_not_called()
    section = made["plan"]["sections"]["searches"]
    assert (section["add"], section["renamed"]) == (1, 1)
    assert section["unresolved"] == [
        {
            "search": "Sanger reads to review",
            "problems": ["There’s no entity type acme/sanger.Read."],
        }
    ]
    assert applied(api, made)["state"] == "applied"
    names = sorted(
        SavedSearch.objects.filter(project=project, created_by=editor).values_list(
            "name", flat=True
        )
    )
    assert names == [AWAITING, f"{AWAITING} (imported)", "Sanger reads to review"]
    plan = BundleImport.objects.get(pk=made["id"]).plan
    labels = {d["label"]: d["action"] for d in plan["members"]["searches"].values()}
    assert labels[f"the saved search “{AWAITING}”"] == "renamed"
