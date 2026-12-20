"""A migration run that changes nothing needs no recovery point (ADR 0344, 2026-12-07)."""

from collections.abc import Callable
from io import StringIO
from typing import Any
from unittest.mock import Mock

import pytest
from django.core.management import CommandError, call_command
from django.core.management.base import BaseCommand
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from iki_server.audit.models import AuditEvent
from iki_server.core import recovery
from iki_server.entities import registry
from iki_server.plugins import baseline, upgrade_preflight
from iki_server.plugins.deploy import Report
from iki_server.plugins.management.commands.migrate_deployment import Command
from iki_server.plugins.models import PluginBaseline
from iki_spec import conditions, migration_api

pytestmark = pytest.mark.django_db(transaction=True)

DEPLOYED = "iki.example/server@sha256:" + "a" * 64
# The same build, pulled from another registry: a restored deployment's recovery images.
MIRRORED = "recovery.example/server@sha256:" + "a" * 64
OTHER = "iki.example/server@sha256:" + "b" * 64
LOCK = "c" * 64
COMMAND = "iki_server.plugins.management.commands.migrate_deployment"
GUARD = upgrade_preflight.guard_apply


@pytest.fixture
def migrate(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Mock:
    """The deploy itself, stubbed, and the preflight gate (one test restores it): the
    recovery gate runs as it does in the migrate Job."""
    settings.IKI_ENVIRONMENT = "production"
    settings.IKI_RECOVERY_KEY_VERSIONS = {"secret-key": "secrets/version/3"}
    monkeypatch.setattr(
        registry, "installed", lambda: {"lock": "test-lock", "lockfile_sha256": LOCK}
    )
    stub = Mock(return_value=Report())
    monkeypatch.setattr(f"{COMMAND}.migrate_deployment", stub)
    monkeypatch.setattr(f"{COMMAND}.upgrade_preflight.guard_apply", lambda *a, **kw: None)
    return stub


def record_deployment(image: str = DEPLOYED) -> AuditEvent:
    """What a finished deploy leaves: its plugin baseline and its finish record."""
    baseline.keep()
    recovery.finish(None, image)
    return AuditEvent.objects.get(action=recovery.FINISHED)


def deploy(image: str = DEPLOYED, *args: str) -> str:
    output = StringIO()
    call_command(
        "migrate_deployment",
        "--operator",
        "Ada",
        "--no-grant",
        "--deployment-image",
        image,
        *args,
        stdout=output,
    )
    return output.getvalue()


def anchor_leaf() -> tuple[str, str]:
    graph = MigrationLoader(connection, ignore_no_migrations=True).graph
    app, name = graph.leaf_nodes(migration_api.ANCHORS_APP)[0]
    return str(app), str(name)


def test_redeploying_the_deployed_build_needs_no_recovery_point(
    migrate: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployed = record_deployment()
    # A recovery point prepared before stays usable: nothing changed after its marker.
    marker = recovery.prepare(DEPLOYED, "Alice on call")
    with monkeypatch.context() as restored:
        restored.setattr(
            recovery, "database_identity", lambda: ["restore", "192.0.2.4", "iki_isolated"]
        )
        evidence = recovery.verify(
            marker.pk, DEPLOYED, timezone.now().isoformat(), "backup", "archive", StringIO()
        )

    # As a restored deployment runs it: no evidence, no override, no preflight, its digest
    # pulled from the recovery registry.
    monkeypatch.setenv("IKI_MIGRATION_RELEASE", "lab/iki@2")
    monkeypatch.setenv("IKI_MIGRATION_EXECUTION", "job-execution")
    log = deploy(MIRRORED)

    migrate.assert_called_once()
    record = AuditEvent.objects.get(action=recovery.UNCHANGED)
    assert f"Deployment audit record {record.pk}." in log
    assert "needs no recovery point" in log
    assert record.data["deployed"] == str(deployed.pk)
    assert record.data["candidate"]["image_digest"] == "sha256:" + "a" * 64
    assert record.data["compared"] == {
        "image_digest": "sha256:" + "a" * 64,
        "plugin_lockfile_sha256": LOCK,
        "plugin_baseline": LOCK,
        "migration_revision": recovery.migration_revision(),
        "applied_migrations": len(MigrationRecorder(connection).applied_migrations()),
        "pending_migrations": 0,
        "unknown_migrations": 0,
        "purges": 0,
        "reversals": 0,
        "physical_changes": 0,
    }
    assert record.data["key_versions"] == recovery.key_versions()
    finished = AuditEvent.objects.filter(action=recovery.FINISHED).first()
    assert finished is not None and finished.data["started"] == str(record.pk)
    for event in (record, finished):
        assert event.actor_label == "Ada"
        assert event.data["release"] == "lab/iki@2"
        assert event.data["execution"] == "job-execution"
    assert not AuditEvent.objects.filter(action__in=(recovery.STARTED, recovery.BYPASSED))
    assert recovery.check_evidence(evidence).pk == marker.pk


def test_a_rollback_redeploys_the_release_its_point_recorded(migrate: Mock) -> None:
    # The database restored to the point holds 1.0.0's finish, not the failed upgrade's.
    record_deployment(DEPLOYED)
    with pytest.raises(CommandError, match="No verified recovery point"):
        deploy(OTHER)  # 1.1.0, again: a change
    deploy(DEPLOYED)  # 1.0.0, the chart's rollback
    assert AuditEvent.objects.get(action=recovery.UNCHANGED).data["candidate"]["image_digest"] == (
        "sha256:" + "a" * 64
    )


def _pending(request: pytest.FixtureRequest) -> None:
    recorder = MigrationRecorder(connection)
    app, name = anchor_leaf()
    recorder.record_unapplied(app, name)
    request.addfinalizer(lambda: recorder.record_applied(app, name))


def _unknown(request: pytest.FixtureRequest) -> None:
    recorder = MigrationRecorder(connection)
    recorder.record_applied(migration_api.ANCHORS_APP, "9999_from_a_newer_iki")
    request.addfinalizer(
        lambda: recorder.record_unapplied(migration_api.ANCHORS_APP, "9999_from_a_newer_iki")
    )


# Each changes one fact. "before" ones change the database before its deploy finished, so
# the finish record still matches it: only the named fact differs.
BEFORE: dict[str, Callable[[pytest.FixtureRequest], None]] = {
    "pending migration": _pending,
    "unknown applied migration": _unknown,
}


@pytest.mark.parametrize(
    "fact",
    [
        "pending migration",
        "unknown applied migration",
        "image digest",
        "plugin lockfile",
        "plugin baseline revision",
        "plugin baseline manifests",
        "word index recipe",
        "migrations since the finish",
        "no finished deployment",
    ],
)
def test_any_difference_still_needs_the_verified_point(
    migrate: Mock,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    fact: str,
) -> None:
    if fact in BEFORE:
        BEFORE[fact](request)
    if fact != "no finished deployment":
        record_deployment()
    image = DEPLOYED
    if fact == "image digest":
        image = OTHER
    elif fact == "plugin lockfile":
        monkeypatch.setattr(
            registry, "installed", lambda: {"lock": "x", "lockfile_sha256": "d" * 64}
        )
    elif fact == "plugin baseline revision":
        PluginBaseline.objects.filter(pk=1).update(revision="d" * 64)
    elif fact == "plugin baseline manifests":
        PluginBaseline.objects.filter(pk=1).update(manifests={})
    elif fact == "word index recipe":
        monkeypatch.setattr(conditions, "WORDS_SEARCHED", 99_999)
    elif fact == "migrations since the finish":
        _pending(request)

    assert upgrade_preflight.unchanged(image) is None
    with pytest.raises(CommandError, match="No verified recovery point"):
        deploy(image)
    migrate.assert_not_called()
    assert not AuditEvent.objects.filter(action=recovery.UNCHANGED).exists()


def test_the_preflight_gate_skips_only_a_proved_unchanged_run(
    migrate: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{COMMAND}.upgrade_preflight.guard_apply", GUARD)
    record_deployment()
    deploy(DEPLOYED)
    assert AuditEvent.objects.filter(action=recovery.UNCHANGED).count() == 1
    with pytest.raises(CommandError, match="needs an approved deployment preflight"):
        deploy(OTHER)


def test_evidence_or_an_override_keeps_its_own_path(migrate: Mock) -> None:
    record_deployment()
    with pytest.raises(CommandError, match="recovery evidence cannot be read"):
        deploy(DEPLOYED, "--recovery-evidence", "/nonexistent/evidence.json")
    deploy(
        DEPLOYED,
        "--recovery-override-reason",
        "Incident 42",
        "--recovery-override-operator",
        "on-call@example.com",
    )
    assert AuditEvent.objects.filter(action=recovery.BYPASSED).count() == 1
    assert not AuditEvent.objects.filter(action=recovery.UNCHANGED).exists()


def test_it_cannot_be_declared_by_values_or_environment(
    migrate: Mock,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    settings: Any,
) -> None:
    # Everything the chart and the environment set says "the deployed build": the image
    # argument, IKI_DEPLOYMENT_IMAGE and the lockfile it names. The database still has a
    # migration to run, so the run changes something and needs its point.
    _pending(request)
    record_deployment()
    settings.IKI_DEPLOYMENT_IMAGE = DEPLOYED
    monkeypatch.setenv("IKI_DEPLOYMENT_IMAGE", DEPLOYED)
    with pytest.raises(CommandError, match="No verified recovery point"):
        deploy(DEPLOYED)
    migrate.assert_not_called()
    # And there's no option to say so.
    with pytest.raises(TypeError, match="Unknown option"):
        call_command("migrate_deployment", "--operator", "Ada", "--no-grant", unchanged=True)
    ours = {a.dest for a in Command().create_parser("iki-server", "migrate")._actions}
    ours -= {a.dest for a in BaseCommand().create_parser("iki-server", "migrate")._actions}
    assert not [o for o in ours if "unchanged" in o or "force" in o or "skip" in o], ours


def test_a_proved_run_that_changes_migrations_is_stopped(
    migrate: Mock, request: pytest.FixtureRequest
) -> None:
    record_deployment()

    def migrates(*args: object, **kwargs: object) -> Report:
        _unknown(request)  # As a deploy that ran something would leave it.
        return Report()

    migrate.side_effect = migrates
    with pytest.raises(CommandError, match="proved unchanged changed"):
        deploy(DEPLOYED)
    assert AuditEvent.objects.filter(action=recovery.UNCHANGED).count() == 1
    assert AuditEvent.objects.filter(action=recovery.FINISHED).count() == 1


def test_schema_setup_keeps_the_first_pinned_deployment_at_the_recovery_gate(
    migrate: Mock, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    settings.IKI_ENVIRONMENT = "dev"
    monkeypatch.setattr(f"{COMMAND}.upgrade_preflight.guard_apply", GUARD)
    monkeypatch.setenv("IKI_MIGRATION_RELEASE", "lab/iki@1")
    monkeypatch.setenv("IKI_MIGRATION_EXECUTION", "pod-1")
    deploy("")
    event = AuditEvent.objects.get(action=recovery.SCHEMA_MIGRATED)
    assert event.actor_label == "Ada"
    assert (event.data["release"], event.data["execution"]) == ("lab/iki@1", "pod-1")
    assert not AuditEvent.objects.filter(action=recovery.FINISHED).exists()
    with pytest.raises(CommandError, match="No verified recovery point was supplied"):
        deploy(DEPLOYED)
    migrate.assert_called_once()
