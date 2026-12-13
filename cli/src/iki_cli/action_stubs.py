"""The opt-in `iki plugin stubs` command."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from iki_cli import plugin_loading, plugin_sources
from iki_codegen import action_stubs


def add_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    command = commands.add_parser(
        "stubs",
        help="Generate Python type stubs for an action's inputs, params and settings.",
    )
    command.add_argument("action", help="The action's name in the plugin.")
    command.add_argument(
        "directory",
        nargs="?",
        type=Path,
        default=Path(),
        help="The plugin's directory (default: the current directory).",
    )
    command.add_argument(
        "--with",
        dest="dependencies",
        action="append",
        type=Path,
        metavar="DIRECTORY",
        default=[],
        help="A plugin this one depends on. Repeat for each.",
    )
    command.add_argument(
        "--output",
        "-o",
        type=Path,
        metavar="FILE",
        help="Write to this file instead of standard output.",
    )
    plugin_sources.add_author_options(command)
    command.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    directory: Path = args.directory
    with plugin_sources.author_inputs(args, sys.stderr) as inputs:
        if inputs is None:
            return 1
        missing = plugin_loading.missing_dependencies([directory, *inputs.dependencies])
        if missing:
            sys.stderr.write("".join(f"error: {message}\n" for message in missing))
            return 1
        result = plugin_loading.load(directory, inputs.dependencies, sys.stderr, hrids=inputs.hrids)
        if result is None:
            return 1
        plugin = result.plugin
        assert plugin is not None  # noqa: S101 - load returns loaded plugins
        action = plugin.actions.get(args.action)
        if action is None:
            sys.stderr.write(f"error: {plugin.name} has no action {args.action!r}.\n")
            return 1
        providers = plugin_loading.load_dependencies(
            directory, inputs.dependencies, sys.stderr, hrids=inputs.hrids
        )
        if providers is None:
            return 1
        types = {
            name: spec for source in [*providers, plugin] for name, spec in source.types.items()
        }
        document = action_stubs.render(action, types, plugin.settings)
    if args.output is None:
        sys.stdout.write(document)
    else:
        try:
            args.output.write_text(document, encoding="utf-8")
        except OSError as error:
            sys.stderr.write(f"error: cannot write {args.output}: {error.strerror}.\n")
            return 1
    return 0
