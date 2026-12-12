"""`iki plugin test`: run worker and server-backed author fixtures."""

from __future__ import annotations

import argparse
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

from iki_cli import plugin_loading, plugin_sources, server_tools
from iki_cli.workers import prepared_source
from iki_spec import action_tests, outputs, schemas
from iki_spec.action_tests import ActionTest
from iki_spec.builtin import core_plugin
from iki_spec.first_party_dependencies import build_order
from iki_spec.formats import FormatRegistry
from iki_spec.model import Action, EntityType, Plugin
from iki_spec.yamlsource import read_documents

#: How much of a failing command's log is shown.
LOG_LINES = 20


def add_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    test = commands.add_parser(
        "test",
        help="Run a plugin's action and record tests.",
        description=(
            f"Run tests in the plugin's {action_tests.DIRECTORY}/ directory. Action tests run "
            "commands locally with iki-worker and check what they propose to write. Record "
            "tests check what Iki actually saves, refuses, signs or sends as notifications "
            "in a scratch PostgreSQL database."
        ),
    )
    test.add_argument(
        "directory",
        nargs="?",
        default=".",
        type=Path,
        help="The plugin's directory (default: the current directory).",
    )
    test.add_argument(
        "--with",
        dest="dependencies",
        action="append",
        default=[],
        type=Path,
        metavar="DIRECTORY",
        help=(
            "A dependency or fixture plugin. Repeat for each. First-party plugins in Iki's "
            "source checkout find their declared dependencies there. Explicit paths take priority."
        ),
    )
    plugin_sources.add_author_options(test)
    test.add_argument(
        "-k",
        dest="select",
        metavar="TEXT",
        help="Run only the tests whose name contains this.",
    )
    test.add_argument(
        "--worker",
        type=Path,
        metavar="PATH",
        help="The iki-worker binary (default: $IKI_WORKER, or iki-worker on the PATH).",
    )
    test.add_argument(
        "--upgrade-from",
        metavar="REF",
        help=(
            "Also test upgrading from the plugin at this git commit: migrate a "
            "scratch database to it, make its action tests' entities, migrate to the plugin "
            "now, and roll back."
        ),
    )
    test.add_argument(
        "--from-lock",
        type=Path,
        metavar="FILE",
        help="Resolve the earlier build's dependencies from this baseline PluginLock.",
    )
    test.add_argument(
        "--database",
        metavar="URL",
        help=(
            "A PostgreSQL server to make the scratch database on, as a postgres:// URL to a "
            "database there (default: $IKI_TEST_DATABASE_URL). Its user needs CREATEDB."
        ),
    )
    test.add_argument(
        "--no-rollback",
        action="store_true",
        help="Don't roll the upgrade back: for one meant to be one-way.",
    )
    test.set_defaults(handler=run_test)


def _test_dependencies(directory: Path, explicit: Sequence[Path]) -> Sequence[Path]:
    """Discover sibling plugins only when testing a first-party plugin in Iki's source tree."""
    target = directory.resolve()
    plugins = target.parent
    checkout = plugins.parent
    if (
        plugins.name != "plugins"
        or not (checkout / "scripts" / "first_party_trees.py").is_file()
        or not (checkout / "spec/src/iki_spec/first_party_trees.json").is_file()
    ):
        return explicit
    manifest = target / "plugin.yaml"
    if manifest.is_symlink():
        return explicit
    documents, _ = read_documents(manifest, "plugin.yaml")
    metadata = documents[0].data if documents else None
    if not isinstance(metadata, dict) or metadata.get("name") != f"iki/{target.name}":
        return explicit
    fixtures = (
        plugins / name.removeprefix("iki/")
        for name in plugin_sources.fixture_plugins(directory)
        if name.startswith("iki/") and name != metadata["name"]
    )
    given = (*explicit, *(path for path in fixtures if (path / "plugin.yaml").is_file()))
    return tuple(path for path in build_order(plugins, directory, *given) if path != directory)


