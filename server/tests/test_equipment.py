"""Equipment review, validity and run provenance."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

import pytest
from django.db import transaction
from django.utils import timezone
from first_party_dependencies import FIRST_PARTY, PLUGINS, ROOT, build_order
from org_world import World, build_world
from scan_fixtures import clean_blob
from test_plugin_migrations import database, django, iki, migrate, sync
from test_signatures import begin, ready, second_factor_provider, signed, standing
from test_states import roles

from iki_server.amounts import services as amounts
from iki_server.audit.models import Via
from iki_server.entities import registry, services, states
from iki_server.entities.models import Entity
from iki_server.files.models import File
from iki_server.org.services import Refused
from iki_server.reviews import choices
from iki_server.runs import catalog, queue, results, triggers
from iki_server.runs import services as runs
from iki_server.runs.models import (
    ActionRun,
    EffectKind,
    FiringState,
    Job,
    Lineage,
    RunEffect,
    TriggerFiring,
)
from iki_spec import procedures, rules
from iki_spec.compute import Binding
from iki_spec.model import Field, Plugin
from iki_spec.validate import load_plugin

__all__ = ["database"]

PLUGIN = PLUGINS / "equipment"
PREFIX = "iki/equipment."
EXAMPLE = ROOT / "examples" / "plugins" / "calibration_tracing"
POLICY = "acme/calibration_tracing."

SERVICED = {
    "performed_by": "engineer",
    "performed_at": "2026-01-05T09:00:00Z",
    "outcome": "in_tolerance",
    "report": "synthetic-report",
}


@pytest.fixture(scope="module")
def equipment() -> Plugin:
    loaded = load_plugin(PLUGIN, dependencies=FIRST_PARTY[PLUGIN])
    assert loaded.plugin is not None, loaded.problems
    return loaded.plugin


#: The procedure each reviewed type's starter applies (ADR 0303).
PROCEDURES = {
    "EquipmentService": PREFIX + "service_review@1",
    "CalibrationImpact": PREFIX + "impact_review@1",
}
#: How the starters bind the procedures' parts.
BINDING = {
    "engineer": "iki/lab_roles.engineer",
    "reviewer": PREFIX + "reviewer",
    "qa": PREFIX + "qa",
}
ASSESSED = {
    "disposition": "repeat_required",
    "reasoning": "Synthetic check outside the lab's tolerance.",
}


def review(equipment: Plugin, type_name: str, flow: str) -> Field:
    """The type's review field as a record pinned to ``flow`` of its starter's procedure has
    it (ADR 0301)."""
    entity_type = equipment.types[PREFIX + type_name]
    assert entity_type.review is not None
    procedure = equipment.procedures[PROCEDURES[type_name]]
    return procedures.review_field(entity_type.review, procedure, flow, binding=BINDING)


def allows(
    equipment: Plugin,
    type_name: str,
    flow: str,
    target: str,
    previous: str,
    actor: str,
    values: dict[str, Any],
    *,
    editor: str | None = None,
) -> bool:
    """Whether ``actor`` may move a record pinned to ``flow`` from ``previous`` to
    ``target``: created by the scheduler, submitted by the engineer and reviewed by the
    reviewer, and edited in its open state by ``editor``."""
    entity_type = equipment.types[PREFIX + type_name]
    state = review(equipment, type_name, flow)
    schema = rules.record_schema(entity_type.label, entity_type.fields, None)
    variables = rules.guard_variables(schema, {"review": state}, [], state)
    initial = state.initial
    assert initial is not None
    transitions: list[dict[str, str]] = [
        {"from": "", "to": initial, "by": "scheduler"},
        {"from": initial, "to": "submitted", "by": "engineer"},
        {"from": "submitted", "to": "reviewed", "by": "reviewer"},
    ]
    (outcomes,) = rules.evaluate(
        variables,
        [(guard.check, rules.CONDITION) for guard in state.states[target].guards.values()],
        [
            {
                "record": values,
                "actor": {"person": actor},
                "state": {"field": "review", "from": previous, "to": target},
                "history": {"review": transitions},
                "last": {"review": {change["to"]: change for change in transitions}},
                "edits": {"review": {initial: [{"by": editor}] if editor else []}},
            }
        ],
    )
    assert all(outcome.error is None or outcome.empty for outcome in outcomes), outcomes
    return all(outcome.value is True for outcome in outcomes)


def test_only_the_engineer_who_performed_the_service_can_sign(equipment: Plugin) -> None:
    service = "EquipmentService"
    assert allows(
        equipment,
        service,
        "research",
        "signed_off",
        "scheduled",
        "engineer",
        SERVICED,
        editor="engineer",
    )
    # Not a colleague who recorded it for them, nor the engineer if they didn't record it.
    assert not allows(
        equipment,
        service,
        "research",
        "signed_off",
        "scheduled",
        "another engineer",
        SERVICED,
        editor="another engineer",
    )
    assert not allows(
        equipment, service, "research", "signed_off", "scheduled", "engineer", SERVICED
    )
    assert allows(
        equipment,
        service,
        "regulated_qc",
        "submitted",
        "scheduled",
        "engineer",
        SERVICED,
        editor="engineer",
    )
    assert not allows(
        equipment,
        service,
        "regulated_qc",
        "submitted",
        "scheduled",
        "engineer",
        SERVICED | {"report": None},
        editor="engineer",
    )
    # Each flow has only its own states. A research service only starts Scheduled: no one
    # sets it again, so a signed-off one isn't reopened; a released one isn't either.
    research = review(equipment, service, "research").states
    assert "submitted" not in research
    assert "signed_off" not in review(equipment, service, "regulated_qc").states
    assert research["scheduled"].set_by == ()
    assert not allows(
        equipment, service, "regulated_qc", "scheduled", "released", "engineer", SERVICED
    )


@pytest.mark.parametrize("flow", ["research", "regulated_qc"])
def test_cancel_only_unperformed_appointments(equipment: Plugin, flow: str) -> None:
    service = "EquipmentService"
    planned = {"performed_at": None, "outcome": None, "report": None}
    assert allows(equipment, service, flow, "cancelled", "scheduled", "engineer", planned)
    assert not allows(equipment, service, flow, "cancelled", "scheduled", "engineer", SERVICED)
    assert not allows(equipment, service, flow, "cancelled", "released", "engineer", SERVICED)


@pytest.mark.parametrize(
    ("type_name", "values"), [("EquipmentService", SERVICED), ("CalibrationImpact", ASSESSED)]
)
def test_regulated_review_and_qa_release_require_independent_signers(
    equipment: Plugin, type_name: str, values: dict[str, Any]
) -> None:
    def may(target: str, previous: str, actor: str, *, editor: str | None = None) -> bool:
        return allows(
            equipment, type_name, "regulated_qc", target, previous, actor, values, editor=editor
        )

    assert may("reviewed", "submitted", "reviewer")
    for person in ("scheduler", "engineer"):
        assert not may("reviewed", "submitted", person)
        assert not may("released", "reviewed", person)
    assert not may("reviewed", "submitted", "editor", editor="editor")
    assert not may("released", "reviewed", "reviewer")
    assert not may("released", "reviewed", "qa", editor="qa")
    assert may("released", "reviewed", "qa")
    assert not may("released", "submitted", "qa")


def test_research_impact_needs_a_reasoned_disposition_signed_by_independent_qa(
    equipment: Plugin,
) -> None:
    def may(actor: str, values: dict[str, Any], *, editor: str | None = None) -> bool:
        return allows(
            equipment,
            "CalibrationImpact",
            "research",
            "signed_off",
            "recorded",
            actor,
            values,
            editor=editor,
        )

    assert may("qa", ASSESSED)
    assert not may("qa", ASSESSED | {"reasoning": None})
    # QA who opened or assessed the case doesn't sign off its disposition.
    assert not may("scheduler", ASSESSED)
    assert not may("qa", ASSESSED, editor="qa")


def test_validity_at_measurement_uses_the_selected_instrument_and_final_calibration(
    equipment: Plugin,
) -> None:
    type_ = equipment.types[PREFIX + "InstrumentUse"]
    guard = type_.rules["valid_for_measurement"]
    assert guard.check is not None
    references = {
        "iki/equipment.Instrument": ("Instrument", {}),
        "iki/core.Entity": ("Entity", {}),
        PREFIX + "EquipmentService": (
            "Equipment service",
            equipment.types[PREFIX + "EquipmentService"].fields,
        ),
    }
    schema = rules.record_schema(type_.label, type_.fields, references.get)
    passing = SERVICED | {
        "instrument": "spectrophotometer",
        "kind": "calibration",
        "review": "released",
        "valid_until": "2026-02-05T09:00:00Z",
    }
    values = {
        "instrument": {"id": "spectrophotometer"},
        "calibration": passing,
        "measurement_at": SERVICED["performed_at"],
    }
    cases = [
        values,
        values | {"measurement_at": passing["valid_until"]},
        values | {"calibration": passing | {"instrument": "other"}},
        values | {"calibration": passing | {"review": "reviewed"}},
        values | {"calibration": passing | {"outcome": "out_of_tolerance"}},
    ]
    outcomes = rules.evaluate(
        rules.rule_variables(schema),
        [(guard.check, rules.CONDITION)],
        [{"record": record, "now": "2026-02-07T09:00:00Z"} for record in cases],
    )
    assert all(result.error is None for [result] in outcomes), outcomes
    assert [result.value for [result] in outcomes] == [True, False, False, False, False]


def test_a_use_no_calibration_covers_names_its_own_and_says_why(equipment: Plugin) -> None:
    """Not covered, a use still pins this instrument's signed calibration in force: a
    failed one, from its suspected onset; and it says why (ADR 0194)."""
    type_ = equipment.types[PREFIX + "InstrumentUse"]
    rule = type_.rules["not_covered_says_why"]
    assert rule.check is not None and rule.when == "record.covered == false"
    references = {
        "iki/equipment.Instrument": ("Instrument", {}),
        "iki/core.Entity": ("Entity", {}),
        PREFIX + "EquipmentService": (
            "Equipment service",
            equipment.types[PREFIX + "EquipmentService"].fields,
        ),
    }
    schema = rules.record_schema(type_.label, type_.fields, references.get)
    failed = SERVICED | {
        "instrument": "spectrophotometer",
        "kind": "calibration",
        "review": "signed_off",
        "outcome": "out_of_tolerance",
        "suspect_since": "2026-01-04T09:00:00Z",
    }
    values = {
        "instrument": {"id": "spectrophotometer"},
        "calibration": failed,
        "measurement_at": "2026-01-06T09:00:00Z",
        "covered": False,
        "not_covered_because": "Spectrophotometer failed calibration on 2026-01-05.",
    }
    cases = [
        values,
        values | {"measurement_at": "2026-01-04T08:59:59Z"},
        values | {"not_covered_because": None},
        values | {"calibration": failed | {"instrument": "other"}},
        values | {"calibration": failed | {"review": "scheduled"}},
        # A passing check before the instrument was marked Failed.
        values | {"calibration": failed | {"outcome": "in_tolerance", "suspect_since": None}},
    ]
    outcomes = rules.evaluate(
        rules.rule_variables(schema),
        [(rule.check, rules.CONDITION)],
        [{"record": record, "now": "2026-02-07T09:00:00Z"} for record in cases],
    )
    assert [result.value for [result] in outcomes] == [True, False, False, False, False, True]


@pytest.mark.parametrize("automatic", [False, True], ids=["equipment", "facility-policy"])
def test_failed_calibrations_trace_signed_measurements(
    tmp_path: Path, database: str, automatic: bool
) -> None:
    build = tmp_path / "build"
    plugins = build_order(PLUGIN, PLUGINS / "samples")
    if automatic:
        plugins = (*plugins, EXAMPLE)
    built = iki("plugin", "build", *plugins, "--output", build, cwd=ROOT)
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(build, database)
    sync(build, database)
    checked = django(
        build,
        database,
        "-c",
        "import django; django.setup(); from test_equipment import exercise_trace; "
        f"exercise_trace(automatic={automatic})",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def execute(run: ActionRun, plugin: Path) -> list[Entity]:
    """Execute the installed action command against the server's actual input pins."""
    job = Job.objects.get(run=run)
    job.lease_token, job.lease_expires_at = uuid4(), timezone.now() + queue.LEASE_TTL
    payload = queue.payload(job, run)
    with TemporaryDirectory() as temp:
        source, output = Path(temp) / "input.json", Path(temp) / "output.json"
        source.write_text(json.dumps(payload))
        interpreter, *arguments = payload["command"]
        assert interpreter == "python"
        subprocess.run(  # noqa: S603 - the action from the plugin under test
            [sys.executable, *arguments],
            cwd=plugin,
            env={**os.environ, "IKI_INPUT": str(source), "IKI_OUTPUT": str(output)},
            check=True,
            timeout=30,
        )
        with transaction.atomic():
            results.commit(
                ActionRun.objects.select_for_update().get(pk=run.pk), json.loads(output.read_text())
            )
    return [effect.entity for effect in RunEffect.objects.filter(run=run, kind=EffectKind.CREATED)]


