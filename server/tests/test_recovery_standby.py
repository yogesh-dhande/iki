"""The WAL reserve and the quiet-window seed boundary used on both clouds."""

import base64
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import boto3
import psycopg
import pytest
from botocore.exceptions import ClientError
from psycopg import Cursor, OperationalError, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.errors import InsufficientPrivilege, UndefinedFunction

from iki_server.core import standby_credentials, standby_subscription, standby_transport
from iki_server.core.recovery_standby import MIB, SeedBoundary, SeedCommit, WalReserve
from iki_server.core.standby_subscription import _suppress_conninfo_logging, create_seed


def test_wal_reserve_uses_the_measured_rate_and_the_longer_seed_horizon() -> None:
    reserve = WalReserve.plan(
        busiest_72h_bytes=72 * 3600 * 2 * MIB,
        planned_bytes_per_second=MIB,
        forecast_seed_and_retry=timedelta(hours=80),
        burst_bytes=100 * MIB,
        checkpoint_bytes=50 * MIB,
        provider_min_mib=102_400,
        provider_max_mib=10_485_760,
    )
    assert reserve.horizon == timedelta(hours=80)
    assert reserve.slot_keep_mib == 576_150
    assert reserve.source_headroom_bytes == 576_200 * MIB
    assert reserve.alert(288_075 * MIB - 1) is None
    assert reserve.alert(288_075 * MIB) == "warning"
    assert reserve.alert(reserve.slot_keep_mib * MIB * 3 // 4) == "critical"


def test_wal_reserve_fails_when_the_provider_cannot_hold_a_long_weekend() -> None:
    with pytest.raises(ValueError, match="cannot cover"):
        WalReserve.plan(
            busiest_72h_bytes=0,
            planned_bytes_per_second=3 * MIB,
            forecast_seed_and_retry=timedelta(),
            burst_bytes=0,
            checkpoint_bytes=0,
            provider_min_mib=102_400,
            provider_max_mib=200_000,
        )


def _commit(name: str, second: int, lsn: int) -> SeedCommit:
    return SeedCommit(name, datetime(2026, 12, 10, second=second, tzinfo=UTC), lsn, lsn + 32)


def test_seed_boundary_uses_the_commit_end_and_checks_both_markers() -> None:
    before, after = _commit("before", 5, 32), _commit("after", 15, 128)
    boundary = SeedBoundary.choose(
        before, after, slot_consistent_lsn=16, max_clock_error=timedelta(milliseconds=400)
    )
    assert boundary.restore_at.second == 7
    assert boundary.origin_lsn == 64
    boundary.verify(restored_markers={"before"}, first_applied=after)

    with pytest.raises(ValueError, match="restored database"):
        boundary.verify(restored_markers={"before", "after"}, first_applied=after)
    with pytest.raises(ValueError, match="first applied"):
        boundary.verify(restored_markers={"before"}, first_applied=before)


def test_seed_boundary_refuses_a_short_window_or_a_slot_created_too_late() -> None:
    before, after = _commit("before", 5, 32), _commit("after", 7, 128)
    with pytest.raises(ValueError, match="too short"):
        SeedBoundary.choose(before, after, slot_consistent_lsn=32, max_clock_error=timedelta())
    with pytest.raises(ValueError, match="ordered boundary"):
        SeedBoundary.choose(before, after, slot_consistent_lsn=100, max_clock_error=timedelta())


def test_subscription_bootstrap_uses_preconfigured_rds_logging_defaults() -> None:
    cursor = Mock(spec=Cursor)
    cursor.fetchone.side_effect = [("0",), ("0",), ("none",)]

    _suppress_conninfo_logging(cursor)

    assert [call.args[0] for call in cursor.execute.call_args_list] == [
        "SELECT current_setting(%s)",
        "SELECT current_setting(%s)",
        "SELECT current_setting('pgaudit.log', true)",
    ]


def test_cloud_sql_bootstrap_keeps_configured_auditing_with_literals_masked() -> None:
    cursor = Mock(spec=Cursor)
    cursor.fetchone.side_effect = [("0",), ("0",), ("ddl,role",), ("on", "off")]

    _suppress_conninfo_logging(cursor)

    assert len(cursor.execute.call_args_list) == 4
    assert all(
        call.args[0].startswith("SELECT current_setting") for call in cursor.execute.call_args_list
    )


@pytest.mark.parametrize(
    "conninfo",
    [
        "host=publisher password=dummy sslmode=verify-full",
        "host=publisher password=dummy sslmode=require channel_binding=require sslrootcert=/ca.pem",
        "host=publisher password=dummy sslmode=verify-full "
        "channel_binding=require sslrootcert=system",
        "host=publisher password=dummy sslmode=verify-full channel_binding=require",
        "host=publisher sslmode=verify-full channel_binding=require sslrootcert=/ca.pem",
    ],
)
def test_subscription_refuses_unbound_or_unencrypted_credentials(conninfo: str) -> None:
    with pytest.raises(ValueError, match="hostname verification, a pinned CA"):
        create_seed("standby", slot="seed", publication="data", conninfo=conninfo, ca_sha256="")


def test_operator_checks_the_ca_pin_before_connecting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ca = tmp_path / "server-ca.pem"
    ca.write_bytes(b"CA")
    database = Mock()
    database.get_connection_params.return_value = {
        "sslmode": "verify-full",
        "channel_binding": "require",
        "sslrootcert": str(ca),
    }
    database.settings_dict = {"IKI_SSLROOTCERT_SHA256": "0" * 64}
    monkeypatch.setattr(standby_transport, "connections", {"default": database})
    with pytest.raises(ValueError, match="pinned SHA-256"):
        standby_transport.require_operator("default")
    database.ensure_connection.assert_not_called()
    database.settings_dict["IKI_SSLROOTCERT_SHA256"] = sha256(ca.read_bytes()).hexdigest()
    standby_transport.require_operator("default")
    database.ensure_connection.assert_called_once_with()


_PUBLISHER = (
    "host=writer.internal hostaddr=10.2.0.10 sslrootcert=/operator.pem "
    "sslmode=verify-full channel_binding=require require_auth=scram-sha-256"
)


@pytest.mark.parametrize(
    ("provider", "encryption", "flag", "accepted"),
    [
        ("aws", "scram-sha-256", "scram-sha-256", True),
        ("aws", "md5", "md5", False),
        ("gcp", "scram-sha-256", "off", True),
        ("gcp", "scram-sha-256", "on", False),
    ],
)
def test_publisher_requires_scram_configuration(
    provider: str, encryption: str, flag: str, accepted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    rds_policy = Mock()
    monkeypatch.setattr(standby_transport, "_check_rds_policy", rds_policy)
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = (
        encryption == "scram-sha-256" and (flag == "off" if provider == "gcp" else True),
    )
    if accepted:
        standby_transport.check_source(connection, provider)
    else:
        with pytest.raises(ValueError, match="SCRAM password settings"):
            standby_transport.check_source(connection, provider)
    if accepted and provider == "aws":
        rds_policy.assert_called_once_with(connection.info.host)
    else:
        rds_policy.assert_not_called()
    statement = connection.execute.call_args.args[0].as_string()
    assert "current_setting('password_encryption') = 'scram-sha-256'" in statement
    assert ("cloudsql.allow_passwordless_local_connections" in statement) == (provider == "gcp")


@pytest.mark.parametrize("provider", ["aws", "gcp"])
def test_managed_publisher_can_check_policy_without_reading_protected_settings(
    _postgres_url: str, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    suffix = uuid4().hex[:10]
    source_admin = f"iki_test_source_admin_{suffix}"
    publisher = f"iki_test_publisher_{suffix}"
    guest = f"iki_test_guest_{suffix}"
    flag = "cloudsql.allow_passwordless_local_connections"
    password = base64.urlsafe_b64encode(b"p" * 32).decode().rstrip("=")
    conninfo = make_conninfo(_PUBLISHER, password=password)

    with (
        psycopg.connect(_postgres_url, autocommit=True) as admin,
        admin.transaction(force_rollback=True),
        admin.cursor() as cursor,
    ):
        for role in (source_admin, publisher, guest):
            cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
        cursor.execute(
            sql.SQL("GRANT CREATE ON SCHEMA public TO {}").format(sql.Identifier(source_admin))
        )
        cursor.execute(
            sql.SQL("GRANT pg_read_all_settings TO {}").format(sql.Identifier(source_admin))
        )
        cursor.execute("SET LOCAL password_encryption = 'scram-sha-256'")
        cursor.execute("SELECT set_config(%s, 'off', true)", [flag])
        with pytest.raises(ValueError, match="managed source administrator"):
            standby_transport.grant_publisher_policy_check(cursor, publisher, provider)
        cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(source_admin)))
        cursor.execute("SET LOCAL search_path = public")
        standby_transport.grant_publisher_policy_check(cursor, publisher, provider)
        cursor.execute("SHOW search_path")
        assert cursor.fetchone() == ("pg_catalog, pg_temp",)
        cursor.execute("""
            SELECT pg_get_userbyid(proowner), pronargs, prorettype = 'boolean'::regtype,
                prosecdef, proconfig
            FROM pg_proc WHERE oid = 'public.iki_standby_scram_policy()'::regprocedure
            """)
        assert cursor.fetchone() == (
            source_admin,
            0,
            True,
            True,
            ["search_path=pg_catalog, pg_temp"],
        )
        cursor.execute("""
            SELECT grantee::regrole::text
            FROM pg_proc CROSS JOIN LATERAL aclexplode(proacl)
            WHERE pg_proc.oid = 'public.iki_standby_scram_policy()'::regprocedure
                AND privilege_type = 'EXECUTE'
            """)
        assert {row[0] for row in cursor.fetchall()} == {source_admin, publisher}
        cursor.execute("RESET ROLE")

        monkeypatch.setattr(standby_transport, "pinned_ca", Mock())
        monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kw: nullcontext(admin))
        rds_policy = Mock()
        monkeypatch.setattr(standby_transport, "_check_rds_policy", rds_policy)
        monkeypatch.setattr(
            standby_transport,
            "check_source",
            Mock(side_effect=InsufficientPrivilege(f'permission denied to examine "{flag}"')),
        )

        cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(guest)))
        with (
            pytest.raises(ValueError, match="Could not read the verified publisher's SCRAM policy"),
            admin.transaction(),
        ):
            standby_transport.check_publisher(conninfo, ca_sha256="pin", provider=provider)

        cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(publisher)))
        with pytest.raises(InsufficientPrivilege), admin.transaction():
            cursor.execute("SHOW data_directory")
        with pytest.raises(InsufficientPrivilege), admin.transaction():
            cursor.execute("SELECT pg_read_file('PG_VERSION')")
        with pytest.raises(UndefinedFunction), admin.transaction():
            cursor.execute("SELECT public.iki_standby_scram_policy('data_directory')")
        standby_transport.check_publisher(conninfo, ca_sha256="pin", provider=provider)
        cursor.execute("SELECT current_user")
        assert cursor.fetchone() == (publisher,)
        if provider == "aws":
            rds_policy.assert_called_once_with(admin.info.host)
        else:
            rds_policy.assert_not_called()

        cursor.execute("RESET ROLE")
        if provider == "gcp":
            cursor.execute("SELECT set_config(%s, 'on', true)", [flag])
        else:
            cursor.execute("SET LOCAL password_encryption = 'md5'")
        cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(publisher)))
        with pytest.raises(ValueError, match="SCRAM password settings"):
            standby_transport.check_publisher(conninfo, ca_sha256="pin", provider=provider)


