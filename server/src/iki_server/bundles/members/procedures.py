"""``procedures.ndjson`` (ADR 0378): the review procedure versions the bundle's records are
pinned to, at any of their revisions, and for a whole project those its choices name, each
with the project's choices that name it.

Each version goes with its definition and digest, and its flows. An app-composed version
(ADR 0370) goes whole: with its composition too (what it reviews, what it was based on, who
composed it, when and why), and the app-composed version it was based on, however far. A
plugin's definition is there to be read, so the bundle says how its records were reviewed
without the plugin (ADR 0415). It's never installed from the bundle: its plugin installs it,
as it installs the types, so the plan checks it's here.

Where it's imported:

- A version keeps its qualified name, so the records pinned to it need no rewrite. One here
  already with the same digest is the same version; one with another is a conflict. The
  digest is worked out again from the definition, which must match it.
- Its composition is the target project's, marked with the import that brought it, composed
  by its author there, at that time. One composed there as the deployment's default is the
  project's here too: the target deployment's default is its own admins'. It keeps its
  version number when the project has no composition of that number for the type, else it
  follows the project's latest. The procedure's own version, in its name, never changes.
- The project's choices arrive as they were, but never override the target's. One current
  there is current here only if the project here chooses nothing for its type, or for a type
  it's a kind of; otherwise it arrives superseded as of the import, and the plan says so.

They're written before the entities, whose rows name the flow states they're pinned to.
Who is to sign each stage of a record's pinned version goes in ``assignments.ndjson``.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from django.utils import timezone

from iki_server.bundles import members
from iki_server.bundles.members import _ledgers
from iki_server.bundles.members._ledgers import stamp
from iki_server.bundles.models import EntityPlan
from iki_server.entities import registry
from iki_server.entities.models import Entity
from iki_server.entities.values import shape
from iki_server.org.models import Project
from iki_server.reviews import compose, pins, sync
from iki_server.reviews.models import Choice, Composition, Flow, Procedure
from iki_spec.bundles import reading
from iki_spec.model import ReviewProcedure

#: What the plan does with each version: install it, reuse the one here, or neither.
INSTALL, REUSE, CONFLICT, MISSING = "install", "reuse", "conflict", "missing"


def _app(qualified: str) -> bool:
    return qualified.startswith(compose.APP)


# --- Export -------------------------------------------------------------------------------


def _pinned(entities: Iterable[Entity]) -> set[str]:
    """The versions the records were pinned to at any revision: one read per reviewed type."""
    by_type: dict[str, list[uuid.UUID]] = {}
    for entity in entities:
        if entity.registry_id is None and pins.review_of(entity.type) is not None:
            by_type.setdefault(entity.type, []).append(entity.pk)
    found: set[str] = set()
    for type_name, ids in by_type.items():
        history = shape(type_name).part_of("review_procedure").history._default_manager
        found.update(
            history.filter(entity_id__in=ids, review_procedure__isnull=False)
            .values_list("review_procedure", flat=True)
            .distinct()
        )
    return found


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    chosen = list(
        Choice.objects.filter(project=context.project).order_by("entity_type", "chosen_at", "id")
    )
    wanted = _pinned(context.entities.values())
    if context.whole_project:
        wanted |= {c.procedure_id for c in chosen}
    rows: dict[str, Procedure] = {}
    composed: dict[str, Composition] = {}
    # The app-composed versions they were based on go too, however far.
    while wanted:
        fetched = list(Procedure.objects.filter(qualified__in=wanted))
        rows.update((p.qualified, p) for p in fetched)
        wanted = set()
        for c in Composition.objects.filter(procedure_id__in=[p.qualified for p in fetched]):
            composed[c.procedure_id] = c
            if _app(c.based_on_id) and c.based_on_id not in rows:
                wanted.add(c.based_on_id)
    flows: dict[str, list[dict[str, str]]] = {}
    for f in Flow.objects.filter(procedure_id__in=rows).order_by("procedure_id", "id"):
        flows.setdefault(f.procedure_id, []).append({"name": f.name, "label": f.label})
    plugins = registry.plugins()
    for qualified, row in sorted(rows.items()):
        app = _app(qualified)
        composition = composed.get(qualified)
        # A plugin's version goes with the project's choices of it only in a whole project's
        # bundle; an app-composed one, with every choice of it.
        named = [c for c in chosen if c.procedure_id == qualified]
        if not (app or context.whole_project):
            named = []
        if composition is not None:
            context.people.add(composition.composed_by_id)
        context.people.update(c.chosen_by_id for c in named)
        installed = plugins.get(row.plugin)
        yield {
            "qualified": qualified,
            "plugin": row.plugin,
            "name": row.name,
            "version": row.version,
            "label": row.label,
            "digest": row.digest,
            "release": None if app or installed is None else installed.version,
            "definition": row.definition,
            "flows": flows.get(qualified, []),
            "composition": _composition(composition) if app and composition else None,
            "choices": [_choice(c) for c in named],
        }


def _composition(c: Composition) -> dict[str, Any]:
    return {
        "scope": "deployment" if c.project_id is None else "project",
        "entity_type": c.entity_type,
        "version": c.version,
        "flow": c.flow,
        "based_on": c.based_on_id,
        "based_on_app": _app(c.based_on_id),
        "based_on_flow": c.based_on_flow,
        "binding": c.binding,
        "changes": c.changes,
        "reason": c.reason,
        "composed_by": str(c.composed_by_id),
        "composed_at": stamp(c.composed_at),
    }


def _choice(c: Choice) -> dict[str, Any]:
    return {
        "entity_type": c.entity_type,
        "flow": c.flow,
        "binding": c.binding,
        "starter": c.starter,
        "reason": c.reason,
        "chosen_by": str(c.chosen_by_id),
        "chosen_at": stamp(c.chosen_at),
        "superseded_at": stamp(c.superseded_at),
    }


# --- Plan ---------------------------------------------------------------------------------


def _checked(line: dict[str, Any]) -> ReviewProcedure | None:
    """The version the line defines, checked against its digest and name: the app-composed
    one, for the import to install; None for a plugin's, whose definition is only to be
    read. Refuses the bundle when they disagree: it's signed, but what it says must be
    consistent too."""
    qualified = line["qualified"]
    app = _app(qualified) and line["plugin"].startswith(compose.APP)
    if not app and line["composition"] is not None:
        raise reading.BundleError(
            f"The bundle composes {qualified}, a plugin's review procedure: only one "
            "composed in the app is, and a plugin installs its own."
        )
    if app and line["composition"] is None:
        raise reading.BundleError(
            f"The bundle names {qualified}, composed in the app, without its composition."
        )
    if sync.digest(line["definition"]) != line["digest"]:
        raise reading.BundleError(
            f"The bundle's review procedure {qualified} isn't the one its digest names, so "
            "nothing in it can be trusted to review its records. Export it again where it's from."
        )
    if not app:
        # As its plugin installed it, by a release that may write it otherwise than this one.
        return None
    try:
        procedure = sync.from_definition(line["definition"])
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise reading.BundleError(
            f"The bundle's review procedure {qualified} can't be read as one."
        ) from error
    said = (procedure.qualified_name, procedure.plugin, procedure.name, procedure.version)
    flows = [(f["name"], f["label"]) for f in line["flows"]]
    if said != (qualified, line["plugin"], line["name"], line["version"]) or flows != [
        (name, f.label) for name, f in procedure.flows.items()
    ]:
        raise reading.BundleError(
            f"The bundle's review procedure {qualified} isn't what its definition says."
        )
    return procedure


def _records(hrids: list[str]) -> str:
    """The records named, as a sentence's subject: ``PC-1``, ``PC-1 and PC-2`` or ``PC-1 and
    4 other records``."""
    if len(hrids) == 1:
        return hrids[0]
    if len(hrids) == 2:
        return f"{hrids[0]} and {hrids[1]}"
    return f"{hrids[0]} and {len(hrids) - 1:,} other records"


def _type_label(type_name: str) -> str:
    found = registry.types().get(type_name)
    return found.label if found is not None else type_name


def _governing(project: Project, type_name: str, *, lock: bool = False) -> Choice | None:
    """The project's own current choice for the type or a type it's a kind of, nearest
    first: what new records of the type follow in the project, the deployment's default
    aside, which is no project's choice."""
    lineage = registry.effective(type_name).chain
    rows = Choice.objects.filter(
        project=project, entity_type__in=lineage, superseded_at__isnull=True
    ).select_related("procedure")
    found = list(rows.select_for_update(of=("self",)) if lock else rows)
    found.sort(key=lambda c: lineage.index(c.entity_type))
    return found[0] if found else None


