"""The attribution policy covers every Iki management command."""

from typing import Any

import pytest
from django.core.management import get_commands, load_command_class
from django.core.management.base import CommandError

from iki_server.audit import log as audit
from iki_server.audit.commands import OperatorCommand, ServiceCommand
from iki_server.audit.models import AuditEvent

OPERATORS = {
    "apply_standby_release",
    "replay_standby_migrations",
    "capture_standby_seed",
    "configure_standby_publisher",
    "standby_subscription",
    "verify_recovery_standby",
    "seal_standby_marker",
    "recovery_sequence_watermark",
    "setup_link",
    "owner_link",
    "operator_bootstrap",
    "create_registration_token",
    "rotate_encryption",
    "signing_key",
    "sync_plugins",
    "grant_app_privileges",
    "migrate_deployment",
    "load_samples",
}
SERVICES = {
    "observe_recovery_standby",
    "poll_recovery_authority",
    "maintain",
    "verify_records",
    "provision",
    "tasks",
    "clear_expired_sessions",
    "collect_backup_health",
    "index_notebook_search",
    "load_performance_seed",
    "setup_storage",
}
# These take the operator from their own report or a specific subcommand.
ATTRIBUTED = {
    "standby_drain",
    "recovery_journal",
    "check_restore",
    "database_cutover",
    "prepare_recovery_point",
    "read_only_mode",
    "record_backup",
    "record_restore_drill",
    "record_restore_test",
    "record_settings_change",
    "record_upgrade",
    "record_usage_revision",
    "recovery_mode",
    "restore_file_versions",
    "rollback_point",
    "verify_rollback",
}
OTHER = {
    "plan_standby_wal",
    "reconcile_audit",
    "report_source_writes",
    "bundle_key",
    "check_settings",
    "deployment_preflight",
    "egress_proxy",
    "export_plugin_baseline",
    "openapi",
    "serve",
    "usage_export",
    "verify_bundle",
    "verify_imported_history",
    "verify_recovery_point",
    "wait_for_database",
}


def test_every_iki_command_has_an_attribution_policy() -> None:
    commands = {name for name, app in get_commands().items() if app.startswith("iki_server.")}
    assert commands == OPERATORS | SERVICES | ATTRIBUTED | OTHER


@pytest.mark.django_db
@pytest.mark.parametrize("name", sorted(OPERATORS | SERVICES))
def test_command_context(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    command = load_command_class(get_commands()[name], name)

    def operation(*args: object, **kwargs: Any) -> None:
        with audit.cli():
            audit.record("encryption.rotated")

    monkeypatch.setattr(command, "handle", operation)
    options: dict[str, Any] = {
        "skip_checks": True,
        "force_color": False,
        "no_color": False,
        "rotate": True,
    }
    if name in OPERATORS:
        assert isinstance(command, OperatorCommand)
        assert command.create_parser("iki-server", name).get_default("operator") is None
        with pytest.raises(CommandError, match="--operator"):
            command.execute(operator="  ", **options)
        command.execute(operator=" Ada ", **options)
        label = "Ada"
    else:
        assert isinstance(command, ServiceCommand)
        command.execute(**options)
        label = command.service
    event = AuditEvent.objects.get(action="encryption.rotated")
    assert (event.actor_label, event.via) == (label, "cli" if name in OPERATORS else "system")
