"""Read-only deployment reports and the gate that requires them."""

import json
import os
import subprocess
import sys
from dataclasses import replace
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection, migrations
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.operations.base import Operation
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone
from org_world import build_world
from psycopg.errors import QueryCanceled
from pydantic import ValidationError
from test_oauth import bearer, signed_in_token

from iki_server import __version__
from iki_server.audit.models import AuditEvent
from iki_server.core import recovery
from iki_server.core.models import DeploymentMode
from iki_server.core.postgresql import version as postgres_version
from iki_server.entities import registry, services
from iki_server.entities.models import Entity
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.plugins import baseline, deploy, physical, sync
from iki_server.plugins import upgrade_preflight as upgrade
from iki_server.plugins.deploy import Report as DeployReport
from iki_server.plugins.models import PluginBaseline
from iki_spec import conditions, migration_api
from iki_spec.migration_api import Anchor
from iki_spec.model import plugin_to_dict

pytestmark = pytest.mark.django_db(transaction=True)

SOURCE = "sha256:" + "a" * 64
TARGET = "sha256:" + "b" * 64
SOURCE_LOCK = "c" * 64
TARGET_LOCK = "d" * 64
OLD_BUILD = "e" * 40
NEW_BUILD = "f" * 40
COMMAND = "iki_server.plugins.management.commands.migrate_deployment"


@pytest.fixture
def proposal(monkeypatch: pytest.MonkeyPatch, settings: Any) -> upgrade.DeploymentPreflightRequest:
    return deployed(monkeypatch, settings, __version__)


def deployed(
    monkeypatch: pytest.MonkeyPatch, settings: Any, version: str
) -> upgrade.DeploymentPreflightRequest:
    """A source deployment of Iki ``version``, and the request to move it to this build."""
    monkeypatch.setattr(recovery, "__version__", version)
    settings.IKI_DEPLOYMENT_IMAGE = TARGET
    settings.IKI_BUILD_REVISION = OLD_BUILD
    settings.IKI_ENVIRONMENT = "production"
    settings.IKI_RECOVERY_KEY_VERSIONS = {"secret-key": "secrets/version/3"}

    def use_lock(digest: str) -> None:
        monkeypatch.setattr(
            registry, "installed", lambda: {"lock": "test-lock", "lockfile_sha256": digest}
        )

    use_lock(SOURCE_LOCK)
    baseline.keep()
    recovery.finish(None, SOURCE)
    use_lock(TARGET_LOCK)
    settings.IKI_BUILD_REVISION = NEW_BUILD
    return upgrade.DeploymentPreflightRequest(
        source=upgrade.UpgradeBuild(
            image_digest=SOURCE,
            version=version,
            build_revision=OLD_BUILD,
            plugin_lockfile_sha256=SOURCE_LOCK,
        ),
        candidate_image_digest=TARGET,
        candidate_plugin_lockfile_sha256=TARGET_LOCK,
        capacity=upgrade.CapacityMeasurement(
            available_bytes=100_000_000_000, evidence="test meter"
        ),
    )