def _choice_key(qualified: str, choice: Mapping[str, Any]) -> str:
    return f"choice:{choice['entity_type']}:{qualified}:{choice['chosen_at']}"


def _plan(context: members.Planning) -> dict[str, Any]:
    lines = {line["qualified"]: line for line in context.lines()}
    project = context.made.project
    checked = {q: _checked(line) for q, line in lines.items()}
    pinned = _pinned_here(context)
    here = {p.qualified: p for p in Procedure.objects.filter(qualified__in=[*lines, *pinned])}
    section: dict[str, Any] = {
        "procedures": [],
        "compositions": [],
        "choices": [],
        "installed": 0,
        "reused": 0,
        "conflicts": 0,
    }

    def title(qualified: str) -> str:
        line = lines.get(qualified)
        return f"{line['label']} version {line['version']}" if line else qualified

    for qualified, line in sorted(lines.items()):
        found = here.get(qualified)
        app = checked[qualified] is not None
        if found is None:
            action = INSTALL if app else MISSING
        else:
            action = REUSE if found.digest == line["digest"] else CONFLICT
        if action == CONFLICT:
            section["conflicts"] += 1
            context.problems.append(
                f"The review procedure {title(qualified)} ({qualified}) is installed here "
                "already, with other stages than the bundle's. Records are pinned to it by "
                "that name, and an installed version never changes: import into a "
                "deployment that hasn't one by this name, or export the bundle without the "
                "records reviewed under it."
            )
        elif action == MISSING:
            context.problems.append(_not_installed(context, qualified, line, pinned))
        elif action == INSTALL:
            section["installed"] += 1
        else:
            section["reused"] += 1
        section["procedures"].append(
            {
                "procedure": qualified,
                "label": line["label"],
                "version": line["version"],
                "owner": "app" if app else "plugin",
                "action": action,
            }
        )
        context.decisions[f"procedure:{qualified}"] = {"label": title(qualified), "action": action}
    for qualified in sorted(pinned.keys() - lines.keys() - here.keys()):
        context.problems.append(_not_installed(context, qualified, None, pinned))
    _plan_compositions(context, project, lines, section, title)
    _plan_choices(context, project, lines, section, title)
    return section


