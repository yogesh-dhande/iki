"""``searches.ndjson`` (ADR 0378): a whole project's saved searches (ADR 0037), each its
owner's, shared with the project or not, as it was saved.

Where it's imported, each is its owner's here: the person the bundle's people match, or
their placeholder. One the project has by its ID, or its owner has by its name with the
same search, is here already; one its owner has by its name with another search arrives
as ``<name> (imported)``. A search naming types or fields this deployment hasn't still
arrives: the plan says what it can't find, as running it here does until they're
installed.

A search of every project (one without a project) is its owner's alone, not the project's,
and stays where it was saved.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from django.db import IntegrityError, transaction
from pydantic import ValidationError

from iki_server.bundles import members
from iki_server.bundles.members import _setup
from iki_server.searches import schema, services
from iki_server.searches.models import SavedSearch
from iki_spec.bundles import reading

NAME = "searches"
#: The longest name a saved search has.
_NAMED = SavedSearch._meta.get_field("name").max_length or 100


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    if not context.whole_project:
        return
    for saved in SavedSearch.objects.filter(project=context.project).order_by("pk"):
        context.people.add(saved.created_by_id)
        yield {
            "id": str(saved.pk),
            "name": saved.name,
            "query": saved.query,
            "shared": saved.shared,
            "created_by": str(saved.created_by_id),
            "created_at": _setup.stamp(saved.created_at),
            "updated_at": _setup.stamp(saved.updated_at),
        }


def _query(line: dict[str, Any]) -> dict[str, Any]:
    stored = schema.StoredQuery.model_validate(line["query"])
    query = schema.QueryIn.model_validate(
        schema.for_input(stored.model_dump(by_alias=True, exclude_unset=True))
    )
    return schema.for_storage(query)


def _same(saved: SavedSearch, line: dict[str, Any]) -> bool:
    return bool(saved.query == line["query"]) and saved.shared == line["shared"]


def _plan(context: members.Planning) -> dict[str, Any]:
    section: dict[str, Any] = dict.fromkeys(("searches", "add", "renamed", "here", "kept"), 0)
    section["unresolved"] = []
    lines = list(context.lines())
    if not lines:
        return section
    project = context.made.project
    people = _setup.people(context.made)
    ids = {str(s.pk): s for s in SavedSearch.objects.filter(pk__in=[line["id"] for line in lines])}
    mine = list(SavedSearch.objects.filter(project=project))
    #: The names each owner's searches of the project have here, or are given by the plan.
    used: dict[str, set[str]] = {}
    named: dict[tuple[str, str], SavedSearch] = {}
    for s in mine:
        used.setdefault(str(s.created_by_id), set()).add(s.name)
        named[(str(s.created_by_id), s.name)] = s
    for line in lines:
        section["searches"] += 1
        label = f"the saved search “{line['name']}”"
        try:
            line["query"] = _query(line)
        except ValidationError as error:
            for issue in error.errors():
                field = ".".join(map(str, issue["loc"]))
                context.problems.append(
                    f"The field “{field}” in {label} is invalid. {issue['msg']}. "
                    "Export it again from Iki."
                )
            continue
        here = ids.get(line["id"])
        if here is not None and here.project_id == project.pk:
            action = "here" if _same(here, line) and here.name == line["name"] else "kept"
            section[action] += 1
            context.decisions[line["id"]] = {"label": label, "action": action}
            continue
        owner = people.get(line["created_by"])
        if line["created_by"] not in people:
            context.problems.append(
                f"{label.capitalize()}'s owner isn't among the bundle's people. Export it "
                "again from Iki."
            )
            continue
        name = line["name"]
        if owner is not None:
            same = named.get((str(owner.pk), name))
            if same is not None and _same(same, line):
                section["here"] += 1
                context.decisions[line["id"]] = {"label": label, "action": "here"}
                continue
            name = _setup.free_name(name, used.get(str(owner.pk), set()), _NAMED)
            used.setdefault(str(owner.pk), set()).add(name)
        action = "add" if name == line["name"] else "renamed"
        section[action] += 1
        context.decisions[line["id"]] = {
            "label": label,
            "action": action,
            "id": line["id"] if here is None else _setup.new_id(context, SavedSearch, line["id"]),
            "name": name,
        }
        if unfound := _unfound(context, line):
            section["unresolved"].append({"search": name, "problems": unfound})
    return section


def _unfound(context: members.Planning, line: dict[str, Any]) -> list[str]:
    """What the search names that isn't here, as running it here would say."""
    try:
        services.clean(context.made.requested_by, context.made.project, line["query"])
    except services.Refused as error:
        return [detail for _, detail in error.errors]
    return []


def _apply(context: members.Applying) -> dict[str, int]:
    rows = []
    for line in context.lines():
        decision = context.decisions.get(line["id"], {})
        if decision.get("action") not in ("add", "renamed"):
            continue
        owner = context.user(line["created_by"])
        if owner is None:
            raise reading.BundleError(
                "A saved search's owner isn't among the bundle's people. Export it again from Iki."
            )
        rows.append(
            SavedSearch(
                id=decision["id"],
                project=context.made.project,
                name=decision["name"],
                query=_query(line),
                shared=line["shared"],
                created_by=owner,
                created_at=line["created_at"],
                updated_at=line["updated_at"],
            )
        )
    try:
        with transaction.atomic():
            SavedSearch.objects.bulk_create(rows)
    except IntegrityError:
        raise reading.BundleError(
            "Someone saved a search under a name the import gives one while it was applied, "
            "so nothing was imported. Plan it again."
        ) from None
    return {"searches": len(rows)}


members.register(
    members.Member(name=NAME, line="savedSearch", export=_export, plan=_plan, apply=_apply)
)
