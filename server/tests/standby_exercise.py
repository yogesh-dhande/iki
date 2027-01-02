"""Run the recovery exercise in the candidate plugin build's Python process."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from datetime import timedelta
from io import StringIO
from typing import TYPE_CHECKING
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import django
from psycopg import sql
from psycopg.conninfo import make_conninfo

from iki_server.core.recovery_standby import format_lsn

if TYPE_CHECKING:
    from iki_server.core.recovery_authority import RecoveryPoint

PUBLICATION = "iki_test_pub"


def run_release_command(
    authority: dict[str, str],
    retained_point: RecoveryPoint,
    *,
    generation: str,
    subscription: str,
    publication: str,
    reader: str,
    app_role: str,
    operator: str,
    apply_timeout: int,
) -> UUID:
    from django.core.management import call_command
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    from iki_server.plugins.management.commands.apply_standby_release import Approval

    executor = MigrationExecutor(connection)
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    approval = Approval(
        generation=generation,
        retained_point=retained_point,
        steps=[(migration.app_label, migration.name) for migration, _ in plan],
    )
    output = StringIO()
    with patch("sys.stdin", StringIO(approval.model_dump_json())):
        call_command(
            "apply_standby_release",
            "--operator",
            operator,
            standby="recovery",
            subscription=subscription,
            publication=publication,
            reader=reader,
            app_role=app_role,
            apply_timeout=apply_timeout,
            stdout=output,
            **authority,
        )
    return UUID(json.loads(output.getvalue())["applied_marker"])


def main() -> None:
    inputs = json.loads(sys.argv[1])
    os.environ["IKI_RECOVERY_DATABASE_URL"] = inputs["recovery"]
    django.setup()

    from django.db import connection, connections
    from django.utils import timezone
    from notebook_order import assert_notebook_order

    from iki_plugin_iki__core.models import NotebookEntry
    from iki_server.core import (
        read_only,
        recovery_mode,
        standby_drain,
        standby_seed,
        standby_subscription,
        standby_verify,
    )
    from iki_server.core import recovery_authority as journal
    from iki_server.core.standby_publisher import configure_publication
    from iki_server.entities.models import Entity
    from iki_server.org.models import Project

    for name in ("historical", "replacement"):
        connections.databases[name] = {
            **connections.databases["recovery"],
            "NAME": urlsplit(inputs[name]).path[1:],
        }

    app_role = "iki_test_standby_app"
    app_password = secrets.token_urlsafe(32)
    for alias in ("default", "recovery"):
        with connections[alias].cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(app_role), sql.Literal(app_password)
                )
            )
    source_app = make_conninfo(os.environ["IKI_DATABASE_URL"], user=app_role, password=app_password)
    os.environ["IKI_APP_DATABASE_URL"] = source_app

    entry = NotebookEntry.objects.create(
        type=NotebookEntry.IKI_TYPE,
        hrid="NBK-000001",
        title="Standby notebook",
        review="recorded",
        review_procedure="iki/core.notebook_review@5",
        review_flow="author_signed",
        owner_project=Project.objects.get(name="Antibodies"),
    )
    assert_notebook_order()
    published = configure_publication(PUBLICATION, "postgres")
    assert "iki_notebook_last_edit" in published
    first = _seed("recovery", "iki_test_initial", inputs["publisher"])
    # A full dump carries the keys. Logical apply also carries every later
    # change, since the subscriber runs without the source's row triggers.
    assert_notebook_order("recovery")
    changed = Entity.objects.filter(pk=entry.pk).update(updated_at=timezone.now())
    assert changed == 1
    with connection.cursor() as source:
        source.execute(
            "SELECT active_pid FROM pg_replication_slots WHERE slot_name = %s",
            ["iki_test_initial"],
        )
        row = source.fetchone()
        assert row and row[0] is not None
        original_sender = row[0]
        source.execute("SELECT pg_terminate_backend(%s)", [original_sender])
        assert source.fetchone() == (True,)
    # The apply worker replaces its connection asynchronously on the same slot.
    deadline = time.monotonic() + 20
    with connection.cursor() as source:
        while True:
            source.execute(
                "SELECT active_pid FROM pg_replication_slots WHERE slot_name = %s",
                ["iki_test_initial"],
            )
            row = source.fetchone()
            if row and row[0] is not None and row[0] != original_sender:
                break
            assert time.monotonic() < deadline, f"Same-slot reconnect stalled: {row!r}"
            time.sleep(0.1)
    differences = _compare("recovery")
    assert not differences, differences
    assert_notebook_order("recovery")

    # A physical seed carries the guard to the recovery database. Logical
    # apply must still be able to reach the cutoff before that copy serves.
    with connections["recovery"].cursor() as target:
        target.execute(
            "CREATE PUBLICATION iki_test_restored_guard FOR TABLE iki_recovery_seed_marker"
        )
    try:
        recovery_app = make_conninfo(inputs["recovery"], user=app_role, password=app_password)
        with (
            patch.dict(os.environ, IKI_APP_DATABASE_URL=recovery_app),
            standby_drain.window("Hold restored writes.", using="recovery"),
        ):
            marker = uuid4()
            standby_seed.write_marker(marker)
            standby_verify.wait_for_marker(marker, using="recovery", timeout=20)
    finally:
        with connections["recovery"].cursor() as target:
            target.execute("DROP PUBLICATION iki_test_restored_guard")

    rotated = secrets.token_urlsafe(32)
    with connection.cursor() as source:
        source.execute(
            sql.SQL("CREATE ROLE iki_test_publisher_rotated LOGIN REPLICATION PASSWORD {}").format(
                sql.Literal(rotated)
            )
        )
    configure_publication(PUBLICATION, "iki_test_publisher_rotated")
    assert (
        standby_subscription.rotate_publisher(
            "iki_test_initial",
            slot="iki_test_initial",
            publication=PUBLICATION,
            conninfo=make_conninfo(
                inputs["publisher"], user="iki_test_publisher_rotated", password=rotated
            ),
            ca_sha256=os.environ["IKI_DB_SSLROOTCERT_SHA256"],
            worker_ca="/tls/tls.crt",
            worker_addr="",
            worker_port="5432",
            using="recovery",
        )
        == "verify-full"
    )
    assert not _compare("recovery")
    with connection.cursor() as source:
        source.execute(
            "SELECT r.usename FROM pg_replication_slots s JOIN pg_stat_replication r "
            "ON r.pid = s.active_pid WHERE s.slot_name = %s",
            ["iki_test_initial"],
        )
        assert source.fetchone() == ("iki_test_publisher_rotated",)
    old = journal.RecoveryPoint(
        generation="initial",
        marker=str(first),
        cutoff_at=timezone.now(),
        build="previous",
        backup="historical",
    )
    record = journal.Authority(generation="primary", deposed=set(), selected=old, state="migrating")

    # Keep the matching old schema and cutoff in a recovery-owned point. The provider
    # proof will make this a physical backup. Here pg_dump supplies the local fixture.
    _copy_fixture(
        connections["recovery"].settings_dict["NAME"],
        connections["historical"].settings_dict["NAME"],
        producer="recovery",
    )

    from iki_server.audit.models import AuditEvent
    from iki_server.core import recovery, standby_operations

    def release() -> UUID:
        with (
            patch.object(journal, "read_version", return_value=(record, "version-1")),
            patch.object(standby_operations, "_keys", return_value=iter(())),
            patch.object(standby_operations, "_create"),
        ):
            return run_release_command(
                {"provider": "gcp", "bucket": "local", "key": "authority"},
                old,
                generation="primary",
                subscription="iki_test_initial",
                publication=PUBLICATION,
                reader="iki_test_publisher_rotated",
                app_role=app_role,
                operator="Standby release test",
                apply_timeout=20,
            )

    read_only.set_mode(enabled=True, operator="test", explanation="Release test")
    recovery_mode.enable(operator="test", explanation="Release test")
    with patch.object(standby_subscription, "resume", side_effect=RuntimeError("interrupted")):
        try:
            release()
        except RuntimeError as error:
            assert str(error) == "interrupted"
        else:
            raise AssertionError("Expected a release interruption")
    assert record.state == "migrating"
    selected = journal.begin_promotion(
        record,
        expected_generation="primary",
        incoming="recovered",
        disposition="unreachable",
        operator="Historical recovery test",
    ).selected
    assert selected == old
    assert_notebook_order("historical")
    with connections["historical"].cursor() as cursor:
        cursor.execute("SELECT name, count, old FROM acme__lab_sample")
        assert cursor.fetchall() == [("S1", 3, "not in the live schema after upgrade")]
        cursor.execute("SELECT 1 FROM iki_recovery_seed_marker WHERE id = %s", [first])
        assert cursor.fetchone() == (1,)

    standby_subscription.resume("iki_test_initial", using="recovery", refresh=True)
    marker = release()
    event = AuditEvent.objects.filter(action=recovery.SCHEMA_MIGRATED).latest("occurred_at")
    assert event.actor_label == "Standby release test"
    assert AuditEvent.objects.using("recovery").get(pk=event.pk).actor_label == event.actor_label
    read_only.set_mode(enabled=False, operator="test", explanation="Release applied")
    recovery_mode.disable(operator="test", explanation="Release applied")
    assert marker != first and not _compare("recovery")
    with connections["recovery"].cursor() as cursor:
        cursor.execute("SELECT title, count FROM acme__lab_sample")
        assert cursor.fetchall() == [("S1", 4.5)]
        cursor.execute("UPDATE acme__lab_sample SET count = -1")
    differences = _compare("recovery")
    assert differences == ("acme__lab_sample",)

    candidate = old.model_copy(update={"generation": "after-release", "marker": str(marker)})
    record = record.model_copy(update={"state": "verifying", "pending": candidate})
    with (
        patch.object(journal, "read_version", return_value=(record, "version-1")),
        patch.object(journal, "store") as persist,
    ):
        journal.finish_verification(
            {}, generation="primary", point=candidate, differences=differences
        )
        assert persist.call_args.kwargs["expected"] == "version-1"
        record = persist.call_args.args[1]
    assert record.state == "degraded" and record.selected == old and record.pending is None

    standby_subscription.detach("iki_test_initial", using="recovery")
    # This is an ordinary source write during recovery. The same seed path must
    # include it, rather than trying to repair the damaged subscriber in place.
    with connection.cursor() as cursor:
        cursor.execute("UPDATE acme__lab_sample SET count = 9.5")
        cursor.execute("CREATE TABLE iki_standby_migration (old_receipt text)")
    _seed("replacement", "iki_test_reseed", inputs["publisher"])
    assert not _compare("replacement")
    standby_subscription.detach("iki_test_reseed", using="replacement")
    # The promoted copy maintains its own keys on its first local write.
    records = Entity.objects.using("replacement").filter(pk=entry.pk)
    changed = records.update(updated_at=timezone.now())
    assert changed == 1
    assert_notebook_order("replacement")
    with connections["replacement"].cursor() as cursor:
        cursor.execute("SELECT to_regclass('public.iki_standby_migration')")
        assert cursor.fetchone() == (None,)
        cursor.execute("SELECT 1 FROM pg_subscription WHERE subname = 'iki_test_reseed'")
        assert cursor.fetchone() is None
        cursor.execute("UPDATE acme__lab_sample SET count = 10.5 RETURNING count")
        assert cursor.fetchall() == [(10.5,)]


def _seed(database: str, name: str, publisher: str) -> UUID:
    from django.db import connection, connections

    from iki_server.core import standby_seed, standby_subscription, standby_verify

    target = connections[database]
    _copy_fixture(connection.settings_dict["NAME"], target.settings_dict["NAME"])
    with connection.cursor() as source, target.cursor() as standby:
        # A local copy stands in for PITR. The live probes prove the timestamp
        # boundary and managed origin privileges independently on each provider.
        source.execute("SELECT pg_create_logical_replication_slot(%s, 'pgoutput')", [name])
        boundary = standby_seed.capture(name, PUBLICATION, max_clock_error=timedelta())
        before, after = UUID(boundary.before.marker), UUID(boundary.after.marker)
        source.execute("SELECT * FROM iki_recovery_seed_marker WHERE id = %s", [before])
        standby.execute(
            "INSERT INTO iki_recovery_seed_marker VALUES (%s, %s, %s, %s)", source.fetchone()
        )
    standby_subscription.create_seed(
        name,
        slot=name,
        publication=PUBLICATION,
        conninfo=publisher,
        ca_sha256=os.environ["IKI_DB_SSLROOTCERT_SHA256"],
        worker_ca="/tls/tls.crt",
        worker_addr="",
        worker_port="5432",
        using=database,
    )
    standby_subscription.start_seed(
        name,
        before=before,
        after=after,
        slot=name,
        origin_lsn=format_lsn(boundary.origin_lsn),
        using=database,
    )
    standby_verify.wait_for_marker(after, using=database, timeout=20)
    return after


def _compare(database: str) -> tuple[str, ...]:
    from iki_server.core import standby_verify

    with standby_verify.matching_snapshots(database, apply_timeout=20, scan_timeout=30) as marker:
        return standby_verify.compare(marker, database, PUBLICATION).differences


def _copy_fixture(source: str, target: str, *, producer: str = "source") -> None:
    cli = [
        "kubectl",
        "--context",
        os.environ["IKI_TEST_STANDBY_CONTEXT"],
        "-n",
        os.environ["IKI_TEST_STANDBY_NAMESPACE"],
        "exec",
        "-i",
    ]
    dump = subprocess.run(  # noqa: S603 - local kind and test databases
        [
            *cli,
            f"deployment/{producer}",
            "--",
            "pg_dump",
            "-U",
            "postgres",
            "-Fc",
            "--no-subscriptions",
            "--no-publications",
            source,
        ],
        check=True,
        stdout=subprocess.PIPE,
    )
    # The fixture copies data into an independent cluster with its own roles.
    subprocess.run(  # noqa: S603 - local kind and test databases
        [
            *cli,
            "deployment/recovery",
            "--",
            "pg_restore",
            "--no-acl",
            "-U",
            "postgres",
            "-d",
            target,
        ],
        check=True,
        input=dump.stdout,
    )


if __name__ == "__main__":
    main()
