"""Checks a bundle's registry entries' history without a database (ADR 0115, as ADR 0378
amends it).

An entry that goes with its history carries every revision, 1 first, and each of its
tables' values at each revision that changed it, in the shape an entity's history has; its
``values`` are those of its latest revision. An import registers it with that history, and
a signature pinning one of its revisions is checked against that revision's values: so the
history must be whole and agree with itself. Both an import's plan and ``iki bundle
verify`` check it, alike, and refuse a bundle whose history doesn't hold together, saying
which entry and what's wrong.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from iki_server.bundles.reading import BundleError
from iki_server.signatures import proof


def values_at(line: Mapping[str, Any], revision: int) -> dict[str, Any]:
    """An entity's or entry's values at ``revision``, from its history: each table's row at
    the latest revision up to it that changed that table, merged."""
    latest: dict[str, tuple[int, dict[str, Any]]] = {}
    for h in line.get("history") or ():
        number = int(h["revision"])
        if number <= revision and number >= latest.get(h["table"], (0, {}))[0]:
            latest[h["table"]] = (number, h["values"])
    out: dict[str, Any] = {}
    for _, values in latest.values():
        out.update(values)
    return out


def validate(lines: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Checks each entry that has its history; gives those, by ID. An entry without it
    (a lab list's option, a superseded one, one filled through another project, or one from
    a bundle made before ADR 0378) is checked by its signatures alone, as before."""
    found: dict[str, Mapping[str, Any]] = {}
    for line in lines:
        if not line.get("revisions"):
            continue
        name = f"Registry entry {line['hrid']}"
        numbers = [int(r["number"]) for r in line["revisions"]]
        if numbers != list(range(1, len(numbers) + 1)):
            raise BundleError(
                f"{name}'s history isn't whole: its revisions are numbered "
                f"{', '.join(map(str, numbers))}, not 1 to {len(numbers)}, in order."
            )
        ids = [str(r["id"]) for r in line["revisions"]]
        if len(set(ids)) != len(ids):
            raise BundleError(f"{name}'s history has a revision twice.")
        latest = len(numbers)
        tables: set[tuple[str, int]] = set()
        for h in line.get("history") or ():
            number = int(h["revision"])
            if not 1 <= number <= latest:
                raise BundleError(
                    f"{name}'s history has values for revision {number}, which it hasn't got."
                )
            if (h["table"], number) in tables:
                raise BundleError(f"{name}'s history has two sets of values for revision {number}.")
            tables.add((h["table"], number))
        now = values_at(line, latest)
        changed = sorted(
            n
            for n, v in (line.get("values") or {}).items()
            if n in now and proof.canonical(now[n]) != proof.canonical(v)
        )
        if changed:
            raise BundleError(
                f"{name}'s values aren't those of its latest revision, {latest}: "
                + ", ".join(f"`{n}`" for n in changed)
                + " differ from its history."
            )
        found[str(line["id"])] = line
    return found
