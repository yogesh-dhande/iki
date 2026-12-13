"""Compose a dev deployment's config from the product config and overlays on it.

An overlay is a directory beside this file with a compute.yaml, and perhaps a
plugins.lock.yaml of its own: `fixtures` (dev-ci's plugins and their compute) and
`slurm` (the container Slurm cluster's template, ``make dev-slurm``). An overlay's
compute.yaml adds templates and bindings; its binding for an environment the product
config binds replaces that one, as a deployment rebinds an environment to its cluster.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

import yaml

from iki_spec import API_VERSION, compute, lockfile, schemas

DEV = Path(__file__).resolve().parent
OVERLAYS = ("fixtures", "slurm")


def _documents(path: Path) -> list[dict[str, Any]]:
    documents: list[dict[str, Any]] = []
    for document in yaml.safe_load_all(path.read_text()):
        if not document:
            continue
        if document.get("kind") == "EnvironmentBinding" and "environments" in document:
            issues = schemas.check("environment-binding", document)
            if issues:
                raise ValueError(f"{path}: " + "; ".join(issue.message for issue in issues))
            documents.extend(member for member, _ in compute.binding_members(document))
        else:
            documents.append(document)
    return documents


def compose(output: Path, overlays: list[str]) -> None:
    """Write the combined configuration where this image build can read it."""
    sources = [DEV, *(DEV / name for name in overlays)]
    pins = []
    for source in sources:
        if not (source / lockfile.FILENAME).exists():
            continue
        result = lockfile.load_lock(source / lockfile.FILENAME, test_only=source != DEV)
        if result.lock is None:
            raise ValueError("\n".join(f"{p.file}: {p.message}" for p in result.problems))
        for plugin in result.lock.plugins:
            pin = plugin.to_dict()
            for key in ("local", "settings"):
                if key in pin:
                    pin[key] = os.path.relpath(source / pin[key], output)
            pins.append(pin)

    documents: list[dict[str, Any]] = []
    for source in sources:
        overlay = _documents(source / compute.FILENAME)
        rebound = {d["environment"] for d in overlay if d.get("kind") == "EnvironmentBinding"}
        documents = [
            d
            for d in documents
            if d.get("kind") != "EnvironmentBinding" or d["environment"] not in rebound
        ]
        documents += overlay

    output.mkdir(parents=True, exist_ok=True)
    (output / lockfile.FILENAME).write_text(
        yaml.safe_dump(
            {"apiVersion": API_VERSION, "kind": lockfile.KIND, "plugins": pins},
            sort_keys=False,
        )
    )
    (output / compute.FILENAME).write_text(yaml.safe_dump_all(documents, sort_keys=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", type=Path)
    parser.add_argument("overlays", nargs="+", choices=OVERLAYS)
    args = parser.parse_args()
    compose(args.output, args.overlays)
