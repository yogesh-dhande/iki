"""Compare the dependencies selected by the image builds at two Git commits.

Read build instructions as data. Never run a historical Dockerfile, shell script,
build backend or crate. Cargo.lock alone loses target and dev edges, so ask Cargo
for each build's tree. Likewise let uv expand the groups, extras and markers.
"""

import io
import json
import posixpath
import re
import shlex
import subprocess
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import unquote, urlsplit

import yaml
from packaging.markers import Marker
from packaging.tags import Tag, compatible_tags, cpython_tags
from packaging.utils import parse_wheel_filename

PYTHON = "uv.lock"
RUST = "worker/Cargo.lock"
WEB = "pnpm-lock.yaml"
LOCKS = (PYTHON, RUST, WEB)

# These commands produce data even when CI forces colour on captured streams.
GIT = ("git", "-c", "color.ui=never", "-c", "color.diff=never")


class Package(NamedTuple):
    target: str
    name: str
    version: str
    source: str
    digest: str


@dataclass
class Resolution:
    # Keep targets separate, even when two builds select the same package.
    shipped: set[Package] = field(default_factory=set)
    versions: set[tuple[str, str]] = field(default_factory=set)


def _run(root: Path, *args: str) -> bytes:
    result = subprocess.run(args, cwd=root, capture_output=True, timeout=90, check=False)  # noqa: S603
    if result.returncode:
        message = result.stderr.decode(errors="replace").strip()
        raise ValueError(f"{args[0]}: {message[-500:]}")
    return result.stdout


def _commands(source: str, command: str) -> list[list[str]]:
    # The images use shell-form RUN, with some cargo builds in copied scripts.
    lines = source.replace("\\\n", " ").splitlines()
    return [
        shlex.split(args)
        for line in lines
        if not line.lstrip().startswith("#")
        for args in re.findall(rf"\b{command}\s+([^&|;]+)", line)
    ]


def _architectures(root: Path) -> list[str]:
    workflow = yaml.safe_load((root / ".github/workflows/publish.yml").read_text())
    matrix = workflow["jobs"]["build"]["strategy"]["matrix"]
    return [{"amd64": "x86_64", "arm64": "aarch64"}[arch] for arch in matrix["arch"]]


@lru_cache(maxsize=8)
def _tags(arch: str, python: tuple[int, int]) -> list[Tag]:
    # Debian trixie's glibc is 2.41. Rank wheels for the image, never the host.
    platforms = [f"manylinux_2_{n}_{arch}" for n in range(41, 16, -1)]
    platforms += [f"manylinux2014_{arch}", f"linux_{arch}"]
    interpreter = f"cp{python[0]}{python[1]}"
    tags = list(cpython_tags(python, abis=[interpreter], platforms=platforms))
    tags.extend(compatible_tags(python, interpreter=interpreter, platforms=platforms))
    return tags


def _wheel(package: dict[str, Any], arch: str, python: tuple[int, int]) -> dict[str, Any]:
    by_tag: dict[Tag, dict[str, Any]] = {}
    for wheel in package.get("wheels", []):
        filename = unquote(urlsplit(wheel["url"]).path.split("/")[-1])
        for tag in parse_wheel_filename(filename)[3]:
            by_tag[tag] = wheel
    for tag in _tags(arch, python):
        if tag in by_tag:
            return by_tag[tag]
    return dict(package["sdist"])


def _python(root: Path, docker: str, result: Resolution) -> None:
    lock = tomllib.loads((root / PYTHON).read_text())
    if lock["version"] != 1 or lock["revision"] != 5:
        raise ValueError("unknown uv lock version or revision")
    result.versions.update((p["name"], p["version"]) for p in lock["package"])
    image = re.search(r"^ARG PYTHON_IMAGE=python:(\d+\.\d+)-slim-trixie@", docker, re.M)
    if not image:
        raise ValueError("unrecognized server Python image")
    version = image[1]
    major, minor = map(int, version.split("."))
    selections = set()
    for args in _commands(docker, "uv (?:sync|export)"):
        flags: list[str] = []
        while args:
            flag = args.pop(0)
            if flag in {"--only-group", "--group", "--no-group", "--extra", "--package"}:
                flags.extend((flag, args.pop(0)))
            elif flag in {"--no-dev", "--no-default-groups"}:
                flags.append(flag)
            elif flag not in {
                "--locked",
                "--no-editable",
                "--no-install-local",
                "--no-install-workspace",
            }:
                raise ValueError(f"unsupported uv option {flag}")
        selections.add(tuple(flags))
    for selection in selections:
        export = _run(
            root,
            "uv",
            "export",
            "--color",
            "never",
            "--offline",
            "--frozen",
            "--format",
            "pylock.toml",
            *selection,
        )
        packages = tomllib.loads(export.decode())["packages"]
        for arch in _architectures(root):
            env = {
                "python_version": version,
                "python_full_version": f"{version}.0",
                "platform_machine": arch,
                "platform_system": "Linux",
                "sys_platform": "linux",
                "platform_python_implementation": "CPython",
                "implementation_name": "cpython",
                "os_name": "posix",
            }
            for package in packages:
                if "marker" in package and not Marker(package["marker"]).evaluate(env):
                    continue
                name = package["name"]
                if "directory" in package:
                    path = package["directory"]["path"]
                    [local] = [p for p in lock["package"] if p["name"] == name]
                    result.shipped.add(Package(arch, name, local["version"], path, ""))
                    continue
                artifact = _wheel(package, arch, (major, minor))
                digest = artifact["hashes"]["sha256"]
                if not re.fullmatch("[0-9a-f]{64}", digest):
                    raise ValueError(f"missing or invalid hash for {name}")
                source = package["index"] + " " + artifact["url"]
                result.shipped.add(Package(arch, name, package["version"], source, digest))


