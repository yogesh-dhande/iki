"""The installed workflow through scheduling, storage, the draw ledger and signatures."""

import datetime as dt
import importlib
import json
import runpy
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
import yaml
from api_client import Api, problem
from browser import Response
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.utils import timezone
from first_party_dependencies import PLUGINS, ROOT, build_order
from iki_test_plugins import run_output
from org_world import build_world
from scan_fixtures import clean_blob
from service_reviews import serve
from test_plugin_migrations import database, django, iki, migrate, sync
from test_signatures import begin, ready, second_factor_provider, signed

from iki_server.accounts.models import User
from iki_server.amounts import services as amounts
from iki_server.amounts.models import Amount, DrawPurpose, Movement
from iki_server.entities import requests, services, states
from iki_server.entities.models import Entity
from iki_server.entities.values import Invalid
from iki_server.files.models import File
from iki_server.org.models import LabRoleGrant
from iki_server.org.services import Refused
from iki_server.reviews import pins
from iki_server.runs import catalog, queue, results
from iki_server.runs import services as runs
from iki_server.runs.models import ActionRun, Job, RunEffect
from iki_server.signatures.models import Signature
from iki_server.signatures.services import verify
from iki_server.storage import services as storage
from iki_spec.compute import Binding

__all__ = ["database"]

PLUGIN = PLUGINS / "stability"
PREFIX = "iki/stability."
LAB = "iki/lab_roles."
SPEC = "iki/qc."
#: A mAb drug substance's shelf-life specification (ICH Q6B): its criteria, methods and
#: revisions as a QC lab's are, illustrative, as are the lots and results below.
SHELF_LIFE = PLUGINS / "qc" / "tests" / "data" / "mab07-drug-substance-shelf-life.json"
#: A lab's own type of potency result, including iki/qc's TestResult with nothing computed:
#: whoever records it, its outcome agrees with its limits (ADR 0319).
POTENCY = {
    "plugin.yaml": """\
apiVersion: iki/v1
kind: Plugin
name: acme/potency
version: 0.1.0
title: Potency results
description: Potency results a lab records itself.
license: Apache-2.0
iki: ">=0.1"
dependencies:
  iki/qc: { groups: { TestResult: 2 } }
""",
    "types/potency_result.yaml": """\
apiVersion: iki/v1
kind: EntityType
name: PotencyResult
schema_version: 1
hrid: { prefix: ACP }
includes: [iki/qc.TestResult]
fields:
  sample: { type: string, max_length: 100 }
""",
}


@pytest.fixture
def schedule_input() -> dict[str, Any]:
    fixture = next(yaml.safe_load_all((PLUGIN / "tests" / "stability.yaml").read_text()))
    study = fixture["inputs"]["study"][0]
    study.update(id="study", revision=1)
    study["values"]["lot"] = "lot"
    study["values"]["assignments"][0]["tube"] = "tube"
    study["included"]["lot"][0].update(id="lot", roles={"material": "of"})
    study["included"]["assignments.tube"] = [{"id": "tube", "values": {"contents": "lot"}}]
    return {"inputs": {"study": [study]}}


@pytest.mark.parametrize(
    ("type_name", "material_field"),
    [
        ("iki/lots.GenericLot", "of"),
        ("iki/reagents.StockLot", "item"),
        ("acme/lab.MyProteinLot", "protein"),
    ],
)
def test_schedule_checks_the_material_declared_by_the_lot(
    schedule_input: dict[str, Any], type_name: str, material_field: str
) -> None:
    schedule = runpy.run_path(str(PLUGIN / "scripts" / "stability.py"))["schedule"]
    study = schedule_input["inputs"]["study"][0]
    lot = study["included"]["lot"][0]
    lot.update(type=type_name, roles={"material": material_field}, values={material_field: "other"})
    with pytest.raises(ValueError, match="material"):
        schedule(schedule_input)
    lot["values"][material_field] = study["values"]["material"]
    assert len(schedule(schedule_input)["creates"]) == 1
    del lot["roles"]
    with pytest.raises(ValueError, match="material"):
        schedule(schedule_input)


def test_schedule_uses_the_physical_isolate_as_the_material(schedule_input: dict[str, Any]) -> None:
    schedule = runpy.run_path(str(PLUGIN / "scripts" / "stability.py"))["schedule"]
    study = schedule_input["inputs"]["study"][0]
    lot = study["included"]["lot"][0]
    lot.update(
        type="iki/strains.StrainIsolate", roles={"material": "id"}, values={"strain": "design"}
    )
    for material in ("design", "other-isolate"):
        study["values"]["material"] = material
        with pytest.raises(ValueError, match="material does not match"):
            schedule(schedule_input)
    study["values"]["material"] = lot["id"]
    [pull] = schedule(schedule_input)["creates"]
    assert pull["values"]["lot"] == lot["id"]