def choose(world: World, flow: str) -> None:
    """The project's Admin chooses how its new appointments and impact cases are signed, as
    the equipment starters bind their parts."""
    for type_name, procedure in PROCEDURES.items():
        choices.choose(
            world.users["admin"],
            project=world.project,
            type_name=PREFIX + type_name,
            procedure=procedure,
            flow=flow,
            binding=BINDING,
        )


def exercise_trace(*, automatic: bool) -> None:
    world = build_world()
    ready(world)
    roles(world, editor=("iki/lab_roles.engineer", "iki/lab_roles.analyst"), admin=(PREFIX + "qa",))
    project, editor = world.project, world.users["editor"]
    choose(world, "research")
    # The facility's trigger runs Equipment's own action (ADR 0298), in Equipment's
    # environment: the policy plugin has none.
    environment = PREFIX + "equipment-tools"
    catalog.compute().bindings[environment] = Binding(
        environment=environment, templates=(("backend-small", 0),)
    )

    def make(type_name: str, *, by_run: bool = False, **values: Any) -> Entity:
        saved = services.create(editor, type_name, project, values, by_run=by_run)
        return Entity.objects.get(pk=saved.entity.pk)

    instrument = make(PREFIX + "Instrument", name="Synthetic absorbance reader")
    tube = make("iki/inventory.Tube", name="Absorbance reference", contents=str(instrument.pk))
    amounts.record(editor, tube, amounts.Given.of({"value": 10, "unit": "uL"}))
    measured = make("iki/samples.ReviewedSample", source=str(tube.pk), run="RUN-000001")
    amounts.draw(
        editor,
        tube,
        amounts.Given.of({"value": 1, "unit": "uL"}),
        used_in=measured,
        confirm=tube.hrid,
    )
    for status in ("received", "in_testing"):
        measured.refresh_from_db()
        states.set_state(editor, measured, "status", status, expected_revision=measured.revision)
    measured.refresh_from_db()
    services.update(
        editor,
        measured,
        {"measurements": [{"method": "Absorbance", "value": "0.5", "unit": "AU"}]},
        expected_revision=measured.revision,
    )
    signed(world, "editor", str(measured.pk), "in_review")
    measured.refresh_from_db()
    measured_revision = measured.revision
    attachment = File.objects.create(
        blob=clean_blob(sha256="a" * 64, size=12, storage_uri="s3://iki/passing"),
        name="Synthetic passing calibration.txt",
        media_type="text/plain",
        project=project,
    )

    def service(performed: str, **values: Any) -> Entity:
        record = make(
            PREFIX + "EquipmentService",
            by_run=True,
            instrument=str(instrument.pk),
            kind="calibration",
            due_on=performed[:10],
            procedure="Synthetic optical check",
            performed_by=str(editor.pk),
            performed_at=performed,
            report=str(attachment.pk),
            **values,
        )
        signed(world, "editor", str(record.pk), "signed_off", field="review")
        record.refresh_from_db()
        return record

    calibration = service(
        "2026-01-05T09:00:00Z", valid_until="2026-02-05T09:00:00Z", outcome="in_tolerance"
    )
    action = catalog.action(PREFIX + "record_instrument_use")
    assert action is not None
    evidence = {"instrument": instrument, "result": measured, "calibration": calibration}
    run = runs.launch(
        editor,
        action,
        project,
        {name: [entity.pk] for name, entity in evidence.items()},
        {"measurement_at": "2026-01-05T10:30:00Z"},
        reuse_results=False,
    )
    [use] = execute(run, PLUGIN)
    assert use.type == PREFIX + "InstrumentUse"
    inputs = Lineage.objects.filter(entity=use, run=run).values_list(
        "input", "parent_id", "parent_revision"
    )
    assert set(inputs) == {(name, entity.pk, entity.revision) for name, entity in evidence.items()}

    def failure(at: str) -> Entity:
        return service(
            at,
            outcome="out_of_tolerance",
            suspect_since="2026-01-05T09:00:00Z",
            notes="Review measurements since the last passing check.",
        )

    failures = [failure("2026-01-06T09:00:00Z")]
    cases: list[Entity] = []

    def trace_manually() -> ActionRun:
        trace = catalog.action(PREFIX + "trace_failed_calibrations")
        assert trace is not None
        return runs.launch(
            editor,
            trace,
            project,
            {
                "instrument": [instrument.pk],
                "calibrations": [record.pk for record in [calibration, *failures]],
                "uses": [use.pk],
                "existing": [case.pk for case in cases],
            },
            {},
            reuse_results=False,
        )

    # A facility can review and sign a disposition before another failure is identified.
    [first_case] = execute(trace_manually(), PLUGIN)
    cases.append(first_case)
    services.update(
        editor,
        first_case,
        {"disposition": "repeat_required", "reasoning": "Repeat the read."},
        expected_revision=first_case.revision,
    )
    signed(world, "admin", str(first_case.pk), "signed_off", field="review")
    first_case.refresh_from_db()
    signed_revision = first_case.revision

    failures.append(failure("2026-01-07T09:00:00Z"))
    name = POLICY + "trace_failed_instrument"
    assert triggers.trigger(PREFIX + "trace_failed_instrument") is None
    if automatic:
        triggers.enable(world.users["admin"], project, name)
    else:
        assert triggers.trigger(name) is None

    changed = states.set_state(
        editor,
        instrument,
        "calibration",
        "failed",
        expected_revision=instrument.revision,
        reason="Failed calibration.",
    )
    assert services.values_at(instrument, changed.number)["calibration"] == "failed"

    if automatic:
        firing = TriggerFiring.objects.get(trigger__trigger=name, entity=instrument)
        assert (firing.event, firing.revision) == ("changed", changed.number)
        triggers.fire(str(firing.pk))
        firing.refresh_from_db()
        assert firing.state == FiringState.LAUNCHED, firing.error
        assert firing.related == {"calibrations": 3, "uses": 1, "existing": 1}
        # The policy's trigger, Equipment's run: its action, environment and version.
        traced = firing.run
        assert traced is not None
        assert traced.action == PREFIX + "trace_failed_calibrations"
        assert (traced.environment, Job.objects.get(run=traced).environment) == (
            "equipment-tools",
            PREFIX + "equipment-tools",
        )
        assert traced.plugin_version == registry.plugins()["iki/equipment"].version
        assert (traced.via, traced.requested_by) == (Via.TRIGGER, world.users["admin"])
        assert triggers.fire(str(firing.pk)) == "already fired"
        [second_case] = execute(traced, PLUGIN)
    else:
        assert not TriggerFiring.objects.exists()
        assert Entity.objects.filter(type=PREFIX + "CalibrationImpact").count() == 1
        [second_case] = execute(trace_manually(), PLUGIN)
    cases.append(second_case)

    for case, failed in zip(cases, failures, strict=True):
        pinned = services.current_values(services.specific(case))
        assert (pinned["failure"], pinned["failure_revision"]) == (failed.pk, failed.revision)
        assert (pinned["use"], pinned["result"]) == (use.pk, measured.pk)
    assert execute(trace_manually(), PLUGIN) == []
    assert Entity.objects.filter(type=PREFIX + "CalibrationImpact").count() == 2
    for record, revision in [(measured, measured_revision), (first_case, signed_revision)]:
        record.refresh_from_db()
        assert record.revision == revision
        [signature] = standing(world, str(record.pk))
        assert signature["verification"]["valid"], signature

    # Uses recorded after the failure, with no passing check since, are recorded, never
    # refused, as not covered, with why (ADR 0194).
    instrument.refresh_from_db()

    def use_on(result: Entity, calibrated_by: Entity, at: str) -> tuple[ActionRun, list[Entity]]:
        used = {"instrument": [instrument.pk], "result": [result.pk]}
        run = runs.launch(
            editor,
            action,
            project,
            used | {"calibration": [calibrated_by.pk]},
            {"measurement_at": at},
            reuse_results=False,
        )
        return run, execute(run, PLUGIN)

    def coverage(use: Entity) -> tuple[bool, str | None]:
        pinned = services.current_values(services.specific(use))
        return pinned["covered"], pinned["not_covered_because"]

    # The reference standard, read after the failure: its case opens in the same run.
    _, made = use_on(tube, failures[-1], "2026-01-07T10:00:00Z")
    [read], [opened] = (
        [e for e in made if e.type == PREFIX + t] for t in ("InstrumentUse", "CalibrationImpact")
    )
    assert coverage(read) == (
        False,
        "Synthetic absorbance reader failed calibration on 2026-01-07.",
    )
    tube_case = services.current_values(services.specific(opened))
    assert (tube_case["failure"], tube_case["failure_revision"]) == (
        failures[-1].pk,
        failures[-1].revision,
    )
    assert (tube_case["use"], tube_case["result"], tube_case["opened"]) == (
        read.pk,
        tube.pk,
        "traced",
    )
    # The measured sample, read again: it has its case for this failure already, which
    # stands as the trace opened it, signed or not.
    again, [reread] = use_on(measured, failures[-1], "2026-01-07T11:00:00Z")
    assert coverage(reread)[0] is False
    kept = RunEffect.objects.get(run=again, entity=second_case)
    assert kept.kind == EffectKind.REUSED
    assert services.current_values(services.specific(second_case))["use"] == use.pk
    # With the passing check before the failure selected: the instrument says it has
    # failed, so that check covers nothing now, and the failure's trace opens the case.
    _, [stale] = use_on(measured, calibration, "2026-01-07T12:00:00Z")
    assert coverage(stale) == (False, "Synthetic absorbance reader's calibration is marked Failed.")
    assert Entity.objects.filter(type=PREFIX + "CalibrationImpact").count() == 3


