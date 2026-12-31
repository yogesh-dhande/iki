"""What the single-machine installer asks and records when a lab changes the settings of
its external services (ADR 0393).

``install.py change-settings`` runs ``iki-server check_settings`` in a short-lived pod that
has the new settings, before Iki does: the three database roles and what each may do, the
release's schema, whether this is the database Iki uses now, the store that holds its
files, and the mail server, which has to accept a test message. Each problem is a code,
with only detail that is safe to show: never an address, a login or a server's own message.

Once Iki runs on the new settings, ``iki-server record_settings_change`` puts the change in
the audit log: who made it, what changed from what to what, and how the installer knew it
was the same database. A login or key is recorded only as there or not: ``"set"`` or null.
"""

from __future__ import annotations

import io
import os
import smtplib
import socket
import ssl
import uuid
from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import urlsplit

import psycopg
from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from iki_server import database_check
from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent, Via
from iki_server.core import db_roles, recovery
from iki_server.core.installer_backups import Text

if TYPE_CHECKING:
    from django.core.mail import EmailMessage

CHANGED = "deployment.settings_changed"
ROLLED_BACK = "deployment.settings_change_rolled_back"
#: How many of the latest files a new store has to hold.
SAMPLE = 20

Problem = dict[str, str]


def problem(code: str, detail: str = "") -> Problem:
    return {"code": code, "detail": detail}


# --- The database -------------------------------------------------------------------------------


def identity() -> dict[str, str | None]:
    """What the database says it is: Iki's deployment ID, which a copy shares, and
    PostgreSQL's system identifier, which a server restored from a dump doesn't."""
    from iki_server.core.models import UsageJournal

    deployment = UsageJournal.objects.filter(pk=1).values_list("deployment_id", flat=True).first()
    system: str | None = None
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT system_identifier::text FROM pg_control_system()")
            system = str(cursor.fetchone()[0])
    except DatabaseError:
        pass  # Some hosted PostgreSQL keeps it from ordinary roles.
    return {
        "deployment_id": str(deployment) if deployment else None,
        "system_identifier": system,
    }


def lock_seen(key: int) -> bool:
    """Whether another session holds the lock in this database: the installer's, in the
    database Iki uses now. An advisory lock is one server's own, so no copy shows it."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [key])
        return not cursor.fetchone()[0]


def marker_found(marker: uuid.UUID) -> bool:
    return AuditEvent.objects.filter(pk=marker, action=recovery.MARKER).exists()


def holds_iki() -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM unnest(%s::text[]) AS name WHERE to_regclass('public.' || name)"
            " IS NOT NULL",
            [["django_migrations", "iki_audit_event", "iki_usage_journal"]],
        )
        return bool(cursor.fetchone()[0] == 3)


def schema_current() -> bool:
    """The schema is this build's: neither an earlier release's nor a later one's."""
    executor = MigrationExecutor(connection)
    loader = executor.loader
    if executor.migration_plan(loader.graph.leaf_nodes()):
        return False
    known = set(loader.disk_migrations) | set(loader.replacements)
    ours = {app for app, _ in known}
    return not {key for key in loader.applied_migrations if key[0] in ours and key not in known}


