"""Publication, interruption and offline verification of the independent stream."""

import json
from collections.abc import Iterator
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.utils import timezone
from opentelemetry.metrics import CallbackOptions

from iki_server.audit import archive, delivery, log, transport
from iki_server.audit.models import Pending, StreamCursor
from iki_server.core import backup_health, read_only, standby_drain
from iki_server.observability.logging import configure_logging

pytestmark = pytest.mark.django_db


@pytest.fixture
def output() -> Iterator[StringIO]:
    stream = StringIO()
    configure_logging("ERROR", "console", stream=stream)
    try:
        while delivery.drain():
            pass
        stream.seek(0)
        stream.truncate()
        yield stream
    finally:
        configure_logging()


@pytest.mark.parametrize(
    ("level", "fmt"), [("WARNING", "json"), ("ERROR", "console"), ("INFO", "console")]
)
def test_large_export_is_one_complete_event_at_every_log_level(
    output: StringIO, level: str, fmt: str
) -> None:
    configure_logging(level, fmt, output)
    event = log.record("encryption.rotated", data={"records": ["ä" * 42] * 10_000})
    assert delivery.drain() == 1
    lines = output.getvalue().splitlines(keepends=True)
    assert len(lines) > 70
    assert max(len(line.encode()) for line in lines) <= transport.MAX_LINE
    wrapped = [json.dumps({"jsonPayload": json.loads(line)}) for line in reversed(lines)]
    assert list(archive.events(wrapped + lines)) == [log.message(event)]
    with pytest.raises(transport.StreamError, match="part"):
        list(archive.events(lines[1:]))
    altered = json.loads(lines[0])
    altered["content"] = "YQ=="
    with pytest.raises(transport.StreamError, match="damaged"):
        list(archive.events([json.dumps(altered), *lines[1:]]))
    with pytest.raises(transport.StreamError, match="Conflicting"):
        list(archive.events([json.dumps(altered), *lines]))


def test_archive_identifies_lost_events_and_whole_windows(output: StringIO) -> None:
    for _ in range(3):
        log.record("encryption.rotated")
        delivery.drain()
    lines = output.getvalue().splitlines()
    assert len(lines) == 6
    for lost in ({2}, {3}, {2, 3}, {5}):
        with pytest.raises(transport.StreamError, match="window"):
            list(archive.events(line for i, line in enumerate(lines) if i not in lost))
    changed = json.loads(lines[1])
    changed["ids_sha256"] = "0" * 64
    with pytest.raises(transport.StreamError, match="window"):
        list(archive.events([lines[0], json.dumps(changed)]))


@pytest.mark.parametrize("fail_at", [0, 1, 2, 3])
def test_a_kill_before_ack_replays_the_same_window(
    output: StringIO, monkeypatch: pytest.MonkeyPatch, fail_at: int
) -> None:
    event = log.record("encryption.rotated")
    write = output.write
    emitted = 0

    def interrupted(line: str) -> int:
        nonlocal emitted
        if emitted == fail_at:
            raise SystemExit
        emitted += 1
        return write(line)

    with monkeypatch.context() as patch, pytest.raises(SystemExit):
        patch.setattr(output, "write", interrupted)
        if fail_at == 2:
            patch.setattr(delivery, "_acknowledge", lambda cursor: throw())
        if fail_at == 3:
            save = StreamCursor.save

            def stop_after_delete(cursor: StreamCursor, **kwargs: Any) -> None:
                if not cursor.sealed_at:
                    raise SystemExit
                save(cursor, **kwargs)

            patch.setattr(StreamCursor, "save", stop_after_delete)
        delivery.drain()
    assert Pending.objects.filter(pk=event.pk).exists()
    window = StreamCursor.objects.get()
    assert window.members == [event.pk]
    next_event = log.record("encryption.rotated")
    assert delivery.drain() == 1
    assert Pending.objects.get().pk == next_event.pk
    assert delivery.drain() == 1
    assert not Pending.objects.exists()
    assert StreamCursor.objects.get().members == []
    assert {e["audit_id"] for e in archive.events(output.getvalue().splitlines())} == {
        str(event.pk),
        str(next_event.pk),
    }


def throw() -> None:
    raise SystemExit


