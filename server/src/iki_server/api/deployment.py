"""Operator-only deployment preflight using the server's installed candidate."""

from django.http import HttpRequest, HttpResponse
from ninja import Router

from iki_server.api.common import caller, require, require_scope
from iki_server.api.security import BearerAuth
from iki_server.entities import access
from iki_server.org.models import Project
from iki_server.org.permissions import Action
from iki_server.plugins import preflight, upgrade_preflight

router = Router(tags=["deployment"])


@router.post(
    "/deployment/preflight",
    auth=BearerAuth(),
    response=upgrade_preflight.DeploymentPreflightReport,
    summary="Check a deployment upgrade using this candidate image",
)
def deployment_preflight(
    request: HttpRequest,
    response: HttpResponse,
    proposal: upgrade_preflight.DeploymentPreflightRequest,
) -> upgrade_preflight.DeploymentPreflightReport:
    from django.conf import settings

    user = caller(request)
    require(user, Action.ORG_MANAGE)
    require_scope(user, "read")
    response["Cache-Control"] = "private, no-store"

    def check_access() -> None:
        if Project.objects.exclude(pk__in=access.readable_projects(user).values("pk")).exists():
            raise preflight.NeedsEveryProject(
                "Deployment preflight reads all projects. Use an operator with access to every "
                "project, including archived projects."
            )

    return upgrade_preflight.assess(
        proposal,
        settings.IKI_DEPLOYMENT_IMAGE,
        check_access=check_access,
    )
