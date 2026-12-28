"""Bundles: a project's entities, with their history, for another deployment (ADR 0096)."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from django.db.models import Model, Prefetch, QuerySet
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema
from ninja.responses import Status
from pydantic import field_serializer

from iki_server.api.common import caller, project
from iki_server.api.files import PartOut, PartsIn, _invalid, _storage
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page, PersonRef
from iki_server.bundles import applying, exports, imports, people, waiting
from iki_server.bundles.models import (
    BundleExport,
    BundleImport,
    ImportEntity,
    ImportPerson,
    ImportState,
    MoveProject,
)
from iki_server.entities import access
from iki_server.files import scan_state
from iki_server.files import services as files
from iki_server.org.permissions import Action, can
from iki_server.org.services import Refused

router = Router(tags=["bundles"])


class ExportIn(RequestBody):
    reason: str = Field(
        min_length=1,
        max_length=2000,
        description="Why: the bundle, the export and the audit log keep it.",
    )
    collection: str | None = Field(
        None,
        description="A collection in the project, by ID or HRID. A static one's members go "
        "with it; a dynamic one's, what its search finds for you now in this project.",
    )
    entities: list[str] = Field(
        default_factory=list,
        max_length=exports.MAX_PICKED,
        description="Or entities owned by the project, by ID or HRID.",
    )
    whole_project: bool = Field(
        False,
        description="Or the whole project (ADR 0378): every record it owns that isn't purged, "
        "as it is when the bundle is written, with what they refer to. No pick limit applies. "
        "The bundle must fit the uncompressed size limit (IKI_BUNDLE_MAX_BYTES). Each revision "
        "of a record is an NDJSON line of its own, of up to 64 MiB (ADR 0397). A sample project "
        "can't be exported whole.",
    )


class ExportCounts(Schema):
    entities: int
    revisions: int
    files: int
    outside: int = Field(
        description="Records, files and runs it refers to that aren't in it (ADR 0378)."
    )
    runs: int = Field(0, description="The runs that made or changed its entities.")


class ExportOut(Schema):
    id: UUID
    project: UUID = Field(alias="project_id")
    state: Literal["queued", "writing", "ready", "failed", "expired"]
    requested_by: PersonRef
    reason: str
    selection: str = Field(description="What was picked, in words.")
    error: str = Field(description="Why it failed, if it did.")
    sha256: str = Field(description="The archive's SHA-256, once it's ready.")
    size: int | None = Field(description="The archive's size in bytes, once it's ready.")
    counts: ExportCounts | None
    file_name: str
    created_at: datetime
    finished_at: datetime | None
    expires_at: datetime | None = Field(
        description="When its archive is deleted. Exports from a project under a legal hold "
        "are kept until the hold is released."
    )

    @staticmethod
    def resolve_selection(made: BundleExport, context: dict[str, Any]) -> str:
        if access.all_references_readable(caller(context["request"]), made.picked):
            return made.selection
        return "Selected records"

    @staticmethod
    def resolve_error(made: BundleExport, context: dict[str, Any]) -> str:
        if made.error and not access.all_references_readable(
            caller(context["request"]), made.picked
        ):
            return "The selected records could not be exported."
        return made.error

    @staticmethod
    def resolve_counts(made: BundleExport) -> dict[str, int] | None:
        return made.counts or None

    @staticmethod
    def resolve_file_name(made: BundleExport) -> str:
        return exports.file_name(made)


def _export(request: HttpRequest, export_id: UUID) -> BundleExport:
    me = caller(request)
    made = (
        BundleExport.objects.select_related("project__team", "requested_by")
        .filter(pk=export_id, inspection__isnull=True)
        .first()
    )
    if made is None or not can(me, Action.PROJECT_EXPORT, made.project):
        raise Problem(404, "No such export, or it isn't yours to see.")
    return made


@router.post("/projects/{project_id}/bundles", response={202: ExportOut}, summary="Export a bundle")
def start_export(request: HttpRequest, project_id: UUID, payload: ExportIn) -> Status[Any]:
    """Asks for a bundle of a collection, of entities or of the whole project (ADR 0378), with
    every revision, the files they name and who made them, and what they refer to in the
    project (ADR 0096). It's written in the background (202): read the export until it's
    ready, then download it. Needs the project's Admin role, and a token's admin scope."""
    me = caller(request)
    target = project(me, project_id, Action.PROJECT_EXPORT)
    _storage()
    try:
        made = exports.start(
            me,
            target,
            reason=payload.reason,
            collection=payload.collection,
            entities=payload.entities,
            whole_project=payload.whole_project,
        )
    except Refused as error:
        raise _invalid(error) from None
    return Status(202, BundleExport.objects.select_related("requested_by").get(pk=made.pk))


@router.get(
    "/projects/{project_id}/bundles", response=Page[ExportOut], summary="The project's exports"
)
def list_exports(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Newest first: who asked for each, why, and whether it's ready."""
    me = caller(request)
    target = project(me, project_id, Action.PROJECT_EXPORT)
    found = BundleExport.objects.filter(project=target, inspection__isnull=True).select_related(
        "project", "requested_by"
    )
    return page(found, params, newest_first=True)