def _cargo(root: Path, docker: str, result: Resolution) -> None:
    lock = tomllib.loads((root / RUST).read_text())
    if lock["version"] != 4:
        raise ValueError("unknown Cargo.lock version")
    crates = {}
    for package in lock["package"]:
        key = (package["name"], package["version"])
        if "source" in package and not package["source"].startswith("registry+"):
            raise ValueError(f"unsupported Cargo source for {key}")
        if key in crates:
            raise ValueError(f"ambiguous Cargo source for {key}")
        crates[key] = package
        result.versions.add(key)

    worker = (root / "worker/Dockerfile").read_text()
    scripts = re.findall(
        r"(?:RUN|&&) /src/(scripts/build-[\w-]+-wasm\.sh)", docker.replace("\\\n", " ")
    )
    sources = [worker, docker, *((root / script).read_text() for script in scripts)]
    builds: set[tuple[str, tuple[str, ...]]] = set()
    for source in sources:
        commands = _commands(source, "cargo build")
        if (
            not commands
            and "rustc --crate-name" not in source
            and not (source == docker and scripts)
        ):
            raise ValueError("could not identify the Cargo build in an image or its Wasm script")
        for args in commands:
            packages = set()
            target = ""
            while args:
                flag = args.pop(0)
                if flag == "--target":
                    target = args.pop(0)
                elif flag in {"-p", "--package"}:
                    packages.add(args.pop(0))
                elif flag == "--target-dir":
                    args.pop(0)
                elif flag not in {"--locked", "--release"}:
                    raise ValueError(f"unsupported cargo build option {flag}")
            if target == "$target" and 'target="$(uname -m)-unknown-linux-musl"' in source:
                targets = [f"{arch}-unknown-linux-musl" for arch in _architectures(root)]
            else:
                targets = [target]
            if not packages or not targets or any(not t or "$" in t for t in targets):
                raise ValueError(f"unresolved cargo build for {target!r}")
            for triple in targets:
                builds.add((triple, tuple(sorted(packages))))

    for triple, roots in sorted(builds):
        args = [arg for name in roots for arg in ("-p", name)]
        tree = _run(
            root / "worker",
            "cargo",
            "tree",
            "--color",
            "never",
            "--locked",
            "--target",
            triple,
            "--edges",
            "normal,build",
            "--prefix",
            "none",
            "--format",
            "{p}",
            *args,
        )
        for line in tree.decode().splitlines():
            if not line:
                continue
            name, version, *_ = line.split()
            version = version.removeprefix("v")
            crate = crates[name, version]
            source = crate.get("source", "")
            digest = crate["checksum"] if source else ""
            result.shipped.add(Package(triple, name, version, source, digest))


def _supported(constraints: list[str], value: str) -> bool:
    allowed = {c for c in constraints if not c.startswith("!")}
    return f"!{value}" not in constraints and (not allowed or value in allowed)


def _web(root: Path, docker: str, result: Resolution) -> None:
    documents = list(yaml.safe_load_all((root / WEB).read_text()))
    if any(doc["lockfileVersion"] != "9.0" for doc in documents):
        raise ValueError("unknown pnpm lock version")
    # pnpm 12 stores the package manager itself in a separate first document.
    [lock] = [doc for doc in documents if any(key != "." for key in doc["importers"])]
    packages = lock["packages"]
    for key in packages:
        name, version = key.rsplit("@", 1)
        result.versions.add((name, version))
    workspaces = {}
    manifests = {}
    for path in lock["importers"]:
        if Path(path).is_absolute() or ".." in Path(path).parts:
            raise ValueError(f"invalid workspace path {path!r}")
        manifest = root / path / "package.json"
        if manifest.is_file():
            data = json.loads(manifest.read_text())
            workspaces[data["name"]] = path
            manifests[path] = data

    apps = [
        args[1]
        for args in _commands(docker, "pnpm")
        if args[:1] == ["--filter"] and args[2:] == ["build:web"]
    ]
    if len(apps) != 1:
        raise ValueError("could not identify the pnpm web build")
    [app] = apps
    pending = [workspaces[app]]
    seen = set()
    external = []
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        # pnpm also writes auto-installed peers (including build tools) under
        # dependencies. Start only at declared production dependencies.
        for group in ("dependencies", "optionalDependencies"):
            declared = set(manifests[path].get(group, {}))
            locked = set(lock["importers"][path].get(group, {}))
            if unexpected := locked - declared - set(manifests[path].get("peerDependencies", {})):
                raise ValueError(f"unexpected {group} in {path}: {sorted(unexpected)}")
            for name in declared:
                version = lock["importers"][path][group][name]["version"]
                if version.startswith("link:"):
                    pending.append(posixpath.normpath(posixpath.join(path, version[5:])))
                else:
                    external.append(f"{name}@{version}")

    for arch in _architectures(root):
        cpu = {"x86_64": "x64", "aarch64": "arm64"}[arch]
        pending = external.copy()
        seen = set()
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            base = key.split("(", 1)[0]
            name, version = base.rsplit("@", 1)
            meta = packages[base]
            platform = {"os": "linux", "cpu": cpu, "libc": "glibc"}
            if any(not _supported(meta.get(key, []), value) for key, value in platform.items()):
                continue
            source = meta["resolution"]
            snapshot = lock["snapshots"][key]
            if not source["integrity"]:
                raise ValueError(f"missing integrity for {key}")
            result.shipped.add(
                Package(arch, name, version, source.get("tarball", "npm"), source["integrity"])
            )
            for group in ("dependencies", "optionalDependencies"):
                for dep, pin in snapshot.get(group, {}).items():
                    pending.append(f"{dep}@{pin}")


