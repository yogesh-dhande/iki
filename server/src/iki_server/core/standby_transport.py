"""Transport policy for recovery-owned PostgreSQL connections."""

from __future__ import annotations

import base64
import binascii
import os
import re
from hashlib import sha256
from ipaddress import ip_address, ip_network
from pathlib import Path, PurePosixPath
from socket import getaddrinfo
from typing import TYPE_CHECKING

import boto3
import psycopg
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.db import connections
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

if TYPE_CHECKING:
    from psycopg import Connection, Cursor

_PRIVATE = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
_RDS_INSTANCE = re.compile(r"arn:(aws(?:-[a-z]+)*):rds:([a-z0-9-]+):([0-9]{12}):db:([a-z0-9-]+)")
_CLIENT_CONFIG = Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 2})


def check_password(password: str) -> None:
    """Require the unpadded URL-safe encoding used for generated publisher credentials."""
    try:
        clear = base64.b64decode(
            password + "=" * (-len(password) % 4), altchars=b"-_", validate=True
        )
    except (ValueError, binascii.Error):
        clear = b""
    if len(clear) < 32 or base64.urlsafe_b64encode(clear).decode().rstrip("=") != password:
        raise ValueError("Use a generated publisher password of at least 32 random bytes.")


def pinned_ca(path: str, expected: str) -> None:
    if not PurePosixPath(path).is_absolute() or len(expected) != 64:
        raise ValueError("Supply the absolute server CA path and its pinned SHA-256.")
    try:
        matches = sha256(Path(path).read_bytes()).hexdigest() == expected
    except OSError:
        matches = False
    if not matches:
        raise ValueError("The PostgreSQL server CA file does not match its pinned SHA-256.")


def require_operator(using: str) -> None:
    """Check the live Iki connection and its artifact pin before using recovery controls."""
    wrapper = connections[using]
    options = wrapper.get_connection_params()
    if options.get("sslmode") != "verify-full" or options.get("channel_binding") != "require":
        raise ValueError(
            "Recovery commands need hostname verification and required channel binding."
        )
    pinned_ca(
        str(options.get("sslrootcert") or ""),
        wrapper.settings_dict.get("IKI_SSLROOTCERT_SHA256", ""),
    )
    wrapper.ensure_connection()


def publisher_options(conninfo: str) -> dict[str, str | int | None]:
    try:
        options = conninfo_to_dict(conninfo)
    except psycopg.Error:
        raise ValueError("Supply a valid publisher connection string.") from None
    rootcert = options.get("sslrootcert")
    if (
        options.get("sslmode") != "verify-full"
        or options.get("channel_binding") != "require"
        or options.get("require_auth") != "scram-sha-256"
        or not isinstance(rootcert, str)
        or not PurePosixPath(rootcert).is_absolute()
    ):
        raise ValueError(
            "The publisher connection needs hostname verification, a pinned CA file, "
            "required channel binding and SCRAM-SHA-256."
        )
    return options


def private_publisher(host: str, hostaddr: str = "") -> None:
    if not host or "," in host or "," in hostaddr:
        raise ValueError("Supply one private publisher endpoint.")
    try:
        addresses = {hostaddr} if hostaddr else {info[4][0] for info in getaddrinfo(host, None)}
        if addresses and all(
            any(ip_address(address) in net for net in _PRIVATE) for address in addresses
        ):
            return
    except (OSError, ValueError):
        pass
    raise ValueError("The publisher endpoint must resolve only to private VPC or PSC addresses.")


def _scram_policy(provider: str | None) -> sql.Composable:
    encryption = sql.SQL("current_setting('password_encryption') = 'scram-sha-256'")
    if provider == "gcp":
        return encryption + sql.SQL(
            " AND current_setting('cloudsql.allow_passwordless_local_connections', true) = 'off'"
        )
    return encryption


def check_source(connection: Connection, provider: str | None) -> None:
    """Check the effective server policy with source administrator privileges."""
    result = connection.execute(sql.SQL("SELECT {}").format(_scram_policy(provider))).fetchone()
    if result != (True,):
        raise ValueError("The publisher database must enforce its SCRAM password settings.")
    if provider == "aws":
        _check_rds_policy(connection.info.host)