@router.get("/bundles/{export_id}", response=ExportOut, summary="An export")
def get_export(request: HttpRequest, export_id: UUID) -> BundleExport:
    return _export(request, export_id)


@router.get("/bundles/{export_id}/content", response={302: None}, summary="Download an export")
def download_export(request: HttpRequest, export_id: UUID) -> HttpResponse:
    """Redirects to the archive, for a few minutes. Each download is in the audit log."""
    made = _export(request, export_id)
    _storage()
    try:
        url = exports.download_url(caller(request), made)
    except Refused as error:
        raise Problem(409, str(error), code="refused") from None
    response = HttpResponse(status=302)
    response["Location"] = url
    return response


# --- Imports ----------------------------------------------------------------------------------


class ImportIn(RequestBody):
    name: str = Field(max_length=1000, description="The archive's file name.")
    size: int = Field(gt=0, description="The archive's size in bytes.")
    sha256: str = Field(
        min_length=64, max_length=64, description="Of the archive's bytes, as hex: Iki checks them."
    )


class ImportSource(Schema):
    deployment: str = Field(
        description="The environment's name of the deployment it's from, as its signature "
        "says. Others may share it: deployment_id tells them apart."
    )
    deployment_id: UUID | None = Field(
        None,
        description="The ID of the deployment it's from, the same across its upgrades and "
        "restores (ADR 0380). None for a bundle from a release before it.",
    )
    label: str = Field("", description="The deployment as people know it.")
    url: str
    iki: str = Field(description="The Iki release that made it.")
    exported_at: datetime
    exported_by: dict[str, str] = Field(description="Their name and email address.")
    reason: str
    project: dict[str, str] = Field(description="Its id, team, name and slug there.")
    selection: str


class ImportCounts(Schema):
    entities: int
    new: int
    update: int = Field(description="Here from an earlier import: their newer revisions are added.")
    skip: int = Field(description="Here already: nothing changes.")
    conflict: int
    renumbered: int = Field(description="New ones whose HRID is another entity's here.")
    revisions: int = Field(description="The revisions importing adds.")
    people: int
    placeholders: int = Field(
        description="People nobody here is: a placeholder is made for each (ADR 0382)."
    )
    mapped: int = Field(0, description="People the reviewed email mapping says who they are.")
    suggested: int = Field(
        0,
        description="People someone here has the address of, whom no rule matched: the admin "
        "confirms it's them by naming them in the mapping.",
    )
    files: int
    runs: int = Field(0, description="The runs that made or changed them, new here.")
    runs_here: int = Field(0, description="Runs here already, from an earlier import.")
    runs_renumbered: int = Field(0, description="New runs whose HRID is another run's here.")


class ImportType(Schema):
    type: str
    plugin: str
    schema_version: int = Field(description="Its schema version in the bundle.")
    here: int | None = Field(description="Its schema version here; none if it isn't here.")


