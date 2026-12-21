"""Recovery control records bracket commands without including their arguments."""

import json
from collections.abc import Iterator
from datetime import datetime
from io import StringIO
from unittest.mock import MagicMock, call, patch
from uuid import UUID

import pytest
from django.core.management import CommandError, call_command, get_commands, load_command_class
from django.test import override_settings

from iki_server.core import recovery_authority as journal
from iki_server.core import standby_credentials, standby_transport
from iki_server.core import standby_operations as operations
from iki_server.core.management.commands import standby_subscription as subscription

LOCATION = {"bucket": "recovery", "key": "authority", "region": "region"}
CONFIG = {"provider": "aws", **LOCATION}
OPERATOR = "Standby operator"


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, bytes]]:
    objects: dict[str, bytes] = {}

    def create(config: dict[str, str], key: str, data: bytes) -> None:
        assert config == CONFIG
        assert key not in objects
        objects[key] = data

    monkeypatch.setattr(operations, "_create", create)
    monkeypatch.setattr(operations, "_keys", lambda *args: iter(objects))
    with override_settings(IKI_BACKUP_HEALTH={"provider": "aws", "authority": LOCATION}):
        yield objects


def check_pair(log: dict[str, bytes], step: str, outcome: str) -> None:
    start, finish = [json.loads(data) for data in log.values()]
    identity = UUID(start["operation_id"])
    assert list(log) == [
        f"authority.operations/{identity}/{name}.json" for name in ("intent", "outcome")
    ]
    for record, status in [(start, "started"), (finish, outcome)]:
        assert datetime.fromisoformat(record["at"]).tzinfo
        assert record == {
            "operation_id": str(identity),
            "operator": OPERATOR,
            "step": step,
            "at": record["at"],
            "outcome": status,
        }


@pytest.mark.parametrize(
    "step",
    [
        "configure_standby_publisher",
        "capture_standby_seed",
        "seal_standby_marker",
        "verify_recovery_standby",
        "apply_standby_release",
        "replay_standby_migrations",
        "standby_subscription issue-publisher",
        "standby_subscription create-seed",
        "standby_subscription start-seed",
        "standby_subscription detach",
        "standby_subscription rotate-publisher",
        "standby_drain begin",
        "standby_drain abort",
        "standby_drain promote",
        "standby_drain end",
        "read_only_mode enable",
        "read_only_mode disable",
        "recovery_mode enable",
        "recovery_mode disable",
        "recovery_sequence_watermark publish",
        "recovery_sequence_watermark restore",
    ],
)
def test_every_control_brackets_its_sql(step: str, log: dict[str, bytes]) -> None:
    name, _, action = step.partition(" ")
    command = load_command_class(get_commands()[name], name)
    options = {"operator": OPERATOR}
    if action:
        options["mode" if name.endswith("_mode") else "action"] = action
    # Refuse the intent at the storage boundary, before the handler can run.
    with (
        patch.object(operations, "_create", side_effect=OSError("private DSN")) as create,
        pytest.raises(CommandError, match="No SQL was run"),
    ):
        command.handle(**options)
    create.assert_called_once()
    assert json.loads(create.call_args.args[2])["step"] == step
    assert not log


def capture() -> None:
    call_command(
        "capture_standby_seed",
        "--operator",
        OPERATOR,
        "--slot",
        "private",
        "--publication",
        "private",
        "--clock-error-ms",
        "100",
    )


def test_intent_failure_refuses_sql(log: dict[str, bytes]) -> None:
    with (
        patch.object(operations, "_create", side_effect=OSError("private")),
        patch("iki_server.core.standby_transport.require_operator") as sql,
    ):
        with pytest.raises(CommandError, match="No SQL was run"):
            capture()
        sql.assert_not_called()
    assert not log


def test_sql_failure_records_only_the_outcome(log: dict[str, bytes]) -> None:
    with (
        patch.object(standby_transport, "require_operator"),
        patch("iki_server.core.standby_seed.capture", side_effect=RuntimeError("private DSN")),
        pytest.raises(RuntimeError, match="private DSN"),
    ):
        capture()
    check_pair(log, "capture_standby_seed", "failed")


