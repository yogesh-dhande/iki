"""Which tools a client lists, by area, and how a tool is retired (ADR 0398).

``catalogue.json`` gives each tool the area it's listed in. A client lists the default
areas, and the others its address names: ``/mcp?areas=notebooks,review``, or
``?areas=all`` for every tool. Areas choose only what a client lists. Every tool answers
at every address, and the person's roles and the scopes they granted decide what it may
do.

A deprecated tool's row also says the release that deprecated it and what to use
instead. It stays listed, its description says so first, and its listing and every
answer carry the notice in ``_meta`` under :data:`DEPRECATION_META`. It stays through
the end of the first LTS line that ships its deprecation, and goes in the next LTS line
at the earliest (:func:`removal_problem`). Its row says the release it goes in once
that's decided, and stays once it's gone.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, InputRequiredResult, TextContent, Tool

from iki_server.mcp import api
from iki_spec import releases

#: The ASGI scope key in which the endpoint tells the server which areas to list.
AREAS_KEY = "iki.mcp_areas"
#: What an address names to list every area.
ALL = "all"
#: Where a tool's listing says its area.
AREA_META = "org.ikisci/area"
#: Where a deprecated tool's listing and answers carry its notice.
DEPRECATION_META = "org.ikisci/deprecation"


@dataclass(frozen=True)
class Area:
    name: str
    title: str
    description: str
    #: Whether every client lists it.
    default: bool


@dataclass(frozen=True)
class Deprecation:
    #: The release that deprecated it, such as ``1.2``.
    since: str
    #: What to use instead: a tool's name, or what to do.
    use: str
    #: The release it goes in, once that's decided.
    removed: str | None = None


@dataclass(frozen=True)
class Entry:
    name: str
    area: str
    deprecation: Deprecation | None = None


@cache
def _table() -> dict[str, Any]:
    text = resources.files("iki_server.mcp").joinpath("catalogue.json").read_text("utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


@cache
def areas() -> dict[str, Area]:
    """Every area, in the order ``list_tool_areas`` gives them."""
    return {
        row["name"]: Area(row["name"], row["title"], row["description"], row["default"])
        for row in _table()["areas"]
    }


@cache
def entries() -> dict[str, Entry]:
    """Every tool Iki has listed, removed ones included, by name."""
    found = {}
    for name, row in _table()["tools"].items():
        deprecation = None
        if "deprecated" in row:
            deprecation = Deprecation(row["deprecated"], row["use"], row.get("removed"))
        found[name] = Entry(name, row["area"], deprecation)
    return found


def defaults() -> frozenset[str]:
    return frozenset(name for name, area in areas().items() if area.default)


def parse(values: Iterable[str]) -> frozenset[str]:
    """The areas an address lists: the default ones, and those its ``areas`` names,
    comma-separated, or every one for ``all``."""
    named = {part.strip() for value in values for part in value.split(",") if part.strip()}
    if ALL in named:
        return frozenset(areas())
    unknown = sorted(named - set(areas()))
    if unknown:
        raise ValueError(
            f"Iki's MCP server has no tool area {', '.join(unknown)}. Its areas are "
            f"{', '.join(areas())}, or {ALL} for every tool."
        )
    return defaults() | named


def query(listed: Iterable[str]) -> str:
    """The query an address lists these areas with: ``?areas=notebooks,review``."""
    extra = [name for name in areas() if name in set(listed) and name not in defaults()]
    if len(extra) == len(areas()) - len(defaults()):
        return f"?areas={ALL}"
    return f"?areas={','.join(extra)}" if extra else ""


def notice(deprecation: Deprecation) -> dict[str, Any]:
    """A deprecated tool's notice, as clients read it from ``_meta``."""
    return {
        "deprecated_in": deprecation.since,
        "use": deprecation.use,
        "removed_in": deprecation.removed,
        "kept_until": "the end of the first LTS line that includes its deprecation",
    }


def notice_text(name: str, deprecation: Deprecation) -> str:
    """A deprecated tool's notice, as its description and answers start."""
    return (
        f"Deprecated in Iki {deprecation.since}: use {deprecation.use} instead. {name} "
        "stays until the end of the first LTS line that includes its deprecation."
    )