class ImportFiles(Schema):
    files: int
    here: int = Field(description="Here already.")
    carried: int = Field(description="The distinct contents the bundle carries.")
    registered: int = Field(description="Registered where they are (ADR 0055), not carried.")


class OutsideRef(Schema):
    id: UUID
    kind: Literal["entity", "file", "run"] = Field(
        description="A record its values, runs or ledgers name, or a record, file or run its "
        "notebooks name (ADR 0378)."
    )
    hrid: str | None = Field(
        description="A record's or run's HRID, given when the exporter could read it."
    )
    name: str | None = Field(description="A file's name, given when the exporter could read it.")
    type: str | None = Field(description="A record's type.")
    revision: int | None = Field(
        description="The revision a record was at when the bundle was made, if it says."
    )
    why: Literal[
        "another-project", "history", "ledger", "purged", "run", "unfinished", "unreadable"
    ] = Field(
        description="Why it isn't in the bundle. `ledger`: another project's record only a "
        "ledger's rows name, which wait for it here and are completed once it's imported."
    )
    here: bool = Field(description="Whether a record, file or run with its ID is here.")
    arriving: bool = Field(
        False,
        description="For a move's project: whether it's one of the move's other projects' "
        "records, which arrive with the move (ADR 0380).",
    )


class ImportOutside(Schema):
    count: int = Field(
        description="The records, files and runs it refers to that aren't in it (ADR 0378)."
    )
    here: int = Field(description="How many of them are here.")
    arriving: int = Field(0, description="How many of them arrive with the move it's part of.")
    first: list[OutsideRef] = Field(description=f"The first {imports.OUTSIDE_SHOWN}.")


class WaitingProject(Schema):
    id: UUID = Field(description="Its ID where the bundle is from.")
    slug: str
    name: str


class ImportWaitingRow(Schema):
    member: str = Field(description="The optional member (ADR 0378) whose rows they are.")
    label: str = Field(description="What waits, in words.")
    project: WaitingProject | None = Field(
        description="The project it waits for, as it is where the bundle is from: its rows "
        "are added when that project's bundle is imported here."
    )
    entities: list[str] = Field(
        description="Or the records it waits for, by HRID, when it's records it names."
    )
    state: Literal["waiting", "completed", "abandoned"] = Field(
        "waiting",
        description="Once the import is applied: whether it still waits, was completed (written, "
        "or found here, once what it joins was imported), or a later import's copy of it "
        "replaced it.",
    )
    why: str = Field(
        "",
        description="Why it still waits though what it joins is here: what here differs from "
        "it. Iki doesn't merge, so it waits until that's put right.",
    )
    ended_at: datetime | None = Field(None, description="When it was completed or replaced.")


class ImportWaiting(Schema):
    count: int = Field(
        description="The rows joining its records to another project's (ADR 0378) that wait "
        "for that project to be imported here. They don't stop the import.",
    )
    completed: int = Field(
        0,
        description="Of them, once it's applied, how many have since been completed, by the "
        "import that brought what they join.",
    )
    first: list[ImportWaitingRow] = Field(description=f"The first {imports.WAITING_SHOWN}.")


class ImportCompletesRow(Schema):
    member: str = Field(description="The optional member (ADR 0378) whose row it is.")
    label: str = Field(description="What waits, in words.")
    import_id: UUID = Field(alias="import", description="The earlier import that left it waiting.")
    completes: bool = Field(
        description="Whether importing this completes it; if not, it waits on, saying why."
    )
    why: str = Field(description="Why it would still wait: what here differs from it.")


class ImportCompletes(Schema):
    count: int = Field(
        description="The rows earlier imports left waiting for this bundle's project or "
        "records (ADR 0378) that importing it completes."
    )
    conflicts: int = Field(
        description="Those it would let be written that would still wait, as what's here "
        "differs from them. They don't stop the import."
    )
    first: list[ImportCompletesRow] = Field(description=f"The first {imports.WAITING_SHOWN}.")


