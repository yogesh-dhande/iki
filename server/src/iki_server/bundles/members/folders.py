"""``folders.ndjson`` (ADR 0378): the project's folders, a line each, every folder after its
parent's, with the bundle's entities placed in it.

Which folders: a whole project's whole tree; for records picked from it, the folders that
hold them, with their ancestors, so each keeps its path.

Where it's imported, a folder is one here when the project has it: the folder with its ID
(brought by an earlier import), or else the folder of its name in its parent here, so one
whose path (its names from the root) is here already is that folder. The others are made,
with their IDs where those are free, and new ones otherwise. A folder made beside folders
the project has comes after them, in the order the bundle's siblings had; one made in a
folder the import makes keeps its position. Each entity the import makes, adds revisions to
or skips (here as it is) is placed in its folders where it isn't yet, through its link to
the project; one in conflict is placed nowhere.

A folder has no history of its own: what was done to it is in its project's audit events,
which ``audit.ndjson`` carries (a whole project's, or those about the folders that go).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

from iki_server.bundles import members, reading
from iki_server.bundles.models import EntityPlan
from iki_server.entities import folders
from iki_server.entities.models import Folder, FolderPlacement, ProjectLink

NAME = "folders"
#: The fates of entities that are placed in the bundle's folders.
_PLACED = (EntityPlan.NEW, EntityPlan.UPDATE, EntityPlan.SKIP)


# --- Export ------------------------------------------------------------------------------------


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    rows = Folder.objects.filter(project=context.project)
    if not context.whole_project:
        rows = rows.filter(pk__in=folders.holding(context.project, list(context.entities)))
    found = {f.pk: f for f in rows}
    placed: dict[uuid.UUID, list[str]] = {}
    for folder, entity in (
        FolderPlacement.objects.filter(folder_id__in=list(found))
        .order_by("folder_id", "membership__entity_id")
        .values_list("folder_id", "membership__entity_id")
    ):
        if entity in context.entities:
            placed.setdefault(folder, []).append(str(entity))
    for each in sorted(found.values(), key=lambda f: (_depth(f, found), f.position, f.pk)):
        yield {
            "id": str(each.pk),
            "parent": str(each.parent_id) if each.parent_id else None,
            "name": each.name,
            "position": each.position,
            "records": placed.get(each.pk, []),
        }


def _depth(folder: Folder, found: dict[uuid.UUID, Folder]) -> int:
    depth = 0
    while folder.parent_id is not None and folder.parent_id in found and depth <= len(found):
        folder, depth = found[folder.parent_id], depth + 1
    return depth


# --- Plan --------------------------------------------------------------------------------------


def _plan(context: members.Planning) -> dict[str, Any]:
    section = {"folders": 0, "same": 0, "create": 0, "placements": 0}
    lines = list(context.lines())
    if not lines:
        return section
    project = context.made.project
    here = list(Folder.objects.filter(project=project).order_by("position", "id"))
    mine = {str(f.pk): f for f in here}
    named: dict[tuple[str | None, str], str] = {}
    siblings: dict[str | None, int] = {}
    for f in here:
        parent = str(f.parent_id) if f.parent_id else None
        named.setdefault((parent, f.name), str(f.pk))
        siblings[parent] = max(siblings.get(parent, -1), f.position)
    taken = {
        str(pk)
        for pk in Folder.objects.filter(pk__in=[line["id"] for line in lines]).values_list(
            "pk", flat=True
        )
    }
    target: dict[str, str] = {}
    paths: dict[str, str] = {}
    made: dict[str | None, list[dict[str, Any]]] = {}
    for line in lines:
        section["folders"] += 1
        parent = line["parent"]
        if parent is not None and parent not in target:
            context.problems.append(
                f"The bundle's folder {line['name']} comes before its parent. Export it again "
                "from Iki."
            )
            continue
        paths[line["id"]] = (f"{paths[parent]} / " if parent else "") + line["name"]
        decision: dict[str, Any] = {"label": paths[line["id"]]}
        into = target[parent] if parent else None
        if line["id"] in mine:
            decision.update(action="same", folder=line["id"])
        elif (into, line["name"]) in named:
            decision.update(action="same", folder=named[(into, line["name"])])
        else:
            pk = line["id"] if line["id"] not in taken else _new_id(context, line["id"])
            decision.update(action="create", folder=pk)
            made.setdefault(into, []).append(line)
        target[line["id"]] = decision["folder"]
        section[decision["action"]] += 1
        context.decisions[line["id"]] = decision
    _positions(context, made, siblings)
    for source, places in _placements(context, lines).items():
        context.decisions[source]["placements"] = len(places)
        section["placements"] += len(places)
    return section


def _new_id(context: members.Planning, source: str) -> str:
    """An ID for a folder whose own is another's here: the same every time it's planned."""
    attempt = 0
    while True:
        candidate = uuid.uuid5(context.made.pk, f"folder:{source}:{attempt}")
        if not Folder.objects.filter(pk=candidate).exists():
            return str(candidate)
        attempt += 1


def _positions(
    context: members.Planning,
    made: dict[str | None, list[dict[str, Any]]],
    siblings: dict[str | None, int],
) -> None:
    """Each folder made where the project has folders comes after them, as the bundle's
    siblings were ordered; one made in a folder the import makes keeps its position."""
    for into, lines in made.items():
        after = siblings.get(into)
        ordered = sorted(lines, key=lambda line: (line["position"], line["id"]))
        for rank, line in enumerate(ordered):
            position = line["position"] if after is None else after + 1 + rank
            context.decisions[line["id"]]["position"] = position


def _placements(
    context: members.Planning | members.Applying, lines: list[dict[str, Any]]
) -> dict[str, list[str]]:
    """The entities each of the bundle's folders places here, by its ID in the bundle: those
    that come or are here, and aren't in it yet."""
    wanted: dict[str, list[str]] = {}
    for line in lines:
        decision = context.decisions.get(line["id"])
        if decision is None or decision.get("action") not in ("same", "create"):
            continue
        records = [r for r in line["records"] if context.fate(r) in _PLACED]
        if records:
            wanted[line["id"]] = records
    folders_here = {context.decisions[source]["folder"] for source in wanted}
    there = {
        (str(folder), str(entity))
        for folder, entity in FolderPlacement.objects.filter(
            folder_id__in=folders_here
        ).values_list("folder_id", "membership__entity_id")
    }
    return {
        source: [r for r in records if (context.decisions[source]["folder"], r) not in there]
        for source, records in wanted.items()
    }


