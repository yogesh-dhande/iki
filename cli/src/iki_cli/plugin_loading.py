"""Load plugins and write their diagnostics for CLI commands."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from iki_spec import API_VERSION, naming
from iki_spec.builtin import core_plugin
from iki_spec.lockfile import redact_credentials
from iki_spec.model import Plugin
from iki_spec.problems import Problem, Severity
from iki_spec.validate import DIRECTORIES, Result, load_plugin
from iki_spec.yamlsource import read_documents


def load(
    directory: Path,
    dependencies: Sequence[Path],
    out: TextIO,
    *,
    historical: bool = False,
    hrids: Mapping[str, str] | None = None,
) -> Result | None:
    """The plugin, or None after printing why it can't be built."""
    result = load_plugin(directory, dependencies=dependencies, historical=historical, hrids=hrids)
    if result.plugin is not None:
        return result
    problems = list(result.problems)
    sources = {p.file: directory / p.file for p in problems if p.file}
    errors = sum(p.is_error for p in problems)
    write_text(out, result, problems, directory, sources, errors, len(problems) - errors)
    return None


def load_dependencies(
    directory: Path,
    dependencies: Sequence[Path],
    err: TextIO,
    *,
    hrids: Mapping[str, str] | None = None,
) -> list[Plugin] | None:
    """Load the core plugin and each supplied plugin with the same local declarations."""
    found = [core_plugin()]
    for dependency in dependencies:
        others = [d for d in (directory, *dependencies) if d != dependency]
        result = load(dependency, others, err, hrids=hrids)
        if result is None:
            return None
        assert result.plugin is not None  # noqa: S101 - load returns loaded plugins
        found.append(result.plugin)
    return found


def defaults(plugin: Plugin) -> dict[str, Any]:
    return {
        name: setting.default for name, setting in plugin.settings.items() if setting.has_default
    }


def declaration(file: Path) -> tuple[str | None, tuple[str, ...]]:
    """A plugin's name and the names it depends on. The full loader diagnoses bad manifests."""
    documents, _ = read_documents(file, "plugin.yaml")
    data = documents[0].data if documents else None
    if not isinstance(data, dict) or not isinstance(name := data.get("name"), str):
        return None, ()
    dependencies = data.get("dependencies")
    required = (
        tuple(sorted(n for n in dependencies if isinstance(n, str)))
        if isinstance(dependencies, dict)
        else ()
    )
    return name, required


def missing_dependencies(directories: Sequence[Path]) -> list[str]:
    """Plugins the given ones depend on but that weren't given, from each plugin.yaml."""
    declared = {}
    for directory in directories:
        name, needs = declaration(directory / "plugin.yaml")
        if name is not None:
            declared[name] = needs
    return [
        f"{name} needs the {dependency} plugin: give its directory too."
        for name, dependencies in declared.items()
        for dependency in dependencies
        if dependency != naming.CORE and dependency not in declared
    ]


def _display_path(directory: Path, file: str | None, sources: dict[str, Path]) -> str:
    """Relative to the current directory when inside it (so editors can open it), else as given."""
    if file is None:
        return str(directory)
    path = sources.get(file, directory / file)
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return str(path)