class ImportSigningKey(Schema):
    key: str = Field(description="The Ed25519 public key, as signatures name it.")
    deployment: str = Field(description="The deployment it signs for, as the bundle says.")
    deployment_id: UUID | None = Field(
        None, description="That deployment's ID, when the bundle gives it (ADR 0380)."
    )
    source: bool = Field(
        description="Whether that's the deployment the bundle is from; otherwise one it vouches "
        "for."
    )


class ImportPlan(Schema):
    counts: ImportCounts
    types: list[ImportType]
    files: ImportFiles
    outside: ImportOutside
    sections: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="What each of the bundle's optional members (ADR 0378) adds, and what "
        "conflicts, by the member's name.",
    )
    waiting: ImportWaiting = Field(
        default_factory=lambda: ImportWaiting(count=0, completed=0, first=[])
    )
    completes: ImportCompletes = Field(
        default_factory=lambda: ImportCompletes(count=0, conflicts=0, first=[])
    )
    not_carried: dict[str, int] = Field(
        default_factory=dict,
        description="For a whole project's bundle (ADR 0378): how many rows the source project "
        "had of each table no bundle carries yet, by the table's model label. They stay there.",
    )
    signing_keys: list[ImportSigningKey] = Field(
        description="The signing keys it brings that this deployment doesn't trust yet: "
        "importing trusts each for the signatures it brings, and records it in the audit log. "
        "None can sign for this deployment.",
    )
    problems: list[str] = Field(
        description="What blocks this import, including files that exceed the destination's "
        "scan limit under its refusal policy."
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="What to review before applying, including files above the destination's "
        "scan limit that its policy permits. Warnings allow the import to proceed.",
    )
    applicable: bool = Field(description="Whether it can be applied as planned.")


class MappingEntry(Schema):
    line: int = Field(description="Its line in the CSV, from 1 for the header.")
    source: str = Field(description="An email address or a person's ID, as the bundle has it.")
    target: str = Field(description="Their email address here.")


class PeopleMappingOut(Schema):
    name: str = Field(description="The file's name, as uploaded.")
    by: UUID = Field(description="Who gave it.")
    at: datetime
    entries: list[MappingEntry]


class ImportOut(Schema):
    id: UUID
    project: UUID = Field(alias="project_id")
    state: Literal[
        "uploading",
        "scanning",
        "quarantined",
        "not_scanned",
        "planning",
        "planned",
        "refused",
        "applying",
        "applied",
        "failed",
        "discarded",
    ]
    error: str = Field(description="Why it was refused or failed, if it was.")
    requested_by: PersonRef
    name: str = Field(description="The archive's file name, as uploaded.")
    sha256: str
    size: int
    upload: UUID = Field(alias="upload_id", description="Its archive's upload.")
    source: ImportSource | None = Field(description="Where it's from, once it's been read.")
    trusted_as: str = Field(description="The trusted deployment its signature is from.")
    plan: ImportPlan | None = Field(
        description="Once planned: counts, types, files, what it refers to outside it, and "
        "the problems that keep it from being applied (empty when it can be)."
    )
    created_at: datetime
    planned_at: datetime | None = Field(
        description="Revision of the published plan. Pass this value unchanged when applying it."
    )
    applied_by: PersonRef | None = Field(description="Who confirmed applying it.")
    reason: str = Field(description="Why they applied it.")
    applied_at: datetime | None
    people_mapping: PeopleMappingOut | None = Field(
        description="The reviewed email mapping that says who some of its people are here "
        "(ADR 0382), if it has one."
    )

    move: UUID | None = Field(
        description="The move it's one of the projects of (ADR 0380), if it is: its people "
        "mapping is the move's, changed on the move."
    )

    @staticmethod
    def resolve_people_mapping(made: BundleImport) -> dict[str, Any] | None:
        return made.people_mapping or None

    @staticmethod
    def resolve_move(made: BundleImport) -> UUID | None:
        try:
            return made.move_project.move_id
        except MoveProject.DoesNotExist:
            return None

    @field_serializer(
        "planned_at",
        return_type=Annotated[str, Field(json_schema_extra={"format": "date-time"})] | None,
    )
    def serialize_planned_at(self, value: datetime | None) -> str | None:
        # DjangoJSONEncoder truncates datetimes to milliseconds. The revision must round-trip.
        return value.isoformat() if value is not None else None

    @staticmethod
    def resolve_state(made: BundleImport) -> str:
        return imports.state_of(made)[0]

    @staticmethod
    def resolve_error(made: BundleImport) -> str:
        return imports.state_of(made)[1]

    @staticmethod
    def resolve_name(made: BundleImport) -> str:
        return made.upload.name

    @staticmethod
    def resolve_source(made: BundleImport) -> dict[str, Any] | None:
        return made.source or None

    @staticmethod
    def resolve_plan(made: BundleImport) -> dict[str, Any] | None:
        plan: dict[str, Any] = made.plan
        if not plan:
            return None
        if made.state == ImportState.APPLIED and (now := waiting.of_import(made)) is not None:
            # What it left waiting, as it is now: some may have been completed since.
            return {**plan, "waiting": now}
        return plan


