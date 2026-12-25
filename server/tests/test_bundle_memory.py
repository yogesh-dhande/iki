"""Writing, checking and planning a bundle hold a bounded amount however long its records'
histories (ADR 0400): ten times the revisions of each record leave every step's peak memory
where it was. What a step keeps of every record is at most a few of its IDs, never its
history, so ten times the records raise it by little more than those."""

from pathlib import Path
from typing import Any

import pytest
from bundle_memory import PUBLIC, measure, mib
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from iki_server.bundles import imports

#: The most any step's peak may be above what its process held as it began.
BOUND = 64 * 1024 * 1024
#: The most each record may add to a step's peak: a few of its IDs, never its history,
#: which takes kilobytes a revision.
PER_RECORD = 2048
#: The most ten times the revisions may add to a step's peak: a batch of records' revisions'
#: IDs, as an import's plan holds them (``imports.BATCH_REVISIONS``).
HISTORY = 16 * 1024 * 1024


@pytest.mark.django_db(transaction=True)
def test_a_bundles_memory_stays_flat_as_its_project_grows(
    s3: Any, settings: Any, tmp_path: Path, spans: InMemorySpanExporter
) -> None:
    settings.IKI_BUNDLE_TRUSTED_KEYS = {"test": (PUBLIC,)}
    small = measure(1_000, 10, tmp_path / "small.tar.gz", spans)
    longer = measure(1_000, 100, tmp_path / "longer.tar.gz", spans)
    larger = measure(10_000, 10, tmp_path / "larger.tar.gz", spans)
    said = [
        f"{a.name}: {mib(a.rise)} for 1,000 records of 10 revisions, {mib(b.rise)} of 100, "
        f"{mib(c.rise)} for 10,000 of 10"
        for a, b, c in zip(small, longer, larger, strict=True)
    ]
    for a, b, c in zip(small, longer, larger, strict=True):
        assert max(b.rise, c.rise) < BOUND, said
        assert b.rise - a.rise < HISTORY, said
        assert c.rise - a.rise < 9_000 * PER_RECORD, said


def test_a_plan_holds_a_batch_of_records_or_of_revisions_whichever_is_fewer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(imports, "BATCH", 4)
    monkeypatch.setattr(imports, "BATCH_REVISIONS", 10)
    # A plate read daily for a year, four new tubes, then two plates read for a week.
    lines = [
        {"id": "plate", "revisions": ["r"] * 365},
        *({"id": f"tube {n}", "revisions": ["r"]} for n in range(4)),
        {"id": "plate 2", "revisions": ["r"] * 7},
        {"id": "plate 3", "revisions": ["r"] * 7},
        {"id": "tube 4", "revisions": ["r"]},
    ]
    held = [[line["id"] for line in batch] for batch in imports._held(lines)]
    assert held == [
        ["plate"],
        ["tube 0", "tube 1", "tube 2", "tube 3"],
        ["plate 2", "plate 3"],
        ["tube 4"],
    ]
