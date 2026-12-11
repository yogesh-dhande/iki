"""The format-1 stored boundaries still decode with current readers (ADR 0383)."""

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.apps import apps
from django.db import IntegrityError, connection, transaction
from org_world import World
from test_workflows import started, world

from iki_codegen import build
from iki_server.api.plugins import PluginCandidateIn
from iki_server.entities import registry
from iki_server.plugins import baseline
from iki_server.plugins.models import PluginBaseline
from iki_server.runs import workflows
from iki_server.runs.models import ActionRun, WorkflowRun
from iki_spec.model import action_from_dict
from iki_spec.naming import package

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

    (built,) = build([compiled], tmp_path / "built")
    assert json.loads((built / "manifest.json").read_text()) == {"format_version": 1, **snapshot}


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
    assert deployment.manifests == snapshot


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
