"""Deployment lock sources and the dependency closure of a plugin under development."""

from __future__ import annotations

from argparse import ArgumentParser, Namespace
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TextIO

from iki_cli import fetch, plugin_loading
from iki_spec import action_tests, naming, record_tests
from iki_spec.lockfile import FILENAME, Lock, LockedPlugin, load_lock
from iki_spec.yamlsource import read_documents


@dataclass(frozen=True)
class Options:
    cache: Path | None
    mirrors: tuple[str, ...]
    allow_local: bool
    test_only: bool

    @classmethod
    def from_args(cls, args: Namespace) -> Options:
        return cls(args.cache, tuple(dict.fromkeys(args.mirror)), args.allow_local, args.test_only)


def add_source_options(command: ArgumentParser) -> None:
    command.add_argument(
        "--allow-local", action="store_true", help="Accept local sources (development only)."
    )
    command.add_argument(
        "--test-only",
        action="store_true",
        help="Accept Iki's example, template and test plugin sources.",
    )
    command.add_argument(
        "--mirror",
        action="append",
        default=[],
        metavar="URL",
        help="A mirror for Iki's pinned plugins. Repeat to try several in order.",
    )
    command.add_argument(
        "--cache",
        type=Path,
        metavar="DIRECTORY",
        help="Where to keep fetched repositories (default: ~/.cache/iki/git).",
    )


def add_author_options(command: ArgumentParser) -> None:
    command.add_argument(
        "--lock",
        type=Path,
        metavar="FILE",
        help="Resolve dependencies from this deployment's PluginLock.",
    )
    add_source_options(command)


def read_lock(file: Path, options: Options, err: TextIO) -> Lock | None:
    if file.is_dir():
        file = file / FILENAME
    for url in options.mirrors:
        why = fetch.check_mirror(url, fetch.PROTOCOLS)
        if why is not None:
            err.write(f"error: --mirror {why}.\n")
            return None
    result = load_lock(file, mirrors=options.mirrors, test_only=options.test_only)
    if result.lock is None or not result.ok:
        plugin_loading.write_problems(err, result.problems, file.parent, {str(file): file})
        return None
    lock = result.lock
    if lock.has_local and not options.allow_local:
        names = ", ".join(p.name for p in lock.plugins if p.local is not None)
        err.write(
            f"error: {names} come(s) from a local directory, which is only for development. "
            "Pin them with `git` and `sha`, or pass --allow-local.\n"
        )
        return None
    return lock


def fetch_entry(entry: LockedPlugin, lock: Lock, into: Path, options: Options) -> fetch.Fetched:
    """Read the same verified source for a deploy and for an author command."""
    found = fetch.fetch(entry, lock.directory, into, cache=options.cache, mirrors=options.mirrors)
    declared, _ = plugin_loading.declaration(found.directory / "plugin.yaml")
    if declared is not None and declared != entry.name:
        label = f"{entry.name}@{entry.sha[:12]}" if entry.sha is not None else entry.local
        raise fetch.FetchError(
            f"the lockfile's {entry.name} is the plugin `{declared}` ({label}). "
            "Check its `name` or `path`."
        )
    return found


@dataclass(frozen=True)
class Inputs:
    dependencies: Sequence[Path]
    hrids: Mapping[str, str] = field(default_factory=dict)


def fixture_plugins(directory: Path, *, include_records: bool = True) -> tuple[str, ...]:
    """Plugins explicitly named by test fixtures, in addition to manifest dependencies."""
    found: set[str] = set()

    def add(qualified: object) -> None:
        if isinstance(qualified, str):
            plugin, separator, _ = qualified.partition(".")
            if separator and "/" in plugin:
                found.add(plugin)

    def walk(node: object) -> None:
        if isinstance(node, dict):
            add(node.get("type"))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for file in action_tests.fixture_files(directory):
        documents, _ = read_documents(file, file.name)
        for document in documents:
            body = document.data
            if not isinstance(body, dict):
                continue
            if body.get("kind") == action_tests.KIND:
                walk(body.get("inputs"))
            elif include_records and body.get("kind") == record_tests.KIND:
                for qualified in record_tests.references(body):
                    add(qualified)
    return tuple(sorted(found - {naming.CORE}))


