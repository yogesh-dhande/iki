"""An operator's read-only, deployment-wide usage journal."""

from typing import Annotated, Any, Literal

from django.http import HttpRequest, HttpResponse
from ninja import Field, Router, Schema

from iki_server.api.common import caller, require
from iki_server.api.problems import Problem
from iki_server.api.security import BearerAuth
from iki_server.org.permissions import Action
from iki_server.usage import journal

router = Router(tags=["usage"])


class UsagePageOut(Schema):
    schema_version: Literal["iki.usage/v1"] = Field(alias="schema")
    deployment_id: journal.Identifier
    cursor: str
    next_cursor: str
    records: list[journal.Record]


@router.get(
    "/usage",
    auth=BearerAuth(),
    response=UsagePageOut,
    by_alias=True,
    summary="Read one page of the deployment's usage journal",
    openapi_extra={
        "responses": {410: {"description": "The deployment does not have that usage cursor."}}
    },
)
def usage_page(
    request: HttpRequest,
    response: HttpResponse,
    cursor: Annotated[str, Field(pattern=journal.CURSOR)] = "",
) -> dict[str, Any]:
    """Requires the usage:read scope and a deployment-wide operator role."""
    require(caller(request), Action.USAGE_READ)
    response["Cache-Control"] = "private, no-store"
    try:
        return journal.read(cursor)
    except journal.CursorUnavailable as error:
        raise Problem(
            410,
            "This deployment does not have that usage cursor. Check the deployment and "
            "recovery point. Resume from a confirmed earlier cursor or replay from the beginning.",
            code="usage_cursor_unavailable",
        ) from error