@pytest.mark.parametrize(
    ("policy", "status", "public", "address", "api_denied", "error"),
    [
        ("scram", "in-sync", False, "publisher.example", False, None),
        ("md5+scram", "in-sync", False, "publisher.example", False, "SCRAM-only"),
        (None, "in-sync", False, "publisher.example", False, "SCRAM-only"),
        ("scram", "pending-reboot", False, "publisher.example", False, "in sync"),
        ("scram", "in-sync", True, "publisher.example", False, "private RDS instance"),
        ("scram", "in-sync", False, "different.example", False, "private RDS instance"),
        ("scram", "in-sync", False, "publisher.example", True, "Could not read"),
    ],
)
def test_rds_publisher_attests_its_active_private_parameter_group(
    monkeypatch: pytest.MonkeyPatch,
    policy: str | None,
    status: str,
    public: bool,
    address: str,
    api_denied: bool,
    error: str | None,
) -> None:
    arn = "arn:aws:rds:eu-west-1:123456789012:db:publisher"
    role = "arn:aws:iam::123456789012:role/standby-policy-reader"
    monkeypatch.setenv("IKI_RDS_PUBLISHER_ARN", arn)
    monkeypatch.setenv("IKI_RDS_PUBLISHER_POLICY_ROLE_ARN", role)
    sts, rds = Mock(), Mock()
    sts.assume_role.return_value = {
        "Credentials": {
            "AccessKeyId": "key",
            "SecretAccessKey": "secret",
            "SessionToken": "session",
        }
    }
    rds.describe_db_instances.return_value = {
        "DBInstances": [
            {
                "DBInstanceArn": arn,
                "Engine": "postgres",
                "PubliclyAccessible": public,
                "Endpoint": {"Address": address, "Port": 5432},
                "DBParameterGroups": [
                    {"DBParameterGroupName": "publisher-pg", "ParameterApplyStatus": status}
                ],
            }
        ]
    }
    if api_denied:
        rds.describe_db_instances.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied"}}, "DescribeDBInstances"
        )
    rds.get_paginator.return_value.paginate.return_value = [
        {
            "Parameters": [
                {"ParameterName": "password_encryption", "ParameterValue": "scram-sha-256"}
            ]
        },
        {
            "Parameters": (
                [{"ParameterName": "rds.accepted_password_auth_method", "ParameterValue": policy}]
                if policy
                else []
            )
        },
    ]
    monkeypatch.setattr(boto3, "client", Mock(side_effect=[sts, rds]))
    connection = Mock()

    # RDS's control plane manages this flag. PostgreSQL still reports the
    # actual session encryption, even when the vendor flag is absent from SQL.
    def read_setting(statement: sql.Composable) -> Mock:
        assert statement.as_string() == (
            "SELECT current_setting('password_encryption') = 'scram-sha-256'"
        )
        row = Mock()
        row.fetchone.return_value = (True,)
        return row

    connection.execute.side_effect = read_setting
    connection.info.host = "publisher.example"
    if error:
        with pytest.raises(ValueError, match=error):
            standby_transport.check_source(connection, "aws")
    else:
        standby_transport.check_source(connection, "aws")
        rds.get_paginator.return_value.paginate.assert_called_once_with(
            DBParameterGroupName="publisher-pg", Source="user"
        )
    assert sts.assume_role.call_args.kwargs["RoleArn"] == role
    rds.describe_db_instances.assert_called_once_with(DBInstanceIdentifier="publisher")