def _pinned_here(context: members.Planning) -> dict[str, list[str]]:
    """The versions the records the import writes are pinned to, at any of their revisions,
    each with those records' HRIDs."""
    names = _ledgers.Names(context)
    pinned: dict[str, list[str]] = {}
    for line in context.bundle.records("entities.ndjson"):
        if context.fate(line["id"]) not in (EntityPlan.NEW, EntityPlan.UPDATE):
            continue
        for row in line["history"]:
            qualified = row["values"].get("review_procedure")
            if not qualified:
                continue
            records = pinned.setdefault(qualified, [])
            hrid = names.of(line["id"])
            if hrid not in records:
                records.append(hrid)
    return pinned


def _not_installed(
    context: members.Planning,
    qualified: str,
    line: Mapping[str, Any] | None,
    pinned: Mapping[str, list[str]],
) -> str:
    """Why a version neither carried nor here keeps the import from being applied, saying
    what to deploy."""
    records = pinned.get(qualified)
    if records:
        who = f"{_records(records)} {'is' if len(records) == 1 else 'are'} reviewed under"
    else:
        who = f"{context.bundle.manifest['project']['name']} chooses"
    if _app(qualified):
        return (
            f"{who} {qualified}, which was composed in the app where the bundle is from, and "
            "the bundle doesn't carry it: export it again with a release of Iki that carries "
            "review procedures."
        )
    plugin, _, _ = qualified.partition(".")
    release = line["release"] if line is not None else None
    if release is None:
        release = next(
            (p["version"] for p in context.bundle.manifest["plugins"] if p["name"] == plugin),
            None,
        )
    named = f"{line['label']} version {line['version']} ({qualified})" if line else qualified
    deploy = f"{plugin} {release}" if release else f"a release of {plugin} that declares it"
    return (
        f"{who} {named}, which isn't installed here: deploy {deploy}, then plan the import again."
    )