def test_a_tube_can_supply_repeated_pulls_only_under_one_storage_condition(
    schedule_input: dict[str, Any],
) -> None:
    schedule = runpy.run_path(str(PLUGIN / "scripts" / "stability.py"))["schedule"]
    study = schedule_input["inputs"]["study"][0]
    values = study["values"]
    values["time_points"].append({**values["time_points"][0], "code": "M2", "interval": 2})
    values["assignments"].append({**values["assignments"][0], "time_point": "M2"})
    assert len(schedule(schedule_input)["creates"]) == 2
    values["conditions"].append(
        {**values["conditions"][0], "code": "accelerated", "temperature": 40}
    )
    values["assignments"].extend([{**a, "condition": "accelerated"} for a in values["assignments"]])
    with pytest.raises(ValueError, match="condition"):
        schedule(schedule_input)
    for row in values["assignments"]:
        if row["condition"] == "accelerated":
            row["tube"] = "second"
    study["included"]["assignments.tube"].append({"id": "second", "values": {"contents": "lot"}})
    assert len(schedule(schedule_input)["creates"]) == 4


#: USP-NF General Notices 7.20's own examples: the limit, the result as measured, the
#: result rounded to the limit's places, and whether it conforms.
USP_7_20 = [
    ("98.0", None, 97.96, "98.0", "pass"),
    ("98.0", None, 97.92, "97.9", "oos"),
    (None, "101.5", 101.55, "101.6", "oos"),
    (None, "0.02", 0.025, "0.03", "oos"),
    (None, "3", 2.5, "3", "pass"),
    # The mAb's purity at its limit, and below it.
    ("95.0", None, 94.96, "95.0", "pass"),
    ("95.0", None, 94.62, "94.6", "oos"),
]


@pytest.mark.parametrize(("lower", "upper", "measured", "reported", "outcome"), USP_7_20)
def test_a_measurement_is_rounded_as_a_release_test_is(
    lower: str | None, upper: str | None, measured: float, reported: str, outcome: str
) -> None:
    """Stability keeps its own copy of release testing's reportable value: the two agree."""
    stability = runpy.run_path(str(PLUGIN / "scripts" / "stability.py"))
    release = runpy.run_path(str(PLUGINS / "qc_release" / "scripts" / "qc_release.py"))
    criterion = {"test": "Purity (SEC)", "lower": lower, "upper": upper}
    value = stability["number"](measured)
    assert stability["reportable"](value, criterion) == release["reportable"](value, criterion)
    typed = {"kind": "numeric", "value": measured}
    assert stability["evaluated"](criterion, typed) == (outcome == "oos")
    assert (typed["reported"], typed["outcome"]) == (reported, outcome)


def test_a_research_study_without_a_specification_records_values_alone() -> None:
    measure = runpy.run_path(str(PLUGIN / "scripts" / "stability.py"))["measure"]
    study = {
        "review_procedure": "iki/core.result_review@1",
        "review_flow": "research",
        "scheduled": True,
        "tests": [{"test": "Purity (SEC)", "method": "SEC-HPLC, ATM-0031 rev 4", "unit": "%"}],
    }
    pull = {
        "id": "pull",
        "revision": 2,
        "values": {
            "status": "pulled",
            "study_revision": 1,
            "pulled_on": "2026-05-04",
            "study": "study",
            **dict.fromkeys(("condition", "condition_label", "time_point"), "LT"),
            "elapsed_days": 89,
            "replicate": 1,
            "tests": ["Purity (SEC)"],
        },
        "included": {"study": [{"id": "study", "values": study}]},
    }
    run = {
        "run": {},
        "inputs": {"pull": [pull]},
        "params": {"test": "Purity (SEC)", "value": 98.62},
    }
    [created] = measure(run)["creates"]
    assert created["values"]["value"] == 98.62
    assert not {"lower", "upper", "rounding", "reported", "outcome"} & created["values"].keys()
    # A Regulated QC study is always tested against its specification.
    study["review_flow"] = "regulated_qc"
    with pytest.raises(ValueError, match="tested against its shelf-life specification"):
        measure(run)