@pytest.mark.parametrize("crash", [True, False])
def test_unfinished_is_visible_to_the_next_command(log: dict[str, bytes], crash: bool) -> None:
    def interrupt(*args: object, **kwargs: object) -> MagicMock:
        assert len(log) == 1
        if crash:
            raise KeyboardInterrupt
        return MagicMock(
            before=MagicMock(marker="first", commit_lsn=1),
            after=MagicMock(marker="last", end_lsn=3),
            origin_lsn=2,
            slot_consistent_lsn=0,
            restore_at=MagicMock(isoformat=lambda: "then"),
        )

    create = operations._create

    def fail_outcome(config: dict[str, str], key: str, data: bytes) -> None:
        if key.endswith("outcome.json"):
            raise OSError("private DSN")
        create(config, key, data)

    with (
        patch.object(operations, "_create", side_effect=fail_outcome),
        patch("iki_server.core.standby_transport.require_operator"),
        patch("iki_server.core.standby_seed.capture", side_effect=interrupt),
        pytest.raises(KeyboardInterrupt if crash else CommandError),
    ):
        capture()
    assert len(log) == 1
    identity = json.loads(next(iter(log.values())))["operation_id"]
    warnings = StringIO()
    with patch.object(
        journal,
        "read_version",
        return_value=(journal.Authority(generation="old", deposed=set()), "v"),
    ):
        call_command(
            "recovery_journal",
            "aws",
            "recovery",
            "authority",
            "read",
            "--region",
            "region",
            stderr=warnings,
        )
    assert f"{identity} started, outcome unknown" in warnings.getvalue()
    assert "private" not in warnings.getvalue()


def test_create_only_and_paginated_pending_lookup() -> None:
    with patch.object(journal, "_s3") as aws:
        client = aws.return_value
        client.get_paginator.return_value.paginate.return_value = [
            {},
            {"Contents": [{"Key": "p/a"}]},
            {"Contents": [{"Key": "p/b"}]},
        ]
        assert list(operations._keys(CONFIG, "p/")) == ["p/a", "p/b"]
        operations._create(CONFIG, "p/a", b"data")
        assert client.put_object.call_args.kwargs["IfNoneMatch"] == "*"
    with patch.object(journal, "_google_session") as gcp:
        session = gcp.return_value.__enter__.return_value
        session.get.return_value.json.side_effect = [
            {"nextPageToken": "more"},
            {"items": [{"name": "p/a"}]},
        ]
        config = {**CONFIG, "provider": "gcp"}
        assert list(operations._keys(config, "p/")) == ["p/a"]
        assert session.get.call_args.kwargs["params"]["pageToken"] == "more"
        operations._create(config, "p/a", b"data")
        assert session.post.call_args.kwargs["params"]["ifGenerationMatch"] == "0"


def test_issue_publisher_sql_and_order(log: dict[str, bytes]) -> None:
    with (
        patch.object(subscription, "connections") as connections,
        patch.object(subscription, "Cursor") as cursor,
        patch.object(subscription, "transaction"),
        patch.object(standby_credentials, "issue", return_value=("private", "version")),
        patch.object(standby_transport, "require_operator"),
        patch.object(standby_transport, "check_source"),
        patch.object(standby_transport, "grant_publisher_policy_check") as policy,
    ):
        source = connections.__getitem__.return_value
        source.connection.pgconn.encrypt_password.return_value = b"verifier"
        control = source.cursor.return_value.__enter__.return_value
        control.fetchone.side_effect = [(True,), ("0", "0")]
        update = cursor.return_value.__enter__.return_value
        calls = MagicMock()
        calls.attach_mock(control.execute, "query")
        calls.attach_mock(update.execute, "execute")
        calls.attach_mock(policy, "grant")

        def before_sql(*args: object) -> None:
            assert len(log) == 1

        control.execute.side_effect = before_sql
        call_command(
            "standby_subscription",
            "--operator",
            OPERATOR,
            "issue-publisher",
            "--provider",
            "aws",
            "--secret",
            "private",
            "--role",
            "role",
        )
        assert calls.mock_calls == [
            call.query(
                "SELECT rolcanlogin "
                "AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls) "
                "AND (rolreplication OR EXISTS (SELECT FROM pg_roles r "
                "WHERE r.rolname = 'rds_replication' AND pg_has_role(p.oid, r.oid, 'MEMBER'))) "
                "AND NOT EXISTS (SELECT FROM pg_roles r WHERE r.rolname IN "
                "('rds_iam', 'cloudsqliamuser', 'cloudsqliamserviceaccount', 'cloudsqlsuperuser') "
                "AND pg_has_role(p.oid, r.oid, 'MEMBER')) FROM pg_roles p WHERE p.rolname = %s",
                ["role"],
            ),
            call.query(
                "SELECT current_setting('log_parameter_max_length'), "
                "current_setting('log_parameter_max_length_on_error')"
            ),
            call.execute("SELECT set_config('iki.publisher_role', %s, true)", ["role"]),
            call.execute("SELECT set_config('iki.publisher_verifier', %s, true)", ["verifier"]),
            call.execute(
                """
                        DO $issue$
                        BEGIN
                            EXECUTE format('ALTER ROLE %I PASSWORD %L',
                                current_setting('iki.publisher_role'),
                                current_setting('iki.publisher_verifier'));
                        EXCEPTION WHEN OTHERS THEN
                            RAISE EXCEPTION 'Could not set the publisher login verifier.';
                        END $issue$
                        """
            ),
            call.grant(update, "role", "aws"),
        ]
    check_pair(log, "standby_subscription issue-publisher", "succeeded")
