"""A mismatch keeps both sides' evidence from the same point."""

import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from standby_promotion_evidence import compare_drained

from iki_server.core import cutover_data, standby_verify


def test_drained_comparison_preserves_counts_and_checksums(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        standby_verify,
        "_relations",
        lambda alias, publication: (
            {"different": 1, "missing": 2} if alias == "default" else {"different": 3},
            True,
        ),
    )

    def checksum(value: int) -> str:
        return sha256(str(value).encode()).hexdigest()

    def read_table(
        name: str, oid: int, *, binary_text_cast: bool, using: str = "default"
    ) -> cutover_data.TableEvidence:
        assert binary_text_cast
        return cutover_data.TableEvidence(rows=oid, sha256=checksum(oid), definition=checksum(0))

    monkeypatch.setattr(cutover_data, "table_evidence", read_table)
    marker = uuid4()
    path = tmp_path / "drained-checksums.jsonl"
    verification = compare_drained(marker, "recovery", "proof", path=path)
    assert verification.marker == marker
    assert verification.differences == ("different", "missing")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[0] == {
        "source_tables": ["different", "missing"],
        "standby_tables": ["different"],
        "missing_on_standby": ["missing"],
    }
    assert {(row["table"], row["side"]): (row["rows"], row["sha256"]) for row in rows[1:]} == {
        ("different", "source"): (1, checksum(1)),
        ("different", "standby"): (3, checksum(3)),
        ("missing", "source"): (2, checksum(2)),
        ("missing", "standby"): (None, None),
    }
