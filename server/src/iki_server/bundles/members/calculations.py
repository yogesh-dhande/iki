"""``calculations.ndjson`` (ADR 0378): the calculations (ADR 0310) a whole project's Admin
turned off, or on again, each with who did and why, as its setting's latest revision.

A calculation's definition is its plugin's action, which plugins install, as the types.
What a record's calculations worked out goes with the record, and what needs working out
again is worked out from what's carried (``Recalculation`` is rebuilt).

Where it's imported, the project's own setting of a calculation is kept: the bundle's
arrives only where the project has none, so a calculation the source turned off stays off.
A setting of a calculation this deployment hasn't installed still arrives, and applies once
it's installed: the plan names it.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from django.db import IntegrityError, transaction

from iki_server.bundles import members
from iki_server.bundles.members import _setup
from iki_server.runs import calculations
from iki_server.runs.models import ProjectCalculation
from iki_spec.bundles import reading

NAME = "calculations"
_FIELDS = ("enabled", "revision", "reason")


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    if not context.whole_project:
        return
    for row in ProjectCalculation.objects.filter(project=context.project).order_by("action"):
        context.people.add(row.changed_by_id)
        yield {
            "id": str(row.pk),
            "action": row.action,
            "enabled": row.enabled,
            "revision": row.revision,
            "changed_by": str(row.changed_by_id),
            "changed_at": _setup.stamp(row.changed_at),
            "reason": row.reason,
        }


def _plan(context: members.Planning) -> dict[str, Any]:
    section: dict[str, Any] = dict.fromkeys(("settings", "add", "here", "kept"), 0)
    section["not_installed"] = []
    lines = list(context.lines())
    if not lines:
        return section
    here = {
        row.action: row for row in ProjectCalculation.objects.filter(project=context.made.project)
    }
    taken = _setup.taken(ProjectCalculation, [line["id"] for line in lines])
    for line in lines:
        section["settings"] += 1
        label = f"the setting of the calculation {line['action']}"
        row = here.get(line["action"])
        if row is not None:
            same = str(row.pk) == line["id"] and all(getattr(row, f) == line[f] for f in _FIELDS)
            action = "here" if same else "kept"
            section[action] += 1
            context.decisions[line["id"]] = {"label": label, "action": action}
            continue
        section["add"] += 1
        context.decisions[line["id"]] = {
            "label": label,
            "action": "add",
            "id": line["id"]
            if line["id"] not in taken
            else _setup.new_id(context, ProjectCalculation, line["id"]),
        }
        if calculations.calculation(line["action"]) is None:
            section["not_installed"].append(line["action"])
    return section


def _apply(context: members.Applying) -> dict[str, int]:
    rows = []
    for line in context.lines():
        decision = context.decisions.get(line["id"], {})
        if decision.get("action") != "add":
            continue
        who = context.user(line["changed_by"])
        if who is None:
            raise reading.BundleError(
                "Who changed a calculation's setting isn't among the bundle's people. Export "
                "it again from Iki."
            )
        rows.append(
            ProjectCalculation(
                id=decision["id"],
                project=context.made.project,
                action=line["action"],
                enabled=line["enabled"],
                revision=line["revision"],
                changed_by=who,
                changed_at=line["changed_at"],
                reason=line["reason"],
            )
        )
    try:
        with transaction.atomic():
            ProjectCalculation.objects.bulk_create(rows)
    except IntegrityError:
        raise reading.BundleError(
            "A calculation was turned off or on here while the import was applied, so nothing "
            "was imported. Plan it again."
        ) from None
    return {"settings": len(rows)}


members.register(
    members.Member(name=NAME, line="calculationSetting", export=_export, plan=_plan, apply=_apply)
)
