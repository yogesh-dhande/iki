"""Author docs keep the version table in sync with the manifest schemas."""

import subprocess
import sys
from pathlib import Path


def test_the_plugin_version_table_matches_the_schemas() -> None:
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(  # noqa: S603 - this interpreter and repository script
        [sys.executable, str(root / "scripts/plugin_version_table.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
