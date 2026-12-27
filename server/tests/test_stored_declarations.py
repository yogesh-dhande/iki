"""The format-1 stored boundaries still decode with current readers (ADR 0383), and a
release that adds an attribute with a default writes each of them as it was (ADR 0413)."""

import dataclasses
import functools
import json
import typing
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.apps import apps
from django.db import IntegrityError, connection, transaction
from first_party_dependencies import FIRST_PARTY, PLUGINS
from jsonschema import Draft202012Validator
from org_world import World
from test_workflows import started, world

from iki_codegen import build
from iki_server.api.plugins import PluginCandidateIn
from iki_server.entities import registry
from iki_server.plugins import baseline
from iki_server.plugins.models import PluginBaseline
from iki_server.reviews import sync
from iki_server.runs import workflows
from iki_server.runs.models import RUN_TIERS, SERVER_TIER, ActionRun, WorkflowRun
from iki_server.spreadsheets import services as spreadsheets
from iki_spec import model, schemas
from iki_spec.builtin import core_plugin
from iki_spec.effective import effective_from_dict
from iki_spec.model import (
    Action,
    ReviewProcedure,
    Workflow,
    action_from_dict,
    action_to_dict,
    plugin_from_dict,
    plugin_to_dict,
    workflow_from_dict,
    workflow_to_dict,
)
from iki_spec.naming import package
from iki_spec.validate import load_plugin

__all__ = ["world"]

DATA = Path(__file__).parent / "data" / "stored-declarations" / "v1"
PLUGIN = "fixture/cabinets"
TYPE = f"{PLUGIN}.Cabinet"


def _fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((DATA / name).read_text("utf-8"))
    assert "format_version" not in data  # Captured before the explicit discriminator.
    return data


@pytest.fixture
def manifest_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    config = SimpleNamespace(name=package(PLUGIN), path=tmp_path)
    monkeypatch.setattr(apps, "get_app_configs", lambda: [config])

    def clear() -> None:
        registry._manifests.cache_clear()
        registry.plugins.cache_clear()
        registry.effective.cache_clear()
        registry._effective.cache_clear()

    clear()
    try:
        yield tmp_path / "manifest.json"
    finally:
        clear()


@pytest.mark.parametrize("explicit", [False, True])
def test_read_compiled_manifest(manifest_path: Path, explicit: bool, tmp_path: Path) -> None:
    snapshot = _fixture("manifest.json")
    document = {"format_version": 1, **snapshot} if explicit else snapshot
    manifest_path.write_text(json.dumps(document))
    compiled = registry.plugins()[PLUGIN]
    assert compiled.version == "1.0.0"
    field = registry.effective(TYPE).fields["code"]
    assert field.required and field.max_length == 48
    assert PluginCandidateIn.model_validate(document).format_version == 1

    # The build writes it again with each attribute at its default left out: the same
    # plugin, and the same effective declarations.
    (built,) = build([compiled], tmp_path / "built")
    rebuilt = json.loads((built / "manifest.json").read_text())
    assert rebuilt["format_version"] == 1
    assert rebuilt["apiVersion"] == snapshot["apiVersion"]
    assert plugin_from_dict(rebuilt["plugin"]) == compiled == plugin_from_dict(snapshot["plugin"])
    assert rebuilt["plugin"] == plugin_to_dict(compiled)
    assert {n: effective_from_dict(n, e) for n, e in rebuilt["effective"].items()} == {
        n: effective_from_dict(n, e) for n, e in snapshot["effective"].items()
    }


def test_rejects_unknown_compiled_manifest_format(manifest_path: Path) -> None:
    manifest_path.write_text(json.dumps({"format_version": 2, **_fixture("manifest.json")}))
    with pytest.raises(ValueError, match=r"manifest.json format_version 2"):
        registry.plugins()