def _script() -> Any:
    """The plugin's own action script, as a module."""
    spec = importlib.util.spec_from_file_location(
        "equipment_script", PLUGIN / "scripts/equipment.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_trace_says_what_interval_it_reviewed(capsys: pytest.CaptureFixture[str]) -> None:
    """The investigator reads which measurements a trace reviewed for each failure, and
    when no recovery bounds the window."""
    instrument = "instrument"

    def service(hrid: str, performed: str, outcome: str, **values: str) -> dict[str, Any]:
        return {
            "id": hrid.lower(),
            "hrid": hrid,
            "revision": 1,
            "values": {
                "instrument": instrument,
                "kind": "calibration",
                "review": "signed_off",
                "performed_at": performed,
                "outcome": outcome,
                **values,
            },
        }

    def use(n: int, at: str) -> dict[str, Any]:
        values = {"instrument": instrument, "result": f"r{n}", "measurement_at": at}
        return {"id": f"u{n}", "hrid": f"EQU-00000{n}", "revision": 1, "values": values}

    failed = service(
        "EQS-000002",
        "2026-01-10T09:00:00Z",
        "out_of_tolerance",
        suspect_since="2026-01-05T09:00:00Z",
    )
    recovered = service("EQS-000003", "2026-01-12T09:00:00Z", "in_tolerance")
    uses = [
        use(1, "2026-01-04T09:00:00Z"),
        use(2, "2026-01-06T09:00:00Z"),
        use(3, "2026-01-13T09:00:00Z"),
    ]
    trace = _script().trace

    def run(*calibrations: dict[str, Any]) -> list[dict[str, Any]]:
        inputs = {
            "instrument": [{"id": instrument}],
            "calibrations": list(calibrations),
            "uses": uses,
        }
        made: list[dict[str, Any]] = trace({"inputs": inputs})
        return made

    assert [c["values"]["use"] for c in run(failed, recovered)] == ["u2"]
    said = capsys.readouterr().out
    assert (
        "EQS-000002: reviewed measurements from 2026-01-05T09:00:00+00:00 to the passing "
        "calibration at 2026-01-12T09:00:00+00:00. 1 of the 3 selected uses are in it, the "
        "last at 2026-01-06T09:00:00+00:00."
    ) in said
    assert "Only the selected uses were checked" in said
    # Without the recovery, the window stays open, and says so.
    assert [c["values"]["use"] for c in run(failed)] == ["u2", "u3"]
    assert "so the window stays open. 2 of the 3 selected uses are in it" in capsys.readouterr().out


# --- Cases opened manually (ADR 0239) ---------------------------------------------------------


@pytest.mark.parametrize("flow", ["research", "regulated_qc"])
def test_qa_opens_a_case_for_a_result_no_use_was_recorded_for(
    tmp_path: Path, database: str, flow: str
) -> None:
    build = tmp_path / "build"
    built = iki("plugin", "build", *build_order(PLUGIN), "--output", build, cwd=ROOT)
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(build, database)
    sync(build, database)
    checked = django(
        build,
        database,
        "-c",
        "import django; django.setup(); from test_equipment import exercise_manual_case; "
        f"exercise_manual_case(flow={flow!r})",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def refused(run: ActionRun) -> str:
    """Why the run's output was refused: it wrote nothing."""
    with pytest.raises(results.InvalidOutput) as refusal:
        execute(run, PLUGIN)
    return " ".join(error["detail"] for error in refusal.value.errors)


def exercise_manual_case(*, flow: str) -> None:
    """A plate read on a reader whose calibration later failed, with no instrument use
    recorded: Equipment QA opens its case, which then needs the flow's signers as a traced
    case does, and the trace leaves it the result's only case for that failure."""
    world = build_world()
    ready(world, second_factor_provider())
    regulated = flow == "regulated_qc"
    # The runner is Equipment QA, an equipment reviewer and the performing engineer; the
    # editor reviews, and the admin, a second QA, signs off or releases.
    roles(
        world,
        runner=("iki/lab_roles.engineer", PREFIX + "qa", PREFIX + "reviewer"),
        editor=(PREFIX + "reviewer",),
        admin=(PREFIX + "qa",),
    )
    project, runner = world.project, world.users["runner"]
    catalog.compute().bindings[PREFIX + "equipment-tools"] = Binding(
        environment=PREFIX + "equipment-tools", templates=(("backend-small", 0),)
    )

    def make(type_name: str, *, by_run: bool = False, **values: Any) -> Entity:
        saved = services.create(runner, type_name, project, values, by_run=by_run)
        return Entity.objects.get(pk=saved.entity.pk)

    instrument = make(PREFIX + "Instrument", name="Synthetic absorbance reader")
    plate = make("iki/core.Collection", name="Plate 7, absorbance at 260 nm")
    report = File.objects.create(
        blob=clean_blob(sha256="b" * 64, size=12, storage_uri="s3://iki/failed"),
        name="Synthetic failed calibration.txt",
        media_type="text/plain",
        project=project,
    )
    failed = {
        "instrument": str(instrument.pk),
        "kind": "calibration",
        "due_on": "2026-01-12",
        "procedure": "Synthetic optical check",
        "performed_by": str(runner.pk),
        "performed_at": "2026-01-12T09:00:00Z",
        "report": str(report.pk),
        "outcome": "out_of_tolerance",
        "suspect_since": "2026-01-08T10:00:00Z",
        "notes": "Review measurements since the last passing check.",
    }
    # Until the project's Admin chooses how they're signed, or the deployment has a
    # default, it can't schedule service: no plugin default chooses for it.
    with pytest.raises(Refused, match="Equipment service has no review procedure"):
        make(PREFIX + "EquipmentService", by_run=True, **failed)
    choose(world, flow)
    failure = make(PREFIX + "EquipmentService", by_run=True, **failed)
    if regulated:
        signed(world, "runner", str(failure.pk), "submitted", field="review")
        signed(world, "editor", str(failure.pk), "reviewed", field="review")
        signed(world, "admin", str(failure.pk), "released", field="review")
    else:
        signed(world, "runner", str(failure.pk), "signed_off", field="review")
    failure.refresh_from_db()
    action = catalog.action(PREFIX + "open_impact_case")
    assert action is not None

    def open_case(who: str, reason: str = "Bench logbook, page 41: plate 7 read here.") -> Any:
        return runs.launch(
            world.users[who],
            action,
            project,
            {"failure": [failure.pk], "result": [plate.pk]},
            {"measurement_at": "2026-01-09T11:15:00Z", "reason": reason},
            reuse_results=False,
        )

    # Only Equipment QA opens a case without a recorded use: the editor isn't QA.
    assert "Equipment QA" in refused(open_case("editor"))
    [case] = execute(open_case("runner"), PLUGIN)
    opened = services.current_values(services.specific(case))
    assert (opened["opened"], opened["opened_by"], opened["use"]) == ("manually", runner.pk, None)
    assert opened["opened_reason"] == "Bench logbook, page 41: plate 7 read here."
    assert (opened["failure"], opened["failure_revision"]) == (failure.pk, failure.revision)
    assert opened["result"] == plate.pk
    # It's pinned to the project's choice for impact cases, not copied from the failure.
    assert (opened["review_procedure"], opened["review_flow"]) == (
        PROCEDURES["CalibrationImpact"],
        flow,
    )
    # Who opened it, and when, the server records with the record.
    assert case.created_by_id == runner.pk and case.created_at is not None

    # A second case for the same result and failure is refused, manual or traced.
    assert "already has an impact case" in refused(open_case("runner", "The same plate, again."))
    calibration = make(
        PREFIX + "EquipmentService",
        by_run=True,
        instrument=str(instrument.pk),
        kind="calibration",
        due_on="2026-01-05",
        procedure="Synthetic optical check",
        performed_by=str(runner.pk),
        performed_at="2026-01-05T09:00:00Z",
        report=str(report.pk),
        outcome="in_tolerance",
        valid_until="2026-02-05T09:00:00Z",
    )
    if regulated:
        signed(world, "runner", str(calibration.pk), "submitted", field="review")
        signed(world, "editor", str(calibration.pk), "reviewed", field="review")
        signed(world, "admin", str(calibration.pk), "released", field="review")
    else:
        signed(world, "runner", str(calibration.pk), "signed_off", field="review")
    record_use = catalog.action(PREFIX + "record_instrument_use")
    assert record_use is not None
    evidence = {"instrument": instrument, "result": plate, "calibration": calibration}
    [use] = execute(
        runs.launch(
            runner,
            record_use,
            project,
            {name: [entity.pk] for name, entity in evidence.items()},
            {"measurement_at": "2026-01-09T11:15:00Z"},
            reuse_results=False,
        ),
        PLUGIN,
    )
    trace = catalog.action(PREFIX + "trace_failed_calibrations")
    assert trace is not None

    def traced(existing: list[Entity]) -> ActionRun:
        return runs.launch(
            runner,
            trace,
            project,
            {
                "instrument": [instrument.pk],
                "calibrations": [calibration.pk, failure.pk],
                "uses": [use.pk],
                "existing": [record.pk for record in existing],
            },
            {},
            reuse_results=False,
        )

    assert execute(traced([case]), PLUGIN) == []
    # A trace that isn't given the case finds it: the result's one case for this failure,
    # kept as Equipment QA opened it.
    without = traced([])
    assert execute(without, PLUGIN) == []
    assert RunEffect.objects.get(run=without, entity=case).kind == EffectKind.REUSED
    assert Entity.objects.filter(type=PREFIX + "CalibrationImpact").count() == 1
    kept = services.current_values(services.specific(case))
    assert (kept["opened"], kept["use"]) == ("manually", None)

    # The disposition, signatures and independence are a traced case's.
    case.refresh_from_db()
    services.update(
        runner,
        case,
        {"disposition": "repeat_required", "reasoning": "Repeat the read on a passing reader."},
        expected_revision=case.revision,
    )
    if regulated:
        signed(world, "runner", str(case.pk), "submitted", field="review")
        # Its opener, though an equipment reviewer and Equipment QA, can't review or release it.
        with pytest.raises(Refused, match="someone other than whoever created the record"):
            begin(world, "runner", str(case.pk), "reviewed", field="review")
        signed(world, "editor", str(case.pk), "reviewed", field="review")
        with pytest.raises(Refused, match="someone other than whoever created the record"):
            begin(world, "runner", str(case.pk), "released", field="review")
        signed(world, "admin", str(case.pk), "released", field="review")
    else:
        # Its opener, though Equipment QA, doesn't sign off its disposition.
        with pytest.raises(Refused, match="someone other than whoever created the record"):
            begin(world, "runner", str(case.pk), "signed_off", field="review")
        signed(world, "admin", str(case.pk), "signed_off", field="review")
    case.refresh_from_db()
    assert case.locked
    for signature in standing(world, str(case.pk)):
        assert signature["verification"]["valid"], signature
