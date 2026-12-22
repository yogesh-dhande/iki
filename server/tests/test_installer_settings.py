"""What the single-machine installer asks Iki before a change of its external services'
settings, and the record it leaves (ADR 0393).

A kinase lab's database moves to the institute's new PostgreSQL server, and its files to a
new S3 gateway. ``check_settings`` runs in a pod that has the new settings; its report is
all the installer sees, so nothing in it may hold a login or an address. How the database
connection itself fails is tests/test_database_check.py's.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import uuid
from collections.abc import Callable, Iterator
from io import BytesIO, StringIO, TextIOWrapper
from typing import Any
from urllib.parse import urlsplit

import psycopg
import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from psycopg import sql

from iki_server import database_check
from iki_server.audit.models import AuditEvent, Via
from iki_server.core import db_roles, installer_settings, recovery
from iki_server.core.models import UsageJournal
from iki_server.files import storage
from iki_server.files.models import Blob

DEPLOYMENT = uuid.UUID("0193a2b4-0000-7e2f-9a3b-4c5d6e7f8091")


def check(*options: str) -> dict[str, Any]:
    out = StringIO()
    call_command("check_settings", *options, stdout=out)
    report = json.loads(out.getvalue())
    assert report["schema_version"] == 1
    return dict(report)


def codes(*options: str) -> list[str]:
    return [found["code"] for found in check(*options)["problems"]]


@pytest.fixture
def admin(db: None, _postgres_url: str) -> Iterator[Callable[..., Any]]:
    """Statements of the server's operator, committed beside the test's transaction."""
    name = str(connection.settings_dict["NAME"])
    parts = urlsplit(_postgres_url)._replace(path=f"/{name}")
    with psycopg.connect(parts.geturl(), autocommit=True) as operator:
        yield operator.execute


@pytest.fixture
def reader(
    admin: Callable[..., Any], _postgres_url: str, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> Iterator[str]:
    """The upgrade check's own role, and the three connections a check's pod is given."""
    role = f"iki_reader_{secrets.token_hex(4)}"
    name = sql.Identifier(role)
    admin(sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'reader'").format(name))
    admin(sql.SQL("GRANT pg_read_all_data TO {}").format(name))
    parts = urlsplit(_postgres_url)._replace(path=f"/{connection.settings_dict['NAME']}")
    address = parts.netloc.rpartition("@")[2]
    monkeypatch.setenv("IKI_DATABASE_MIGRATOR_URL", parts.geturl())
    monkeypatch.setenv(
        "IKI_DATABASE_PREFLIGHT_URL",
        parts._replace(netloc=f"{role}:reader@{address}").geturl(),
    )
    # The test server has no TLS, and the tests run as its superuser.
    monkeypatch.setattr(database_check, "connect", lambda uri, _: psycopg.connect(uri))
    monkeypatch.setattr(db_roles, "problems", list)
    yield role
    admin(sql.SQL("DROP OWNED BY {}").format(name))
    admin(sql.SQL("DROP ROLE {}").format(name))


# --- The database -------------------------------------------------------------------------------


def test_a_database_with_its_three_roles_as_installed_has_no_problems(reader: str) -> None:
    UsageJournal.objects.update_or_create(pk=1, defaults={"deployment_id": DEPLOYMENT})
    report = check("--database")
    assert report["problems"] == []
    assert report["identity"]["deployment_id"] == str(DEPLOYMENT)
    assert report["identity"]["system_identifier"].isdigit()


def test_what_each_role_may_do_is_checked(
    reader: str, admin: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    name = sql.Identifier(reader)
    admin(sql.SQL("GRANT INSERT ON public.iki_audit_event TO {}").format(name))
    assert codes("--database") == ["preflight_writes"]
    admin(sql.SQL("REVOKE INSERT ON public.iki_audit_event FROM {}").format(name))
    admin(sql.SQL("REVOKE pg_read_all_data FROM {}").format(name))
    assert codes("--database") == ["preflight_reads"]
    monkeypatch.setenv("IKI_DATABASE_MIGRATOR_URL", os.environ["IKI_DATABASE_PREFLIGHT_URL"])
    assert codes("--database") == ["migrator_owner", "preflight_reads"]
    monkeypatch.setattr(db_roles, "problems", lambda: ["is a superuser", "can create roles"])
    found = check("--database")["problems"][0]
    assert found == {"code": "app_role", "detail": "is a superuser; can create roles"}


def test_the_schema_is_this_releases(reader: str) -> None:
    applied = MigrationRecorder.Migration.objects.filter(app="iki_core")
    latest = applied.order_by("-id").first()
    assert latest
    MigrationRecorder.Migration.objects.create(app="iki_core", name="9999_a_later_release")
    assert codes("--database") == ["schema"]
    MigrationRecorder.Migration.objects.filter(name="9999_a_later_release").delete()
    assert codes("--database") == []
    # A plugin's own history isn't this build's to judge.
    MigrationRecorder.Migration.objects.create(app="lab_plugin_since_removed", name="0001_initial")
    assert codes("--database") == []


@pytest.mark.django_db
def test_another_applications_database_is_told_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(installer_settings, "holds_iki", lambda: False)
    report = check("--database", "--files", "--lock", "7")
    assert [p["code"] for p in report["problems"]] == ["not_iki"]
    assert "lock_seen" not in report


def test_a_lock_held_elsewhere_is_seen_and_a_marker_found(
    admin: Callable[..., Any], db: None
) -> None:
    key = secrets.randbits(62)
    marker = AuditEvent.objects.create(action=recovery.MARKER, data={})
    other = AuditEvent.objects.create(action="deployment.migration_started", data={})
    # Another key: the test's own transaction keeps what it's asked about.
    assert check("--lock", str(key + 1))["lock_seen"] is False
    admin("SELECT pg_advisory_lock(%s)", [key])
    assert check("--lock", str(key), "--marker", str(marker.pk)) | {"identity": {}} == {
        "schema_version": 1, "problems": [], "identity": {},
        "lock_seen": True, "marker_found": True,
    }  # fmt: skip
    assert check("--marker", str(other.pk))["marker_found"] is False


# --- The files ----------------------------------------------------------------------------------


@pytest.fixture
def bucket(db: None, versioned_s3: Any, settings: Any) -> Any:
    settings.IKI_PUBLIC_URL = "https://iki.example.com"
    settings.IKI_WEB_DEV_SERVER = False
    call_command("setup_storage", stdout=StringIO())
    return versioned_s3


def plate_read(s3: Any, body: bytes) -> Blob:
    digest = hashlib.sha256(body).hexdigest()
    key = storage.blob_key(digest)
    version = s3.put_object(Bucket=storage.bucket(), Key=key, Body=body)["VersionId"]
    return Blob.objects.create(
        sha256=digest, size=len(body), storage_uri=storage.uri(key), object_version=version
    )


def test_a_store_that_holds_ikis_files_has_no_problems_and_keeps_no_test_file(bucket: Any) -> None:
    plate_read(bucket, b"well,signal\nA01,18220\n")
    assert codes("--files") == []
    kept = bucket.list_object_versions(Bucket=storage.bucket())
    keys = [v["Key"] for v in kept.get("Versions", []) + kept.get("DeleteMarkers", [])]
    assert not [key for key in keys if "settings-check" in key]


def test_a_store_without_ikis_files_is_told_apart(bucket: Any) -> None:
    """Its bucket has the same name, and none of the versions Iki recorded."""
    plate_read(bucket, b"well,signal\nA01,18220\n")
    gone = plate_read(bucket, b"well,signal\nA01,17904\n")
    bucket.delete_object(
        Bucket=storage.bucket(), Key=storage.split_uri(gone.storage_uri)[1],
        VersionId=gone.object_version,
    )  # fmt: skip
    assert check("--files")["problems"] == [{"code": "store_files", "detail": "1 of the latest 2"}]


def test_logins_buckets_and_versioning_have_their_own_words(bucket: Any, settings: Any) -> None:
    name = settings.IKI_FILES_BUCKET
    settings.IKI_FILES_BUCKET = "no-such-bucket"
    assert codes("--files") == ["store_bucket"]
    settings.IKI_FILES_BUCKET = name
    bucket.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Suspended"})
    assert codes("--files")[0] in {"store_setup", "store_versions"}


def test_refused_credentials_are_a_login_problem(
    bucket: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "not-the-key")
    storage.reset()
    try:
        report = check("--files")
    finally:
        monkeypatch.undo()
        storage.reset()
    assert [p["code"] for p in report["problems"]] == ["store_login"]
    assert "not-the-key" not in json.dumps(report)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("endpoint", "code"),
    [
        ("https://127.0.0.1:1", "store_refused"),
        ("https://s3.lab.invalid", "store_dns"),
    ],
)
def test_an_endpoint_that_cant_be_reached_is_told_in_seconds(
    settings: Any, endpoint: str, code: str
) -> None:
    settings.IKI_FILES_ENDPOINT_URL = endpoint
    assert codes("--files") == [code]


def test_a_store_without_tls_is_told_apart(bucket: Any, settings: Any) -> None:
    settings.IKI_FILES_ENDPOINT_URL = settings.IKI_FILES_ENDPOINT_URL.replace("http:", "https:")
    settings.IKI_FILES_CA_BUNDLE = ""
    assert codes("--files") == ["store_no_tls"]


# --- The record ---------------------------------------------------------------------------------


def report(**changed: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "result": "changed",
        "operator": "priya with the Iki installer",
        "started_at": "2026-12-21T17:40:02Z",
        "finished_at": "2026-12-21T17:44:31Z",
        "changes": [
            {"setting": "database.address", "before": "pg.institute.example.org:5432",
             "after": "pg2.institute.example.org:5432"},
            {"setting": "database.app_login", "before": "set", "after": "set"},
        ],
        "same_database": "marker",
        "unavailable_seconds": 41,
        "message": None,
    } | changed  # fmt: skip


def record(monkeypatch: pytest.MonkeyPatch, found: dict[str, Any]) -> str:
    out = StringIO()
    monkeypatch.setattr("sys.stdin", TextIOWrapper(BytesIO(json.dumps(found).encode())))
    call_command("record_settings_change", "--report", "-", stdout=out)
    return out.getvalue()


@pytest.mark.django_db
def test_a_change_is_in_the_audit_log_with_who_made_it(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "Recorded the settings change (changed)" in record(monkeypatch, report())
    event = AuditEvent.objects.get(action=installer_settings.CHANGED)
    # The operator, from the report, as for an upgrade: no account ran the installer.
    assert event.actor_label == "priya with the Iki installer" and event.via == Via.CLI
    assert event.actor is None and event.data["operator"] == event.actor_label
    assert event.data["changes"][0]["after"] == "pg2.institute.example.org:5432"
    assert event.data["unavailable_seconds"] == 41
    record(monkeypatch, report(result="rolled_back", message="Iki isn't ready."))
    (rolled_back,) = AuditEvent.objects.filter(action=installer_settings.ROLLED_BACK)
    assert (rolled_back.actor_label, rolled_back.via) == ("priya with the Iki installer", Via.CLI)


@pytest.mark.django_db
def test_turning_email_off_and_a_mail_login_set_replaced_or_removed_are_in_the_audit_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    off = [{"setting": "email.server", "before": "smtp+tls://smtp.institute.example.org:587",
            "after": None}]  # fmt: skip
    replaced = [
        {"setting": "email.login", "before": "set", "after": "set"},
        {"setting": "email.from", "before": "iki@kinase-lab.example.org",
         "after": "Iki <iki@kinase-lab.example.org>"},
    ]  # fmt: skip
    # A relay inside the network: no login, and networks where there were none.
    removed = [
        {"setting": "email.login", "before": "set", "after": None},
        {"setting": "email.networks", "before": None, "after": "192.0.2.96/29"},
    ]
    turned_on = [{"setting": "email.login", "before": None, "after": "set"}]
    for changes in (off, replaced, removed, turned_on):
        record(monkeypatch, report(changes=changes, same_database=None))
    events = AuditEvent.objects.filter(action=installer_settings.CHANGED).order_by("id")
    assert [e.data["changes"] for e in events] == [off, replaced, removed, turned_on]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "changed",
    [
        {"changes": [{"setting": "database.app_login", "before": None, "after": "s3cret"}]},
        {"changes": [{"setting": "email.login", "before": "s3cret", "after": None}]},
        {"changes": [{"setting": "email.login", "before": "set", "after": "sha256:s3cret"}]},
        # A login entry that says nothing about whether there is one.
        {"changes": [{"setting": "email.login", "before": None, "after": None}]},
        # None is null, never empty.
        {"changes": [{"setting": "email.networks", "before": "", "after": "192.0.2.96/29"}]},
        {"changes": [{"setting": "database.password"}]},
        {"changes": []},
        {"result": "rolled_back"},
        {"finished_at": "2026-12-21T17:00:00Z"},
        {"password": "s3cret"},
    ],
)
def test_a_report_with_a_secret_or_that_doesnt_add_up_is_refused(
    monkeypatch: pytest.MonkeyPatch, changed: dict[str, Any]
) -> None:
    with pytest.raises(CommandError) as refused:
        record(monkeypatch, report(**changed))
    assert "s3cret" not in str(refused.value)
    assert not AuditEvent.objects.filter(action=installer_settings.CHANGED).exists()
