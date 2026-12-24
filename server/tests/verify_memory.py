"""Measure the real record check in a fresh process, outside the importer's peak RSS."""

import json
import os
import resource
import sys
from pathlib import Path
from unittest.mock import patch

import django
from django.conf import settings


def peak_bytes() -> int:
    # On Linux getrusage may include the parent's high water mark before exec.
    status = Path("/proc/self/status")
    if status.exists():
        peak = next(line for line in status.read_text().splitlines() if line.startswith("VmHWM:"))
        return int(peak.split()[1]) * 1024
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def main() -> None:
    from django.core.management import call_command

    settings.DATABASES["default"].update(json.loads(os.environ["CHECK_DATABASE"]))
    django.setup()
    from iki_server.audit.models import RecordCheck
    from iki_server.entities.management.commands import verify_records

    advance = verify_records.advance
    peaks: list[int] = []

    def sample(progress: RecordCheck) -> bool:
        if progress.checked in (100_000, 1_000_000):
            peaks.append(peak_bytes())
            print(f"{progress.checked:,} records, peak {peaks[-1]:,} bytes", flush=True)  # noqa: T201
        if len(peaks) == 2:
            # Stop at a committed batch boundary even on the larger 10M fixture.
            raise SystemExit(0 if peaks[1] <= peaks[0] + 32 * 1024**2 else "Unbounded RSS growth")
        return advance(progress)

    with patch.object(verify_records, "advance", sample):
        call_command("verify_records")
    sys.exit("Verification finished before both samples were taken")


if __name__ == "__main__":
    main()