class ImportStartedOut(ImportOut):
    parts: list[PartOut] = Field(description="Every part of the archive, with where to send it.")

    @staticmethod
    def resolve_parts(made: BundleImport) -> list[dict[str, Any]]:
        return files.parts(made.upload) if made.state == ImportState.UPLOADING else []


class ImportEntityOut(Schema):
    id: UUID = Field(alias="entity_id", description="Its ID, which importing keeps.")
    type: str
    hrid: str = Field(description="Its HRID where it's from.")
    hrid_here: str = Field(description="Its HRID here, or empty when it gets a new one.")
    title: str
    action: Literal["new", "update", "skip", "conflict"]
    revisions: int = Field(description="How many it has in the bundle.")
    adds: int = Field(description="How many of them importing adds.")
    why: str


class ImportPersonOut(Schema):
    id: UUID = Field(alias="source_id", description="Their ID where the bundle is from.")
    kind: Literal["person", "service"]
    name: str
    email: str = Field(description="Their address where the bundle is from.")
    email_verified: bool = Field(
        description="Whether the identity provider where they're from verified their address."
    )
    email_typed: bool = Field(
        description="Their address was typed on a personal install, and nobody verified it."
    )
    user: PersonRef | None = Field(
        description="Who they are here, or, once it's applied, their placeholder."
    )
    placeholder: bool = Field(
        description="Nobody here is them: a placeholder who can't sign in stands for them, "
        "until the person it stands for does (ADR 0382)."
    )
    matched_by: (
        Literal["here", "imported", "external_id", "user_name", "email", "address", "mapping"]
        | None
    ) = Field(
        description="The rule that says who they are here, strongest first: the bundle is from "
        "this deployment; an earlier import from the same deployment; an ID the same identity "
        "provider gave them; their sign-in name there; an address verified there and here; a "
        "service account's address; the reviewed mapping. None: a placeholder nobody named."
    )
    why: str = Field(description="Why, in words.")
    suggested: PersonRef | None = Field(
        description="Someone here with their address, whom no rule matched: name them in the "
        "mapping if it's them."
    )
    claimable_by: str = Field(
        description="For a placeholder: the address whose verified owner takes it over when "
        "they first sign in or are provisioned. Empty: only their ID at their provider does."
    )

    @staticmethod
    def resolve_placeholder(person: ImportPerson) -> bool:
        return person.user is None or person.user.is_placeholder

    @staticmethod
    def resolve_matched_by(person: ImportPerson) -> str | None:
        return person.matched_by or None

    @staticmethod
    def resolve_email_verified(person: ImportPerson) -> bool:
        return bool(person.identity.get("email_verified_by"))

    @staticmethod
    def resolve_email_typed(person: ImportPerson) -> bool:
        return bool(person.identity.get("email_typed"))


class PeopleMappingIn(RequestBody):
    csv: str = Field(
        max_length=people.MAPPING_BYTES,
        description="The mapping, as CSV: a header naming a source column (an email address or "
        "a person's ID in the bundle) and a target column (their email address here), then a "
        "line per person. Other columns are ignored.",
    )
    name: str = Field("", max_length=255, description="The file's name, to show with it.")


