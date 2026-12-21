"""The slow-apply proof records the disconnected worker and source slot before refusing."""

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
import standby_apply_lag

from iki_server.core.recovery_authority import StandbyReading


@pytest.fixture
def cloud_sql_sender_timeout() -> str:
    return (Path(__file__).with_name("fixtures") / "cloud-sql-walsender-timeout.log").read_text()


def test_sender_timeout_is_not_mistaken_for_a_stalled_connected_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cloud_sql_sender_timeout: str
) -> None:
    assert "terminating walsender process due to replication timeout" in cloud_sql_sender_timeout
    connected = StandbyReading(
        observed_at=datetime(2026, 12, 19, tzinfo=UTC),
        slot="streaming",
        reserve_bytes=100 * 1024**3,
        retained_bytes=8 * 1024**2,
        subscription_enabled=True,
    )
    disconnected = connected.model_copy(
        update={"slot": "disconnected", "retained_bytes": 12 * 1024**2, "apply_errors": 1}
    )
    monkeypatch.setattr(
        standby_apply_lag, "sample", Mock(side_effect=[connected, connected, disconnected])
    )
    source = {"pid": 7, "reply_time": "earlier", "wal_status": "reserved"}
    subscriber = {"pid": 8, "enabled": True}
    monkeypatch.setattr(
        standby_apply_lag,
        "_read",
        Mock(
            side_effect=[
                source,
                subscriber,
                source,
                subscriber,
                {**source, "pid": None},
                {**subscriber, "pid": None, "apply_errors": 1},
            ]
        ),
    )
    monkeypatch.setattr(standby_apply_lag, "sleep", lambda _: None)
    connection = MagicMock()
    monkeypatch.setattr(standby_apply_lag, "connections", {"default": connection})
    evidence = tmp_path / "samples.jsonl"

    with pytest.raises(AssertionError, match="lost its original connected subscription"):
        standby_apply_lag.prove(
            connection,
            slot="original",
            mark=uuid4,
            confirm=Mock(),
            budget=lambda: 60,
            evidence=evidence,
        )

    last = json.loads(evidence.read_text().splitlines()[-1])
    assert last["phase"] == "under-load"
    assert last["publisher"] == {**source, "pid": None}
    assert last["subscriber"] == {**subscriber, "pid": None, "apply_errors": 1}
    assert last["reading"]["retained_bytes"] == 12 * 1024**2
    assert last["reading"]["slot"] == "disconnected"
    assert connection.execute.call_args_list[-2].args[0].startswith("DROP TRIGGER")
    assert connection.execute.call_args_list[-1].args[0].startswith("DROP FUNCTION")
