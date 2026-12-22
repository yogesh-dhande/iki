"""Faults the installer drill injects into ``install.py upgrade`` and ``change-settings``,
to prove that a failed one rolls back cleanly (scripts/ci/test-installer-vm.sh).

Never part of a release: scripts/ci/package_installer.py packages the installer's files by
name and leaves this one out, and its test checks that. The drill copies it beside the
extracted package, and the installer only loads it from there. It acts only when
``IKI_INSTALLER_DRILL_FAULT`` names one of these faults:

- ``migration``: the migration Job is given one second, so it fails before it migrates.
- ``health``: the upgraded release fails its health check, after its migration changed the
  database: the rollback has to restore it.
- ``settings``: ``install.py change-settings`` fails its health check, once Iki runs on the
  new settings: the old ones have to come back.
- ``interrupted``: ``install.py change-settings`` is killed at the same moment, as by a
  power cut.
"""

from __future__ import annotations

import os
import signal
from typing import Any

VARIABLE = "IKI_INSTALLER_DRILL_FAULT"
FAULTS = ("migration", "health", "settings", "interrupted")


def chosen() -> str | None:
    fault = os.environ.get(VARIABLE)
    if fault is not None and fault not in FAULTS:
        raise SystemExit(f"{VARIABLE} is one of {', '.join(FAULTS)}.")
    return fault


def values() -> dict[str, Any]:
    """Helm values merged into the upgrade's."""
    if chosen() == "migration":
        return {"migrate": {"activeDeadlineSeconds": 1}}
    return {}


def at(stage: str) -> str | None:
    """A failure to raise at ``stage``, if the drill asked for one there."""
    fault = chosen()
    if fault == "interrupted" and stage == "settings":
        os.kill(os.getpid(), signal.SIGKILL)
    if fault == stage == "health":
        return "The installer drill failed this upgrade's health check on purpose."
    if fault == stage == "settings":
        return "The installer drill failed this change's health check on purpose."
    return None