class _Style:
    def __init__(self, out: TextIO) -> None:
        force = os.environ.get("FORCE_COLOR") not in (None, "", "0")
        self.on = "NO_COLOR" not in os.environ and (force or (out.isatty()))

    def __call__(self, text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.on else text


def write_text(
    out: TextIO,
    result: Result,
    problems: Sequence[Problem],
    directory: Path,
    sources: dict[str, Path],
    errors: int,
    warnings: int,
) -> None:
    style = write_problems(out, [*problems, *result.notices], directory, sources)
    out.write(_summary(result, errors, warnings, color=style.on) + "\n")


def write_problems(
    out: TextIO,
    problems: Sequence[Problem],
    directory: Path,
    sources: dict[str, Path],
    *,
    label: str | None = None,
) -> _Style:
    """Each problem the way compilers print them. ``label`` names files instead of their paths."""
    style = _Style(out)
    lines_cache: dict[str, list[str]] = {}
    colors = {Severity.ERROR: "1;31", Severity.WARNING: "1;33", Severity.NOTICE: "1;36"}
    for problem in problems:
        if label is not None:
            where = f"{label}/{problem.file}" if problem.file else label
        else:
            where = _display_path(directory, problem.file, sources)
        if problem.location:
            where += f":{problem.location.line}:{problem.location.column}"
        color = colors[problem.severity]
        level = style(problem.severity, color)
        out.write(
            f"{style(where, '1')}: {level}: {problem.message} {style(f'[{problem.code}]', '2')}\n"
        )
        if problem.file and problem.location and not problem.extra.get("hide_source"):
            source = _source_line(
                sources, directory, problem.file, problem.location.line, lines_cache
            )
            if source is not None:
                number = str(problem.location.line)
                gutter = " " * len(number)
                caret = " " * (problem.location.column - 1) + "^"
                out.write(f" {style(number, '2')} | {source}\n")
                out.write(f" {gutter} | {style(caret, color)}\n")
        if problem.hint:
            out.write(f"  {style('hint', '1;36')}: {problem.hint}\n")
        out.write("\n")
    return style


def _source_line(
    sources: dict[str, Path], directory: Path, file: str, line: int, cache: dict[str, list[str]]
) -> str | None:
    if file not in cache:
        path = sources.get(file, directory / file)
        try:
            cache[file] = path.read_text("utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            cache[file] = []
    lines = cache[file]
    if 0 < line <= len(lines):
        # A URL's user, token or password is never printed, from any file.
        return redact_credentials(lines[line - 1].expandtabs(1))
    return None


def _summary(result: Result, errors: int, warnings: int, *, color: bool) -> str:
    plugin = result.plugin
    if errors:
        counts = _count(errors, "error") + (
            f" and {_count(warnings, 'warning')}" if warnings else ""
        )
        return f"{counts} in {result.directory}."
    assert plugin is not None  # noqa: S101 - a plugin without errors was read
    tail = f", with {_count(warnings, 'warning')}" if warnings else ""
    mark = "\033[1;32m✓\033[0m" if color else "✓"
    loaded = loaded_counts(plugin)
    width = max(len(where) for where in loaded)
    lines = [f"  {where:<{width}}  {', '.join(counts)}" for where, counts in loaded.items()]
    return "\n".join([f"{mark} {plugin.name} {plugin.version} is valid{tail}. It loaded:", *lines])


def loaded_counts(plugin: Plugin) -> dict[str, list[str]]:
    """What validation read from each place in a plugin, counted by kind, none left out: a
    count of 0 where the author expected more shows what Iki didn't read."""
    lists = sum(t.is_lab_list for t in plugin.types.values())
    return {
        "plugin.yaml": [
            _count(len(plugin.settings), "setting"),
            _count(len(plugin.roles), "lab role"),
            _count(len(plugin.writers), "writer"),
        ],
        f"{DIRECTORIES['EntityType']}/": [
            _count(len(plugin.types) - lists, "entity type"),
            _count(lists, "lab list"),
            _count(len(plugin.extensions), "extension"),
        ],
        f"{DIRECTORIES['FieldGroup']}/": [_count(len(plugin.groups), "field group")],
        f"{DIRECTORIES['Action']}/": [_count(len(plugin.actions), "action")],
        f"{DIRECTORIES['Environment']}/": [_count(len(plugin.environments), "environment")],
        f"{DIRECTORIES['Workflow']}/": [_count(len(plugin.workflows), "workflow")],
        f"{DIRECTORIES['Trigger']}/": [_count(len(plugin.triggers), "trigger")],
        f"{DIRECTORIES['Component']}/": [_count(len(plugin.components), "component")],
        f"{DIRECTORIES['ReviewProcedure']}/": [_count(len(plugin.procedures), "review procedure")],
        f"{DIRECTORIES['Starter']}/": [_count(len(plugin.starters), "starter")],
    }


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def write_github(
    out: TextIO,
    result: Result,
    problems: Sequence[Problem],
    directory: Path,
    sources: dict[str, Path],
    errors: int,
    warnings: int,
) -> None:
    for problem in (*problems, *result.notices):
        level = problem.severity
        properties = [f"title={_escape_property(problem.code)}"]
        if problem.file:
            properties.insert(
                0, f"file={_escape_property(_display_path(directory, problem.file, sources))}"
            )
        if problem.location:
            properties.insert(1, f"line={problem.location.line}")
            properties.insert(2, f"col={problem.location.column}")
        message = problem.message + (f"\n{problem.hint}" if problem.hint else "")
        out.write(f"::{level} {','.join(properties)}::{_escape_data(message)}\n")
    out.write(_summary(result, errors, warnings, color=False) + "\n")


def _escape_data(text: str) -> str:
    # https://github.com/actions/toolkit/blob/main/packages/core/src/command.ts
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(text: str) -> str:
    return _escape_data(text).replace(":", "%3A").replace(",", "%2C")


def write_json(
    out: TextIO, result: Result, problems: Sequence[Problem], directory: Path, *, failed: bool
) -> None:
    plugin = result.plugin
    document = {
        "apiVersion": API_VERSION,
        "directory": str(directory),
        "valid": not failed,
        "plugin": (
            {
                "name": plugin.name,
                "version": plugin.version,
                "types": sorted(plugin.types),
                "extensions": [e.adds_to for e in plugin.extensions],
                "settings": sorted(plugin.settings),
                "actions": sorted(plugin.actions),
                "environments": sorted(plugin.environments),
                "workflows": sorted(plugin.workflows),
                "triggers": sorted(plugin.triggers),
                "components": sorted(plugin.components),
                "groups": sorted(plugin.groups),
                "procedures": sorted(plugin.procedures),
                "starters": sorted(plugin.starters),
                "roles": sorted(plugin.roles),
                "writers": sorted(plugin.writers),
            }
            if plugin
            else None
        ),
        "errors": sum(p.is_error for p in problems),
        "warnings": sum(not p.is_error for p in problems),
        "problems": [p.as_dict() for p in problems],
        "notices": [notice.as_dict() for notice in result.notices],
    }
    json.dump(document, out, indent=2, ensure_ascii=False)
    out.write("\n")
