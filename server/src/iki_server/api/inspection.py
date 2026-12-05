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
from iki_server.api.files import ContentUrlOut, _invalid, _storage, titles_of
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page
from iki_server.bundles import inspection
from iki_server.bundles.models import BundleExport
from iki_server.entities import access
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


class InspectionRecordOut(Schema):
    id: UUID
    hrid: str
    title: str = Field(description="Its title now. The copy shows the frozen revision.")
    type: str
    revision: int = Field(description="The revision frozen in the export.")
    entry_revision: int | None = Field(description="Its registry entry's frozen revision.")


class InspectionVerifyOut(Schema):
    deployment: str = Field(description="The deployment name to pass to `iki bundle verify`.")
    key: str = Field(description="The public key that signed the pack, to trust it with.")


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
    selected: list[InspectionRecordOut] = Field(
        description="The records the request picked that you can still read, at the revisions "
        "it froze."
    )
    verify_with: InspectionVerifyOut | None = Field(
        description="For a ready pack: `iki bundle verify FILE --trust DEPLOYMENT=KEY`."
    )

    @staticmethod
    def resolve_selected(made: BundleExport) -> list[dict[str, Any]]:
        return list(made.named.get("selected", []))

    @staticmethod
    def resolve_verify_with(made: BundleExport) -> dict[str, str] | None:
        found = made.inspection_plan().get("verify_with")
        return found if made.state == "ready" else None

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


class InspectionDetailOut(InspectionOut):
    contents: list[InspectionRecordOut] = Field(
        description="Each record revision a ready export holds that you can still read."
    )
    unreadable: int = Field(
        description="Revisions it holds of records you can no longer read, without identifiers."
    )

    @staticmethod
    def resolve_contents(made: BundleExport) -> list[dict[str, Any]]:
        return list(made.named.get("contents", []))

    @staticmethod
    def resolve_unreadable(made: BundleExport) -> int:
        return int(made.named.get("unreadable", 0))


def _described(
    request: HttpRequest, exports: list[BundleExport], *, contents: bool = False
) -> list[BundleExport]:
    """Name each export's records as the caller can read them now, in one read for all."""
    user = caller(request)
    wanted: set[UUID] = set()
    for made in exports:
        plan = made.inspection_plan()
        lists = [plan.get("selected", [])] + ([plan.get("copies", [])] if contents else [])
        wanted.update(UUID(pin["record"]) for pins in lists for pin in pins)
    found = {e.pk: e for e in access.visible(user).filter(pk__in=wanted)} if wanted else {}
    titles = titles_of(list(found.values()))

    def named(pins: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "id": entity.pk,
                "hrid": entity.hrid,
                "title": titles.get(entity.pk, entity.hrid),
                "type": entity.type,
                "revision": pin["revision"],
                "entry_revision": pin.get("entry_revision"),
            }
            for pin in pins
            if (entity := found.get(UUID(pin["record"]))) is not None
        ]

    for made in exports:
        plan = made.inspection_plan()
        made.named = {"selected": named(plan.get("selected", []))}
        if contents:
            held = plan.get("copies", [])
            made.named["contents"] = named(held)
            made.named["unreadable"] = len(held) - len(made.named["contents"])
    return exports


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
    response={202: InspectionDetailOut},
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
    return Status(202, _described(request, [made], contents=True)[0])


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
    found = page(rows, params, newest_first=True)
    found["items"] = _described(request, list(found["items"]))
    return found


@router.get("/inspection-exports/{export_id}", response=InspectionDetailOut)
def get_inspection(request: HttpRequest, export_id: UUID) -> BundleExport:
    """Poll an inspection export by its ID as the requester."""
    return _described(request, [_mine(request, export_id)], contents=True)[0]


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
