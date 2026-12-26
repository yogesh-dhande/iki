#!/usr/bin/env python3
"""The plugin lock of a release's first-party server image: every plugin in ``plugins/``.

Each release builds one server image with all of Iki's own plugins, each pinned to the
release commit, as a lab's config repository pins them (ADR 0400). This writes that
lockfile for a commit, from the plugins Git tracks there, so the image's build and the
signed release manifest that names it read the same bytes and the same SHA-256.

    python3 -IB scripts/ci/first_party_lock.py DIRECTORY [--seed-cache CACHE_HOME]

writes DIRECTORY/plugins.lock.yaml for HEAD and prints its SHA-256, with the machines
the plugins' actions run on beside it: deploy/first-party/compute.yaml as Git tracks it
there (ADR 0402). With --seed-cache, it
also fetches HEAD from this checkout into the bare cache `iki deploy build` reads first
under CACHE_HOME (its XDG_CACHE_HOME, iki_cli.fetch), so the build needs no network for
Iki's repository and can build a commit that isn't pushed yet. The lockfile still names
Iki's repository and the commit. Uses only the standard library: the release manifest's
job imports it as it is.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

#: Iki's repository, as a lab's lockfile names it for Iki's own plugins (ADR 0113).
REPOSITORY = "https://github.com/yogesh-dhande/iki.git"
#: The first-party images' compute templates and bindings, beside the lock (ADR 0402).
COMPUTE = "deploy/first-party/compute.yaml"
#: A first-party plugin's directory: its short name, as ``iki/<name>``.
SHORT_NAME = re.compile(r"[a-z][a-z0-9_]*")


def plugins(root: Path, commit: str) -> list[str]:
    """Iki's plugins at ``commit``, by name: each directory of ``plugins/`` Git tracks a
    ``plugin.yaml`` in."""
    listed = subprocess.check_output(  # noqa: S603 - Git against the checkout
        ["git", "ls-tree", "--name-only", "-z", f"{commit}:plugins"],  # noqa: S607 - Git on PATH
        cwd=root,
    ).split(b"\0")
    found = []
    for raw in filter(None, listed):
        name = raw.decode("utf-8")
        manifest = subprocess.run(  # noqa: S603 - Git against the checkout
            ["git", "cat-file", "-e", f"{commit}:plugins/{name}/plugin.yaml"],  # noqa: S607
            cwd=root,
            check=False,
            capture_output=True,
        )
        if manifest.returncode != 0:
            continue
        if not SHORT_NAME.fullmatch(name):
            raise ValueError(f"plugins/{name} isn't a first-party plugin's short name.")
        found.append(f"iki/{name}")
    if not found:
        raise ValueError(f"Commit {commit} has no first-party plugins in plugins/.")
    return sorted(found)


def lock_text(root: Path, commit: str) -> str:
    """The lockfile, for ``commit`` given in full."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Pin the first-party plugins to a full commit.")
    lines = [
        "# Every first-party plugin, pinned to the release commit (ADR 0400).",
        "apiVersion: iki/v1",
        "kind: PluginLock",
        "plugins:",
    ]
    for name in plugins(root, commit):
        short = name.removeprefix("iki/")
        lines += [
            f"  - name: {name}",
            f"    git: {REPOSITORY}",
            f"    path: plugins/{short}",
            f"    sha: {commit}",
            "    state: active",
        ]
    return "\n".join(lines) + "\n"


def compute_text(root: Path, commit: str) -> str:
    """The compute file, as ``commit`` has it."""
    return subprocess.check_output(  # noqa: S603 - Git against the checkout
        ["git", "show", f"{commit}:{COMPUTE}"],  # noqa: S607 - Git on PATH
        cwd=root,
        text=True,
    )


def sha256(text: str) -> str:
    """The lockfile's SHA-256, as the built image's lock.json and upgrade preflight give it."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def seed_cache(root: Path, commit: str, cache_home: Path) -> Path:
    """Fetch ``commit``, the checkout's HEAD, into the bare repository ``iki deploy build``
    caches Iki's repository in under ``cache_home``: one per source, named by its URL's
    SHA-256 (``iki_cli.fetch``)."""
    key = hashlib.sha256(REPOSITORY.encode()).hexdigest()[:24]
    cache = cache_home / "iki" / "git" / key
    git = ["git", f"--git-dir={cache}"]
    # Git makes no missing parents of --git-dir.
    cache.mkdir(parents=True, exist_ok=True)
    subprocess.run([*git, "init", "--quiet", "--bare"], check=True)  # noqa: S603
    # The release jobs check out one commit; --update-shallow takes a shallow history.
    subprocess.run(  # noqa: S603 - Git against the checkout
        [*git, "fetch", "--quiet", "--no-tags", "--update-shallow", str(root), "HEAD"],
        check=True,
    )
    fetched = subprocess.check_output(  # noqa: S603 - Git against the cache
        [*git, "rev-parse", "--verify", "FETCH_HEAD^{commit}"], text=True
    ).strip()
    if fetched != commit:
        raise ValueError(f"The checkout's HEAD moved while it was fetched: {fetched}.")
    return cache


def main() -> None:
    args = sys.argv[1:]
    cache_home = None
    if len(args) == 3 and args[1] == "--seed-cache":
        cache_home = Path(args.pop())
        args.pop()
    if len(args) != 1:
        raise SystemExit(__doc__)
    root = Path(__file__).resolve().parents[2]
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "HEAD^{commit}"],  # noqa: S607 - Git on PATH
        cwd=root,
        text=True,
    ).strip()
    text = lock_text(root, commit)
    directory = Path(args[0])
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "plugins.lock.yaml").write_text(text, "utf-8")
    (directory / "compute.yaml").write_text(compute_text(root, commit), "utf-8")
    if cache_home is not None:
        seed_cache(root, commit, cache_home)
    print(sha256(text))  # noqa: T201 - the program's output


if __name__ == "__main__":
    main()