def database_problems() -> list[Problem]:
    if not holds_iki():
        return [problem("not_iki")]
    found = []
    if not schema_current():
        found.append(problem("schema"))
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_extension WHERE extname = 'pg_trgm'")
        if not cursor.fetchone()[0]:
            found.append(problem("extension", "pg_trgm"))
        cursor.execute(
            "SELECT has_table_privilege(current_user, 'public.iki_audit_event', 'SELECT') "
            "AND has_table_privilege(current_user, 'public.iki_audit_event', 'INSERT')"
        )
        if not cursor.fetchone()[0]:
            found.append(problem("app_grants"))
    if excess := db_roles.problems():
        found.append(problem("app_role", "; ".join(excess)[:500]))
    ca = settings.DATABASES["default"]["OPTIONS"].get("sslrootcert", "")
    if uri := os.environ.get(database_check.OTHER_ROLES["migrator"]):
        with database_check.connect(uri, ca) as migrator:
            if not database_check.one(
                migrator,
                "SELECT bool_and(pg_has_role(current_user, tableowner, 'USAGE')) "
                "AND has_schema_privilege(current_user, 'public', 'CREATE') "
                "FROM pg_tables WHERE schemaname = 'public'",
            ):
                found.append(problem("migrator_owner"))
    if uri := os.environ.get(database_check.OTHER_ROLES["preflight"]):
        with database_check.connect(uri, ca) as reader:
            if not database_check.one(
                reader,
                "SELECT bool_and(has_table_privilege(current_user, oid, 'SELECT')) "
                "FROM pg_class WHERE relkind IN ('r', 'p') "
                "AND relnamespace = 'public'::regnamespace",
            ):
                found.append(problem("preflight_reads"))
            if database_check.one(
                reader,
                "SELECT bool_or(has_table_privilege(current_user, oid, 'INSERT, UPDATE, DELETE')) "
                "FROM pg_class WHERE relkind IN ('r', 'p') "
                "AND relnamespace = 'public'::regnamespace",
            ):
                found.append(problem("preflight_writes"))
    return found


# --- The files ----------------------------------------------------------------------------------


def reach_store() -> str:
    """Why the store's endpoint can't be connected to, or nothing: a few seconds, where an
    S3 client would retry for minutes."""
    from botocore.httpsession import get_cert_path

    parts = urlsplit(str(settings.IKI_FILES_ENDPOINT_URL))
    host = parts.hostname or ""
    secure = parts.scheme == "https"
    try:
        with socket.create_connection(
            (host, parts.port or (443 if secure else 80)), timeout=10
        ) as sock:
            if secure:
                ca = settings.IKI_FILES_CA_BUNDLE or get_cert_path(True)
                context = ssl.create_default_context(cafile=ca)
                context.wrap_socket(sock, server_hostname=host).close()
    except ssl.SSLCertVerificationError as error:
        return database_check.verification_failure(error)
    except ssl.SSLError:
        return "no_tls"
    except socket.gaierror:
        return "dns"
    except ConnectionRefusedError:
        return "refused"
    except OSError:
        return "timeout"
    return ""


def files_problems() -> list[Problem]:
    """The store takes Iki's login, keeps versions, can be written, and holds the files Iki
    stored last, at the versions it recorded."""
    from botocore.exceptions import BotoCoreError, ClientError
    from django.core.management import CommandError, call_command

    from iki_server.files import storage
    from iki_server.files.models import Blob

    if unreachable := reach_store():
        return [problem(f"store_{unreachable}")]
    s3, bucket = storage.client(), storage.bucket()
    try:
        quiet = io.StringIO()
        call_command("setup_storage", check=True, stdout=quiet, stderr=quiet)
        body, key = uuid.uuid4().bytes, storage.staging_key(f"settings-check-{uuid.uuid4()}")
        version = s3.put_object(Bucket=bucket, Key=key, Body=body).get("VersionId")
        if not version:
            return [problem("store_versions")]
        kept = s3.get_object(Bucket=bucket, Key=key, VersionId=version)["Body"].read()
        s3.delete_object(Bucket=bucket, Key=key, VersionId=version)
        if kept != body:
            return [problem("store_versions")]
        latest = list(
            Blob.objects.filter(registered_external=False)
            .order_by("-id")
            .values_list("storage_uri", "object_version", "size")[:SAMPLE]
        )
        missing = 0
        for uri, version, size in latest:
            name, stored = storage.split_uri(uri)
            try:
                found = (
                    s3.head_object(Bucket=name, Key=stored, VersionId=version)
                    if version
                    else s3.head_object(Bucket=name, Key=stored)
                )
            except ClientError as error:
                if error.response["ResponseMetadata"]["HTTPStatusCode"] not in {400, 403, 404}:
                    raise
                missing += 1
            else:
                missing += found["ContentLength"] != size
        if missing:
            return [problem("store_files", f"{missing} of the latest {len(latest)}")]
    except CommandError as error:
        # Iki's own words, which name the bucket and what it lacks.
        return [problem("store_setup", str(error))]
    except ClientError as error:
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in {"NoSuchBucket", "404"}:
            return [problem("store_bucket")]
        if error.response["ResponseMetadata"]["HTTPStatusCode"] in {401, 403}:
            return [problem("store_login")]
        return [problem("store_unexpected", code if code.isalnum() else "")]
    except BotoCoreError as error:
        return [problem("store_unexpected", type(error).__name__)]
    return []