def _plan_compositions(
    context: members.Planning,
    project: Project,
    lines: Mapping[str, dict[str, Any]],
    section: dict[str, Any],
    title: Callable[[str], str],
) -> None:
    composed = set(
        Composition.objects.filter(procedure_id__in=list(lines)).values_list(
            "procedure_id", flat=True
        )
    )
    taken: dict[str, set[int]] = {}
    adding = sorted(
        (q for q, line in lines.items() if line["composition"] is not None),
        key=lambda q: (lines[q]["composition"]["composed_at"], q),
    )
    for qualified in adding:
        c = lines[qualified]["composition"]
        type_name = c["entity_type"]
        if qualified in composed:
            action, version = "here", None
        else:
            action = "add"
            if type_name not in taken:
                taken[type_name] = set(
                    Composition.objects.filter(project=project, entity_type=type_name).values_list(
                        "version", flat=True
                    )
                )
            used = taken[type_name]
            version = c["version"] if c["version"] not in used else max(used) + 1
            used.add(version)
            base = c["based_on"]
            if base not in lines and not Procedure.objects.filter(qualified=base).exists():
                context.problems.append(
                    f"{title(qualified)} was composed from {base}, which isn't installed here "
                    "and the bundle doesn't carry: deploy the plugin that declares it, then "
                    "plan the import again."
                )
        section["compositions"].append(
            {
                "procedure": qualified,
                "label": lines[qualified]["label"],
                "type": type_name,
                "type_label": _type_label(type_name),
                "scope": c["scope"],
                "version": version,
                "action": action,
            }
        )
        context.decisions[f"composition:{qualified}"] = {
            "label": f"{title(qualified)}, composed for {_type_label(type_name)}",
            "action": action,
            "version": version,
        }


def _plan_choices(
    context: members.Planning,
    project: Project,
    lines: Mapping[str, dict[str, Any]],
    section: dict[str, Any],
    title: Callable[[str], str],
) -> None:
    for qualified, line in sorted(lines.items()):
        for choice in line["choices"]:
            type_name = choice["entity_type"]
            label = _type_label(type_name)
            flows = {f["name"]: f["label"] for f in line["flows"]}
            why = ""
            if type_name not in registry.types():
                context.problems.append(
                    f"{context.bundle.manifest['project']['name']} chooses {title(qualified)} "
                    f"for {type_name}, which isn't installed here: deploy the plugin that "
                    "declares it, then plan the import again."
                )
                arrives = "superseded"
            elif Choice.objects.filter(
                project=project,
                entity_type=type_name,
                procedure_id=qualified,
                chosen_at=choice["chosen_at"],
            ).exists():
                arrives = "here"
            elif choice["superseded_at"] is not None:
                arrives = "superseded"
            elif (governing := _governing(project, type_name)) is not None:
                arrives = "superseded"
                mine = governing.procedure
                why = (
                    f"{project.name} chooses {mine.label} version {mine.version} for "
                    f"{_type_label(governing.entity_type)} already, which new {label} records "
                    "here still follow: this choice arrives superseded, as of the import."
                )
            else:
                arrives = "current"
            section["choices"].append(
                {
                    "procedure": qualified,
                    "label": line["label"],
                    "version": line["version"],
                    "type": type_name,
                    "type_label": label,
                    "flow": choice["flow"],
                    "flow_label": flows.get(choice["flow"], choice["flow"]),
                    "chosen_at": choice["chosen_at"],
                    "was_current": choice["superseded_at"] is None,
                    "arrives": arrives,
                    "why": why,
                }
            )
            context.decisions[_choice_key(qualified, choice)] = {
                "label": f"{label}: {title(qualified)}",
                "arrives": arrives,
            }