@pytest.mark.django_db
@pytest.mark.parametrize("explicit", [False, True])
def test_read_deployment_baseline(explicit: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = _fixture("plugin-baseline.json")
    revision = "a" * 64
    PluginBaseline.objects.update_or_create(
        pk=1,
        defaults={
            "revision": revision,
            "manifests": snapshot,
            "format_version": 1 if explicit else None,
        },
    )
    saved = baseline.current()
    assert saved is not None
    assert saved[0] == revision
    assert saved[1][PLUGIN].types[TYPE].schema_version == 1
    assert saved[1][PLUGIN].types[TYPE].fields["code"].max_length == 48

    monkeypatch.setattr(registry, "plugins", lambda: saved[1])
    monkeypatch.setattr(registry, "installed", lambda: {"lockfile_sha256": revision})
    baseline.keep()
    deployment = PluginBaseline.objects.get(pk=1)
    assert deployment.format_version == 1
    assert deployment.manifests == {n: plugin_to_dict(p) for n, p in saved[1].items()}
    assert {n: plugin_from_dict(d) for n, d in deployment.manifests.items()} == saved[1]


@pytest.mark.django_db
def test_candidate_reads_baseline_before_database_migration() -> None:
    revision = "b" * 64
    PluginBaseline.objects.update_or_create(
        pk=1, defaults={"revision": revision, "manifests": _fixture("plugin-baseline.json")}
    )
    # The test transaction rolls back this DDL. A candidate preflights the table as
    # it existed in the previous image, before its own migration adds the column.
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE iki_plugin_baseline DROP COLUMN format_version")

    saved = baseline.current()
    assert saved is not None
    assert saved[0] == revision
    assert saved[1][PLUGIN].types[TYPE].schema_version == 1


@pytest.mark.django_db
def test_rejects_unknown_baseline_format() -> None:
    with pytest.raises(IntegrityError, match="iki_plugin_baseline_format"), transaction.atomic():
        PluginBaseline.objects.update_or_create(
            pk=1,
            defaults={
                "revision": "a",
                "manifests": _fixture("plugin-baseline.json"),
                "format_version": 2,
            },
        )


@pytest.mark.django_db
def test_read_saved_action_and_workflow_specs(world: World) -> None:
    launched = started(world)
    workflow = WorkflowRun.objects.filter(hrid=launched["hrid"])
    action = ActionRun.objects.filter(workflow=workflow.get())
    assert workflow.values_list("format_version", flat=True).get() == 1
    assert action.values_list("format_version", flat=True).get() == 1

    assert "format_version" not in workflow.get().spec
    assert "format_version" not in action.get().spec
    action_spec = _fixture("action-run.spec.json")
    workflow_spec = _fixture("workflow-run.spec.json")
    for version in (None, 1):
        action.update(spec=action_spec, format_version=version)
        workflow.update(spec=workflow_spec, format_version=version)
        stored_action = action.get()
        stored_workflow = workflow.get()
        assert stored_action.spec == action_spec
        assert stored_workflow.spec == workflow_spec
        assert stored_workflow.spec["tiers"]["weigh"] == {
            "action": "acme/protein.compute_properties",
            "tier": "backend",
        }
        decoded_action = action_from_dict(stored_action.spec)
        assert decoded_action.command == ("python", "./scripts/properties.py")
        assert decoded_action.updates[0].fields == ("molecular_weight",)
        decoded_workflow = workflows.spec_of(stored_workflow)
        assert decoded_workflow.order() == ["weigh", "align"]
        assert decoded_workflow.steps["align"].inputs["target"] == "$inputs.target"

    for saved in (action, workflow):
        with pytest.raises(IntegrityError, match="_spec_format"), transaction.atomic():
            saved.update(format_version=2)


# --- Populated format-1 specs, and what they cover ----------------------------------------


def _populated(kind: str) -> dict[str, dict[str, Any]]:
    """The populated run specs (README.md), by the action or workflow they're of."""
    return {
        path.name.split(".")[1]: _fixture(path.name)
        for path in sorted(DATA.glob(f"{kind}-run.*.spec.json"))
    }


def test_read_populated_action_specs() -> None:
    specs = _populated("action")
    decoded = {name: action_from_dict(spec) for name, spec in specs.items()}
    # Each spec is as the writer writes it: nothing at its default is in it.
    assert {name: action_to_dict(action) for name, action in decoded.items()} == specs

    mutagenesis = decoded["apply_mutagenesis"]
    assert mutagenesis.qualified_name == "iki/dna.apply_mutagenesis"
    assert [(c.type, c.cardinality, c.derived_from) for c in mutagenesis.creates] == [
        ("iki/dna.DNASequence", "many", ("mutagenesis",)),
        ("iki/dna.Primer", "many", ("mutagenesis",)),
    ]
    assert mutagenesis.updates[0].input == "mutagenesis"
    assert "primers_designed" in mutagenesis.updates[0].fields
    assert [(w.name, w.version, w.url) for w in mutagenesis.software] == [
        ("Biopython", "1.88", "https://biopython.org")
    ]
    assert mutagenesis.metrics["primers"].label == "Primers designed"
    assert mutagenesis.inputs["mutagenesis"].include == ("template",)
    anneal = mutagenesis.params["anneal_tm"]
    assert (anneal.type, anneal.has_default, anneal.default, anneal.min, anneal.max) == (
        "float",
        True,
        60.0,
        40.0,
        80.0,
    )
    # Left out, so at their defaults.
    assert anneal.searchable and not anneal.required and anneal.states == {}
    assert mutagenesis.resources == model.Resources()
    assert (mutagenesis.batchable, mutagenesis.timeout, mutagenesis.retry_max) == (10, 900, 2)
    assert mutagenesis.retry_on == ("worker_lost", "interrupted")

    withdrawn = decoded["hold_withdrawn"]
    assert [(h.input, h.source) for h in withdrawn.holds] == [("tubes", "source")]
    tubes = withdrawn.inputs["tubes"]
    assert tubes.derived_from == model.DerivedFrom("source", ("aliquot", "transfer"), 10)
    assert (tubes.cardinality, tubes.optional) == ("many", True)

    descriptors = decoded["compute_descriptors"]
    assert descriptors.keeps == model.Keeps("compound", ("smiles", "inchikey"), "")
    assert [w.name for w in descriptors.software] == ["RDKit", "InChI"]

    fetch = decoded["fetch_sequences"]
    (key,) = fetch.secrets
    assert (key.name, key.required) == ("NCBI_API_KEY", False)
    assert fetch.network == ("eutils.ncbi.nlm.nih.gov",)

    verification = decoded["record_plasmid_verification"]
    assert verification.checks["evidence"].param == "report"
    assert verification.checks["override_verdict"].when is not None
    assert verification.checks["evidence"].when is None
    assert verification.params["report"].type == "file"
    assert "application/pdf" in verification.params["report"].media_types

    (use,) = decoded["predict_structure"].apis
    assert use.inputs == {"protein": ("sequence",)}
    assert use.params == ("model", "num_recycles")
    assert use.api is not None and use.api.credential is not None and use.api.jobs is not None
    assert use.api.credential == model.ApiCredential(
        "FOLDCLOUD_API_KEY",
        description="An API key from FoldCloud's console, for the organization's account.",
    )
    assert (use.api.jobs.done, use.api.jobs.failed) == (("succeeded",), ("failed", "canceled"))
    assert (use.api.jobs.every, use.api.jobs.timeout) == (30, 86400)
    assert use.api.jobs.webhook == model.ApiWebhook("standard-webhooks", "FOLDCLOUD_WEBHOOK_SECRET")
    assert use.api.usage == {"gpu_seconds": "/usage/gpu_seconds"}


def test_read_populated_workflow_specs() -> None:
    specs = _populated("workflow")
    decoded = {name: workflows.spec_of(WorkflowRun(spec=spec)) for name, spec in specs.items()}
    assert {n: workflow_to_dict(w) for n, w in decoded.items()} == {
        n: spec["workflow"] for n, spec in specs.items()
    }
    sha = "4a36b67a91875191d48d177f2d6597e651c8b174"

    translation = decoded["translate_and_characterize"]
    assert translation.order() == ["translate", "properties"]
    frame = translation.params["frame"]
    assert (frame.type, frame.default, frame.min, frame.max) == ("int", 1, 1, 3)
    assert translation.params["complete_cds"].default is False
    assert specs["translate_and_characterize"]["tiers"]["translate"] == {
        "action": "iki/protein.translate",
        "tier": "backend",
        "sha": sha,
    }

    conditional = decoded["align_then_weigh"]
    (when,) = conditional.steps["weigh"].when
    assert when == model.Condition("$steps.align.metrics.score", "at_least", "$params.min_score")
    assert conditional.params["min_score"].default == 10

    approved = decoded["review_then_weigh"]
    assert approved.steps["weigh"].approval == model.Approval(
        "runner", "Check the alignment before the target is weighed."
    )
    assert approved.steps["weigh"].needs == ("align",)
    assert approved.steps["align"].approval is None
    assert {pin["sha"] for pin in specs["review_then_weigh"]["tiers"].values()} == {sha}


#: Dataclasses an action's or a workflow's type hints reach that no run spec can hold,
#: because the schemas forbid them, with why. Every other one is in a frozen spec.
NEVER_IN_A_RUN_SPEC: dict[type, dict[type, str]] = {
    root: {
        model.State: "A param is never a state field: `type` takes no `state`.",
        model.StateMove: "Only a state field's states move.",
        model.Signature: "Only a state signs.",
        model.Guard: "Only a state is guarded.",
        model.Maker: "Only a state names its maker.",
        model.Exclusion: "Only a state names whom its signer must not be.",
        model.Evidence: "Only a state asks for evidence.",
        model.CorrectionReturn: "Only a state is returned for correction.",
        model.RowRole: "A param is never a table: `type` takes no `rows`.",
    }
    for root in (Action, Workflow)
}
NEVER_IN_A_RUN_SPEC[Workflow][model.DerivedFrom] = (
    "A workflow's inputs take `derived_from` only as an accepted spelling Iki ignores: the "
    "installed workflow keeps none."
)


def _reachable(root: type) -> set[type]:
    seen: set[type] = set()
    todo = [root]
    while todo:
        cls = todo.pop()
        if cls in seen:
            continue
        seen.add(cls)
        for hint in typing.get_type_hints(cls).values():
            todo.extend(_classes(hint))
    return seen


def _classes(hint: Any) -> Iterator[type]:
    if isinstance(hint, typing.TypeAliasType):
        hint = hint.__value__
    if isinstance(hint, type) and dataclasses.is_dataclass(hint):
        yield hint
    for arg in typing.get_args(hint):
        yield from _classes(arg)


def _held(value: Any, out: set[type]) -> set[type]:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        out.add(type(value))
        for f in dataclasses.fields(value):
            _held(getattr(value, f.name), out)
    elif isinstance(value, dict):
        for v in value.values():
            _held(v, out)
    elif isinstance(value, list | tuple):
        for v in value:
            _held(v, out)
    return out


def test_frozen_specs_hold_every_shape_a_run_spec_can() -> None:
    held = {
        Action: set().union(
            *(_held(action_from_dict(_fixture(p.name)), set()) for p in DATA.glob("action-run*"))
        ),
        Workflow: set().union(
            *(
                _held(workflow_from_dict(_fixture(p.name)["workflow"]), set())
                for p in DATA.glob("workflow-run*")
            )
        ),
    }
    for root, never in NEVER_IN_A_RUN_SPEC.items():
        reachable = _reachable(root)
        assert never.keys() <= reachable, f"{root.__name__} can no longer reach them"
        assert not never.keys() & held[root], "a frozen spec holds a shape listed as impossible"
        missing = reachable - held[root] - never.keys()
        assert not missing, (
            f"No frozen {root.__name__} spec holds {sorted(c.__name__ for c in missing)}: add "
            "one from a real action or workflow, as README.md says, or list why none can."
        )


def test_every_frozen_spec_follows_run_spec_v1() -> None:
    validator = Draft202012Validator(schemas.load("run-spec"), registry=schemas.registry())
    action = Draft202012Validator(
        {"$ref": f"{schemas.url('run-spec')}#/$defs/action"}, registry=schemas.registry()
    )
    paths = sorted(DATA.glob("*-run*.spec.json"))
    assert len(paths) == 11
    for path in paths:
        spec = _fixture(path.name)
        assert not list(validator.iter_errors(spec)), path.name
        assert action.is_valid(spec) == path.name.startswith("action-run"), path.name
    assert not validator.is_valid({**_fixture("action-run.spec.json"), "renamed": True})


def test_iki_s_own_actions_follow_run_spec_v1() -> None:
    action = Draft202012Validator(
        {"$ref": f"{schemas.url('run-spec')}#/$defs/action"}, registry=schemas.registry()
    )
    tiers = schemas.load("run-spec")["$defs"]["action"]["properties"]["tier"]["enum"]
    assert tiers == list(RUN_TIERS)
    spec = action_to_dict(spreadsheets.action_for("acme/protein.Protein"))
    assert spec["tier"] == SERVER_TIER
    assert {p["type"] for p in spec["params"].values()} >= {"file", "json"}
    assert not list(action.iter_errors(spec))


# --- An attribute added with a default ----------------------------------------------------


@functools.cache
def _noted(cls: type) -> type:
    """``cls`` as a release that adds an attribute with a default to it would have it."""
    return dataclasses.make_dataclass(
        cls.__name__,
        [("note", str | None, dataclasses.field(default=None))],
        bases=(cls,),
        frozen=True,
    )


def _with_notes(value: Any) -> Any:
    """``value`` with every dataclass in it given that attribute, at its default."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        given = {f.name: _with_notes(getattr(value, f.name)) for f in dataclasses.fields(value)}
        return _noted(type(value))(**given)
    if isinstance(value, dict):
        return {k: _with_notes(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(_with_notes(v) for v in value)
    return value


def _first_party_procedures() -> dict[str, ReviewProcedure]:
    found = dict(core_plugin().procedures)
    for path, dependencies in FIRST_PARTY.items():
        if any((path / "procedures").glob("*.yaml")):
            loaded = load_plugin(path, dependencies=dependencies)
            assert loaded.plugin is not None, path
            found.update(loaded.plugin.procedures)
    return found


def test_an_attribute_added_with_a_default_changes_no_stored_dump() -> None:
    """Every dataclass given one more attribute, as a release adding it would write them."""
    procedures = _first_party_procedures()
    assert {q.split(".")[0] for q in procedures} >= {"iki/core", "iki/equipment"}
    assert all(p.plugin == q.split(".")[0] for q, p in procedures.items())
    assert (PLUGINS / "equipment") in FIRST_PARTY
    for qualified, procedure in procedures.items():
        noted = _with_notes(procedure)
        assert dataclasses.fields(noted)[-1].name == "note"
        assert sync.digest(sync.definition(noted)) == sync.digest(sync.definition(procedure)), (
            qualified
        )

    for path in [*DATA.glob("action-run*"), *DATA.glob("workflow-run*")]:
        spec = _fixture(path.name)
        if "workflow" in spec:
            noted_workflow = _with_notes(workflow_from_dict(spec["workflow"]))
            assert workflow_to_dict(noted_workflow) == workflow_to_dict(
                workflow_from_dict(spec["workflow"])
            )
        else:
            noted_action = _with_notes(action_from_dict(spec))
            assert action_to_dict(noted_action) == action_to_dict(action_from_dict(spec))
            if path.name != "action-run.spec.json":  # written before the rule
                assert action_to_dict(noted_action) == spec

    # The compiled manifest and the deployment baseline are the plugin as it writes.
    core = core_plugin()
    assert plugin_to_dict(_with_notes(core)) == plugin_to_dict(core)
