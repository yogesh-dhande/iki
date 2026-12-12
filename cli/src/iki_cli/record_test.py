"""Run record scenarios in the compiled, migrated server harness (ADR 0391)."""

import json
import tempfile
from pathlib import Path
from typing import TextIO

from iki_cli import author_harness, plugin_sources
from iki_spec.record_tests import RecordTest

LOG_LINES = 20


def run(
    directory: Path,
    inputs: plugin_sources.Inputs,
    tests: list[RecordTest],
    database: str,
    out: TextIO,
    err: TextIO,
) -> bool:
    with tempfile.TemporaryDirectory(prefix="iki-record-tests-") as staging:
        build = Path(staging) / "build"
        if author_harness.build(directory, inputs, build, err) is None:
            return False
        state = Path(staging) / "tests.json"
        state.write_text(json.dumps({"tests": [test.body for test in tests]}), "utf-8")
        scratch = author_harness.ScratchDatabase(database, err, purpose="records")
        with scratch as url:
            if url is None:
                return False
            done = author_harness.run_server(
                "iki_server.plugins.record_test", build, url, str(state)
            )
            if done.returncode:
                err.write("error: the record test server stopped before it reported results.\n")
                _log(err, done.stdout + done.stderr)
                return False
            found = json.loads(state.read_text("utf-8"))
            if "deploy_error" in found:
                err.write(f"error: {found['deploy_error']}\n")
                _log(err, found["deploy_log"])
                return False
        results = found["results"]
        for test, error in zip(tests, results, strict=True):
            out.write(f"  {'ok    ' if error is None else 'FAILED'}  {test.name} ({test.file})\n")
            if error is not None:
                out.write(f"          {error}\n")
        passed = results.count(None)
        out.write(f"{passed} of {len(tests)} record tests passed.\n")
        return passed == len(tests) and not scratch.left


def _log(err: TextIO, log: str) -> None:
    err.write("".join(f"  | {line}\n" for line in log.splitlines()[-LOG_LINES:]))
