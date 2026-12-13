"""`iki plugin …`: commands for plugin authors."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TextIO

from iki_cli import plugin_loading, plugin_sources, server_tools
from iki_codegen import build as build_apps
from iki_spec import API_VERSION, action_helper, naming
from iki_spec.validate import check_settings_values, load_plugin


def add_commands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    plugin = subparsers.add_parser(
        "plugin",
        help="Check and build plugins.",
        description="Commands for plugin authors.",
    )
    commands = plugin.add_subparsers(dest="plugin_command", metavar="COMMAND")
    validate = commands.add_parser(
        "validate",
        help="Check a plugin's manifests.",
        description=(
            f"Check every manifest in a plugin against the {API_VERSION} spec: the JSON Schemas, "
            "units, references between types and plugins, and the rules for tables, indexes, "
            "identities and settings."
        ),
    )
    validate.add_argument(
        "directory",
        nargs="?",
        default=".",
        type=Path,
        help="The plugin's directory, holding plugin.yaml (default: the current directory).",
    )
    validate.add_argument(
        "--with",
        dest="dependencies",
        action="append",
        default=[],
        type=Path,
        metavar="DIRECTORY",
        help="A plugin this one depends on, so references to it can be checked. Repeat for each.",
    )
    validate.add_argument(
        "--settings",
        type=Path,
        metavar="FILE",
        help="Also check a deployment's values for this plugin's settings (a YAML mapping).",
    )
    plugin_sources.add_author_options(validate)
    validate.add_argument(
        "--format",
        choices=("text", "json", "github"),
        default="text",
        help="text for people (default), json for tools, github for GitHub Actions annotations.",
    )
    validate.add_argument(
        "--strict",
        action="store_true",
        help="Fail on warnings too.",
    )
    validate.set_defaults(handler=run_validate)

    build = commands.add_parser(
        "build",
        help="Compile plugins into Django apps.",
        description=(
            "Check plugins, then compile them into Django apps: a package per plugin "
            "(iki_plugin_<namespace>__<name>) with its models and migrations, and "
            "iki_installed_plugins, "
            "which the server installs. Give every plugin the deployment installs."
        ),
    )
    build.add_argument("directories", nargs="+", type=Path, metavar="DIRECTORY")
    build.add_argument(
        "--output",
        "-o",
        required=True,
        type=Path,
        metavar="DIRECTORY",
        help="Where to write the packages (put it on the server's PYTHONPATH).",
    )
    build.set_defaults(handler=run_build)

    makemigrations = commands.add_parser(
        "makemigrations",
        help="Make migrations for a plugin's changes.",
        description=(
            "Compile the plugin and the plugins it depends on, then run Django's makemigrations "
            "on it, asking about renames. New migrations are written to the plugin's "
            "migrations/ directory, to be committed with the change. Needs no database."
        ),
    )
    makemigrations.add_argument(
        "directory",
        nargs="?",
        default=".",
        type=Path,
        help="The plugin's directory (default: the current directory).",
    )
    makemigrations.add_argument(
        "--with",
        dest="dependencies",
        action="append",
        default=[],
        type=Path,
        metavar="DIRECTORY",
        help="A plugin this one depends on, directly or not. Repeat for each.",
    )
    makemigrations.add_argument("--name", help="A name for the migration.")
    plugin_sources.add_author_options(makemigrations)
    makemigrations.add_argument(
        "--check",
        action="store_true",
        help="Write nothing; fail if the manifests have changes no migration has (for CI).",
    )
    makemigrations.add_argument(
        "--dry-run", action="store_true", help="Show what the migration would do; write nothing."
    )
    makemigrations.add_argument(
        "--no-input",
        action="store_true",
        help="Ask nothing: no renames, and fail where Django needs an answer.",
    )
    makemigrations.add_argument(
        "--merge", action="store_true", help="Merge migrations that branched (two leaves)."
    )
    makemigrations.add_argument(
        "--empty", action="store_true", help="Write an empty migration, to fill in by hand."
    )
    makemigrations.set_defaults(handler=run_makemigrations)

    vendor = commands.add_parser(
        "vendor",
        help="Write Iki's action helper into a plugin's scripts.",
        description=(
            f"Write Iki's action helper, scripts/{action_helper.FILE_NAME} "
            f"(version {action_helper.CURRENT}), which a plugin's scripts import to read "
            "their run and write their output (ADR 0287). Commit it unchanged: `iki plugin "
            "validate` refuses a copy that isn't a version Iki published."
        ),
    )
    vendor.add_argument(
        "directory",
        nargs="?",
        default=".",
        type=Path,
        help="The plugin's directory (default: the current directory).",
    )
    vendor.add_argument(
        "--check",
        action="store_true",
        help="Write nothing; fail if the copy isn't this Iki's version (for CI).",
    )
    vendor.set_defaults(handler=run_vendor)
    from iki_cli import action_stubs, preflight, testing, writer_commands

    action_stubs.add_command(commands)
    preflight.add_command(commands)
    testing.add_command(commands)
    writer_commands.add_command(commands)
    plugin.set_defaults(handler=lambda _args: _help(plugin))


def _help(parser: argparse.ArgumentParser) -> int:
    parser.print_help()
    return 0


def run_vendor(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    root: Path = args.directory
    if not (root / "plugin.yaml").is_file():
        sys.stderr.write(f"error: {root} has no plugin.yaml, so it isn't a plugin.\n")
        return 1
    target = root / "scripts" / action_helper.FILE_NAME
    wanted = action_helper.source()
    current = target.read_bytes() if target.is_file() and not target.is_symlink() else None
    if args.check:
        if current == wanted:
            out.write(f"{target} is Iki's action helper {action_helper.CURRENT}.\n")
            return 0
        found = action_helper.version_of(current) if current is not None else None
        why = "is missing" if current is None else f"is {found}" if found else "was changed"
        sys.stderr.write(
            f"error: {target} {why}; this Iki's is {action_helper.CURRENT}. "
            "Run `iki plugin vendor` to write it.\n"
        )
        return 1
    if target.is_symlink():
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(wanted)
    out.write(f"Wrote Iki's action helper {action_helper.CURRENT} to {target}.\n")
    return 0


def run_validate(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    with plugin_sources.author_inputs(args, sys.stderr) as inputs:
        if inputs is None:
            return 1
        return _validate(args, inputs, out)


def _validate(args: argparse.Namespace, inputs: plugin_sources.Inputs, out: TextIO) -> int:
    directory: Path = args.directory
    result = load_plugin(directory, dependencies=inputs.dependencies, hrids=inputs.hrids)
    problems = list(result.problems)
    sources: dict[str, Path] = {p.file: directory / p.file for p in problems if p.file}
    if args.settings is not None and result.plugin is not None:
        name = str(args.settings)
        settings = check_settings_values(result.plugin, args.settings, name)
        problems.extend(settings)
        sources[name] = args.settings
    errors = sum(p.is_error for p in problems)
    warnings = len(problems) - errors
    failed = errors > 0 or (args.strict and warnings > 0)
    if args.format == "json":
        plugin_loading.write_json(out, result, problems, directory, failed=failed)
    elif args.format == "github":
        plugin_loading.write_github(out, result, problems, directory, sources, errors, warnings)
    else:
        plugin_loading.write_text(out, result, problems, directory, sources, errors, warnings)
    return 1 if failed else 0


def run_build(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    directories: list[Path] = args.directories
    missing = plugin_loading.missing_dependencies(directories)
    if missing:
        sys.stderr.write("".join(f"error: {m}\n" for m in missing))
        return 1
    plugins = []
    for directory in directories:
        others = [d for d in directories if d != directory]
        result = plugin_loading.load(directory, others, sys.stderr)
        if result is None:
            return 1
        assert result.plugin is not None  # noqa: S101 - plugin_loading.load returns loaded plugins
        plugins.append((result.plugin, directory))
    try:
        packages = build_apps(
            [p for p, _ in plugins],
            args.output,
            migrations={p.name: d / "migrations" for p, d in plugins},
            sources={p.name: d for p, d in plugins},
            # Built without a deployment, settings take their defaults, as they do when a
            # deployment leaves them out.
            settings={p.name: plugin_loading.defaults(p) for p, _ in plugins},
        )
    except ValueError as error:
        sys.stderr.write(f"error: {error}.\n")
        return 1
    for package in packages:
        out.write(f"Built {package}\n")
    return 0


def run_makemigrations(args: argparse.Namespace) -> int:
    if not server_tools.available(sys.stderr):
        return 1
    with plugin_sources.author_inputs(args, sys.stderr) as inputs:
        if inputs is None:
            return 1
        return _makemigrations(args, inputs)


def _makemigrations(args: argparse.Namespace, inputs: plugin_sources.Inputs) -> int:
    directory: Path = args.directory
    dependencies = inputs.dependencies
    result = plugin_loading.load(directory, dependencies, sys.stderr, hrids=inputs.hrids)
    if result is None:
        return 1
    plugin = result.plugin
    assert plugin is not None  # noqa: S101 - plugin_loading.load returns loaded plugins
    plugins = [(plugin, directory)]
    for dependency in dependencies:
        loaded = plugin_loading.load(
            dependency, [d for d in dependencies if d != dependency], sys.stderr, hrids=inputs.hrids
        )
        if loaded is None:
            return 1
        assert loaded.plugin is not None  # noqa: S101 - plugin_loading.load returns loaded plugins
        has_models = bool(loaded.plugin.types or loaded.plugin.extensions)
        if has_models and not any((dependency / "migrations").glob("0*.py")):
            sys.stderr.write(
                f"error: {loaded.plugin.name} has no migrations. Run "
                f"`iki plugin makemigrations` in {dependency} first.\n"
            )
            return 1
        plugins.append((loaded.plugin, dependency))
    with tempfile.TemporaryDirectory(prefix="iki-build-") as tmp:
        try:
            build_apps(
                [p for p, _ in plugins],
                Path(tmp),
                migrations={p.name: d / "migrations" for p, d in plugins},
                sources={p.name: d for p, d in plugins},
                hrids=inputs.hrids,
            )
        except ValueError as error:
            sys.stderr.write(f"error: {error}. Check the dependencies in --lock or --with.\n")
            return 1
        built = Path(tmp) / naming.package(plugin.name) / "migrations"
        before = {f.name for f in built.glob("*.py")}
        target = directory / "migrations"
        command = [
            sys.executable,
            "-m",
            "iki_server.plugins.makemigrations",
            naming.app_label(plugin.name),
        ]
        command += [f"--name={args.name}"] if args.name else []
        for flag in ("check", "dry_run", "no_input", "merge", "empty"):
            if getattr(args, flag):
                command.append("--" + flag.replace("_", "-"))
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(filter(None, [tmp, os.environ.get("PYTHONPATH")])),
            "PYTHONDONTWRITEBYTECODE": "1",
            "IKI_MIGRATIONS_DISPLAY_DIR": str(target),
        }
        code = subprocess.run(command, env=env, check=False).returncode  # noqa: S603 - our own module, with this interpreter
        new = sorted(f for f in built.glob("*.py") if f.name not in before)
        if new and not (args.check or args.dry_run):
            target.mkdir(exist_ok=True)
            for file in new:
                shutil.copyfile(file, target / file.name)
    return code
