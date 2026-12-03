"""Installed as iki_installed_plugins only on a verified stock image."""

import hashlib
import json
import os
import sys
from importlib.machinery import PathFinder
from pathlib import Path

from iki_server import __version__

IKI_VERSION = __version__

APPS: list[str] = []


def _verify() -> None:
    directory = Path(__file__).parent
    overlay = directory.parent.resolve()
    other_paths = [entry for entry in sys.path if Path(entry).resolve() != overlay]
    if PathFinder.find_spec("iki_installed_plugins", other_paths) is not None:
        raise RuntimeError("The stock plugin lock cannot cover an installed plugin package.")

    image = json.loads((directory / "image.json").read_text("utf-8"))
    digest = os.environ.get("IKI_DEPLOYMENT_IMAGE", "").rsplit("@", 1)[-1]
    revision = Path("/opt/iki/build-revision").read_text("utf-8").strip()
    if (digest, revision) != (image["digest"], image["revision"]):
        raise RuntimeError("The stock plugin lock was prepared for a different server image.")

    lock = (directory / "plugins.lock.yaml").read_bytes()
    record = json.loads((directory / "lock.json").read_text("utf-8"))
    if lock != b"apiVersion: iki/v1\nkind: PluginLock\nplugins: []\n" or record != {
        "lockfile_sha256": hashlib.sha256(lock).hexdigest(),
        "lock": {"apiVersion": "iki/v1", "kind": "PluginLock", "plugins": []},
        "plugins": [],
    }:
        raise RuntimeError("The stock plugin lock is not the canonical empty deployment lock.")


_verify()