class ApplyIn(RequestBody):
    planned_at: datetime = Field(description="The planned_at of the plan being confirmed.")
    reason: str = Field(
        min_length=1, max_length=2000, description="Why: the import and the audit log keep it."
    )


class ImportMemberParams(PageParams):
    planned_at: datetime | None = Field(
        None, description="Read this revision of the plan. A newer plan answers 409."
    )


class ImportEntityParams(ImportMemberParams):
    action: Literal["new", "update", "skip", "conflict"] | None = None


def _import(request: HttpRequest, import_id: UUID) -> BundleImport:
    me = caller(request)
    made = (
        BundleImport.objects.select_related(
            "project__team", "requested_by", "applied_by", "upload", "move_project"
        )
        .filter(pk=import_id)
        .first()
    )
    if made is None or not can(me, Action.PROJECT_IMPORT, made.project):
        raise Problem(404, "No such import, or it isn't yours to see.")
    return made


def _member_page[M: Model](
    made: BundleImport, members: QuerySet[M], params: ImportMemberParams
) -> dict[str, Any]:
    result = page(members, params)
    # The page is materialized in one query. Fence it with the import read before it and a
    # fresh check afterward, so a replan or a discard cannot mix plans during pagination.
    # Applying the plan doesn't replace it: each row keeps its place, and only gains what
    # the apply made (a new HRID, a placeholder), so the plan's pages read on across it.
    if params.planned_at is not None and (
        made.planned_at != params.planned_at
        or made.state == ImportState.DISCARDED
        or not BundleImport.objects.filter(pk=made.pk, planned_at=params.planned_at)
        .exclude(state=ImportState.DISCARDED)
        .exists()
    ):
        raise Problem(409, "The plan changed. Review the current plan.", code="stale_plan")
    return result


def _imported(made: BundleImport) -> BundleImport:
    return BundleImport.objects.select_related(
        "requested_by", "applied_by", "upload", "move_project"
    ).get(pk=made.pk)


@router.post(
    "/projects/{project_id}/imports",
    response={201: ImportStartedOut},
    summary="Start importing a bundle",
)
def start_bundle_import(request: HttpRequest, project_id: UUID, payload: ImportIn) -> Status[Any]:
    """Answers with the parts of the archive to send, as an upload does. Once they're in,
    complete it: Iki checks the bundle and plans the import, changing nothing (ADR 0096).
    Needs an Org Admin who is also the project's Admin, and a token's admin scope."""
    me = caller(request)
    target = project(me, project_id, Action.PROJECT_IMPORT)
    _storage()
    try:
        made = imports.start(
            me, target, name=payload.name, size=payload.size, sha256=payload.sha256
        )
    except Refused as error:
        raise _invalid(error) from None
    return Status(201, _imported(made))


@router.post(
    "/imports/{import_id}/parts", response=list[PartOut], summary="Sign an import's parts again"
)
def sign_import_parts(
    request: HttpRequest, import_id: UUID, payload: PartsIn
) -> list[dict[str, Any]]:
    """New URLs, when the earlier ones expired before every part was sent."""
    made = _import(request, import_id)
    _storage()
    return files.parts(made.upload, payload.numbers)


@router.post(
    "/imports/{import_id}/complete",
    response={202: ImportOut, 200: ImportOut},
    summary="Finish uploading an import",
)
def complete_import(request: HttpRequest, import_id: UUID) -> Status[BundleImport]:
    """Once every part has arrived. Iki checks the bytes, then the bundle, and plans it
    (202). Finishing it again changes nothing."""
    made = _import(request, import_id)
    _storage()
    files.complete(made.upload)
    made = _imported(made)
    return Status(200 if made.state != ImportState.UPLOADING else 202, made)


