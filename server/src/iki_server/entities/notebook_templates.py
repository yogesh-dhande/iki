"""Reusable notebook documents that have revisions and are never signed."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.http import Http404

from iki_plugin_iki__core.models import NotebookTemplate
from iki_server.entities import notebook_library, notebooks, protocols, registry, services
from iki_server.entities.values import Invalid, RowProblems
from iki_server.org import permissions
from iki_server.org.permissions import Action

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.entities import pipeline
    from iki_server.org.models import Project

TYPE = notebook_library.TEMPLATE
BLOCKS = frozenset(
    {"section", "prose", "checklist", "prompt", "table", "working_table", "working_values"}
)


def experiment_body() -> list[dict[str, Any]]:
    return [
        {"kind": "prompt", "prompt_label": "Purpose", "prompt_hint": "What are you testing?"},
        {
            "kind": "prompt",
            "prompt_label": "Method",
            "prompt_hint": "Record the method or cite the protocol and version you followed.",
        },
        {
            "kind": "prompt",
            "prompt_label": "Observations",
            "prompt_hint": "Record what happened, and add relevant files or records.",
        },
    ]


def catalogue(project: Project) -> QuerySet[NotebookTemplate]:
    return notebook_library.available(NotebookTemplate.objects.all(), project)


def require_manager(user: User, project: Project) -> None:
    if not notebook_library.can_manage(user, project):
        raise PermissionDenied("Editing notebook templates requires the Template manager role.")


def validate_body(body: list[dict[str, Any]]) -> None:
    problems = {}
    for i, block in enumerate(body):
        kind = block["kind"]
        if kind not in BLOCKS:
            problems[str(i)] = ["Choose a section, instruction, checklist, prompt or empty table."]
        elif kind == "prompt" and block.get("prompt_answer") is not None:
            problems[f"{i}/prompt_answer"] = ["Leave the answer blank in a template."]
        elif kind == "table" and (block["table"]["rows"] or block["table"].get("step_id")):
            problems[f"{i}/table"] = ["A template table has columns only."]
        elif kind == "working_table" and block["working_table"]["rows"]:
            problems[f"{i}/working_table"] = ["A template table has columns only."]
    if problems:
        raise RowProblems(problems)


def validate_plan(plan: pipeline.Plan) -> None:
    if not registry.is_a(plan.type_name, TYPE) or not plan.values:
        return
    project = plan.project
    assert project is not None  # noqa: S101 - templates belong to a project
    if notebook_library.SHARING in plan.values:
        notebook_library.validate_sharing(project, plan.values[notebook_library.SHARING])
    if (protocol := plan.values.get("protocol")) and not protocols.catalogue(project).filter(
        pk=protocol, archived_at__isnull=True
    ).exists():
        raise Invalid({"protocol": ["Choose a protocol available in this project."]})


@transaction.atomic
def start_from(
    user: User, template: NotebookTemplate, target: Project, start: notebooks.Start
) -> services.Saved:
    permissions.require(user, Action.PROJECT_EDIT, target)
    start.check_type()
    live = (
        catalogue(target)
        .filter(pk=template.pk, archived_at__isnull=True)
        .select_for_update(of=("entity",), no_key=True)
        .first()
    )
    if live is None:
        raise Http404("No such notebook template.")
    values = services.values_at(live, live.revision)
    body = notebooks.reusable_blocks(values[notebooks.BODY], start.section_date, template=True)
    start = replace(
        start, entry_kind=start.entry_kind or values.get(notebooks.ENTRY_KIND) or "note"
    )
    origin = notebooks.Origin(live.pk, live.revision, notebooks.TEMPLATE_ORIGIN)
    if protocol := values.get("protocol"):
        version = protocols.current_for(target, protocol)
        return protocols.start_run(user, version, target, start, extra=body, origin=origin)
    return services.create(
        user, start.type_name, target, start.values(body), _notebook_origin=origin
    )