@lru_cache(maxsize=64)
def _resolve(repo: Path, commit: str, path: str) -> Resolution:
    inputs = {
        PYTHON: ["*pyproject.toml", ".github/workflows/publish.yml"],
        RUST: [
            "worker/Cargo.toml",
            "worker/crates",
            "worker/Dockerfile",
            "worker/rust-toolchain.toml",
            "scripts/build-*wasm.sh",
            ".github/workflows/publish.yml",
        ],
        WEB: ["*package.json", ".github/workflows/publish.yml"],
    }
    archive = _run(repo, *GIT, "archive", commit, "--", path, "server/Dockerfile", *inputs[path])
    result = Resolution()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with tarfile.open(fileobj=io.BytesIO(archive)) as files:
            files.extractall(root, filter="data")
        docker = (root / "server/Dockerfile").read_text()
        {PYTHON: _python, RUST: _cargo, WEB: _web}[path](root, docker, result)
    if not result.shipped:
        raise ValueError("no image dependencies resolved")
    return result


def compare(repo: Path, tested: str, head: str, path: str) -> tuple[bool, str]:
    """Only a successful comparison can excuse a changed lockfile."""
    try:
        commit = tested
        before = _resolve(repo, commit, path)
        commit = head
        after = _resolve(repo, commit, path)
        changed = before.shipped != after.shipped
        if changed:
            removed = {(p.name, p.version) for p in before.shipped - after.shipped}
            added = {(p.name, p.version) for p in after.shipped - before.shipped}
            why = "shipped dependencies changed"
        else:
            removed = before.versions - after.versions
            added = after.versions - before.versions
            why = {
                PYTHON: "outside the server's Python selection",
                RUST: "outside the worker and Wasm builds",
                WEB: "outside the web app's production dependencies",
            }[path]
            if not (added or removed):
                why = "shipped packages, sources and hashes are unchanged"
        changes = []
        updated = {name for name, _ in removed} & {name for name, _ in added}
        for name in sorted(
            {name for name, _ in removed | added}, key=lambda n: (n not in updated, n)
        ):
            old, new = (
                ", ".join(sorted(v for n, v in side if n == name)) for side in (removed, added)
            )
            changes.append(
                f"{name} {old or '-'} → {new or '-'}"
                if old != new
                else f"{name} {old} (source, hash or target)"
            )
        if len(changes) > 8:
            changes = [*changes[:8], f"and {len(changes) - 8} more"]
        return changed, why + (": " + ", ".join(changes) if changes else "")
    except Exception as error:
        return True, f"could not resolve image dependencies at {commit[:12]} ({error})"


def only_requirement_versions(repo: Path, tested: str, head: str, path: str) -> bool:
    """A matching lock comparison also covers Dependabot's Cargo requirement edits.

    Keep changes to features, sources, profiles and other build inputs relevant.
    The writer SDK is copied verbatim into the server image.
    """
    if (
        not path.startswith("worker/")
        or not path.endswith("/Cargo.toml")
        or path.startswith("worker/crates/iki-writer/")
    ):
        return False

    def manifest(commit: str) -> dict[str, Any]:
        data = tomllib.loads(_run(repo, *GIT, "show", f"{commit}:{path}").decode())
        for table in [data, data.get("workspace", {}), *data.get("target", {}).values()]:
            for key in ("dependencies", "build-dependencies", "dev-dependencies"):
                for name, spec in table.get(key, {}).items():
                    if isinstance(spec, str):
                        table[key][name] = {}
                    else:
                        spec.pop("version", None)
        return data

    try:
        return manifest(tested) == manifest(head)
    except (ValueError, AttributeError, TypeError):
        return False