def removal_problem(
    deprecation: Deprecation | None, lts_lines: Sequence[str], *, planned: bool = False
) -> str | None:
    """Why a tool can't go in its row's removal release, or None if it can.

    A deprecated tool stays through the end of the first LTS line that ships its
    deprecation, as a plugin contract's preceding reader does (ADR 0383, ADR 0394), so
    it goes in the next LTS line at the earliest. ``lts_lines`` are the releases that
    start one, oldest first, as the release anchors say. A ``planned`` removal, of a tool
    still here, is refused only for what the lines started so far rule out.
    """
    if deprecation is None:
        return "it isn't deprecated: deprecate it first"
    if deprecation.removed is None:
        return "its row doesn't say the release it goes in"
    since = releases.release(deprecation.since)[:2]
    removed = releases.release(deprecation.removed)[:2]
    if removed <= since:
        return f"it goes in a release after {deprecation.since}, which deprecated it"
    starts = sorted(releases.release(line)[:2] for line in lts_lines)
    first = next((line for line in starts if line >= since), None)
    if first is None:
        return (
            None if planned else f"no LTS line includes its deprecation in {deprecation.since} yet"
        )
    keeps = ".".join(map(str, first))
    after = next((line for line in starts if line > first), None)
    if after is None:
        if planned and removed > first:
            return None
        return f"the LTS line {keeps} keeps it, and no later LTS line has started"
    if removed < after:
        upto = ".".join(map(str, after))
        return f"the LTS line {keeps} keeps it: it goes in {upto} at the earliest"
    return None


def mark(tool: Tool, entry: Entry) -> Tool:
    """A tool's listing with its area, and if it's deprecated, the notice first."""
    meta: dict[str, Any] = {**(tool.meta or {}), AREA_META: entry.area}
    if entry.deprecation is None:
        return tool.model_copy(update={"meta": meta})
    meta[DEPRECATION_META] = notice(entry.deprecation)
    text = notice_text(entry.name, entry.deprecation)
    description = f"{text}\n\n{tool.description}" if tool.description else text
    return tool.model_copy(update={"meta": meta, "description": description})


def noted(result: CallToolResult, entry: Entry) -> CallToolResult:
    """A deprecated tool's answer, with the notice in its ``_meta`` and before its text."""
    if entry.deprecation is None:
        return result
    meta = {**(result.meta or {}), DEPRECATION_META: notice(entry.deprecation)}
    content = list(result.content)
    text = notice_text(entry.name, entry.deprecation)
    if content and isinstance(content[0], TextContent):
        content[0] = content[0].model_copy(update={"text": f"{text}\n\n{content[0].text}"})
    else:
        content.insert(0, TextContent(type="text", text=text))
    return result.model_copy(update={"meta": meta, "content": content})


class Server(MCPServer[Any]):
    """Iki's MCP server: it lists the areas its request's address names, and marks a
    deprecated tool's listing and answers."""

    def add_tool(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        # The SDK builds one argument model per function and caches its schema for
        # tools/list. Use that same model for the listing and for tools/call.
        tool = self._tool_manager.add_tool(fn, *args, **kwargs)
        model = tool.fn_metadata.arg_model
        model.model_config["extra"] = "forbid"
        model.model_rebuild(force=True)
        tool.parameters = model.model_json_schema(by_alias=True)

    def listed(self) -> frozenset[str]:
        """The areas this request lists."""
        scope = api.outer_scope()
        found = scope.get(AREAS_KEY) if scope is not None else None
        return found if isinstance(found, frozenset) else defaults()

    async def every_tool(self) -> list[Tool]:
        """Every tool's listing, whatever this request lists."""
        return [mark(tool, entries()[tool.name]) for tool in await super().list_tools()]

    async def list_tools(self) -> list[Tool]:
        shown = self.listed()
        return [t for t in await self.every_tool() if entries()[t.name].area in shown]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        result = await super().call_tool(name, arguments, context)
        entry = entries().get(name)
        if entry is not None and isinstance(result, CallToolResult):
            return noted(result, entry)
        return result

    async def check(self) -> None:
        """Refuses a tool with no row in ``catalogue.json``, a row in no area, and a row
        whose tool is gone though it doesn't say the release it went in."""
        have = {tool.name for tool in await super().list_tools()}
        problems = [f"{n} has no row in catalogue.json" for n in sorted(have - set(entries()))]
        for entry in entries().values():
            if entry.area not in areas():
                problems.append(f"{entry.name}'s area {entry.area} isn't one of the areas")
            planned = entry.deprecation is not None and entry.deprecation.removed is not None
            if entry.name not in have and not planned:
                problems.append(
                    f"{entry.name} is in catalogue.json but isn't a tool: a tool goes only "
                    "after its deprecation, in the release its row says"
                )
        if problems:
            raise RuntimeError("Iki's MCP tool catalogue: " + "; ".join(problems) + ".")
