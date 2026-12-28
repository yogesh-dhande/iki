"""``mappings.ndjson`` (ADR 0378): a whole project's saved spreadsheet mappings (ADR 0178),
each a kind of sheet's columns mapped to a type's fields, with who saved it and when.

Where it's imported, one the project has by its ID, or by its type and name with the same
columns, is here already; one whose type and name the project has with other columns
arrives as ``<name> (imported)``. One mapping to a type this deployment hasn't still
arrives, and maps sheets once the type is installed: the plan names it.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from django.db import IntegrityError, transaction

from iki_server.bundles import members
from iki_server.bundles.members import _setup
from iki_server.entities import registry
from iki_server.spreadsheets.models import SavedMapping
from iki_spec.bundles import reading

NAME = "mappings"
#: What a mapping maps: two with these the same map a sheet alike.
_MAPS = ("columns", "headers", "header_row", "locale")
_NAMED = SavedMapping._meta.get_field("name").max_length or 100


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    if not context.whole_project:
        return
    for m in SavedMapping.objects.filter(project=context.project).order_by("type", "name", "pk"):
        context.people.update((m.created_by_id, m.updated_by_id))
        yield {
            "id": str(m.pk),
            "type": m.type,
            "name": m.name,
            "revision": m.revision,
            "columns": m.columns,
            "headers": m.headers,
            "header_row": m.header_row,
            "locale": m.locale,
            "created_by": str(m.created_by_id),
            "created_at": _setup.stamp(m.created_at),
            "updated_by": str(m.updated_by_id),
            "updated_at": _setup.stamp(m.updated_at),
        }


def _same(m: SavedMapping, line: dict[str, Any]) -> bool:
    return all(getattr(m, f) == line[f] for f in _MAPS)


def _plan(context: members.Planning) -> dict[str, Any]:
    section: dict[str, Any] = dict.fromkeys(("mappings", "add", "renamed", "here", "kept"), 0)
    section["types_missing"] = []
    lines = list(context.lines())
    if not lines:
        return section
    project = context.made.project
    ids = {str(m.pk): m for m in SavedMapping.objects.filter(pk__in=[ln["id"] for ln in lines])}
    used: dict[str, set[str]] = {}
    named: dict[tuple[str, str], SavedMapping] = {}
    for m in SavedMapping.objects.filter(project=project):
        used.setdefault(m.type, set()).add(m.name)
        named[(m.type, m.name)] = m
    types = registry.types()
    for line in lines:
        section["mappings"] += 1
        label = f"the spreadsheet mapping “{line['name']}” of {line['type']}"
        here = ids.get(line["id"])
        if here is not None and here.project_id == project.pk:
            action = "here" if _same(here, line) and here.name == line["name"] else "kept"
            section[action] += 1
            context.decisions[line["id"]] = {"label": label, "action": action}
            continue
        same = named.get((line["type"], line["name"]))
        if same is not None and _same(same, line):
            section["here"] += 1
            context.decisions[line["id"]] = {"label": label, "action": "here"}
            continue
        name = _setup.free_name(line["name"], used.get(line["type"], set()), _NAMED)
        used.setdefault(line["type"], set()).add(name)
        action = "add" if name == line["name"] else "renamed"
        section[action] += 1
        context.decisions[line["id"]] = {
            "label": label,
            "action": action,
            "id": line["id"] if here is None else _setup.new_id(context, SavedMapping, line["id"]),
            "name": name,
        }
        if line["type"] not in types:
            section["types_missing"].append({"mapping": name, "type": line["type"]})
    return section


def _apply(context: members.Applying) -> dict[str, int]:
    rows = []
    for line in context.lines():
        decision = context.decisions.get(line["id"], {})
        if decision.get("action") not in ("add", "renamed"):
            continue
        created_by, updated_by = context.user(line["created_by"]), context.user(line["updated_by"])
        if created_by is None or updated_by is None:
            raise reading.BundleError(
                "Who saved a spreadsheet mapping isn't among the bundle's people. Export it "
                "again from Iki."
            )
        rows.append(
            SavedMapping(
                id=decision["id"],
                project=context.made.project,
                type=line["type"],
                name=decision["name"],
                revision=line["revision"],
                columns=line["columns"],
                headers=line["headers"],
                header_row=line["header_row"],
                locale=line["locale"],
                created_by=created_by,
                created_at=line["created_at"],
                updated_by=updated_by,
                updated_at=line["updated_at"],
            )
        )
    try:
        with transaction.atomic():
            SavedMapping.objects.bulk_create(rows)
    except IntegrityError:
        raise reading.BundleError(
            "Someone saved a spreadsheet mapping under a name the import gives one while it was "
            "applied, so nothing was imported. Plan it again."
        ) from None
    return {"mappings": len(rows)}


members.register(
    members.Member(name=NAME, line="savedMapping", export=_export, plan=_plan, apply=_apply)
)