def dependency_closure(
    directory: Path,
    local: Mapping[str, Path],
    fixture_plugins: Sequence[str],
    locate: Callable[[str, str], Path],
) -> dict[str, Path]:
    """Follow declared dependencies. The author supplies the root outside the lock."""
    root, _ = plugin_loading.declaration(directory / "plugin.yaml")
    sources = dict(local)
    if root is not None:
        sources[root] = directory
    pending = deque((name, root or str(directory)) for name in (*sources, *fixture_plugins))
    graph: dict[str, tuple[str, ...]] = {}
    while pending:
        name, parent = pending.popleft()
        if name == naming.CORE or name in graph:
            continue
        path = sources.get(name)
        if path is None:
            path = sources[name] = locate(name, parent)
        _, declared = plugin_loading.declaration(path / "plugin.yaml")
        needs = tuple(dep for dep in declared if dep != naming.CORE)
        graph[name] = needs
        pending.extend((dep, name) for dep in needs)
    try:
        order = tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        raise fetch.FetchError("Plugin dependency cycle: " + " -> ".join(error.args[1])) from error
    return {name: sources[name] for name in order if name != root}


def locked_inputs(
    directory: Path,
    lock: Lock,
    options: Options,
    into: Path,
    explicit: Sequence[Path],
    fixture_plugins: Sequence[str],
    report: TextIO,
) -> Inputs:
    entries = {entry.name: entry for entry in lock.plugins}
    local: dict[str, Path] = {}
    root, _ = plugin_loading.declaration(directory / "plugin.yaml")
    for path in explicit:
        name, _ = plugin_loading.declaration(path / "plugin.yaml")
        if name is None:
            raise fetch.FetchError(f"There's no named plugin at {path}.")
        if name == root or name in local or name in entries:
            raise fetch.FetchError(
                f"{name} is supplied more than once. Give it with --with or in the lockfile."
            )
        local[name] = path

    def locate(name: str, parent: str) -> Path:
        entry = entries.get(name)
        if entry is None or entry.state == "purged":
            why = "isn't pinned" if entry is None else "is purged"
            raise fetch.FetchError(f"{parent} needs {name}, which {why} in {lock.file}.")
        found = fetch_entry(entry, lock, into, options)
        if entry.sha is None:
            report.write(f"Resolved {name} from {found.directory}.\n")
        else:
            part = f" ({entry.path})" if entry.path is not None else ""
            report.write(f"Resolved {name} at {entry.sha} from {found.source}{part}.\n")
        return found.directory

    sources = dependency_closure(directory, local, fixture_plugins, locate)
    names = {root, *sources}
    hrids = {name: prefix for name, prefix in lock.hrids.items() if name.partition(".")[0] in names}
    return Inputs(tuple(sources.values()), hrids)


@contextmanager
def author_inputs(
    args: Namespace,
    err: TextIO,
    *,
    fixture_plugins: Sequence[str] = (),
    report: TextIO | None = None,
) -> Iterator[Inputs | None]:
    if args.lock is None:
        yield Inputs(args.dependencies)
        return
    options = Options.from_args(args)
    lock = read_lock(args.lock, options, err)
    if lock is None:
        yield None
        return
    with TemporaryDirectory(prefix="iki-plugin-sources-") as tmp:
        try:
            inputs = locked_inputs(
                args.directory,
                lock,
                options,
                Path(tmp),
                args.dependencies,
                fixture_plugins,
                report if report is not None else err,
            )
        except fetch.FetchError as error:
            err.write(f"error: {error}\n")
            yield None
            return
        yield inputs