# --- Apply -------------------------------------------------------------------------------------


def _apply(context: members.Applying) -> dict[str, int]:
    lines = list(context.lines())
    if not lines:
        return {"folders": 0, "placements": 0}
    project = context.made.project
    target = {source: d["folder"] for source, d in context.decisions.items() if "folder" in d}
    # Parents first, as the bundle has them.
    created = Folder.objects.bulk_create(
        Folder(
            id=decision["folder"],
            project=project,
            parent_id=target[line["parent"]] if line["parent"] else None,
            name=line["name"],
            position=decision["position"],
        )
        for line in lines
        if (decision := context.decisions.get(line["id"], {})).get("action") == "create"
    )
    places = _placements(context, lines)
    entities = {r for records in places.values() for r in records}
    links = {
        str(entity): pk
        for entity, pk in ProjectLink.objects.filter(
            project=project, entity_id__in=entities
        ).values_list("entity_id", "pk")
    }
    if missing := entities - links.keys():
        raise reading.BundleError(
            f"{min(missing)} isn't in {project.name}, so it can't be placed in its folders."
        )
    placed = FolderPlacement.objects.bulk_create(
        FolderPlacement(project=project, folder_id=target[source], membership_id=links[r])
        for source, records in places.items()
        for r in records
    )
    return {"folders": len(created), "placements": len(placed)}


members.register(members.Member(name=NAME, line="folder", export=_export, plan=_plan, apply=_apply))
