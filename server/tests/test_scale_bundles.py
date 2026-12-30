"""Load test (ADR 0401): a project's bundle is written, checked offline and planned for
import holding a bounded amount, however many revisions the project has.

A project holds ``IKI_SCALE_BUNDLE_RECORDS`` tubes (100,000 by default) of
``IKI_SCALE_BUNDLE_REVISIONS`` revisions each (10): a million revisions. Each step must
stay within :data:`BOUND` of what its process held as it began (:mod:`bundle_memory`).
``make check-scale-bundles`` runs it, and prints each step's time and peak.
"""

import os
from pathlib import Path
from typing import Any

import pytest
from bundle_memory import PUBLIC, measure, mib
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

pytestmark = [pytest.mark.scale, pytest.mark.timing, pytest.mark.django_db(transaction=True)]

RECORDS = int(os.environ.get("IKI_SCALE_BUNDLE_RECORDS", "100000"))
REVISIONS = int(os.environ.get("IKI_SCALE_BUNDLE_REVISIONS", "10"))
#: The most each step's peak may be above what its process held as it began.
BOUND = 256 * 1024 * 1024
#: Wall time for the weekly fixture of 100,000 tubes with ten revisions apiece.
PLAN_SECONDS = 1_000


def test_a_large_projects_bundle_is_written_checked_and_planned_in_bounded_memory(
    s3: Any, settings: Any, tmp_path: Path, spans: InMemorySpanExporter
) -> None:
    settings.IKI_BUNDLE_TRUSTED_KEYS = {"test": (PUBLIC,)}
    out = tmp_path / "bundle.tar.gz"
    steps = measure(RECORDS, REVISIONS, out, spans)
    print(  # noqa: T201 - the load test's report
        f"{RECORDS:,} records of {REVISIONS} revisions, a {mib(out.stat().st_size)} bundle:"
    )
    for step in steps:
        print(f"  {step.name}: {step.seconds:,.1f}s, peak {mib(step.rise)} above its start")  # noqa: T201
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as report:
            report.write(f"### Bundle of {RECORDS:,} records with {REVISIONS} revisions each\n\n")
            report.write("| Phase | Seconds | Peak above start |\n| --- | ---: | ---: |\n")
            for step in steps:
                report.write(f"| {step.name} | {step.seconds:.1f} | {mib(step.rise)} |\n")
    for step in steps:
        assert step.rise < BOUND, (step.name, mib(step.rise))
    if (RECORDS, REVISIONS) == (100_000, 10):
        assert steps[-1].seconds <= PLAN_SECONDS, steps[-1]


def test_plan_sql_grows_with_batches_of_unique_barcodes(
    s3: Any, settings: Any, tmp_path: Path, spans: InMemorySpanExporter
) -> None:
    settings.IKI_BUNDLE_TRUSTED_KEYS = {"test": (PUBLIC,)}
    counts = []
    for records in (100, 1_000):
        plan = measure(records, 10, tmp_path / f"{records}.tar.gz", spans)[-1]
        print(  # noqa: T201
            f"Plan for {records} tubes: {plan.statements} SQL statements in {plan.seconds:.3f}s",
            flush=True,
        )
        counts.append(plan.statements)
    small, large = counts
    assert 0 < small <= large <= 100, counts
    assert large - small <= 20, counts