@pytest.mark.parametrize("address", ["8.8.8.8", "100.64.2.1", "10.2.0.10,8.8.8.8"])
def test_publisher_refuses_public_and_multiple_destinations(address: str) -> None:
    with pytest.raises(ValueError, match="private"):
        standby_transport.private_publisher("writer.internal", address)


@pytest.mark.parametrize(
    ("provider", "worker_ca", "sqlstate", "mode"),
    [
        ("aws", None, None, "verify-full"),
        ("aws", None, "IK001", "require"),
        ("gcp", None, "IK001", "require"),
        ("aws", "/worker-pin.pem", "IK001", None),
        ("aws", None, "28P01", None),
    ],
)
def test_managed_worker_prefers_ca_and_only_falls_back_on_its_known_limitation(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    worker_ca: str | None,
    sqlstate: str | None,
    mode: str | None,
) -> None:
    cursor = Mock()
    cursor.fetchone.return_value = ("/provider-ca.pem",)
    database = Mock()
    database.cursor.return_value.__enter__ = Mock(return_value=cursor)
    database.cursor.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(standby_subscription, "connections", {"default": database})
    check = Mock()
    monkeypatch.setattr(standby_transport, "check_publisher", check)
    install = Mock()
    if sqlstate:
        failure = OperationalError()
        failure.sqlstate = sqlstate
        install.side_effect = [failure, None]
    if mode is None:
        with pytest.raises(OperationalError):
            standby_subscription._select_transport(
                _PUBLISHER, "pin", provider, worker_ca, None, None, "default", install
            )
        assert install.call_count == 1
    else:
        assert (
            standby_subscription._select_transport(
                _PUBLISHER, "pin", provider, worker_ca, None, None, "default", install
            )
            == mode
        )
    check.assert_called_once_with(_PUBLISHER, ca_sha256="pin", provider=provider)
    connections = [conninfo_to_dict(call.args[0]) for call in install.call_args_list]
    assert connections[0]["sslmode"] == "verify-full"
    assert all(connect["channel_binding"] == "require" for connect in connections)
    assert all(connect["require_auth"] == "scram-sha-256" for connect in connections)
    if mode == "require":
        assert connections[1]["sslmode"] == "require"
        assert "sslrootcert" not in connections[1]