def test_management_entry_point_keeps_startup_logs_off_stdout(tmp_path: Path) -> None:
    settings = tmp_path / "preflight_command_settings.py"
    settings.write_text(
        "from iki_server.settings import *\n"
        "import logging\n"
        "logging.getLogger('test.preflight').warning('starting the preflight test')\n"
    )
    proposal = upgrade.DeploymentPreflightRequest(
        source=upgrade.UpgradeBuild(
            image_digest=SOURCE,
            version=__version__,
            build_revision=OLD_BUILD,
            plugin_lockfile_sha256=SOURCE_LOCK,
        ),
        candidate_image_digest=TARGET,
        candidate_plugin_lockfile_sha256=TARGET_LOCK,
    )
    request = tmp_path / "request.json"
    request.write_text(proposal.model_dump_json())
    command = subprocess.run(  # noqa: S603 - run the installed management entry point
        [
            sys.executable,
            "-m",
            "iki_server.manage",
            "deployment_preflight",
            "--request",
            str(request),
        ],
        env={
            **os.environ,
            "DJANGO_SETTINGS_MODULE": settings.stem,
            "PYTHONPATH": str(tmp_path),
            "IKI_SECRET_KEY": "test-only-settings",
            "IKI_ENCRYPTION_KEYS": "0000000000000000000000000000000000000000000=",
            "IKI_ALLOWED_HOSTS": "localhost",
            "IKI_ENVIRONMENT": "test",
            "IKI_DATABASE_URL": "postgresql://unused@127.0.0.1:1/unused",
            "IKI_DB_POOL": "false",
            "IKI_LOG_LEVEL": "INFO",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert command.returncode == 2, command.stderr
    assert json.loads(command.stdout)["verdict"] == "incomplete"
    assert "starting the preflight test" in command.stderr


def test_version_path_requires_each_intermediate_release() -> None:
    anchors = tuple(Anchor((0, minor), f"000{minor}_iki_0_{minor}", {}) for minor in range(1, 5))
    assert upgrade.version_path("0.1.0", "0.4.0.dev1", anchors).intermediates == [
        "0.2.0",
        "0.3.0",
    ]
    assert upgrade.version_path("0.3.0", "0.4.0.dev1", anchors).status == "direct"
    assert upgrade.version_path("0.3.1", "0.3.0", anchors).status == "unsupported"
    assert upgrade.version_path("0.0.1", "0.4.0.dev1", anchors).status == "unsupported"
    assert upgrade.version_path(None, "0.4.0.dev1", anchors).status == "indeterminate"
    assert upgrade.version_path("0.4.0.dev1", "0.4.0.dev1", anchors).status == "direct"


def lines(*releases: tuple[int, int], lts: set[tuple[int, int]]) -> tuple[Anchor, ...]:
    """Anchors for ``releases``, those in ``lts`` starting an LTS line."""
    return tuple(
        Anchor(release, f"{number:04}_iki_{release[0]}_{release[1]}", {}, lts=release in lts)
        for number, release in enumerate(releases, start=1)
    )


#: Three LTS lines a year apart, with the minor releases between them.
LINES = lines((1, 0), (1, 1), (1, 2), (2, 0), (2, 1), (3, 0), (3, 1), lts={(1, 0), (2, 0), (3, 0)})


@pytest.mark.parametrize("source", ["1.0.0", "1.0.7"])
@pytest.mark.parametrize("candidate", ["2.0.0", "2.0.3", "2.0.0rc1"])
def test_a_release_of_an_lts_line_upgrades_directly_to_the_next_line(
    source: str, candidate: str
) -> None:
    path = upgrade.version_path(source, candidate, LINES)
    assert (path.status, path.intermediates) == ("direct", [])
    assert path.lts_lines == ["1.0", "2.0", "3.0"]


@pytest.mark.parametrize(
    ("source", "candidate", "intermediates"),
    [
        # Two lines later: through the line between, named for the preflight to report.
        ("1.0.7", "3.0.0", ["2.0.0"]),
        ("1.0.7", "3.1.0", ["2.0.0", "3.0.0"]),
        ("1.0.7", "2.1.0", ["2.0.0"]),
        # A release short of the next line is one anchor at a time.
        ("1.0.7", "1.2.0", ["1.1.0"]),
        # A development build reaches its own release first.
        ("2.0.0.dev3", "3.0.0", ["2.0.0"]),
        ("1.0.0.dev1", "2.0.0", ["1.0.0"]),
    ],
)
def test_an_lts_line_goes_through_the_next_line_to_reach_a_later_one(
    source: str, candidate: str, intermediates: list[str]
) -> None:
    path = upgrade.version_path(source, candidate, LINES)
    assert (path.status, path.intermediates) == ("intermediates_required", intermediates)


@pytest.mark.parametrize(
    ("source", "candidate", "status", "intermediates"),
    [
        ("1.1.0", "1.2.0", "direct", []),
        ("1.2.4", "2.0.0", "direct", []),
        ("1.1.0", "2.0.0", "intermediates_required", ["1.2.0"]),
        ("2.1.0", "3.1.0", "intermediates_required", ["3.0.0"]),
        # Once on a line's release, the rest of the way can take the LTS hop.
        ("1.1.0", "3.0.0", "intermediates_required", ["1.2.0", "2.0.0"]),
        ("2.1.0", "2.0.5", "unsupported", []),
        ("0.9.0", "2.0.0", "unsupported", []),
    ],
)
def test_a_release_outside_an_lts_line_takes_each_anchor_in_turn(
    source: str, candidate: str, status: str, intermediates: list[str]
) -> None:
    path = upgrade.version_path(source, candidate, LINES)
    assert (path.status, path.intermediates) == (status, intermediates)


def test_without_lts_lines_every_jump_over_an_anchor_needs_its_release() -> None:
    anchors = tuple(replace(anchor, lts=False) for anchor in LINES)
    path = upgrade.version_path("1.0.7", "3.0.0", anchors)
    assert path.intermediates == ["1.1.0", "1.2.0", "2.0.0", "2.1.0"]
    assert path.lts_lines == []


def test_a_request_can_not_say_which_releases_are_lts(
    proposal: upgrade.DeploymentPreflightRequest,
) -> None:
    """Only the candidate's own anchors, which its signed manifest records, say so."""
    request = proposal.model_dump(mode="json")
    claims = [
        {**request, "lts_lines": ["0.1"]},
        {**request, "source": {**request["source"], "lts": True}},
    ]
    for claim in claims:
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            upgrade.DeploymentPreflightRequest.model_validate(claim)


@pytest.mark.parametrize(
    ("candidate", "verdict", "intermediates", "reasons"),
    [
        ("0.3.0", "approved", [], []),
        ("0.5.0", "intermediates_required", ["0.3.0"], ["intermediate_release_required"]),
    ],
)
def test_the_preflight_approves_the_hop_to_the_next_lts_line_and_names_the_one_between(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
    candidate: str,
    verdict: str,
    intermediates: list[str],
    reasons: list[str],
) -> None:
    request = deployed(monkeypatch, settings, "0.1.4")
    first = migration_api.anchors()[0]
    later = lines((0, 1), (0, 2), (0, 3), (0, 4), (0, 5), lts={(0, 1), (0, 3), (0, 5)})[1:]
    monkeypatch.setattr(migration_api, "anchors", lambda: (replace(first, lts=True), *later))
    monkeypatch.setattr(upgrade, "__version__", candidate)
    report = upgrade.assess(request, TARGET)
    assert report.verdict == verdict, report
    assert report.version_path.intermediates == intermediates
    assert report.version_path.lts_lines == ["0.1", "0.3", "0.5"]
    assert [reason.code for reason in report.reasons] == reasons
    assert bool(report.approval) == (verdict == "approved")
    if intermediates:
        assert report.reasons[0].message == (
            "Preflight and apply 0.3.0 or a later 0.3 release before checking later hops."
        )


def test_management_report_repeats_without_database_changes(
    proposal: upgrade.DeploymentPreflightRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world()
    services.create(
        world.users["editor"], "acme/protein.Sample", world.project, {"label": "preflight"}
    )
    with monkeypatch.context() as source:
        source.setattr(
            registry, "installed", lambda: {"lock": "test-lock", "lockfile_sha256": SOURCE_LOCK}
        )
        recovery.prepare(SOURCE, "test operator")
    marker_before = list(AuditEvent.objects.values())
    entities_before = list(Entity.objects.values())
    revisions_before = MigrationRecorder(connection).applied_migrations()
    baseline_before = baseline.current()
    check = deploy.plugin_reports

    def read_only(*args: Any, **kwargs: Any) -> Any:
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_read_only")
            assert cursor.fetchone()[0] == "on"
        return check(*args, **kwargs)

    monkeypatch.setattr(deploy, "plugin_reports", read_only)
    monkeypatch.setattr(upgrade, "_database_size", Mock(side_effect=[100, 101]))
    request = tmp_path / "request.json"
    request.write_text(proposal.model_dump_json())

    def run() -> upgrade.DeploymentPreflightReport:
        output = StringIO()
        call_command("deployment_preflight", "--request", str(request), stdout=output)
        return upgrade.DeploymentPreflightReport.model_validate_json(output.getvalue())

    report = run()
    repeated = run()
    assert (report.capacity.database_bytes, repeated.capacity.database_bytes) == (100, 101)
    assert (report.capacity.required_bytes, repeated.capacity.required_bytes) == (200, 202)
    exclude = {"capacity": {"database_bytes", "required_bytes"}}
    assert report.model_dump(exclude=exclude) == repeated.model_dump(exclude=exclude)
    assert report.verdict == "approved", report
    assert report.source and report.source.build_revision == OLD_BUILD
    assert report.candidate and report.candidate.build_revision == NEW_BUILD
    assert report.source.version == report.candidate.version
    assert report.source_migration_revision and report.source_anchor
    assert report.capacity.status == "sufficient" and report.capacity.database_bytes
    assert report.plugins and all(item.status == "compatible" for item in report.plugins)
    assert [step.phase for step in report.migration_plan] == ["plugin_sync"]
    assert report.approval
    assert list(AuditEvent.objects.values()) == marker_before
    assert list(Entity.objects.values()) == entities_before
    assert MigrationRecorder(connection).applied_migrations() == revisions_before
    assert baseline.current() == baseline_before


@pytest.mark.parametrize(
    ("candidate_version", "verdict", "reasons"),
    [
        ("0.3.0.dev1", "intermediates_required", ["intermediate_release_required"]),
        ("0.0.1", "refused", ["unsupported_version_path"]),
        ("non-release", "incomplete", ["source_anchor_unavailable"]),
    ],
)
def test_version_path_outcomes(
    proposal: upgrade.DeploymentPreflightRequest,
    monkeypatch: pytest.MonkeyPatch,
    candidate_version: str,
    verdict: str,
    reasons: list[str],
) -> None:
    anchors = (
        *migration_api.anchors(),
        Anchor((0, 2), "0002_iki_0_2", {}),
        Anchor((0, 3), "0003_iki_0_3", {}),
    )
    monkeypatch.setattr(migration_api, "anchors", lambda: anchors)
    monkeypatch.setattr(upgrade, "__version__", candidate_version)
    report = upgrade.assess(proposal, TARGET)
    assert report.verdict == verdict, report
    assert [reason.code for reason in report.reasons] == reasons
    assert not report.approval
    if verdict == "intermediates_required":
        assert report.version_path.intermediates == ["0.1.0", "0.2.0"]


def test_plan_orders_core_before_plugins_and_needs_migration_space(
    proposal: upgrade.DeploymentPreflightRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor = MigrationExecutor(connection)
    graph = executor.loader.graph
    core = ("iki_core", "9999_core_change")
    plugin = ("acme__protein", "9999_plugin_change")

    # Insert pending steps after the real migrations already applied by the fixture.
    class Pending(migrations.Migration):
        operations: list[Operation] = [migrations.RunSQL(migrations.RunSQL.noop)]  # noqa: RUF012 - the stubs declare it per instance

    class CorePending(Pending):
        atomic = False

    for key, migration_type in ((core, CorePending), (plugin, Pending)):
        (tip,) = graph.leaf_nodes(key[0])
        migration = migration_type(key[1], key[0])
        graph.add_node(key, migration)
        graph.add_dependency(migration, key, tip)
        executor.loader.disk_migrations[key] = migration
    graph.add_dependency(graph.nodes[plugin], plugin, core)
    monkeypatch.setattr(deploy, "_executor", lambda: executor)
    report = upgrade.assess(proposal, TARGET)
    assert report.verdict == "incomplete", report
    assert report.capacity.required_bytes is None
    assert [(step.phase, step.migration) for step in report.migration_plan] == [
        ("core", core[1]),
        ("plugin_forward", plugin[1]),
        ("plugin_sync", None),
    ]
    assert not report.migration_plan[0].atomic
    assert report.migration_plan[0].operator_actions
    assert report.migration_plan[1].can_block
    assert proposal.capacity is not None
    measured = proposal.capacity.model_copy(update={"extra_required_bytes": 500})
    approved = upgrade.assess(proposal.model_copy(update={"capacity": measured}), TARGET)
    assert approved.verdict == "approved", approved
    assert approved.capacity.database_bytes is not None
    assert approved.capacity.required_bytes == 2 * approved.capacity.database_bytes + 500


def test_missing_and_inadequate_capacity(proposal: upgrade.DeploymentPreflightRequest) -> None:
    missing = upgrade.assess(proposal.model_copy(update={"capacity": None}), TARGET)
    assert missing.verdict == "incomplete"
    assert missing.capacity.status == "unavailable" and missing.capacity.required_bytes
    assert missing.capacity.available_bytes is None
    measured = upgrade.CapacityMeasurement(available_bytes=0, evidence="full data volume")
    refused = upgrade.assess(proposal.model_copy(update={"capacity": measured}), TARGET)
    assert refused.verdict == "refused"
    assert refused.capacity.status == "insufficient" and refused.capacity.available_bytes == 0


def test_timed_out_check(
    proposal: upgrade.DeploymentPreflightRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    def canceled(*args: object) -> None:
        raise DatabaseError("query canceled") from QueryCanceled()

    monkeypatch.setattr(deploy, "plugin_reports", canceled)
    report = upgrade.assess(proposal, TARGET)
    assert report.verdict == "incomplete"
    assert [reason.code for reason in report.reasons] == ["check_timed_out"]
    assert not report.approval


def test_incompatible_plugin_reports_deployed_records(
    proposal: upgrade.DeploymentPreflightRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world()
    made = services.create(
        world.users["editor"], "acme/protein.Sample", world.project, {"label": "preflight"}
    )
    deployed = registry.plugins()
    plugin = deployed["acme/protein"]
    sample = plugin.types["acme/protein.Sample"]
    fields = {**sample.fields, "purity": replace(sample.fields["purity"], required=True)}
    changed = replace(
        plugin, types={**plugin.types, sample.qualified_name: replace(sample, fields=fields)}
    )
    monkeypatch.setattr(registry, "plugins", lambda: {**deployed, plugin.name: changed})
    report = upgrade.assess(proposal, TARGET)
    assert report.verdict == "refused", report
    outcome = next(p for p in report.plugins if p.report.plugin == plugin.name)
    assert outcome.status == "incompatible"
    findings = {f.subject: f for row in outcome.report.types for f in row.findings}
    assert findings["purity"].count == 1
    assert isinstance(made.entity, Entity)
    assert made.entity.hrid in findings["purity"].examples


@pytest.mark.parametrize(
    "drift", ["revision", "candidate_image", "candidate_lock", "source_lock", "physical_plan"]
)
def test_apply_refuses_drift_before_recovery(
    proposal: upgrade.DeploymentPreflightRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
    drift: str,
    request: pytest.FixtureRequest,
) -> None:
    previous = upgrade.assess(proposal, TARGET)
    assert previous.approval, previous
    report = tmp_path / "preflight.json"
    report.write_text(previous.model_dump_json())
    if drift == "revision":
        recorder = MigrationRecorder(connection)
        recorder.record_applied("iki_anchors", "0219_unknown")
        request.addfinalizer(lambda: recorder.record_unapplied("iki_anchors", "0219_unknown"))
    elif drift == "candidate_image":
        settings.IKI_DEPLOYMENT_IMAGE = "sha256:" + "1" * 64
    elif drift == "candidate_lock":
        monkeypatch.setattr(registry, "installed", lambda: {"lockfile_sha256": "1" * 64})
    elif drift == "source_lock":
        baseline.keep()
    elif drift == "physical_plan":
        monkeypatch.setattr(conditions, "WORDS_SEARCHED", 99_999)
    authorize = Mock(side_effect=AssertionError("guard reached recovery after drift"))
    monkeypatch.setattr(recovery, "authorize", authorize)
    with pytest.raises(CommandError, match="Deployment preflight drift"):
        call_command(
            "migrate_deployment",
            "--operator",
            "Ada",
            "--no-grant",
            "--deployment-image",
            settings.IKI_DEPLOYMENT_IMAGE,
            "--deployment-preflight",
            str(report),
        )
    authorize.assert_not_called()


@pytest.mark.parametrize("available", [202, 200], ids=["still-fits", "outgrows-headroom"])
def test_apply_rechecks_capacity_after_database_growth(
    proposal: upgrade.DeploymentPreflightRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    available: int,
) -> None:
    size = Mock(side_effect=[100, 101])
    monkeypatch.setattr(upgrade, "_database_size", size)
    proposal.capacity = upgrade.CapacityMeasurement(
        available_bytes=available, evidence="test meter"
    )
    previous = upgrade.assess(proposal, TARGET)
    assert previous.verdict == "approved" and previous.approval
    assert previous.capacity.required_bytes == 200
    report = tmp_path / "preflight.json"
    report.write_text(previous.model_dump_json())

    authorize = Mock(return_value=None)
    migrate = Mock(return_value=DeployReport())
    monkeypatch.setattr(recovery, "authorize", authorize)
    monkeypatch.setattr(f"{COMMAND}.migrate_deployment", migrate)
    args = ("--no-grant", "--deployment-image", TARGET, "--deployment-preflight", str(report))
    if available == 202:
        call_command("migrate_deployment", "--operator", "Ada", *args)
        authorize.assert_called_once()
        migrate.assert_called_once()
    else:
        with pytest.raises(CommandError, match="Free at least 2 more bytes of usable headroom"):
            call_command("migrate_deployment", "--operator", "Ada", *args)
        authorize.assert_not_called()
        migrate.assert_not_called()
    assert size.call_count == 2


def test_approved_hop_requires_and_consumes_separate_recovery_evidence(
    proposal: upgrade.DeploymentPreflightRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    output = tmp_path / "preflight.json"
    with monkeypatch.context() as source:
        source.setattr(
            registry, "installed", lambda: {"lock": "test-lock", "lockfile_sha256": SOURCE_LOCK}
        )
        settings.IKI_BUILD_REVISION = OLD_BUILD
        marker = recovery.prepare(SOURCE, "test operator")
        source.setattr(
            recovery, "database_identity", lambda: ["restore", "192.0.2.4", "iki_isolated"]
        )
        evidence = recovery.verify(
            marker.pk, SOURCE, timezone.now().isoformat(), "backup", "archive", StringIO()
        )
    settings.IKI_BUILD_REVISION = NEW_BUILD
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(evidence.model_dump_json())
    monkeypatch.setattr(conditions, "WORDS_SEARCHED", 99_999)
    previous = upgrade.assess(proposal, TARGET)
    assert previous.approval, previous
    assert previous.physical_plan
    assert all(step.action == "replace" and step.concurrent for step in previous.physical_plan)
    (warning,) = previous.warnings
    assert warning.code == "word_index_build_timeout"
    assert "60-second statement limit" in warning.message
    assert "existing word index stays active" in warning.message
    output.write_text(previous.model_dump_json())
    applied = [physical.AppliedStep(step=step, elapsed_ms=1.25) for step in previous.physical_plan]
    migrate = Mock(return_value=DeployReport(synced=sync.Report(word_indexes=applied)))
    monkeypatch.setattr(f"{COMMAND}.migrate_deployment", migrate)
    args = ("--no-grant", "--deployment-image", TARGET, "--deployment-preflight", str(output))
    with pytest.raises(CommandError, match="needs an approved deployment preflight"):
        call_command(
            "migrate_deployment",
            "--operator",
            "Ada",
            "--no-grant",
            "--deployment-image",
            TARGET,
            "--recovery-evidence",
            str(evidence_path),
        )

    with pytest.raises(CommandError, match="No verified recovery point"):
        call_command("migrate_deployment", "--operator", "Ada", *args)
    migrate.assert_not_called()
    assert not AuditEvent.objects.filter(action=recovery.STARTED).exists()
    call_command(
        "migrate_deployment", "--operator", "Ada", *args, "--recovery-evidence", str(evidence_path)
    )
    migrate.assert_called_once()
    started = AuditEvent.objects.get(action=recovery.STARTED)
    assert started.data["word_index_plan"] == [
        step.model_dump(mode="json") for step in previous.physical_plan
    ]
    finished = AuditEvent.objects.filter(action=recovery.FINISHED).first()
    assert finished is not None
    assert finished.data["word_indexes"] == [item.model_dump(mode="json") for item in applied]
    with pytest.raises(CommandError, match="preflight drift"):
        call_command(
            "migrate_deployment",
            "--operator",
            "Ada",
            *args,
            "--recovery-evidence",
            str(evidence_path),
        )
    migrate.assert_called_once()


def test_rest_is_operator_scoped_and_read_only(
    proposal: upgrade.DeploymentPreflightRequest,
) -> None:
    world = build_world()
    path = "/deployment/preflight"
    data = proposal.model_dump(mode="json")
    for who, scope in (("editor", "read admin"), ("org_admin", "read"), ("org_admin", "admin")):
        _, tokens = signed_in_token(world, who, scope=scope)
        assert bearer(tokens["access_token"], "POST", path, data).status_code == 403
    _, tokens = signed_in_token(world, "org_admin", scope="read admin")
    access_token = tokens["access_token"]
    assert bearer(access_token, "POST", path, data).status_code == 403
    for project in (world.project, world.archived):
        ProjectMembership.objects.create(
            project=project,
            user=world.users["org_admin"],
            role=ProjectRole.VIEWER,
        )
    DeploymentMode.objects.update_or_create(pk=1, defaults={"reason": "scheduled maintenance"})
    before = list(AuditEvent.objects.values())
    result = bearer(access_token, "POST", path, data)
    assert result.status_code == 200, result.content
    assert result["Cache-Control"] == "private, no-store"
    assert (
        upgrade.DeploymentPreflightReport.model_validate_json(result.content).verdict == "approved"
    )
    assert list(AuditEvent.objects.values()) == before


@pytest.mark.parametrize("major", [16, 19])
def test_refuses_database_outside_the_supported_major_window(
    proposal: upgrade.DeploymentPreflightRequest, monkeypatch: pytest.MonkeyPatch, major: int
) -> None:
    monkeypatch.setattr(postgres_version, "read_major", lambda cursor: major)
    report = upgrade.assess(proposal, TARGET)
    assert report.verdict == "refused"
    assert report.postgres_major == major
    assert report.approval is None
    assert [reason.code for reason in report.reasons] == ["unsupported_postgres_major"]


def test_framework_version_refusal_still_reports_the_major(
    proposal: upgrade.DeploymentPreflightRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rejected() -> None:
        raise postgres_version.UnsupportedPostgreSQLVersionError(14)

    monkeypatch.setattr(upgrade, "snapshot", rejected)
    report = upgrade.assess(proposal, TARGET)
    assert report.verdict == "refused"
    assert report.postgres_major == 14


@pytest.mark.parametrize(
    ("version", "remove_roles", "requirement", "refusal"),
    [
        ("3.1.0", False, ">=3,<4", None),
        ("3.1.0", True, ">=3,<4", "release 4.0.0"),
        ("4.0.0", False, ">=3,<4", "acme/prediction requires acme/protein >=3,<4"),
        ("4.0.0", True, ">=3", "Cap the range with `<4`"),
    ],
)
def test_preflight_checks_only_the_provider_changed(
    proposal: upgrade.DeploymentPreflightRequest,
    monkeypatch: pytest.MonkeyPatch,
    version: str,
    remove_roles: bool,
    requirement: str,
    refusal: str | None,
) -> None:
    deployed = registry.plugins()
    provider = deployed["acme/protein"]
    consumer = replace(
        deployed["acme/prediction"], dependency_versions={provider.name: requirement}
    )
    before = {**deployed, consumer.name: consumer}
    PluginBaseline.objects.filter(pk=1).update(
        manifests={name: plugin_to_dict(plugin) for name, plugin in before.items()}
    )
    candidate = replace(provider, version=version, roles={} if remove_roles else provider.roles)
    monkeypatch.setattr(registry, "plugins", lambda: {**before, provider.name: candidate})

    report = upgrade.assess(proposal, TARGET)
    if refusal is None:
        assert report.verdict == "approved", report
        assert report.approval
        return
    assert report.verdict == "refused", report
    assert not report.approval
    (reason,) = report.reasons
    assert reason.code == "plugin_dependency_incompatible"
    assert refusal in reason.message
    if remove_roles:
        assert "removed role acme/protein.qa" in reason.message
    with pytest.raises(deploy.DependencyCompatibilityError) as exc:
        deploy.migrate_deployment()
    assert refusal in str(exc.value)