def run_test(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    err = sys.stderr
    if args.from_lock and not args.upgrade_from:
        err.write("error: --from-lock needs --upgrade-from.\n")
        return 1
    if args.upgrade_from and not server_tools.available(err):
        return 1
    fixtures = plugin_sources.fixture_plugins(args.directory) if args.lock is not None else ()
    with plugin_sources.author_inputs(args, err, fixture_plugins=fixtures, report=out) as inputs:
        if inputs is None:
            return 1
        if args.lock is None:
            try:
                dependencies = _test_dependencies(args.directory, inputs.dependencies)
            except ValueError as error:
                err.write(f"error: {error}\n")
                return 1
            inputs = plugin_sources.Inputs(dependencies)
        return _run_test(args, inputs, out, err)


def _run_test(
    args: argparse.Namespace, inputs: plugin_sources.Inputs, out: TextIO, err: TextIO
) -> int:
    directory: Path = args.directory
    dependencies = inputs.dependencies
    missing = plugin_loading.missing_dependencies([directory, *dependencies])
    if missing:
        err.write(
            "".join(
                f"error: {m.replace('give its directory too', 'give it with --with')}\n"
                for m in missing
            )
        )
        return 1
    result = plugin_loading.load(directory, dependencies, err, hrids=inputs.hrids)
    if result is None:
        return 1
    plugin = result.plugin
    assert plugin is not None  # noqa: S101 - plugin_loading.load returns loaded plugins
    dependencies_loaded = _fixture_plugins(directory, inputs, err)
    if dependencies_loaded is None:
        return 1
    types = {name: t for dep in dependencies_loaded for name, t in dep.types.items()}
    extensions = [ext for dep in dependencies_loaded for ext in dep.extensions]
    formats = FormatRegistry([*dependencies_loaded, plugin])
    installed = outputs.SpecTypes(
        {**types, **{t.qualified_name: t for t in plugin.types.values()}},
        [*extensions, *plugin.extensions],
    )
    loaded = action_tests.load_tests(directory, plugin, types)
    if not loaded.ok:
        sources = {p.file: directory / p.file for p in loaded.problems if p.file}
        errors = sum(p.is_error for p in loaded.problems)
        plugin_loading.write_text(err, result, loaded.problems, directory, sources, errors, 0)
        return 1
    tests = [t for t in loaded.tests if not args.select or args.select in t.name]
    records = [t for t in loaded.records if not args.select or args.select in t.name]
    database = args.database or os.environ.get("IKI_TEST_DATABASE_URL")
    if records:
        if not server_tools.available(err):
            return 1
        if not database:
            err.write(
                "error: record tests need PostgreSQL. Set --database or IKI_TEST_DATABASE_URL "
                "to a server where your user can create a scratch database.\n"
            )
            return 1
    failed = False
    if tests:
        worker = _worker(args.worker, err)
        if worker is None:
            return 1
        with tempfile.TemporaryDirectory(prefix="iki-test-code-") as staging:
            try:
                code = prepared_source(plugin.name, directory, Path(staging) / "plugin")
            except ValueError as error:
                err.write(f"error: {error}\n")
                return 1
            failed = not _action_tests(tests, plugin, types, installed, formats, code, worker, out)
    elif not records and not args.upgrade_from:
        matching = f" matching {args.select}" if args.select else ""
        out.write(
            f"{plugin.name} has no action tests{matching}. No record tests{matching} either. "
            f"Add them to {action_tests.DIRECTORY}/ (ADRs 0093 and 0391).\n"
        )
        return 1 if args.select else 0
    if records and database:
        from iki_cli import record_test

        tested = record_test.run(directory, inputs, records, database, out, err)
        failed = failed or not tested
    if args.upgrade_from:
        from iki_cli import upgrade_test

        upgraded = upgrade_test.run(
            directory,
            inputs,
            plugin,
            types,
            args.upgrade_from,
            from_lock=args.from_lock,
            source_options=plugin_sources.Options.from_args(args),
            database=database,
            rollback=not args.no_rollback,
            out=out,
            err=err,
        )
        failed = failed or not upgraded
    return 1 if failed else 0


def _action_tests(
    tests: list[ActionTest],
    plugin: Plugin,
    types: dict[str, EntityType],
    installed: outputs.Types,
    formats: FormatRegistry,
    directory: Path,
    worker: Path,
    out: TextIO,
) -> bool:
    out.write(f"Running {len(tests)} test(s) of {plugin.name} {plugin.version}:\n")
    started = time.monotonic()
    failed = 0
    settings = plugin_loading.defaults(plugin)
    for test in tests:
        took, problems, log = _run_one(
            test, plugin, types, installed, formats, directory, settings, worker
        )
        mark = "ok    " if not problems else "FAILED"
        out.write(f"  {mark}  {test.name}  ({took:.1f}s)\n")
        if problems:
            failed += 1
            out.write(f"          {test.file}\n")
            out.write("".join(f"          {p}\n" for p in problems))
            if log:
                out.write("          Its log ended:\n")
                out.write("".join(f"          | {line}\n" for line in log[-LOG_LINES:]))
    took = time.monotonic() - started
    passed = len(tests) - failed
    out.write(f"{passed} passed{f', {failed} failed' if failed else ''} in {took:.1f}s.\n")
    return not failed


def _fixture_plugins(
    directory: Path, inputs: plugin_sources.Inputs, err: TextIO
) -> list[Plugin] | None:
    """The core plugin and the other plugins whose types the tests' records may have: the
    action's dependencies, and any plugin given with `--with` that depends on the one
    tested, as a conjugate's plugin depends on the complex plugin whose action takes a
    conjugate as a complex."""
    found = [core_plugin()]
    for dependency in inputs.dependencies:
        others = [d for d in (directory, *inputs.dependencies) if d != dependency]
        result = plugin_loading.load(dependency, others, err, hrids=inputs.hrids)
        if result is None:
            return None
        assert result.plugin is not None  # noqa: S101 - plugin_loading.load returns loaded plugins
        found.append(result.plugin)
    return found


def _worker(given: Path | None, err: TextIO) -> Path | None:
    named = given or (Path(os.environ["IKI_WORKER"]) if os.environ.get("IKI_WORKER") else None)
    if named is not None:
        if named.is_file() and os.access(named, os.X_OK):
            return named
        err.write(f"error: {named} isn't an iki-worker binary this can run.\n")
        return None
    found = shutil.which("iki-worker")
    if found is None:
        err.write(
            "error: iki plugin test runs actions with iki-worker, which isn't on the PATH. "
            "Install it, or give it with --worker or $IKI_WORKER.\n"
        )
        return None
    return Path(found)


def _run_one(
    test: ActionTest,
    plugin: Plugin,
    types: dict[str, EntityType],
    installed: outputs.Types,
    formats: FormatRegistry,
    directory: Path,
    settings: dict[str, Any],
    worker: Path,
) -> tuple[float, list[str], list[str]]:
    """How long it took, what's wrong (nothing if it passed), and the command's log."""
    started = time.monotonic()
    root = os.environ.get("IKI_WORK_DIR")
    try:
        if root is not None:
            Path(root).mkdir(mode=0o700, parents=True, exist_ok=True)
        scratch = tempfile.TemporaryDirectory(prefix="iki-test-", dir=root)
    except OSError as error:
        return time.monotonic() - started, [f"Couldn't create the test directory: {error}."], []
    with scratch as tmp:
        work = Path(tmp)
        try:
            given = action_tests.run_input(
                test, plugin, types, directory, settings, work, formats=formats
            )
        except (OSError, ValueError) as error:
            return time.monotonic() - started, [str(error)], []
        code, stdout, log = _execute(test, given, work, directory, worker)
        # Judged while the files the command wrote, a creates file among them, are here.
        judged = _judge(test, installed, code, stdout, log)
        if not judged and test.error is None and test.action.keeps is not None:
            rerun = functools.partial(
                action_tests.run_input, test, plugin, types, directory, settings, formats=formats
            )
            judged = _undeclared_reads(test, given, _result(code, stdout), rerun, directory, worker)
    return time.monotonic() - started, judged, log


def _execute(
    test: ActionTest, given: dict[str, Any], work: Path, directory: Path, worker: Path
) -> tuple[int, str, list[str]]:
    """Runs ``given`` with ``iki-worker run --local`` in ``work``: its exit code, its
    output and its log."""
    (work / "input.json").write_text(json.dumps(given, indent=2), "utf-8")
    done = subprocess.run(  # noqa: S603 - the iki-worker binary, on our own input
        [
            str(worker),
            "run",
            "--local",
            str(work / "input.json"),
            "--plugin",
            str(directory.resolve()),
            "--timeout",
            str(test.action.timeout),
            "--keep",
        ],
        env={**os.environ, "IKI_WORK_DIR": str(work)},
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout, done.stderr.splitlines()


def _result(code: int, stdout: str) -> Any:  # noqa: ANN401 - JSON data
    """What a run gave, to compare with another's: its output, its files by their
    content, or that it failed."""
    if code != 0:
        return ("failed", code)
    try:
        return _by_content(json.loads(stdout))
    except ValueError:
        return ("not JSON", stdout)


def _by_content(value: Any) -> Any:  # noqa: ANN401 - JSON data
    if isinstance(value, dict):
        if "$file" in value and "sha256" in value:
            return {"$file": value["$file"], "sha256": value["sha256"]}
        return {k: _by_content(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_by_content(v) for v in value]
    return value


def _undeclared_reads(
    test: ActionTest,
    given: dict[str, Any],
    expected: Any,  # noqa: ANN401 - JSON data
    rerun: Callable[[Path], dict[str, Any]],
    directory: Path,
    worker: Path,
) -> list[str]:
    """A calculation's reads, checked by what it does (ADR 0310): its test is run again with
    each field of the record and of what its references name that ``keeps`` doesn't say it
    reads emptied, one at a time. Each whose emptying changes the result is one it reads.
    ``rerun`` gives the test's run input again, its files relative to a directory."""
    keeps = test.action.keeps
    assert keeps is not None  # noqa: S101 - only a calculation's tests are checked
    own, through = keeps.split(test.action.inputs[keeps.input].include)
    written = {f for u in test.action.updates if u.input == keeps.input for f in u.fields}
    records = given["inputs"].get(keeps.input) or []
    unread: dict[str, tuple[str | None, str]] = {}
    for record in records:
        for name, value in record["values"].items():
            if name not in own and not _empty(value):
                unread.setdefault(name, (None, name))
        for reference, named in (record.get("included") or {}).items():
            read = through.get(reference)
            if read is None:
                continue
            for other in named:
                for name, value in other["values"].items():
                    if name not in read and not _empty(value):
                        unread.setdefault(f"{reference}.{name}", (reference, name))
    problems = []
    for shown, (reference, name) in sorted(unread.items()):
        with tempfile.TemporaryDirectory(
            prefix="iki-test-", dir=os.environ.get("IKI_WORK_DIR")
        ) as tmp:
            work = Path(tmp)
            emptied = rerun(work)
            for record in emptied["inputs"][keeps.input]:
                holders = (
                    [record]
                    if reference is None
                    else (record.get("included") or {}).get(reference) or []
                )
                for holder in holders:
                    if name in holder["values"]:
                        was = holder["values"][name]
                        holder["values"][name] = [] if isinstance(was, list) else None
            code, stdout, _ = _execute(test, emptied, work, directory, worker)
        # The field emptied is compared on its own: leaving it as it was, or writing what
        # it held, or clearing it once it's empty, isn't reading it.
        skip = name if reference is None and name in written else None
        result = _result(code, stdout)
        was = _settled(expected, records, keeps.input, written, skip)
        got = _settled(result, emptied["inputs"][keeps.input], keeps.input, written, skip)
        if skip is not None and got == was:
            got, was = _rewritten(result, expected, records, keeps.input, skip), True
        if got != was and reference is None and name in written:
            problems.append(
                f"keeps-reads-undeclared: emptying `{shown}` changed its result, so it reads "
                f"the `{name}` it writes. A calculation works out what it writes from what it "
                "reads, every time, so it doesn't read it: give the same result whatever "
                f"`{name}` held."
            )
        elif got != was:
            where = f"what `{reference}` names" if reference else f"`{keeps.input}`"
            problems.append(
                f"keeps-reads-undeclared: emptying `{shown}` changed its result, so it reads "
                f"the `{name}` of {where}, and `keeps.{keeps.input}.reads` doesn't say so. Add "
                f"`{shown}` to it, or a change to it won't work the record out again."
            )
    return problems


def _settled(
    result: Any,  # noqa: ANN401 - JSON data
    records: list[dict[str, Any]],
    kept: str,
    written: set[str],
    skip: str | None = None,
) -> Any:  # noqa: ANN401 - JSON data
    """``result`` with what it updates of the kept records as they'd hold it after: what
    it writes over what they had, but ``skip``, which :func:`_rewritten` compares. A run
    that clears a value, and one that leaves a value already empty as it is, leave the
    record the same."""
    if not isinstance(result, dict) or not isinstance(result.get("updates"), dict):
        return result
    after = {
        r["id"]: {
            n: v for n, v in r["values"].items() if n in written and n != skip and not _empty(v)
        }
        for r in records
    }
    for update in result["updates"].get(kept) or []:
        held = after.setdefault(update["entity"], {})
        for name, value in update["values"].items():
            if name == skip:
                continue
            if _empty(value):
                held.pop(name, None)
            else:
                held[name] = value
    return {**result, "updates": {**result["updates"], kept: after}}


#: A field a run left as it was.
_LEFT = object()


def _rewritten(
    result: Any,  # noqa: ANN401 - JSON data
    expected: Any,  # noqa: ANN401 - JSON data
    records: list[dict[str, Any]],
    kept: str,
    name: str,
) -> bool:
    """Whether a run with ``name`` emptied leaves each record with what the run with it
    held does: what it held, by leaving it or writing it again, or empty, by clearing it
    or leaving it empty."""

    def wrote(output: Any) -> dict[Any, Any]:  # noqa: ANN401 - JSON data
        if not isinstance(output, dict) or not isinstance(output.get("updates"), dict):
            return {}
        return {
            u["entity"]: None if _empty(u["values"][name]) else u["values"][name]
            for u in output["updates"].get(kept) or []
            if name in u["values"]
        }

    held = {
        r["id"]: None if _empty(r["values"].get(name)) else r["values"].get(name) for r in records
    }
    before, after = wrote(expected), wrote(result)
    for record in held.keys() | before.keys() | after.keys():
        value = held.get(record)
        b, a = before.get(record, _LEFT), after.get(record, _LEFT)
        same = a == b or (b is _LEFT and a == value) or (a is _LEFT and b is None)
        if not same:
            return False
    return True


def _empty(value: Any) -> bool:  # noqa: ANN401 - JSON data
    return value is None or value == [] or value == "" or value == {}


def _judge(
    test: ActionTest, installed: outputs.Types, code: int, stdout: str, log: list[str]
) -> list[str]:
    if code == 2:
        return ["iki-worker couldn't run it (see its log)."]
    if code == 130:
        return ["It was interrupted."]
    said = next(
        (line.split("::error", 1)[1].strip() for line in reversed(log) if "::error" in line), None
    )
    if test.error is not None:
        if code == 0:
            return [f"It succeeded, but should have failed with “{test.error}”."]
        if said is None or test.error not in said:
            return [
                f"It failed, but said {f'“{said}”' if said else 'nothing'}, not “{test.error}”."
            ]
        return []
    if code != 0:
        return [f"It failed: {said}" if said else "It failed, and said nothing about why."]
    try:
        output = json.loads(stdout)
    except ValueError:
        return ["Its output isn't JSON."]
    problems = [
        f"output.json: {issue.message}"
        for issue in schemas.check("run-output", _as_written(output))
    ]
    well_formed = not problems
    problems += action_tests.effects(test.action, output)
    if well_formed:
        # As the server checks them, so a test fails where a real run's output is refused.
        creates = output.get("creates") or []
        problems += [
            f"output.json at {p.pointer}: {p.detail}"
            for p in [
                *outputs.created_refs_in_updates(
                    test.action, output.get("updates") or {}, installed
                ),
                *outputs.entry_refs_in_updates(test.action, output.get("updates") or {}, installed),
                *outputs.check_creates(test.action, creates, installed),
            ]
        ]
        problems += _creates_file(test.action, output.get("creates_file"), creates, installed)
    if test.output is not None:
        problems += action_tests.compare(test.output, output, test.tolerance)
    return problems


def _creates_file(
    action: Action,
    described: Any,  # noqa: ANN401 - JSON data
    creates: list[dict[str, Any]],
    installed: outputs.Types,
) -> list[str]:
    """A bulk run's creates file (ADR 0056), each line checked as the server checks it
    before writing it. ``described``: the file, as ``iki-worker run --local`` describes
    one the command wrote."""
    if described is None:
        return []
    path = Path(described["path"]) if isinstance(described, dict) and "path" in described else None
    if path is None or not path.is_file():
        return ["output.json: its creates_file isn't a file the command wrote."]
    name = described.get("$file") or path.name
    with path.open("rb") as lines:
        found = outputs.check_creates_file(action, lines, creates, installed)
    return [f"{name} at {p.pointer}: {p.detail}" for p in found]


def _as_written(value: Any) -> Any:  # noqa: ANN401 - JSON data
    """The output as the command wrote it: ``iki-worker run --local`` describes each
    ``{"$file": …}`` with its name, size, SHA-256 and path, which a test can compare."""
    if isinstance(value, dict):
        if "$file" in value and "sha256" in value:
            return {"$file": value["$file"]}
        return {k: _as_written(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_as_written(v) for v in value]
    return value