def grant_publisher_policy_check(cursor: Cursor, publisher: str, provider: str) -> None:
    """Install the source administrator's narrow policy check in the login transaction."""
    # The SQL body resolves names at creation as well as running with its own search path.
    cursor.execute("SET LOCAL search_path = pg_catalog, pg_temp")
    cursor.execute("""
        SELECT NOT (
            rolsuper
            OR pg_has_role(current_user, 'pg_read_server_files', 'MEMBER')
            OR pg_has_role(current_user, 'pg_write_server_files', 'MEMBER')
            OR pg_has_role(current_user, 'pg_execute_server_program', 'MEMBER')
        ) FROM pg_roles WHERE rolname = current_user
        """)
    if cursor.fetchone() != (True,):
        raise ValueError("Install the publisher policy check as the managed source administrator.")
    cursor.execute(
        sql.SQL("""
            CREATE OR REPLACE FUNCTION public.iki_standby_scram_policy()
            RETURNS boolean
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp
            RETURN {}
            """).format(_scram_policy(provider))
    )
    cursor.execute("ALTER FUNCTION public.iki_standby_scram_policy() OWNER TO CURRENT_USER")
    cursor.execute("REVOKE ALL ON FUNCTION public.iki_standby_scram_policy() FROM PUBLIC")
    cursor.execute(
        sql.SQL("GRANT EXECUTE ON FUNCTION public.iki_standby_scram_policy() TO {}").format(
            sql.Identifier(publisher)
        )
    )


def _check_rds_policy(host: str) -> None:
    """Read the RDS-only authentication flag from the active publisher's parameter group."""
    arn = os.environ.get("IKI_RDS_PUBLISHER_ARN", "")
    role = os.environ.get("IKI_RDS_PUBLISHER_POLICY_ROLE_ARN", "")
    if (instance := _RDS_INSTANCE.fullmatch(arn)) is None:
        raise ValueError("Configure the exact RDS publisher instance ARN.")
    partition, region, account, identifier = instance.groups()
    if not role.startswith(f"arn:{partition}:iam::{account}:role/"):
        raise ValueError("Configure the RDS publisher's source-side policy reader role.")
    try:
        sts = boto3.client("sts", region_name=region, config=_CLIENT_CONFIG)
        credentials = sts.assume_role(
            RoleArn=role, RoleSessionName="iki-standby-publisher-policy", DurationSeconds=900
        )["Credentials"]
        rds = boto3.client(
            "rds",
            region_name=region,
            config=_CLIENT_CONFIG,
            aws_access_key_id=credentials["AccessKeyId"],
            aws_secret_access_key=credentials["SecretAccessKey"],
            aws_session_token=credentials["SessionToken"],
        )
        databases = rds.describe_db_instances(DBInstanceIdentifier=identifier)["DBInstances"]
        if len(databases) != 1:
            raise ValueError("The configured RDS publisher was not found.")
        database = databases[0]
        endpoint = database.get("Endpoint", {})
        groups = database.get("DBParameterGroups", [])
        if (
            database.get("DBInstanceArn") != arn
            or database.get("Engine") != "postgres"
            or database.get("PubliclyAccessible") is not False
            or (endpoint.get("Address") or "").lower().rstrip(".") != host.lower().rstrip(".")
        ):
            raise ValueError("The publisher connection must match the private RDS instance.")
        group = groups[0] if len(groups) == 1 else {}
        group_name = group.get("DBParameterGroupName")
        if not group_name or group.get("ParameterApplyStatus") != "in-sync":
            raise ValueError("The RDS publisher parameter group must be in sync.")
        pages = rds.get_paginator("describe_db_parameters").paginate(
            DBParameterGroupName=group_name, Source="user"
        )
        parameters = {
            parameter["ParameterName"]: parameter["ParameterValue"]
            for page in pages
            for parameter in page["Parameters"]
            if "ParameterValue" in parameter
        }
    except (BotoCoreError, ClientError):
        raise ValueError("Could not read the active RDS publisher authentication policy.") from None
    if (
        parameters.get("rds.accepted_password_auth_method") != "scram"
        or parameters.get("password_encryption") != "scram-sha-256"
    ):
        raise ValueError("The RDS publisher parameter group must require SCRAM-only passwords.")


def check_publisher(conninfo: str, *, ca_sha256: str, provider: str | None) -> None:
    """Prove the exact publisher credential over the pinned management connection."""
    options = publisher_options(conninfo)
    pinned_ca(str(options["sslrootcert"]), ca_sha256)
    password = options.get("password")
    if not isinstance(password, str):
        raise ValueError("Supply the dedicated publisher password.")
    check_password(password)
    if provider:
        private_publisher(str(options.get("host") or ""), str(options.get("hostaddr") or ""))
    try:
        secured = make_conninfo(conninfo, connect_timeout=5, gssencmode="disable")
        conn = psycopg.connect(secured, autocommit=True)
    except psycopg.Error:
        raise ValueError("The publisher did not accept the verified SCRAM connection.") from None
    with conn as verified:
        try:
            if provider is None:
                check_source(verified, None)
            else:
                compliant = verified.execute("SELECT public.iki_standby_scram_policy()").fetchone()
                if compliant != (True,):
                    raise ValueError(
                        "The publisher database must enforce its SCRAM password settings."
                    )
                if provider == "aws":
                    _check_rds_policy(verified.info.host)
        except psycopg.Error:
            raise ValueError("Could not read the verified publisher's SCRAM policy.") from None