def test_study_draw_and_both_review_paths(tmp_path: Path, database: str) -> None:
    build = tmp_path / "build"
    potency = tmp_path / "potency"
    for name, text in POTENCY.items():
        (potency / name).parent.mkdir(parents=True, exist_ok=True)
        (potency / name).write_text(text)
    qc = [arg for d in build_order(PLUGINS / "qc") for arg in ("--with", d)]
    made = iki("plugin", "makemigrations", potency, *qc, "--no-input", cwd=ROOT)
    assert made.returncode == 0, made.stdout + made.stderr
    built = iki(
        "plugin",
        "build",
        *build_order(PLUGIN, PLUGINS / "small_molecule", PLUGINS / "protein"),
        potency,
        "--output",
        build,
        cwd=ROOT,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(build, database)
    sync(build, database)
    exercise = django(
        build,
        database,
        "-c",
        "import django; django.setup(); from test_stability import exercise_stability; "
        "exercise_stability()",
    )
    assert exercise.returncode == 0, exercise.stdout + exercise.stderr


def exercise_stability() -> None:
    sys.path.insert(0, str(PLUGIN / "scripts"))
    sys.path.insert(0, str(PLUGINS / "qc" / "scripts"))
    workflow = importlib.import_module("stability")
    specifications = importlib.import_module("qc")
    world = build_world("stability-")
    ready(world, second_factor_provider())
    editor = world.users["editor"]
    for who, grants in {
        "editor": (LAB + "coordinator", LAB + "analyst", LAB + "reviewer", "iki/lots.qa"),
        "runner": (LAB + "reviewer", LAB + "analyst"),
        "admin": (LAB + "qa", "iki/lots.qa"),
    }.items():
        membership = world.project.memberships.get(user=world.users[who])
        for grant in grants:
            LabRoleGrant.objects.create(membership=membership, role=grant)

    def make(type_name: str, **values: Any) -> Entity:
        return Entity.objects.get(
            pk=services.create(editor, type_name, world.project, values).entity.pk
        )

    # The material's public identity is aspirin, PubChem CID 2244. The lot, tests,
    # method, amounts, assay observations and comment below are synthetic fixtures.
    compound = make(
        "iki/small_molecule.Compound",
        name="Aspirin",
        smiles="CC(=O)OC1=CC=CC=C1C(=O)O",
        inchikey="BSYNRYMUTXBXSQ-UHFFFAOYSA-N",
    )
    lot = make("iki/lots.GenericLot", lot_number="Synthetic lot", of=str(compound.pk), unit="mg")
    container = make("iki/inventory.Box", name="Stability box", rows=1, columns=3)
    tube = make("iki/inventory.Tube", barcode="STUDY-001", contents=str(lot.pk))
    wrong_tube = make("iki/inventory.Tube", barcode="STUDY-002", contents=str(lot.pk))
    for item in [tube, wrong_tube]:
        amounts.adjust(
            editor,
            item,
            amounts.Given.of({"value": 100, "unit": "uL"}),
            reason="Fixture",
            expected_revision=None,
        )

    for tool in (PREFIX + "stability-tools", SPEC + "qc-tools"):
        catalog.compute().bindings[tool] = Binding(
            environment=tool, templates=(("backend-small", 0),)
        )

    def start(
        name: str,
        input_name: str,
        entity: Entity,
        *,
        more: dict[str, list[Any]] | None = None,
        **params: Any,
    ) -> tuple[ActionRun, dict[str, Any]]:
        action = catalog.action((SPEC if name == "publish_version" else PREFIX) + name)
        assert action is not None
        chosen = {input_name: [entity.pk], **(more or {})}
        run = runs.launch(editor, action, world.project, chosen, params, reuse_results=False)
        job = Job.objects.get(run=run)
        job.lease_token, job.lease_expires_at = uuid4(), timezone.now() + queue.LEASE_TTL
        return run, queue.payload(job, run)

    def commit(run: ActionRun, output: dict[str, Any]) -> None:
        with transaction.atomic():
            locked = ActionRun.objects.select_for_update().get(pk=run.pk)
            try:
                results.commit(locked, run_output(output))
            except results.InvalidOutput as invalid:
                raise AssertionError(invalid.errors) from invalid

    today = dt.datetime.now(dt.UTC).date()

    # Aspirin's shelf-life assay: USP's 99.5-100.5% on the dried basis, by its acid-base
    # titration. The specification's number, method code and dates are illustrative.
    assay = {"test": "Assay", "method": "Acid-base titration, ATM-0102 rev 1", "unit": "%"}
    aspirin = make(
        SPEC + "SpecificationSchedule",
        material=str(compound.pk),
        context="Shelf life",
        serves="shelf_life",
    )
    aspirin_spec = make(
        SPEC + "SpecificationVersion",
        schedule=str(aspirin.pk),
        version="SPEC-API-0044 rev 1",
        effective_from="2025-06-02",
        source="SPEC-API-0044 rev 1, aspirin drug substance shelf-life specification",
        criteria=[assay | {"kind": "numeric", "lower": "99.5", "upper": "100.5"}],
    )
    signed(world, "admin", str(aspirin_spec.pk), "approved", field="approval")
    run, doc = start("publish_version", "schedule", aspirin, more={"version": [aspirin_spec.pk]})
    commit(run, specifications.publish_version(doc))
    against = {"specification": [aspirin.pk]}

    # ICH Q1A(R2) §2.1.7.1 gives 25 °C ± 2 °C and 60% RH ± 5% RH general-case long term.
    # https://database.ich.org/sites/default/files/Q1A%28R2%29%20Step4.pdf
    def study_on(revision: str, start_date: dt.date, *, specified: bool = True) -> Entity:
        study = make(
            PREFIX + "Study",
            name="Illustrative lot study",
            material=str(compound.pk),
            lot=str(lot.pk),
            protocol="Stability protocol",
            protocol_revision=revision,
            starts_on=start_date.isoformat(),
            owner=str(editor.pk),
            conditions=[
                {
                    "code": "long_term",
                    "label": "Long term",
                    "temperature": 25,
                    "temperature_tolerance": 2,
                    "humidity": 60,
                    "humidity_tolerance": 5,
                }
            ],
            time_points=[
                {"code": "T0", "interval": 0, "unit": "month", "days_before": 0, "days_after": 0}
            ],
            assignments=[
                {
                    "condition": "long_term",
                    "time_point": "T0",
                    "replicate": 1,
                    "tube": str(tube.pk),
                    "amount": 12,
                    "amount_unit": "uL",
                }
            ],
            tests=[assay],
        )
        chosen = against if specified else None
        run, doc = start("schedule_pulls", "study", study, more=chosen)
        pending, old = start("schedule_pulls", "study", study, more=chosen)
        commit(run, workflow.schedule(doc))
        with pytest.raises(results.Rejected, match="revision"):
            commit(pending, workflow.schedule(old))
        study.refresh_from_db()
        return study

    def pull_for(study: Entity) -> Entity:
        candidates = list(Entity.objects.filter(type=PREFIX + "Pull"))
        values = services.current_values_of(candidates)
        [pull] = [
            candidate for candidate in candidates if values[candidate.pk]["study"] == study.pk
        ]
        return pull

    def draw(
        into: Entity,
        *,
        source: Entity | None = None,
        user: User | None = None,
        volume: int = 12,
        purpose: DrawPurpose = DrawPurpose.QA_SAMPLING,
        confirm: str = "STUDY-001",
    ) -> Movement:
        return amounts.draw(
            user or editor,
            source or tube,
            amounts.Given.of({"value": volume, "unit": "uL"}),
            purpose=purpose,
            used_in=into,
            confirm=confirm,
        )

    def set_status(pull: Entity, state: str, reason: str = "") -> None:
        pull.refresh_from_db()
        states.set_state(
            editor, pull, "status", state, expected_revision=pull.revision, reason=reason
        )

    def observation(pull: Entity, *, refused: tuple[str, str] | None = None) -> Entity:
        prior = set(Entity.objects.filter(type=PREFIX + "Measurement").values_list("pk", flat=True))
        report = File.objects.create(
            name="Synthetic report.csv",
            media_type="text/csv",
            project=world.project,
            blob=clean_blob(
                sha256="e" * 64,
                size=22,
                storage_uri="s3://test/stability-report",
            ),
        )
        run, doc = start("record_measurement", "pull", pull, test="Assay", value=99.84)
        commit(run, workflow.measure(doc))
        found = Entity.objects.filter(type=PREFIX + "Measurement").exclude(pk__in=prior).get()
        if refused is not None:  # Who would sign it first, and into what.
            who, state = refused
            with pytest.raises(Refused, match="attaching its report"):
                begin(world, who, str(found.pk), state, field="review")
        services.update(editor, found, {"report": str(report.pk)}, expected_revision=found.revision)
        return found

    # A study is reviewed under its project's choice, pinned as it's created (ADR 0305).
    with pytest.raises(pins.ProcedureNotChosen):
        study_on("01", today)
    serve(world.users["admin"], world.project, "research", PREFIX + "Study")
    research_study = study_on("01", today, specified=False)
    pull = pull_for(research_study)
    with pytest.raises(states.GuardRefused, match="scan-confirmed draw"):
        set_status(pull, "pulled")
    with pytest.raises(states.GuardRefused, match="last date"):
        set_status(pull, "missed", "Window still open")
    with pytest.raises(amounts.Wrong, match="storage position"):
        draw(pull)
    storage.move(
        editor,
        [storage.Wanted(tube, container, "A1"), storage.Wanted(wrong_tube, container, "A2")],
        reason="Place synthetic study tubes",
    )
    with pytest.raises(amounts.Wrong, match="assigned"):
        draw(pull, source=wrong_tube, confirm="STUDY-002")
    with pytest.raises(amounts.Wrong, match="planned amount"):
        draw(pull, volume=13)
    with pytest.raises(amounts.Wrong, match="Scan"):
        draw(pull, confirm="")
    with pytest.raises(PermissionDenied):
        draw(pull, user=world.users["admin"])
    with pytest.raises(amounts.Wrong, match="quarantined"):
        draw(pull, purpose=DrawPurpose.ROUTINE)

    between = Barrier(2, timeout=10)

    def compete(_: int) -> Movement | None:
        try:
            between.wait()
            return draw(pull)
        except amounts.Wrong as refusal:
            assert "already recorded" in str(refusal)
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        won = [result for result in pool.map(compete, range(2)) if result is not None]
    assert len(won) == 1
    movement = won[0]
    assert (movement.used_in_id, movement.source_id, movement.confirmed) == (
        pull.pk,
        lot.pk,
        "STUDY-001",
    )
    assert movement.change == -12 and Amount.objects.get(entity=tube).value == 88
    # A pull awaits one draw of its assigned tube, as a pending sample does (ADR 0318): a
    # service's result on the pull covers a request for that tube, and not another's.
    assert requests.covers({tube.pk}, pull.pk)
    assert not requests.covers({wrong_tube.pk}, pull.pk)
    with pytest.raises(states.GuardRefused, match="match the project calendar date"):
        set_status(pull, "pulled")
    pull.refresh_from_db()
    services.update(editor, pull, {"pulled_on": today.isoformat()}, expected_revision=pull.revision)
    set_status(pull, "pulled")
    with pytest.raises(amounts.Wrong, match="not awaiting a draw"):
        draw(pull)

    # The project changes its choice. Older studies' measurements still use their pinned flow.
    serve(world.users["admin"], world.project, "regulated_qc", PREFIX + "Study")
    research = observation(pull, refused=("runner", "signed_off"))
    with pytest.raises(Refused, match="no state"):
        begin(world, "editor", str(research.pk), "submitted", field="review")
    sign = signed(world, "runner", str(research.pk), "signed_off", field="review").signature
    assert sign is not None and all(check.ok for check in verify(sign))

    previous_day = today - dt.timedelta(days=1)
    qc = pull_for(study_on("02", previous_day))
    draw(qc)
    services.update(editor, qc, {"pulled_on": today.isoformat()}, expected_revision=qc.revision)
    with pytest.raises(states.GuardRefused, match="recorded draw as a pull"):
        set_status(qc, "missed", "Try to erase late pull")
    with pytest.raises(states.GuardRefused, match="Explain the deviation"):
        set_status(qc, "pulled")
    services.update(
        editor, qc, {"window_note": "Illustrative deviation"}, expected_revision=qc.revision
    )
    set_status(qc, "pulled")

    result = observation(qc, refused=("editor", "submitted"))
    with pytest.raises(Refused, match="no state"):
        begin(world, "runner", str(result.pk), "signed_off", field="review")
    signed(world, "editor", str(result.pk), "submitted", field="review")
    with pytest.raises(Refused, match="someone other than"):
        begin(world, "editor", str(result.pk), "reviewed", field="review")
    signed(world, "runner", str(result.pk), "reviewed", field="review")
    signed(world, "admin", str(result.pk), "released", field="review")
    assert Signature.objects.filter(entity=result).count() == 3

    missed = pull_for(study_on("03", previous_day))
    world.project.time_zone = "Asia/Tokyo"
    world.project.save(update_fields=["time_zone"])
    # The pull can be marked missed at midnight in Tokyo, while it is still
    # the last date of the window in UTC.
    midnight = dt.datetime.combine(previous_day, dt.time(15), tzinfo=dt.UTC)
    with (
        patch("iki_server.org.calendar.now", return_value=midnight - dt.timedelta(seconds=1)),
        pytest.raises(states.GuardRefused, match="last date"),
    ):
        set_status(missed, "missed", "Window still open")
    with patch("iki_server.org.calendar.now", return_value=midnight):
        set_status(missed, "missed", "Illustrative missing sample")
    evidence = missed.revisions.get(state_to="missed").date_rules
    assert [
        {"rule": PREFIX + "Pull.past_window", "time_zone": "Asia/Tokyo", "today": today.isoformat()}
    ] == evidence
    world.project.time_zone = "UTC"
    world.project.save(update_fields=["time_zone"])
    with pytest.raises(amounts.Wrong, match="not awaiting a draw"):
        draw(missed)

    # A reduced design (ADR 0243): accelerated at the start and after a week, long term
    # only at the start, its accelerated pulls planned by mass from a 2 mg/mL tube, so
    # 50 ug is 25 uL. The ICH Q1A(R2) condition is public; the rest is synthetic.
    solution = make(
        "iki/inventory.Tube", barcode="STUDY-003", contents=str(lot.pk), concentration=2
    )
    amounts.adjust(
        editor,
        solution,
        amounts.Given.of({"value": 100, "unit": "uL"}),
        reason="Fixture",
        expected_revision=None,
    )
    storage.move(editor, [storage.Wanted(solution, container, "A3")], reason="Place it")
    accelerated = {"code": "accelerated", "label": "Accelerated", "temperature": 40}
    point = {"days_before": 0, "days_after": 7}
    reduced = {
        "name": "Illustrative reduced study",
        "material": str(compound.pk),
        "lot": str(lot.pk),
        "protocol": "Stability protocol",
        "protocol_revision": "04",
        "starts_on": today.isoformat(),
        "owner": str(editor.pk),
        "conditions": [
            {"code": "long_term", "label": "Long term", "temperature": 25, "humidity": 60},
            accelerated,
        ],
        "time_points": [
            {"code": "T0", "interval": 0, "unit": "month", **point},
            {"code": "W1", "interval": 1, "unit": "week", **point},
        ],
        "assignments": [
            {
                "condition": "long_term",
                "time_point": "T0",
                "replicate": 1,
                "tube": str(tube.pk),
                "amount": 12,
                "amount_unit": "uL",
            },
            *(
                {
                    "condition": "accelerated",
                    "time_point": code,
                    "replicate": 1,
                    "tube": str(solution.pk),
                    "amount": 50,
                    "amount_unit": "ug",
                }
                for code in ("T0", "W1")
            ),
        ],
        "tests": [assay],
    }
    unjustified = make(PREFIX + "Study", **reduced)
    run, doc = start("schedule_pulls", "study", unjustified, more=against)
    with pytest.raises(ValueError, match="design justification"):
        workflow.schedule(doc)
    sparse = make(
        PREFIX + "Study",
        **reduced,
        design_justification="Synthetic: matrixed per protocol section 4.2.",
    )
    run, doc = start("schedule_pulls", "study", sparse, more=against)
    commit(run, workflow.schedule(doc))
    pulls = list(Entity.objects.filter(type=PREFIX + "Pull"))
    current = services.current_values_of(pulls)
    planned = {
        (current[p.pk]["condition"], current[p.pk]["time_point"]): p
        for p in pulls
        if current[p.pk]["study"] == sparse.pk
    }
    assert sorted(planned) == [("accelerated", "T0"), ("accelerated", "W1"), ("long_term", "T0")]
    week = current[planned[("accelerated", "W1")].pk]
    assert week["elapsed_days"] == 7
    assert str(week["due_on"]) == (today + dt.timedelta(days=7)).isoformat()
    by_mass = planned[("accelerated", "T0")]
    with pytest.raises(amounts.Wrong, match="planned amount of 50 ug"):
        draw(by_mass, source=solution, volume=50, confirm="STUDY-003")
    taken = draw(by_mass, source=solution, volume=25, confirm="STUDY-003")
    assert taken.change == -25 and Amount.objects.get(entity=solution).value == 75

    # A Regulated QC study of a mAb drug substance, tested against its shelf-life
    # specification (ADR 0319): iki/qc's, approved by QA and published. The material stands
    # in for mAb-07 by a human VH1 framework; the specification is a typical mAb's.
    mab = make(
        "iki/protein.Protein",
        name="mAb-07 (illustrative IgG1)",
        sequence="QVQLVQSGAEVKKPGASVKVSCKASGYTFT",
    )
    assert mab.entry_id is not None
    material = str(mab.entry_id)
    ds_lot = make("iki/lots.GenericLot", lot_number="DS-24-0117", of=material, unit="mg")
    shelf = json.loads(SHELF_LIFE.read_text(encoding="utf-8"))
    schedule = make(
        SPEC + "SpecificationSchedule", material=material, context="Shelf life", serves="shelf_life"
    )
    version = make(SPEC + "SpecificationVersion", schedule=str(schedule.pk), **shelf)
    signed(world, "admin", str(version.pk), "approved", field="approval")
    run, doc = start("publish_version", "schedule", schedule, more={"version": [version.pk]})
    commit(run, specifications.publish_version(doc))
    vial = make("iki/inventory.Tube", barcode="STUDY-004", contents=str(ds_lot.pk))
    amounts.adjust(
        editor,
        vial,
        amounts.Given.of({"value": 100, "unit": "uL"}),
        reason="Fixture",
        expected_revision=None,
    )
    rack = make("iki/inventory.Box", name="mAb-07 stability", rows=1, columns=1)
    storage.move(editor, [storage.Wanted(vial, rack, "A1")], reason="Place the study vial")
    # Six months ago, so its 6-month pull is due now, at 25 °C/60% RH, the accelerated
    # condition for a drug substance stored in a refrigerator (ICH Q1A(R2) §2.1.7.2).
    started = workflow.anniversary(today, -6)
    criteria = {row["test"]: row for row in shelf["criteria"]}

    def shelf_life_study(revision: str, sec_method: str) -> Entity:
        return make(
            PREFIX + "Study",
            name="mAb-07 drug substance accelerated stability",
            material=material,
            lot=str(ds_lot.pk),
            protocol="STP-DS-0107",
            protocol_revision=revision,
            starts_on=started.isoformat(),
            owner=str(editor.pk),
            conditions=[
                {
                    "code": "ACC",
                    "label": "25 °C ± 2 °C / 60% RH ± 5% RH",
                    "temperature": 25,
                    "temperature_tolerance": 2,
                    "humidity": 60,
                    "humidity_tolerance": 5,
                }
            ],
            time_points=[
                {"code": "M6", "interval": 6, "unit": "month", "days_before": 7, "days_after": 7}
            ],
            assignments=[
                {
                    "condition": "ACC",
                    "time_point": "M6",
                    "replicate": 1,
                    "tube": str(vial.pk),
                    "amount": 12,
                    "amount_unit": "uL",
                }
            ],
            tests=[
                {"test": "Purity (SEC)", "method": sec_method, "unit": "%"},
                {
                    "test": "Appearance",
                    "method": criteria["Appearance"]["method"],
                    "kind": "conforms",
                },
            ],
        )

    current_sec = criteria["Purity (SEC)"]["method"]
    # Regulated QC is scheduled against a specification, and a test's method is its
    # criterion's, revision and all.
    unpinned = shelf_life_study("1", current_sec)
    run, doc = start("schedule_pulls", "study", unpinned)
    with pytest.raises(ValueError, match="tested against its shelf-life specification"):
        workflow.schedule(doc)
    outdated = shelf_life_study("2", "SEC-HPLC, ATM-0031 rev 3")
    run, doc = start("schedule_pulls", "study", outdated, more={"specification": [schedule.pk]})
    with pytest.raises(ValueError, match="rev 3 in the study and SEC-HPLC, ATM-0031 rev 4"):
        workflow.schedule(doc)
    study = shelf_life_study("3", current_sec)
    run, doc = start("schedule_pulls", "study", study, more={"specification": [schedule.pk]})
    commit(run, workflow.schedule(doc))
    with pytest.raises(Invalid, match="saved value"):
        start("schedule_pulls", "study", study, more={"specification": [schedule.pk]})
    pinned = services.current_values_of([study, schedule])
    assert pinned[study.pk]["specification"] == version.pk
    assert pinned[study.pk]["specification_schedule"] == schedule.pk
    assert [row["test"] for row in pinned[study.pk]["criteria"]] == ["Purity (SEC)", "Appearance"]
    # A dependency's schedule, updated by stability's run, as release testing's updates it.
    assert str(pinned[schedule.pk]["tested_through"]) == started.isoformat()
    assert RunEffect.objects.filter(run=run, entity_id=schedule.pk).exists()

    pull = pull_for(study)
    draw(pull, source=vial, confirm="STUDY-004")
    pull.refresh_from_db()
    services.update(editor, pull, {"pulled_on": today.isoformat()}, expected_revision=pull.revision)
    set_status(pull, "pulled")

    def recorded(**params: Any) -> list[Entity]:
        run, doc = start("record_measurement", "pull", pull, **params)
        commit(run, workflow.measure(doc))
        return [e.entity for e in RunEffect.objects.filter(run=run).order_by("entity__hrid")]

    # 94.62% is 94.6 to the limit's tenths, below NLT 95.0%: out of specification, and its
    # investigation opened in the same run, pinned to the study's procedure.
    failed, investigation = recorded(test="Purity (SEC)", value=94.62)
    values = services.current_values_of([failed, investigation])
    assert (values[failed.pk]["reported"], values[failed.pk]["outcome"]) == ("94.6", "oos")
    assert values[failed.pk]["lower"] == "95.0"
    opened = values[investigation.pk]
    assert investigation.hrid.startswith("STO-")
    assert (opened["found_in"], opened["original"]) == (study.pk, failed.pk)
    assert str(opened["observed_by"]) == str(editor.pk)
    assert (opened["review_procedure"], opened["review_flow"]) == (
        "iki/core.result_review@1",
        "regulated_qc",
    )
    [passed] = recorded(test="Appearance", result="conforms", observation="Clear, colourless.")
    assert services.current_values_of([passed])[passed.pk]["outcome"] == "pass"

    # Whoever observed the result or investigates it doesn't sign its review.
    services.update(
        editor,
        investigation,
        {
            "investigator": str(world.users["runner"].pk),
            "resolution": "confirmed",
            "findings": "Illustrative: system suitability passed and the retained vial agrees.",
        },
        expected_revision=investigation.revision,
    )
    signed(world, "editor", str(investigation.pk), "submitted", field="review")
    for who in ("editor", "runner"):
        with pytest.raises(Refused, match="someone other than"):
            begin(world, who, str(investigation.pk), "reviewed", field="review")
    signed(
        world,
        "editor",
        str(investigation.pk),
        "recorded",
        field="review",
        reason="Reassign the investigation",
    )
    investigation.refresh_from_db()
    services.update(
        editor,
        investigation,
        {"investigator": str(editor.pk)},
        expected_revision=investigation.revision,
        reason="The analyst who observed the result investigates it; the runner reviews.",
    )
    signed(world, "editor", str(investigation.pk), "submitted", field="review")
    signed(world, "runner", str(investigation.pk), "reviewed", field="review")
    signed(world, "admin", str(investigation.pk), "released", field="review")
    investigation.refresh_from_db()
    assert states.values_of(investigation)["review"] == "released"

    # A lab's own type including iki/qc's TestResult: a pass outside its limits is refused
    # however it's recorded, here as a direct create through the API.
    api = Api(world.browser("editor"))
    potency = {
        "test": "Relative potency",
        "method": criteria["Relative potency"]["method"],
        "kind": "numeric",
        "unit": "%",
        "lower": "70",
        "upper": "130",
        "rounding": "limit_places",
        "value": 134.6,
        "reported": "135",
    }

    def recorded_by_hand(**values: Any) -> Response:
        body = {
            "type": "acme/potency.PotencyResult",
            "project": str(world.project.pk),
            "values": {"sample": "DS-24-0117 M6 ACC", **values},
        }
        return api.post("/entities", body)

    refused = problem(recorded_by_hand(**potency, outcome="pass"), 422, "validation_failed")
    assert "exactly when its reportable value is outside its limits" in str(refused)
    assert recorded_by_hand(**potency, outcome="oos").status_code == 201
    appearance = {
        "test": "Appearance",
        "method": criteria["Appearance"]["method"],
        "kind": "conforms",
        "acceptance": criteria["Appearance"]["acceptance"],
        "result": "does_not_conform",
    }
    refused = problem(recorded_by_hand(**appearance, outcome="pass"), 422, "validation_failed")
    assert "doesn't conform to its requirement" in str(refused)

    # The vial is planned at 25 °C/60% RH until its M6 window closes. Another study can't
    # plan it at 40 °C/75% RH meanwhile, the accelerated condition for a drug substance
    # stored at room temperature (ICH Q1A(R2) §2.1.7.1): a tube is in one chamber at a time.
    def other_study(name: str, starts: dt.date, condition: dict[str, Any]) -> Entity:
        return make(
            PREFIX + "Study",
            name=name,
            material=material,
            lot=str(ds_lot.pk),
            protocol="STP-DS-0112",
            protocol_revision="1",
            starts_on=starts.isoformat(),
            owner=str(editor.pk),
            conditions=[condition],
            time_points=[
                {"code": "T0", "interval": 0, "unit": "day", "days_before": 0, "days_after": 0}
            ],
            assignments=[
                {
                    "condition": condition["code"],
                    "time_point": "T0",
                    "replicate": 1,
                    "tube": str(vial.pk),
                    "amount": 5,
                    "amount_unit": "uL",
                }
            ],
            tests=[{"test": "Purity (SEC)", "method": current_sec, "unit": "%"}],
        )

    hot = {"code": "ACC40", "label": "40 °C / 75% RH", "temperature": 40.0, "humidity": 75}
    same = {"code": "LT25", "label": "25 °C / 60% RH", "temperature": 25.0, "humidity": 60.0}
    stressed = other_study("mAb-07 drug substance stress study", today, hot)
    run, doc = start("schedule_pulls", "study", stressed, more={"specification": [schedule.pk]})
    planned = workflow.schedule(doc)
    with pytest.raises(results.InvalidOutput) as clash, transaction.atomic():
        results.commit(ActionRun.objects.select_for_update().get(pk=run.pk), run_output(planned))
    assert "stored one way at a time. Assign another tube to 40 °C / 75% RH." in str(
        clash.value.errors
    ), clash.value.errors
    # Pulls of it at the same storage may overlap, whichever study plans them; and once its
    # last window there closes, it can be stored another way.
    alongside = other_study("mAb-07 drug substance in-use study", today, same)
    run, doc = start("schedule_pulls", "study", alongside, more={"specification": [schedule.pk]})
    commit(run, workflow.schedule(doc))
    later = other_study("mAb-07 drug substance stress study", today + dt.timedelta(days=8), hot)
    run, doc = start("schedule_pulls", "study", later, more={"specification": [schedule.pk]})
    commit(run, workflow.schedule(doc))
    stored = {
        values["storage"]
        for values in services.current_values_of(
            list(Entity.objects.filter(type=PREFIX + "Pull"))
        ).values()
        if values["tube"] == vial.pk
    }
    assert stored == {"25 °C / 60% RH", "40 °C / 75% RH"}