@router.get(
    "/projects/{project_id}/imports", response=Page[ImportOut], summary="The project's imports"
)
def list_bundle_imports(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Newest first."""
    me = caller(request)
    target = project(me, project_id, Action.PROJECT_IMPORT)
    found = (
        BundleImport.objects.filter(project=target)
        .select_related("requested_by", "applied_by", "upload", "move_project")
        .prefetch_related(
            Prefetch(
                "upload__scan_decisions",
                queryset=scan_state.current_decisions().select_related("release"),
                to_attr="_current_scan",
            )
        )
    )
    return page(found, params, newest_first=True)


@router.get("/imports/{import_id}", response=ImportOut, summary="An import, and its plan")
def get_bundle_import(request: HttpRequest, import_id: UUID) -> BundleImport:
    return _import(request, import_id)


@router.get(
    "/imports/{import_id}/entities",
    response=Page[ImportEntityOut],
    summary="What importing does to each entity",
)
def import_entities(
    request: HttpRequest, import_id: UUID, params: Query[ImportEntityParams]
) -> dict[str, Any]:
    """In the bundle's order; ``action`` narrows them to new ones, conflicts, and so on."""
    made = _import(request, import_id)
    found = ImportEntity.objects.filter(bundle_import=made)
    if params.action:
        found = found.filter(action=params.action)
    return _member_page(made, found, params)


@router.get(
    "/imports/{import_id}/people",
    response=Page[ImportPersonOut],
    summary="Who the bundle's people are here",
)
def import_people(
    request: HttpRequest, import_id: UUID, params: Query[ImportMemberParams]
) -> dict[str, Any]:
    """Each matched to someone here by what their identity provider vouched for, or by the
    reviewed email mapping, or else a placeholder who can't sign in (ADR 0382)."""
    made = _import(request, import_id)
    return _member_page(
        made,
        ImportPerson.objects.filter(bundle_import=made).select_related("user", "suggested"),
        params,
    )


@router.put(
    "/imports/{import_id}/people-mapping",
    response={202: ImportOut},
    summary="Say who an import's people are here",
)
def set_people_mapping(
    request: HttpRequest, import_id: UUID, payload: PeopleMappingIn
) -> Status[BundleImport]:
    """Gives a planned import a reviewed email mapping (ADR 0382), replacing any it had, and
    plans it again (202): the new plan has a new ``planned_at``. Each line maps one of the
    bundle's people to an account here, or names the address that takes over their
    placeholder; the plan says what each line does, and what keeps it from being applied."""
    made = _import(request, import_id)
    try:
        people.set_mapping(caller(request), made, payload.csv, name=payload.name)
    except Refused as error:
        if error.field:
            raise _invalid(error) from None
        raise Problem(409, str(error), code="refused") from None
    return Status(202, _imported(made))


@router.delete(
    "/imports/{import_id}/people-mapping",
    response={202: ImportOut},
    summary="Take away an import's email mapping",
)
def remove_people_mapping(request: HttpRequest, import_id: UUID) -> Status[BundleImport]:
    """Plans it again without one (202)."""
    made = _import(request, import_id)
    try:
        people.set_mapping(caller(request), made, None)
    except Refused as error:
        raise Problem(409, str(error), code="refused") from None
    return Status(202, _imported(made))


@router.post("/imports/{import_id}/apply", response={202: ImportOut}, summary="Apply an import")
def apply_import(request: HttpRequest, import_id: UUID, payload: ApplyIn) -> Status[BundleImport]:
    """Applies its plan, whole, or nothing of it (202). Iki plans it again first: if what
    it would do changed, nothing is imported, and it's planned again, with the new plan."""
    made = _import(request, import_id)
    _storage()
    try:
        applying.apply(caller(request), made, payload.reason, planned_at=payload.planned_at)
    except applying.StalePlan as error:
        raise Problem(409, str(error), code="stale_plan") from None
    except Refused as error:
        if error.field:
            raise _invalid(error) from None
        raise Problem(409, str(error), code="refused") from None
    return Status(202, _imported(made))


@router.delete("/imports/{import_id}", response={204: None}, summary="Discard an import")
def discard_bundle_import(request: HttpRequest, import_id: UUID) -> Status[None]:
    """Before it's applied: its archive and plan are deleted, and the record stays."""
    made = _import(request, import_id)
    try:
        imports.discard(caller(request), made)
    except Refused as error:
        raise Problem(409, str(error), code="refused") from None
    return Status(204, None)
