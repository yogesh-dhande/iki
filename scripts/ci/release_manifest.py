#!/usr/bin/env python3
"""Inventory Iki's release modules and verify its anchor against the built server."""

import argparse
import hashlib
import json
import posixpath
import re
import stat
import subprocess
import tomllib
from pathlib import Path, PurePosixPath

import first_party_lock
from hcl2.api import loads
from hcl2.utils import SerializationOptions
from packaging.version import Version

MODULE_ROOTS = ("deploy/aws/modules", "deploy/gcp/modules")
ANCHOR_TABLE = "spec/src/iki_spec/migration_api.json"
SERVER_PROJECT = "server/pyproject.toml"
ANCHOR_APP = "iki_anchors"
DRY_RUN_DIGEST = "sha256:" + "0" * 64
# hcl2 8 keeps string literals' quotes and marks blocks unless told otherwise: then
# literal strings come back bare and expressions wrapped in ${...}, as module_calls reads.
HCL = SerializationOptions(strip_string_quotes=True, explicit_blocks=False, with_comments=False)


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(  # noqa: S603 - Git commands against the checkout
        ["git", *args],  # noqa: S607 - Git on PATH
        cwd=root,
    )


def tracked_files(root: Path, *paths: str) -> dict[PurePosixPath, str]:
    files = {}
    for entry in git(root, "ls-tree", "-rz", "HEAD", "--", *paths).split(b"\0"):
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        mode, kind, object_id = metadata.decode("ascii").split()
        path = raw_path.decode("utf-8")
        if "\\" in path or any(part in {"", ".", ".."} for part in path.split("/")):
            raise ValueError(f"Invalid Git path: {path!r}")
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError(f"{path}: expected a Git-tracked regular file (mode {mode}).")
        files[PurePosixPath(path)] = object_id
    return files


def read_tracked(root: Path, path: PurePosixPath, object_id: str) -> bytes:
    actual = root
    for part in path.parts[:-1]:
        actual /= part
        if not stat.S_ISDIR(actual.lstat().st_mode):
            raise ValueError(f"{actual}: expected a directory without symlinks.")
    actual /= path.name
    if not stat.S_ISREG(actual.lstat().st_mode):
        raise ValueError(f"{actual}: expected a regular file without symlinks.")

    content = actual.read_bytes()
    # Read the committed blob directly so Git's checkout filters and stat cache
    # do not affect the byte comparison.
    if content != git(root, "cat-file", "blob", object_id):
        raise ValueError(f"{path} differs from HEAD.")
    return content


def config_file(path: PurePosixPath) -> bool:
    return not path.name.startswith((".", "~")) and path.name.endswith(
        (".tf", ".tf.json", ".tofu", ".tofu.json")
    )


def module_calls(path: PurePosixPath, content: bytes) -> list[tuple[str, object]]:
    if path.suffix == ".json":
        blocks = json.loads(content).get("module", {})
        calls = blocks if isinstance(blocks, list) else [blocks]
        return [(label, body.get("source")) for block in calls for label, body in block.items()]

    return [
        (label, body.get("source"))
        for block in loads(content.decode("utf-8"), serialization_options=HCL).get("module", [])
        for label, body in block.items()
    ]


def config_order(item: tuple[PurePosixPath, bytes]) -> tuple[bool, str]:
    name = item[0].name
    stem = name.removesuffix(".json").rsplit(".", 1)[0]
    return stem == "override" or stem.endswith("_override"), name


def preferred_config(path: PurePosixPath) -> str:
    for ext in (".tf", ".tf.json"):
        if path.name.endswith(ext):
            return path.name.removesuffix(ext) + ext.replace(".tf", ".tofu")
    return path.name