# --- Apply --------------------------------------------------------------------------------


def _apply(context: members.Applying) -> dict[str, int]:
    written = {"installed": 0, "compositions": 0, "choices": 0, "current": 0}
    lines = list(context.lines())
    project = context.made.project
    for line in lines:
        qualified = line["qualified"]
        if _action(context, f"procedure:{qualified}") != INSTALL:
            continue
        if Procedure.objects.filter(qualified=qualified).exists():
            raise reading.BundleError(_changed(qualified))
        sync.keep(sync.from_definition(line["definition"]), line["definition"], line["digest"])
        written["installed"] += 1
    adding = [
        line for line in lines if _action(context, f"composition:{line['qualified']}") == "add"
    ]
    for line in sorted(adding, key=lambda line: line["composition"]["composed_at"]):
        c = line["composition"]
        version = context.decisions[f"composition:{line['qualified']}"]["version"]
        compose.lock(project, c["entity_type"])
        if Composition.objects.filter(
            project=project, entity_type=c["entity_type"], version=version
        ).exists():
            raise reading.BundleError(_changed(line["qualified"]))
        Composition.objects.create(
            procedure_id=line["qualified"],
            project=project,
            entity_type=c["entity_type"],
            version=version,
            flow=c["flow"],
            based_on_id=c["based_on"],
            based_on_flow=c["based_on_flow"],
            binding=c["binding"],
            changes=c["changes"],
            reason=c["reason"],
            composed_by=_person(context, c["composed_by"]),
            composed_at=c["composed_at"],
            bundle_import=context.made,
        )
        written["compositions"] += 1
    now = timezone.now()
    for line in lines:
        for choice in line["choices"]:
            arrives = _action(context, _choice_key(line["qualified"], choice), "arrives")
            if arrives not in ("current", "superseded"):
                continue
            compose.lock(project, choice["entity_type"])
            superseded: str | dt.datetime | None = choice["superseded_at"]
            if arrives == "current":
                if _governing(project, choice["entity_type"], lock=True) is not None:
                    raise reading.BundleError(_changed(line["qualified"]))
                written["current"] += 1
            elif superseded is None:
                # Current where it's from, but the project here chose already.
                superseded = now
            Choice.objects.create(
                project=project,
                entity_type=choice["entity_type"],
                procedure_id=line["qualified"],
                flow=choice["flow"],
                binding=choice["binding"],
                starter=choice["starter"],
                reason=choice["reason"],
                chosen_by=_person(context, choice["chosen_by"]),
                chosen_at=choice["chosen_at"],
                superseded_at=superseded,
            )
            written["choices"] += 1
    return written


def _action(context: members.Applying, key: str, name: str = "action") -> str | None:
    found: str | None = context.decisions.get(key, {}).get(name)
    return found


def _changed(qualified: str) -> str:
    return (
        f"How records are reviewed here changed while the import was applied ({qualified}), "
        "so nothing was imported. Plan it again."
    )


def _person(context: members.Applying, source_id: str) -> Any:  # noqa: ANN401 - a User
    user = context.user(source_id)
    if user is None:
        raise reading.BundleError("The bundle's review procedures name someone it doesn't list.")
    return user


members.register(
    members.Member(
        name="procedures",
        line="procedureVersion",
        export=_export,
        plan=_plan,
        apply=_apply,
        first=True,
    )
)
