"""Identify the release serving requests even while old web pods drain."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

LIBRARY = Path(__file__).resolve().parents[1] / "recovery-lib.sh"
OLD, NEW = "sha256:" + "a" * 64, "sha256:" + "b" * 64


def pod(digest: str, *, ready: bool = True, deleting: bool = False) -> dict[str, Any]:
    return {
        "metadata": {"deletionTimestamp": "2026-12-21T03:28:04Z"} if deleting else {},
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": str(ready)}],
            "containerStatuses": [{"name": "web", "imageID": f"registry/iki@{digest}"}],
        },
    }


@pytest.mark.parametrize(
    ("pods", "expected"),
    [
        ([pod(OLD, deleting=True), pod(NEW), pod(NEW)], NEW),
        ([pod(OLD, ready=False), pod(NEW)], NEW),
        ([pod(OLD, deleting=True), pod(NEW, ready=False)], None),
        ([pod(OLD), pod(NEW)], None),
        ([pod(NEW), pod("")], None),
    ],
)
def test_the_ready_web_pods_must_agree_on_one_image(
    pods: list[dict[str, Any]], expected: str | None
) -> None:
    result = subprocess.run(  # noqa: S603 - checked-in Bash function against a fixture
        ["/bin/bash", "-ec", 'source "$1"; kc() { cat; }; web_digest', "test", str(LIBRARY)],
        input=json.dumps({"items": pods}),
        capture_output=True,
        text=True,
        check=False,
    )
    if expected is None:
        assert result.returncode != 0 and not result.stdout
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected
