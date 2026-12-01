"""Project access for reusable notebook library items."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.db.models import Q, QuerySet

from iki_server.entities.values import Invalid
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.permissions import Action

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.entities.models import Entity


SHARING = "sharing"
PRIVATE: dict[str, Any] = {"scope": "project", "projects": []}
TEMPLATE = "iki/core.NotebookTemplate"
TEMPLATE_MANAGER = "iki/core.template_manager"


def shared_to(project_ids: Iterable[UUID]) -> Q:
    scope = Q(sharing__scope="deployment")
    for pk in project_ids:
        scope |= Q(sharing__scope="projects", sharing__projects__contains=[str(pk)])
    return Q(scope, owner_project__allow_sharing=True, archived_at__isnull=True)


def available[E: Entity](items: QuerySet[E], project: Project) -> QuerySet[E]:
    return items.filter(Q(owner_project=project) | shared_to([project.pk]), purged_at__isnull=True)


def named[E: Entity](items: QuerySet[E], ref: str) -> E | None:
    try:
        pk = UUID(ref)
    except ValueError:
        return items.filter(hrid=ref.upper()).first()
    return items.filter(pk=pk).first()


def validate_sharing(project: Project, sharing: dict[str, Any] | None) -> None:
    if not sharing:
        return
    projects = {UUID(item) for item in sharing.get("projects", [])}
    scope = sharing["scope"]
    if (scope == "projects") != bool(projects):
        raise Invalid({SHARING: ["List projects when sharing with selected projects."]})
    if scope != "project" and not project.allow_sharing:
        raise Invalid({SHARING: ["This project does not allow sharing its records."]})
    if project.pk in projects or Project.objects.filter(pk__in=projects).count() != len(projects):
        raise Invalid({SHARING: ["Choose existing projects other than the owning project."]})


def can_manage(user: User, project: Project) -> bool:
    return permissions.can(user, Action.PROJECT_EDIT, project) and (
        TEMPLATE_MANAGER in permissions.lab_roles(user, project)
    )
