"""Product dev and the fixture build use the same product plugins and compute bindings, and
`make dev-slurm`'s build rebinds only what its overlay binds."""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from deploy.dev import config
from deploy.dev.config import DEV, compose

from iki_spec import compute, lockfile, naming

FIXTURE_PLUGINS = {
    "acme/lims_connector",
    "acme/hosted_models",
    "fixtures/worker_execution",
    "acme/liquid_handling",
    "fixtures/compound_stocks",
}


def _product_bindings() -> list[dict[str, Any]]:
    data = yaml.safe_load_all((DEV / "compute.yaml").read_text())
    return [
        member
        for document in data
        for member in (
            [b for b, _ in compute.binding_members(document)]
            if document["kind"] == "EnvironmentBinding"
            else [document]
        )
    ]


def test_fixture_lock_only_adds_its_plugins_and_compute(tmp_path: Path) -> None:
    compose(tmp_path, ["fixtures"])
    product = lockfile.load_lock(DEV / lockfile.FILENAME)
    combined = lockfile.load_lock(tmp_path / lockfile.FILENAME, test_only=True)
    assert product.lock is not None, product.problems
    assert combined.lock is not None, combined.problems

    base = {p.name for p in product.lock.plugins}
    assert base == naming.FIRST_PARTY - {naming.CORE} - FIXTURE_PLUGINS
    assert {p.name for p in combined.lock.plugins} == base | FIXTURE_PLUGINS
    for plugin in combined.lock.plugins:
        assert plugin.local is not None
        actual = yaml.safe_load((tmp_path / plugin.local / "plugin.yaml").read_text())
        assert actual["name"] == plugin.name

    product_compute = _product_bindings()
    combined_compute = list(yaml.safe_load_all((tmp_path / "compute.yaml").read_text()))
    assert combined_compute[: len(product_compute)] == product_compute
    for docs, expected in ((product_compute, base), (combined_compute, base | FIXTURE_PLUGINS)):
        for doc in docs:
            if doc["kind"] in {"EnvironmentBinding", "ApiPrice"}:
                qualified_name = doc.get("environment") or doc["api"]
                assert qualified_name.rsplit(".", 1)[0] in expected


def test_slurm_overlay_adds_its_template_and_rebinds_only_its_environment(tmp_path: Path) -> None:
    compose(tmp_path, ["slurm"])
    product = _product_bindings()
    overlay = list(yaml.safe_load_all((DEV / "slurm" / "compute.yaml").read_text()))
    combined = list(yaml.safe_load_all((tmp_path / "compute.yaml").read_text()))
    rebound = {d["environment"] for d in overlay if d["kind"] == "EnvironmentBinding"}
    assert rebound == {"iki/protein.alignment-tools"}
    kept = [d for d in product if d.get("environment") not in rebound]
    assert combined == kept + overlay
    (template,) = [d for d in overlay if d["kind"] == "ComputeTemplate"]
    assert template["provisioner"] == "slurm"
    assert template["slurm"]["cluster"] == "hpc1"
    # Its lockfile is the product's: the overlay adds no plugins.
    assert (tmp_path / lockfile.FILENAME).exists()
    combined_lock = lockfile.load_lock(tmp_path / lockfile.FILENAME)
    product_lock = lockfile.load_lock(DEV / lockfile.FILENAME)
    assert combined_lock.lock is not None, combined_lock.problems
    assert product_lock.lock is not None, product_lock.problems
    assert {p.name for p in combined_lock.lock.plugins} == {
        p.name for p in product_lock.lock.plugins
    }


def test_an_overlay_rebinds_one_member_of_a_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    product = tmp_path / "product"
    overlay = product / "overlay"
    overlay.mkdir(parents=True)
    monkeypatch.setattr(config, "DEV", product)
    (product / "compute.yaml").write_text(
        "apiVersion: iki/v1\nkind: EnvironmentBinding\n"
        "environments: [acme/lab.first, acme/lab.second]\n"
        "templates: [{template: backend-small}]\n"
    )
    (overlay / "compute.yaml").write_text(
        "apiVersion: iki/v1\nkind: EnvironmentBinding\n"
        "environment: acme/lab.second\n"
        "templates: [{template: backend-large}]\n"
    )
    destination = tmp_path / "combined"
    compose(destination, ["overlay"])
    bindings = list(yaml.safe_load_all((destination / "compute.yaml").read_text()))
    assert {b["environment"]: b["templates"] for b in bindings} == {
        "acme/lab.first": [{"template": "backend-small"}],
        "acme/lab.second": [{"template": "backend-large"}],
    }


@pytest.mark.parametrize("image", ["server", "worker"])
@pytest.mark.parametrize(("fixtures", "slurm"), [(False, False), (True, False), (False, True)])
def test_build_selects_test_only_for_fixtures(
    tmp_path: Path, image: str, fixtures: bool, slurm: bool
) -> None:
    # Observe the deploy CLI call without building any images.
    uv = tmp_path / "uv"
    uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    uv.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    env.pop("IKI_DEV_FIXTURES", None)
    env.pop("IKI_DEV_SLURM", None)
    if fixtures:
        env["IKI_DEV_FIXTURES"] = "1"
    if slurm:
        env["IKI_DEV_SLURM"] = "1"
    result = subprocess.run(  # noqa: S603 - repository script with fixed arguments
        [str(DEV / "build-plugins.sh"), image, "--output", "out"],
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    args = result.stdout.splitlines()
    assert ("--test-only" in args) == fixtures
    assert args[args.index("build") + 1] == (
        f"build/dev/{image}-config" if fixtures or slurm else "deploy/dev"
    )
    assert "--allow-local" in args