def test_only_one_runner_drains_and_a_deposed_writer_holds_its_queue(output: StringIO) -> None:
    from contextlib import closing

    from django.db import connection

    from iki_server.core.models import DeploymentMode

    event = log.record("encryption.rotated")
    with closing(connection.copy()) as peer, peer.cursor() as other:
        other.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))", [delivery.LOCK])
        try:
            assert not delivery.drain()
        finally:
            other.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", [delivery.LOCK])
    DeploymentMode.objects.update_or_create(pk=1, defaults={"deposed_generation": "old"})
    assert not delivery.drain()
    assert Pending.objects.filter(pk=event.pk).exists()
    assert not output.getvalue()
    DeploymentMode.objects.update(deposed_generation="")
    assert delivery.drain() == 1


def test_migrator_and_tasks_use_the_same_publisher(
    output: StringIO, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = log.record("encryption.rotated")
    settings.IKI_RECOVERY_MODE_REASON = "Testing a restored copy"
    assert not delivery.drain()
    with pytest.raises(transport.StreamError, match="fenced"):
        delivery.migrate(event)
    settings.IKI_RECOVERY_MODE_REASON = ""
    with monkeypatch.context() as patch:
        patch.setattr(standby_drain, "current", lambda: standby_drain.Refusal("Draining"))
        assert not delivery.drain()
    assert not output.getvalue()
    read_only.set_mode(enabled=True, explanation="Upgrading", operator="Ada")
    delivery.migrate(event)
    assert not Pending.objects.filter(pk=event.pk).exists()
    assert log.message(event) in list(archive.events(output.getvalue().splitlines()))
    assert delivery.drain() == 0


def test_web_metrics_see_stalled_publisher_and_oldest_backlog(
    output: StringIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The callback normally runs on its own thread, outside the test transaction.
    monkeypatch.setattr(backup_health, "close_old_connections", lambda: None)
    old = timezone.now() - timedelta(minutes=6)
    StreamCursor.objects.update(acknowledged_at=old)
    assert delivery.drain() == 0
    assert json.loads(output.getvalue())["count"] == 0
    log.record("encryption.rotated")
    Pending.objects.update(queued_at=old)
    StreamCursor.objects.update(acknowledged_at=old)
    assert {"audit_drain", "audit_backlog"} <= {a.code for a in backup_health.status().alerts}
    readings = list(backup_health._audit_observations(CallbackOptions()))
    assert len(readings) == 2 and all(r.value >= 360 for r in readings)
    assert delivery.drain() == 1
    assert all(r.value < 5 for r in backup_health._audit_observations(CallbackOptions()))


def test_restored_database_forks_from_last_known_window(output: StringIO) -> None:
    from django.db import transaction

    from iki_server.core import recovery_mode, recovery_reconcile

    kept = log.record("encryption.rotated")
    delivery.drain()
    previous = StreamCursor.objects.get().window_id
    # Restore a transaction snapshot. The independently published bytes survive.
    with transaction.atomic():
        abandoned = []
        for _ in range(2):
            log.record("encryption.rotated")
            delivery.drain()
            abandoned.append(StreamCursor.objects.get().window_id)
        transaction.set_rollback(True)
    session = recovery_mode.enable(
        operator="Ada", explanation="Verify restored data", restored_at=timezone.now()
    )
    assert not delivery.drain()
    recovery_reconcile.reconcile(operator="Ada", explanation="Read durable receipts")
    recovery_mode.disable(operator="Ada", explanation="Reconciled")
    new = log.record("encryption.rotated")
    delivery.drain()
    lines = output.getvalue().splitlines()
    branch = json.loads(lines[-1])
    assert branch["predecessor"] == str(previous)
    assert branch["recovery_point"] == str(session.pk)
    assert branch["window_id"] not in {str(i) for i in abandoned}
    reports: list[str] = []
    active = list(archive.events(reversed(lines), report=reports.append))
    assert [e for e in active if e["event"] == "encryption.rotated"] == [
        log.message(kept),
        log.message(new),
    ]
    assert reports == [
        f"Audit window {i} was superseded by recovery {session.pk}." for i in abandoned
    ]
    # A later window on the live branch must still link to that branch.
    log.record("encryption.rotated")
    delivery.drain()
    with pytest.raises(transport.StreamError, match="predecessor"):
        list(
            archive.events(
                line
                for line in output.getvalue().splitlines()
                if json.loads(line)["window_id"] != branch["window_id"]
            )
        )