def dependencies(
    module: PurePosixPath,
    modules: set[PurePosixPath],
    configs: dict[PurePosixPath, list[tuple[PurePosixPath, bytes]]],
) -> list[str]:
    found = set()
    pending = [module]
    visited = set()
    while pending:
        directory = pending.pop()
        if directory in visited:
            continue
        visited.add(directory)
        sources = {}
        for path, content in configs[directory]:
            for label, source in module_calls(path, content):
                if source is not None:
                    sources[label] = (path, source)
        for path, source in sources.values():
            if not isinstance(source, str) or not source or "${" in source or "%{" in source:
                raise ValueError(f"{path}: module source must be a literal string.")
            if source.startswith("/") or "\\" in source or re.match(r"^[A-Za-z]:", source):
                raise ValueError(f"{path}: absolute or invalid module source {source!r}.")
            if source not in {".", ".."} and not source.startswith(("./", "../")):
                continue  # External module; the manifest inventories packaged sources.

            target = PurePosixPath(posixpath.normpath(directory / source))
            package = next((p for p in (target, *target.parents) if p in modules), None)
            if package is None or target not in configs:
                raise ValueError(
                    f"{path}: local module source {source!r} is outside the packaged modules "
                    "or has no tracked configuration."
                )
            if package != module:
                found.add(package.as_posix())
            else:
                pending.append(target)
    return sorted(found)