# --- Email -------------------------------------------------------------------------------------

#: What a refusal or an error from the mail server means, by the exception smtplib raises.
#: Only the server's reply code is kept: its words can quote the login.
_SMTP_REFUSALS: tuple[tuple[type[smtplib.SMTPException], str], ...] = (
    (smtplib.SMTPAuthenticationError, "email_login"),
    (smtplib.SMTPSenderRefused, "email_sender"),
    (smtplib.SMTPRecipientsRefused, "email_recipient"),
    (smtplib.SMTPDataError, "email_rejected"),
    (smtplib.SMTPServerDisconnected, "email_closed"),
)


def test_message(to: str, operator: str) -> EmailMessage:
    """What the installer sends to check the settings: whose Iki, and who changed them. It
    says nothing of the server or the login, which anyone who reads it could then know."""
    from django.core.mail import EmailMessage

    origin = settings.IKI_PUBLIC_URL.rstrip("/") or "this Iki"
    return EmailMessage(
        subject="[Iki] Email settings check",
        body=(
            f"The Iki installer sent this message to check the email settings of Iki at "
            f"{origin}, while {operator} set them.\n\n"
            "Iki sends its email notifications this way. There is nothing to do. If you didn't "
            "expect this message, tell whoever runs Iki.\n"
        ),
        to=[to],
    )


def email_problems(to: str, operator: str) -> list[Problem]:
    """The mail server answers, over TLS with the CA Iki has for it, takes Iki's login and
    sender, and accepts a test message: with the options and TLS context of the backend Iki
    sends with, one step at a time, so that each failure is told apart."""
    from django.core.mail import mailers

    from iki_server.notifications.mail import EmailBackend

    backend = mailers.default
    if not settings.IKI_EMAIL_ENABLED or not isinstance(backend, EmailBackend):
        return [problem("email_off")]
    message = test_message(to, operator[:200])
    try:
        timeout = backend.timeout or 20
        client = (
            smtplib.SMTP_SSL(
                backend.host, backend.port, timeout=timeout, context=backend.ssl_context
            )
            if backend.use_ssl
            else smtplib.SMTP(backend.host, backend.port, timeout=timeout)
        )
        with client:
            client.ehlo()
            if backend.use_tls:
                client.starttls(context=backend.ssl_context)
                client.ehlo()
            if backend.username or backend.password:
                client.login(backend.username, backend.password)
            client.sendmail(
                backend.prep_address(message.from_email), [to], message.message().as_bytes()
            )
    except ssl.SSLCertVerificationError as error:
        return [problem(f"email_{database_check.verification_failure(error)}")]
    except ssl.SSLError:
        return [problem("email_no_tls")]
    except smtplib.SMTPNotSupportedError as error:
        # STARTTLS or AUTH, which the server doesn't offer.
        return [problem("email_no_tls" if "STARTTLS" in str(error) else "email_no_login")]
    except smtplib.SMTPException as error:
        code = getattr(error, "smtp_code", None)
        if isinstance(error, smtplib.SMTPRecipientsRefused):
            code = next(iter(error.recipients.values()))[0] if error.recipients else None
        for kind, found in _SMTP_REFUSALS:
            if isinstance(error, kind):
                return [problem(found, str(code or ""))]
        return [problem("email_unexpected", str(code or type(error).__name__))]
    except socket.gaierror:
        return [problem("email_dns")]
    except ConnectionRefusedError:
        return [problem("email_refused")]
    except OSError:
        return [problem("email_timeout")]
    return []


