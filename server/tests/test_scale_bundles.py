"""Load test (ADR 0400): a project's bundle is written, checked offline and planned for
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

pytestmark = [pytest.mark.scale, pytest.mark.django_db(transaction=True)]

RECORDS = int(os.environ.get("IKI_SCALE_BUNDLE_RECORDS", "100000"))
REVISIONS = int(os.environ.get("IKI_SCALE_BUNDLE_REVISIONS", "10"))
#: The most each step's peak may be above what its process held as it began.
BOUND = 256 * 1024 * 1024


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
    for step in steps:
        assert step.rise < BOUND, (step.name, mib(step.rise))