def inventory(root: Path) -> list[dict[str, object]]:
    tracked = tracked_files(root, *MODULE_ROOTS)
    configs: dict[PurePosixPath, list[tuple[PurePosixPath, bytes]]] = {}
    files_by_module: dict[PurePosixPath, list[dict[str, str]]] = {}
    for path, object_id in sorted(tracked.items(), key=lambda item: item[0].as_posix()):
        content = read_tracked(root, path, object_id)
        if len(path.parts) < 5:
            continue
        module = PurePosixPath(*path.parts[:4])
        files_by_module.setdefault(module, []).append(
            {
                "path": path.relative_to(module).as_posix(),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        )
        if config_file(path):
            configs.setdefault(path.parent, []).append((path, content))

    # OpenTofu loads override files last. A .tofu file wins over a .tf file
    # with the same basename and suffix (.json or native HCL).
    for directory, files in configs.items():
        names = {path.name for path, _ in files}
        configs[directory] = sorted(
            (
                (path, content)
                for path, content in files
                if preferred_config(path) == path.name or preferred_config(path) not in names
            ),
            key=config_order,
        )

    modules = set(files_by_module) & configs.keys()
    return [
        {
            "path": module.as_posix(),
            "files": files_by_module[module],
            "dependencies": dependencies(module, modules, configs),
        }
        for module in sorted(modules, key=PurePosixPath.as_posix)
    ]


def checkout_file(root: Path, name: str) -> bytes:
    path = PurePosixPath(name)
    tracked = tracked_files(root, name)
    if path not in tracked:
        raise ValueError(f"{name} is not tracked in HEAD.")
    return read_tracked(root, path, tracked[path])


def generate(
    root: Path,
    built_anchor: object,
    tag: str | None,
    server_image_digest: str | None,
    *,
    first_party_server_image_digest: str | None = None,
    first_party_worker_image_digest: str | None = None,
    dry_run: bool = False,
    candidate_version: str | None = None,
) -> bytes:
    commit = git(root, "rev-parse", "HEAD^{commit}").decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Expected a 40-character Git commit.")
    version = tomllib.loads(checkout_file(root, SERVER_PROJECT).decode())["project"]["version"]
    match = re.fullmatch(r"(\d+\.\d+)\.\d+(?:[-+.][a-zA-Z0-9.-]+)?", version)
    if match is None:
        raise ValueError(f"Invalid server release version: {version!r}")
    if dry_run:
        if (
            tag is not None
            or server_image_digest is not None
            or first_party_server_image_digest is not None
            or first_party_worker_image_digest is not None
            or candidate_version is not None
        ):
            raise ValueError("Dry runs use the checkout version and a placeholder digest.")
        tag, server_image_digest = f"v{version}", DRY_RUN_DIGEST
        first_party_server_image_digest = first_party_worker_image_digest = DRY_RUN_DIGEST
    else:
        if candidate_version is not None:
            if tag is not None or not re.fullmatch(
                r"0\.0\.0-dryrun\.[1-9][0-9]*", candidate_version
            ):
                raise ValueError("Expected an installer dry-run version.")
            tag = f"v{candidate_version}"
        else:
            if tag != f"v{version}":
                raise ValueError(f"Expected the release tag v{version}, found {tag!r}.")
            if (
                git(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").decode().strip()
                != commit
            ):
                raise ValueError(f"Tag {tag} does not point to HEAD.")
        if (
            server_image_digest is None
            or server_image_digest == DRY_RUN_DIGEST
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", server_image_digest)
        ):
            raise ValueError("Expected the signed server OCI index's SHA-256 digest.")
        for kind, found in (
            ("server", first_party_server_image_digest),
            ("worker", first_party_worker_image_digest),
        ):
            if (
                found is None
                or found == DRY_RUN_DIGEST
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", found)
            ):
                raise ValueError(
                    f"Expected the signed first-party {kind} OCI index's SHA-256 digest."
                )

    anchors = json.loads(checkout_file(root, ANCHOR_TABLE))["anchors"]
    if not anchors or anchors[-1]["release"] != match[1]:
        raise ValueError(f"Release {version} needs its own latest anchor in {ANCHOR_TABLE}.")
    if not all(isinstance(row.get("lts"), bool) for row in anchors):
        raise ValueError(
            f"Each anchor in {ANCHOR_TABLE} must say whether its release starts an LTS line."
        )
    lts_lines = [row["release"] for row in anchors if row["lts"]]
    anchor = anchors[-1]
    name = anchor["migration"]
    major, minor = match[1].split(".")
    if not re.fullmatch(rf"[0-9]{{4}}_iki_{major}_{minor}", name):
        raise ValueError(f"Invalid migration name for {version}: {name!r}")
    path = f"server/src/iki_server/anchors/migrations/{name}.py"
    digest = hashlib.sha256(checkout_file(root, path)).hexdigest()
    identity = {"app_label": ANCHOR_APP, "migration_name": name, "sha256": digest}
    # The image installs Python wheel metadata, which normalizes prerelease spellings.
    # The built server decides upgrade paths with the LTS lines its own table lists, so the
    # manifest records them only when the image's agree (ADR 0394).
    built = {
        **identity,
        "version": str(Version(version)),
        "after": anchor["after"],
        "lts_lines": lts_lines,
    }
    if built_anchor != built:
        raise ValueError(f"Built server migration anchor does not match {path} and {ANCHOR_TABLE}.")

    lock = first_party_lock.lock_text(root, commit)
    manifest = {
        "schema_version": 1,
        "version": candidate_version if candidate_version is not None else version,
        "tag": tag,
        "commit": commit,
        "modules": inventory(root),
        "migration_anchor": {**identity, "path": path, "server_image_digest": server_image_digest},
        # The server and worker images with every first-party plugin, pinned to this commit,
        # which the installer runs (ADRs 0400 and 0402): their lockfile is the one
        # first_party_lock.py writes.
        "first_party": {
            "server_image_digest": first_party_server_image_digest,
            "worker_image_digest": first_party_worker_image_digest,
            "plugin_lockfile_sha256": first_party_lock.sha256(lock),
            "plugins": first_party_lock.plugins(root, commit),
        },
        # The minor releases, up to this one, that start an LTS line: a release is LTS when its
        # minor release is listed (ADR 0394).
        "lts_lines": lts_lines,
    }
    return (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--tag", help="release tag pointing to HEAD")
    mode.add_argument("--dry-run", action="store_true", help="use an unsigned placeholder digest")
    mode.add_argument(
        "--candidate-version", help="use an installer dry-run version with a built server digest"
    )
    parser.add_argument("--server-image-digest", help="verified server OCI index digest")
    for kind in ("server", "worker"):
        parser.add_argument(
            f"--first-party-{kind}-image-digest",
            help=f"verified first-party {kind} OCI index digest",
        )
    parser.add_argument(
        "--built-anchor", type=Path, required=True, help="JSON from the server image"
    )
    parser.add_argument("--output", type=Path, default=Path("iki-release-manifest.json"))
    args = parser.parse_args()
    try:
        manifest = generate(
            Path.cwd(),
            json.loads(args.built_anchor.read_bytes()),
            args.tag,
            args.server_image_digest,
            first_party_server_image_digest=args.first_party_server_image_digest,
            first_party_worker_image_digest=args.first_party_worker_image_digest,
            dry_run=args.dry_run,
            candidate_version=args.candidate_version,
        )
        args.output.write_bytes(manifest)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Release manifest: {error}\n")


if __name__ == "__main__":
    main()