def test_publisher_credential_uses_32_bytes_and_only_the_recovery_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[tuple[str, str, dict[str, Any] | None]] = []

    def request(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        requests.append((method, path, body))
        if method == "POST":
            return {"name": "projects/recovery/secrets/publisher/versions/42"}
        saved = requests[0][2]
        assert saved is not None
        return saved

    monkeypatch.setattr(standby_credentials, "_google_request", request)
    secret = "projects/recovery/secrets/publisher"
    password, version = standby_credentials.issue("gcp", secret)
    assert len(base64.urlsafe_b64decode(password + "=")) == 32
    with pytest.raises(ValueError, match="random bytes"):
        standby_transport.check_password(base64.urlsafe_b64encode(bytes(31)).decode().rstrip("="))
    dsn = standby_credentials.connection_string(_PUBLISHER, "gcp", secret, version)
    assert conninfo_to_dict(dsn)["password"] == password
    assert [item[:2] for item in requests] == [
        ("POST", f"{secret}:addVersion"),
        ("GET", f"{secret}/versions/42:access"),
    ]
    with pytest.raises(ValueError, match="secret store"):
        standby_credentials.connection_string(dsn, "gcp", secret, version)
    assert len(requests) == 2


def test_publisher_secret_requires_the_aws_recovery_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Mock()
    client.return_value.get_caller_identity.return_value = {"Account": "111111111111"}
    monkeypatch.setattr(boto3, "client", client)
    secret = "arn:aws:secretsmanager:us-west-2:222222222222:secret:publisher"
    with pytest.raises(ValueError, match="secret version"):
        standby_credentials.read("aws", secret, version="some-version")
    client.assert_called_once_with("sts", region_name="us-west-2")
