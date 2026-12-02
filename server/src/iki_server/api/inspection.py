"""Inspection exports of frozen records and their evidence."""

from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from ninja import Field, Query, Router, Schema
from ninja.responses import Status
from pydantic import ConfigDict

from iki_server.api.common import caller, project, require
from iki_server.api.files import ContentUrlOut, _invalid, _storage
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page
from iki_server.bundles import inspection
from iki_server.bundles.models import BundleExport
from iki_server.files import storage
from iki_server.org.permissions import Action, can
from iki_server.org.services import Refused

router = Router(tags=["inspection"])


class InspectionPickIn(Schema):
    model_config = ConfigDict(extra="forbid")

    record: str = Field(min_length=1, max_length=100, description="A record UUID or HRID.")
    revision: int | None = Field(None, ge=1, description="A saved revision. Defaults to current.")


class InspectionIn(Schema):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["copy", "pack"]
    records: list[InspectionPickIn] = Field(min_length=1, max_length=inspection.MAX_RECORDS)
    linked: bool = Field(
        False, description="Include linked evidence. Requires a pack and one record."
    )
    reason: str = Field(min_length=1, max_length=2000, description="Why this evidence is needed.")


class InspectionResult(Schema):
    records: int
    copies: int
    withheld: int = Field(description="Withheld records or selections, without identifiers.")
    omissions: dict[str, int] = Field(description="Other limitations, by reason.")


class InspectionOut(Schema):
    id: UUID
    project: UUID = Field(alias="project_id")
    kind: Literal["copy", "pack"]
    linked: bool
    state: Literal["queued", "writing", "ready", "failed", "expired"]
    frozen_at: datetime = Field(description="When the selected revisions were frozen.")
    finished_at: datetime | None
    expires_at: datetime | None
    file_name: str
    media_type: str
    size: int | None
    reason: str
    sha256: str
    error: str
    result: InspectionResult | None

    @staticmethod
    def resolve_kind(made: BundleExport) -> str:
        return str(made.inspection_plan()["kind"])

    @staticmethod
    def resolve_linked(made: BundleExport) -> bool:
        return bool(made.inspection_plan()["linked"])

    @staticmethod
    def resolve_frozen_at(made: BundleExport) -> str:
        return str(made.inspection_plan()["frozen_at"])

    @staticmethod
    def resolve_result(made: BundleExport) -> dict[str, Any] | None:
        return made.inspection_result or None

    @staticmethod
    def resolve_file_name(made: BundleExport) -> str:
        return inspection.file_name(made)

    @staticmethod
    def resolve_media_type(made: BundleExport) -> str:
        return inspection.media_type(made)


def _mine(request: HttpRequest, export_id: UUID) -> BundleExport:
    user = caller(request)
    made = (
        BundleExport.objects.select_related("project__team")
        .filter(pk=export_id, requested_by=user, inspection__isnull=False)
        .first()
    )
    if (
        made is None
        or not can(user, Action.PROJECT_READ, made.project)
        or not can(user, inspection.action(made.inspection_plan()["kind"]), made.project)
    ):
        raise Problem(404, "No such inspection export, or it isn't yours to see.")
    return made


@router.post(
    "/projects/{project_id}/inspection-exports",
    response={202: InspectionOut},
    summary="Start an inspection export",
)
def start_inspection(
    request: HttpRequest, project_id: UUID, payload: InspectionIn
) -> Status[BundleExport]:
    """Queue a PDF or verifiable inspection pack. Revisions are frozen in the request."""
    user = caller(request)
    target = project(user, project_id, Action.PROJECT_READ)
    require(user, inspection.action(payload.kind), target)
    _storage()
    try:
        made = inspection.start(
            user,
            target,
            kind=payload.kind,
            linked=payload.linked,
            reason=payload.reason,
            records=[inspection.Pick(item.record, item.revision) for item in payload.records],
        )
    except Refused as error:
        raise _invalid(error) from None
    return Status(202, made)


@router.get("/projects/{project_id}/inspection-exports", response=Page[InspectionOut])
def list_inspections(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """The inspection exports you requested in this project, newest first."""
    user = caller(request)
    target = project(user, project_id, Action.PROJECT_READ)
    rows = BundleExport.objects.filter(
        project=target, requested_by=user, inspection__isnull=False
    ).select_related("project")
    if not can(user, Action.PROJECT_EXPORT, target):
        rows = rows.filter(inspection__kind="copy")
    return page(rows, params, newest_first=True)


@router.get("/inspection-exports/{export_id}", response=InspectionOut)
def get_inspection(request: HttpRequest, export_id: UUID) -> BundleExport:
    """Poll an inspection export by its ID as the requester."""
    return _mine(request, export_id)


@router.get("/inspection-exports/{export_id}/content", response={302: None})
def download_inspection(request: HttpRequest, export_id: UUID) -> HttpResponse:
    """Redirect to a signed link for a ready inspection PDF or pack."""
    return HttpResponse(
        status=302,
        headers={"Location": _link(request, export_id).url, "Cache-Control": "no-store"},
    )


@router.get("/inspection-exports/{export_id}/content-url", response=ContentUrlOut)
def inspection_content_url(
    request: HttpRequest, export_id: UUID, response: HttpResponse
) -> ContentUrlOut:
    """Get a short-lived signed link to use without sending an Iki token."""
    response["Cache-Control"] = "no-store"
    return _link(request, export_id)


def _link(request: HttpRequest, export_id: UUID) -> ContentUrlOut:
    made = _mine(request, export_id)
    _storage()
    try:
        url = inspection.download_url(caller(request), made)
    except Refused as error:
        raise Problem(409, str(error), code="refused") from None
    expires_at = timezone.now().replace(microsecond=0) + timedelta(
        seconds=storage.DOWNLOAD_URL_SECONDS
    )
    return ContentUrlOut(url=url, expires_at=expires_at, sha256=made.sha256)