def check(
    *,
    database: bool,
    files: bool,
    lock: int | None,
    marker: uuid.UUID | None,
    email_to: str | None = None,
    operator: str = "",
) -> dict[str, Any]:
    """The report ``check_settings`` prints for the installer. Email alone asks nothing of
    the database, which an install checks it before Iki's tables exist."""
    report: dict[str, Any] = {"schema_version": 1, "problems": [], "identity": {}}
    if email_to:
        report["problems"] += email_problems(email_to, operator)
    if not (database or files or lock is not None or marker is not None) and email_to:
        return report
    try:
        if database:
            report["problems"] += database_problems()
        if not any(p["code"] == "not_iki" for p in report["problems"]):
            report["identity"] = identity()
            report["lock_seen"] = None if lock is None else lock_seen(lock)
            report["marker_found"] = None if marker is None else marker_found(marker)
            if files:
                report["problems"] += files_problems()
    except (DatabaseError, psycopg.Error) as error:
        state = getattr(error.__cause__ or error, "sqlstate", None)
        report["problems"].append(problem("database_unexpected", state or ""))
    return report


# --- The record ---------------------------------------------------------------------------------

Setting = Literal[
    "database.address",
    "database.name",
    "database.app_login",
    "database.migrator_login",
    "database.preflight_login",
    "database.ca",
    "database.networks",
    "files.endpoint",
    "files.region",
    "files.credentials",
    "files.ca",
    "files.networks",
    "https.certificate",
    "https.ca",
    "email.server",
    "email.login",
    "email.from",
    "email.ca",
    "email.networks",
    "scanning.max_bytes",
    "scanning.oversize_policy",
]
#: Whose values are never told: each side is ``SET`` when there is one, and null when not.
SECRET_SETTINGS = {
    "database.app_login",
    "database.migrator_login",
    "database.preflight_login",
    "files.credentials",
    "email.login",
}
SET = "set"
#: A value; an absent one is null, never empty.
Value = Annotated[str, StringConstraints(min_length=1, max_length=2000)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SettingChange(_Strict):
    setting: Setting
    before: Value | None = None
    after: Value | None = None

    @model_validator(mode="after")
    def _no_secret(self) -> SettingChange:
        if self.setting in SECRET_SETTINGS:
            if {self.before, self.after} - {None, SET}:
                raise ValueError(f'a login\'s values are never recorded, only "{SET}" or null')
            if self.before is None and self.after is None:
                raise ValueError(f'a login that changed is "{SET}" on at least one side')
        return self


class SettingsReport(_Strict):
    schema_version: Literal[1]
    result: Literal["changed", "rolled_back"]
    #: The person who ran the installer, as the machine knows them, and the installer.
    operator: Text
    started_at: AwareDatetime
    finished_at: AwareDatetime
    changes: list[SettingChange] = Field(min_length=1, max_length=20)
    #: How the installer knew it was Iki's own database, when its settings changed.
    same_database: Literal["lock", "marker", "system_identifier"] | None = None
    #: How long Iki didn't answer, in seconds, as the installer saw it.
    unavailable_seconds: int | None = Field(default=None, ge=0)
    #: Why a change was rolled back, in the installer's words.
    message: Text | None = None

    @model_validator(mode="after")
    def _outcome(self) -> SettingsReport:
        if self.finished_at < self.started_at:
            raise ValueError("the change finished before it started")
        if (self.result == "rolled_back") != (self.message is not None):
            raise ValueError("a change that was rolled back says why, and only it")
        return self


def record(report: SettingsReport) -> AuditEvent:
    action = CHANGED if report.result == "changed" else ROLLED_BACK
    with audit.using(audit.Context(via=Via.CLI, actor_label=report.operator)):
        return audit.record(action, data=report.model_dump(mode="json"))
