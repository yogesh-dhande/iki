"""The pull-request dependency review allows every licence exception we reviewed.

osv-scanner.toml records each reviewed licence exception, with its reasons, and
check-deps enforces it. GitHub's dependency review reads its own list, so an
exception missing there fails every pull request that bumps that package.
"""

import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
ECOSYSTEMS = {"PyPI": "pypi", "npm": "npm", "crates.io": "cargo"}


def reviewed_exceptions() -> set[str]:
    overrides = tomllib.loads((ROOT / "osv-scanner.toml").read_text())["PackageOverrides"]
    return {
        f"pkg:{ECOSYSTEMS[o['ecosystem']]}/{o['name']}"
        for o in overrides
        if o.get("license", {}).get("ignore")
    }


def review_allows() -> set[str]:
    config = yaml.safe_load((ROOT / ".github" / "dependency-review-config.yml").read_text())
    # A versioned entry (pkg:cargo/notify@9.0.0) covers its package; a scope's @
    # (pkg:npm/@fontsource-variable/inter) comes before the last slash.
    allowed = set()
    for entry in config["allow-dependencies-licenses"]:
        head, _, name = entry.rpartition("/")
        allowed.add(f"{head}/{name.split('@', 1)[0]}")
    return allowed


def test_dependency_review_allows_each_reviewed_licence_exception() -> None:
    assert reviewed_exceptions() - review_allows() == set()
