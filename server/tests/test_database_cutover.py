from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone
from psycopg import sql

from iki_server.audit import log as audit
from iki_server.core import (
    cutover_data,
    database_cutover,
    db_roles,
    read_only,
    recovery,
    recovery_mode,
    restore,
)
from iki_server.core.models import UsageJournal
from iki_server.entities import registry
from iki_server.plugins.models import PluginBaseline

pytestmark = pytest.mark.django_db(transaction=True)
IMAGE = f"iki.example/server@sha256:{'a' * 64}"


@pytest.fixture
def sealed(settings: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> database_cutover.Seal:
    settings.IKI_DEPLOYMENT_IMAGE = IMAGE
    settings.IKI_BUILD_REVISION = "1" * 40
    lock = {"lock": {"plugins": []}, "lockfile_sha256": "2" * 64}
    monkeypatch.setattr(registry, "installed", lambda: lock)
    monkeypatch.setattr(cutover_data, "require_fence", lambda **_: None)
    PluginBaseline.objects.update_or_create(pk=1, defaults={"revision": "2" * 64, "manifests": {}})
    UsageJournal.objects.get_or_create(pk=1)
    recovery.finish(None, IMAGE)
    point = recovery.prepare(IMAGE, "operator")
    with monkeypatch.context() as clone:
        clone.setattr(recovery, "database_identity", lambda: ["clone", "192.0.2.9", "restore"])
        evidence = recovery.verify(
            point.pk, IMAGE, timezone.now().isoformat(), "backup", "manifest", StringIO()
        )
    read_only.set_mode(enabled=True, explanation="Move database", operator="operator")
    recovery_mode.enable(operator="operator", explanation="Move database")
    filename = tmp_path / "evidence.json"
    filename.write_text(evidence.model_dump_json())
    path = tmp_path / "seal.json"
    stdout = StringIO()
    call_command(
        "database_cutover",
        "seal",
        "--recovery-evidence",
        str(filename),
        "--operator",
        "operator",
        "--seal-output",
        str(path),
        stdout=stdout,
    )
    report = database_cutover.Report.model_validate_json(stdout.getvalue())
    assert report.verdict == "passed"
    seal = database_cutover.read_seal(path)
    assert report.marker == seal.marker
    assert report.usage == seal.state.usage
    return seal


def test_verification_binds_position_and_copied_state(
    sealed: database_cutover.Seal, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = sealed.source.model_copy(update={"name": "target", "oid": sealed.source.oid + 1})
    monkeypatch.setattr(database_cutover.Database, "current", lambda: target)
    lagging = database_cutover.Report(
        operation="verify",
        copy_position=database_cutover.CopyPosition(
            reference="from-source", reached_source_lsn="0/0"
        ),
    )
    with pytest.raises(cutover_data.CutoverError) as caught:
        database_cutover.check(lagging, sealed, 60, isolated=True)
    assert caught.value.code == "target_behind"
    assert lagging.destination == target
    assert lagging.approval is None

    report = database_cutover.Report(
        operation="verify",
        copy_position=database_cutover.CopyPosition(
            reference="from-source", reached_source_lsn=sealed.source_lsn
        ),
    )
    database_cutover.check(report, sealed, 60, isolated=True)
    assert report.approval
    approval = tmp_path / "report.json"
    approval.write_text(report.model_dump_json())

    monkeypatch.setattr(cutover_data, "require_read_only_role", lambda: None)
    database_cutover.ready(approval)
    with override_settings(IKI_BUILD_REVISION="3" * 40):
        with pytest.raises(cutover_data.CutoverError) as caught:
            database_cutover.ready(approval)
        assert caught.value.code == "build_drift"

    approval.write_text(report.model_copy(update={"copy_position": None}).model_dump_json())
    with pytest.raises(cutover_data.CutoverError) as caught:
        database_cutover.ready(approval)
    assert caught.value.code == "invalid_approval"
    approval.write_text(report.model_dump_json())
    confirmed = database_cutover.Report(operation="confirm")
    database_cutover.confirm(confirmed, sealed, approval, 60)
    assert confirmed.verdict == "passed"

    event = audit.record("deployment.recovery_evidence_checked")
    drifted = database_cutover.Report(operation="confirm")
    with pytest.raises(cutover_data.CutoverError) as caught:
        database_cutover.confirm(drifted, sealed, approval, 60)
    assert caught.value.code == "state_mismatch"
    assert [found.action for found in drifted.later_audit_writes] == [event.action]
    assert drifted.later_audit_writes[0].id == event.pk

    monkeypatch.setattr(database_cutover.Database, "current", lambda: sealed.source)
    with pytest.raises(cutover_data.CutoverError) as caught:
        database_cutover.ready(approval)
    assert caught.value.code == "endpoint_mismatch"


def test_stale_or_tampered_seal_cannot_be_used(
    sealed: database_cutover.Seal, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "seal.json"
    path.write_text(sealed.model_copy(update={"source_lsn": "F/F"}).model_dump_json())
    with pytest.raises(cutover_data.CutoverError) as caught:
        database_cutover.read_seal(path)
    assert caught.value.code == "seal_signature"

    path.write_text(sealed.model_dump_json())
    later = timezone.now() + timedelta(days=2)
    monkeypatch.setattr(timezone, "now", lambda: later)
    with pytest.raises(cutover_data.CutoverError) as caught:
        database_cutover.read_seal(path)
    assert caught.value.code == "stale_evidence"


def test_readiness_refuses_a_role_that_can_write() -> None:
    with pytest.raises(cutover_data.CutoverError) as caught:
        cutover_data.require_read_only_role()
    assert caught.value.code == "web_role_can_write"


def test_seal_refuses_a_session_left_open() -> None:
    # Keep the database setting change in a rollback-only transaction for this test.
    late = connection.copy()
    try:
        late.ensure_connection()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("ALTER DATABASE {} SET default_transaction_read_only = on")
                .format(sql.Identifier(str(connection.settings_dict["NAME"])))
                .as_string()
            )
            cursor.execute("SET LOCAL default_transaction_read_only = on")
            with pytest.raises(cutover_data.CutoverError) as caught:
                cutover_data.require_fence()
            assert caught.value.code == "sessions_active"
            transaction.set_rollback(True)
    finally:
        late.close()


def test_file_evidence_refuses_a_replaced_object_version(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("schema", "encryption"):
        monkeypatch.setattr(restore, name, lambda: restore.Check("complete"))

    def files(**options: Any) -> restore.Check:
        stored = restore.Stored("file", "s3://fixture/object", "saved-version", 10, "a" * 64)
        options["keep_version"](stored, "current-version")
        return restore.Check("files", checked=1)

    monkeypatch.setattr(restore, "files", files)
    with pytest.raises(cutover_data.CutoverError) as caught:
        database_cutover._file_evidence()
    assert caught.value.code == "file_version_mismatch"


def test_preview_role_cannot_inherit_function_execution_from_public() -> None:
    # A new login with SELECT still inherits PUBLIC grants, including to functions.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE cutover_test_reader")
        cursor.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO cutover_test_reader")
        cursor.execute(
            "CREATE FUNCTION cutover_public_definer() RETURNS integer "
            "LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'"
        )
        cursor.execute("SET LOCAL ROLE cutover_test_reader")
        with pytest.raises(cutover_data.CutoverError) as caught:
            cutover_data.require_read_only_role()
        assert caught.value.code == "web_role_can_write"
        cursor.execute("RESET ROLE")
        cursor.execute(
            "SELECT p.oid::regprocedure::text FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE p.prosecdef AND n.nspname IN ('public', 'iki_views')"
        )
        for (function,) in cursor.fetchall():
            cursor.execute(
                sql.SQL("REVOKE EXECUTE ON FUNCTION {} FROM PUBLIC")
                .format(sql.SQL(function))
                .as_string()
            )
        cursor.execute("SET LOCAL ROLE cutover_test_reader")
        cutover_data.require_read_only_role()
        # The preview pod must also pass ordinary role readiness with SELECT alone.
        assert db_roles.problems() == []
        transaction.set_rollback(True)
