"""``dashboard.ndjson`` (ADR 0378): the app a whole project's page opens with (ADR 0090), as
its Admin chose it, by whom and when: a line, or none for a project without one.

The app is one of the project's records, so it comes with the bundle. Where it's imported,
it becomes the project's dashboard unless the project has one already: then the project
keeps its own, and the plan says so. If the app doesn't come (it's in conflict), the
project's page opens as it did, and the plan says that too.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from django.db import IntegrityError, transaction

from iki_server.bundles import members
from iki_server.bundles.members import _ledgers, _setup
from iki_server.bundles.models import EntityPlan
from iki_server.entities.models import ProjectDashboard, ProjectLink
from iki_spec.bundles import reading

NAME = "dashboard"
#: The one decision: the project has one dashboard.
_KEY = "dashboard"


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    if not context.whole_project:
        return
    chosen = ProjectDashboard.objects.filter(project=context.project).first()
    if chosen is None:
        return
    if chosen.set_by_id is not None:
        context.people.add(chosen.set_by_id)
    context.references.add(chosen.app_id)
    yield {
        "app": str(chosen.app_id),
        "set_by": _setup.ident(chosen.set_by_id),
        "set_at": _setup.stamp(chosen.set_at),
    }


def _plan(context: members.Planning) -> dict[str, Any]:
    section = dict.fromkeys(("dashboards", "set", "here", "kept", "left"), 0)
    lines = list(context.lines())
    if len(lines) > 1:
        context.problems.append("The bundle gives its project two dashboards. Export it again.")
        return section
    for line in lines:
        section["dashboards"] += 1
        app = _ledgers.Names(context).of(line["app"])
        label = f"the project's dashboard, {app}"
        chosen = ProjectDashboard.objects.filter(project=context.made.project).first()
        fate = context.fate(line["app"])
        if chosen is not None:
            action = "here" if str(chosen.app_id) == line["app"] else "kept"
        elif fate in (EntityPlan.NEW, EntityPlan.UPDATE, EntityPlan.SKIP):
            action = "set"
        else:
            # Its app is in conflict here, or the bundle doesn't carry it.
            action = "left"
        section[action] += 1
        context.decisions[_KEY] = {"label": label, "action": action}
    return section


def _apply(context: members.Applying) -> dict[str, int]:
    if context.decisions.get(_KEY, {}).get("action") != "set":
        return {"dashboards": 0}
    (line,) = context.lines()
    project = context.made.project
    if not ProjectLink.objects.filter(project=project, entity_id=line["app"]).exists():
        raise reading.BundleError(
            f"The project's dashboard, {line['app']}, isn't in {project.name}. Plan it again."
        )
    try:
        with transaction.atomic():
            ProjectDashboard.objects.create(
                project=project,
                app_id=line["app"],
                set_by=context.user(line["set_by"]),
                set_at=line["set_at"],
            )
    except IntegrityError:
        raise reading.BundleError(
            f"{project.name}'s dashboard was chosen while the import was applied, so nothing "
            "was imported. Plan it again."
        ) from None
    return {"dashboards": 1}


members.register(
    members.Member(name=NAME, line="projectDashboard", export=_export, plan=_plan, apply=_apply)
)
