"""Project folders, and the records and subfolders they hold."""

import datetime as dt
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from django.db.models import CharField, DateTimeField, Exists, F, OuterRef, QuerySet, Value
from django.db.models.functions import Lower
from django.http import HttpRequest
from ninja import Field, Query, Router, Schema, Status
from pydantic import StringConstraints, model_validator

from iki_server.api.common import caller, project
from iki_server.api.entities import _referenced
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page, page_by, page_union
from iki_server.api.schemas import Page, ProjectRef
from iki_server.entities import folders, registry, resolve, services
from iki_server.entities.models import Folder, FolderPlacement
from iki_server.entities.values import shape, to_json
from iki_server.org.permissions import Action

router = Router(tags=["folders"])

FolderName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00\r\n]+$"
    ),
]
FolderSort = Literal["position", "name", "-created_at", "-updated_at"]
FolderItemKind = Literal["folder", "entity"]
FolderPosition = Annotated[int, Field(ge=0, le=2_147_483_647)]


class FolderCrumb(Schema):
    id: UUID
    name: str


class FolderOut(FolderCrumb):
    parent_id: UUID | None
    position: int


class FolderItem(FolderOut):
    kind: Literal["folder"]
    has_subfolders: bool = Field(description="Whether it holds folders of its own.")


class FolderFound(FolderOut):
    path: list[FolderCrumb] = Field(description="Its path from the project root, itself last.")


class FolderEntity(Schema):
    kind: Literal["entity"]
    id: UUID
    hrid: str
    title: str
    type: str
    archived: bool
    locked: bool = Field(description="Whether a state locks its values.")
    updated_at: dt.datetime


class FolderContents(Page[FolderItem | FolderEntity]):
    breadcrumb: list[FolderCrumb] = Field(description="This folder's path from the project root.")


class FolderMembership(Schema):
    project: ProjectRef
    breadcrumb: list[FolderCrumb]


class FolderContentsParams(PageParams):
    folder: UUID | None = Field(None, description="Omit for the project's top level.")
    kind: FolderItemKind | None = Field(None, description="Only folders or only records.")
    type: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Only records of these types and their subtypes. Repeat for several.",
    )
    exact_type: bool = Field(False, description="Match the named types without their subtypes.")
    sort: FolderSort = Field(
        "position",
        description=(
            "Folders come first. position: folders by position then name, records by HRID. "
            "name: folders by name and records by HRID. -created_at: each group newest first. "
            "-updated_at: folders by name, records last changed first."
        ),
    )


class FolderSearchParams(PageParams):
    q: str = Field("", max_length=200, description="Only folders whose name contains this.")


class FolderEntityParams(PageParams):
    project: UUID | None = Field(None, description="Disambiguate a record's ID as on its page.")


class FolderIn(RequestBody):
    name: FolderName
    parent: UUID | None = Field(None, description="The parent folder. Omit for the project root.")
    position: FolderPosition = 0


class FolderRenameIn(RequestBody):
    name: FolderName


class FolderMoveItem(RequestBody):
    id: UUID
    position: FolderPosition | None = Field(None, description="Omit to keep its current position.")


class FolderMoveIn(RequestBody):
    folders: list[FolderMoveItem] = Field(min_length=1, max_length=folders.MAX_BATCH)
    parent: UUID | None = Field(
        description="The new parent folder. Null moves to the project root."
    )

    @model_validator(mode="after")
    def unique_folders(self) -> Self:
        if len({folder.id for folder in self.folders}) != len(self.folders):
            raise ValueError("Each folder may appear once.")
        return self


class FolderMoveOut(Schema):
    folders: list[FolderOut]


class PlacementChangeIn(RequestBody):
    entities: list[resolve.RecordRef] = Field(
        min_length=1,
        max_length=folders.MAX_BATCH,
        description="Record IDs or HRIDs in this project.",
    )
    from_folder: UUID | None = Field(description="The source folder. Null adds a placement.")
    to_folder: UUID | None = Field(description="The destination folder. Null removes a placement.")
    only: bool = Field(
        False,
        description=(
            "With to_folder and no from_folder: also take each record out of every other "
            "folder in this project, so it is filed in to_folder only."
        ),
    )

    @model_validator(mode="after")
    def valid_placement_change(self) -> Self:
        if self.from_folder == self.to_folder:
            raise ValueError("Choose different source and destination folders.")
        if self.only and (self.from_folder is not None or self.to_folder is None):
            raise ValueError(
                "Filing a record in one folder only takes a destination, not a source."
            )
        if len(set(self.entities)) != len(self.entities):
            raise ValueError("Each record may appear once.")
        return self


class PlacementChangeOut(Schema):
    entities: list[UUID] = Field(description="The IDs of records whose placements changed.")


#: Folders sort by their names as words; records by HRID, in its byte order (ADR 0103). Each
#: has its own column, since one column of both would be in one order.
_SORTS: dict[FolderSort, tuple[str, ...]] = {
    "position": ("item_kind", "item_position", "item_label", "item_hrid", "item_id"),
    "name": ("item_kind", "item_label", "item_hrid", "item_id"),
    "-created_at": ("item_kind", "-item_id"),
    "-updated_at": ("item_kind", "-item_updated", "item_label", "item_hrid", "item_id"),
}
#: Folders carry no change time: one value for all keeps them in name order when sorted so.
_NEVER = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


@router.get(
    "/projects/{project_id}/folder-contents",
    response=FolderContents,
    summary="List a folder's contents or the project's top level",
)
def list_folder_contents(
    request: HttpRequest, project_id: UUID, params: Query[FolderContentsParams]
) -> dict[str, Any]:
    """The top level contains top-level folders and records with no placement in this project.
    Filtering by record type keeps the folders visible for navigation unless kind=record.
    """
    user = caller(request)
    found = project(user, project_id, Action.PROJECT_READ)
    folder = folders.get(found, params.folder)
    children = Folder.objects.filter(project=found, parent=folder)
    records = folders.records(user, found, folder)
    if params.type:
        names = (
            set(params.type)
            if params.exact_type
            else set().union(*(registry.subtypes(name) for name in params.type))
        )
        records = records.filter(type__in=names)
    queries: list[QuerySet[Any]] = []
    if params.kind != "entity":
        queries.append(
            children.annotate(
                item_kind=Value(0),
                item_position=F("position"),
                item_label=Lower("name"),
                item_hrid=Value("", output_field=CharField()),
                item_updated=Value(_NEVER, output_field=DateTimeField()),
                item_id=F("pk"),
            )
        )
    if params.kind != "folder":
        queries.append(
            records.annotate(
                item_kind=Value(1),
                item_position=Value(0),
                item_label=Value("", output_field=CharField()),
                item_hrid=F("hrid"),
                item_updated=F("updated_at"),
                item_id=F("pk"),
            )
        )
    result = page_union(queries, params, by=_SORTS[params.sort])
    rows = result["items"]
    subfolders = children.annotate(
        has_subfolders=Exists(Folder.objects.filter(parent=OuterRef("pk")))
    ).in_bulk(row["item_id"] for row in rows if row["item_kind"] == 0)
    entities = records.in_bulk(row["item_id"] for row in rows if row["item_kind"] == 1)
    values = services.current_values_of(list(entities.values()))
    refs, _ = _referenced(user, list(entities.values()), values)
    items = []
    for row in rows:
        pk = row["item_id"]
        if row["item_kind"] == 0 and pk in subfolders:
            sub = subfolders[pk]
            items.append(
                {
                    "kind": "folder",
                    **FolderOut.from_orm(sub).model_dump(),
                    "has_subfolders": sub.has_subfolders,
                }
            )
        if row["item_kind"] == 1 and pk in entities:
            record = entities[pk]
            fields = shape(record.type).fields()
            shown = {
                name: to_json(fields[name], value, readable_refs=refs)
                for name, value in values[pk].items()
            }
            items.append(
                {
                    "kind": "entity",
                    "id": record.pk,
                    "type": record.type,
                    "hrid": record.hrid,
                    "title": resolve.title(record, shown),
                    "archived": record.archived_at is not None,
                    "locked": record.locked,
                    "updated_at": record.updated_at,
                }
            )
    breadcrumb = folders.paths([folder.pk])[folder.pk] if folder else []
    return {**result, "items": items, "breadcrumb": breadcrumb}


@router.get(
    "/projects/{project_id}/folders",
    response=Page[FolderFound],
    summary="Find a project's folders by name",
)
def search_folders(
    request: HttpRequest, project_id: UUID, params: Query[FolderSearchParams]
) -> dict[str, Any]:
    """Every folder in the project, or those whose name contains ``q``, by name, each with
    its path: what a folder picker searches."""
    user = caller(request)
    found = project(user, project_id, Action.PROJECT_READ)
    matches = Folder.objects.filter(project=found).annotate(label=Lower("name"))
    if text := params.q.strip():
        matches = matches.filter(name__icontains=text)
    result = page_by(matches, params, by=("label", "id"))
    crumbs = folders.paths(folder.pk for folder in result["items"])
    return {
        **result,
        "items": [
            {**FolderOut.from_orm(folder).model_dump(), "path": crumbs[folder.pk]}
            for folder in result["items"]
        ],
    }


@router.post("/projects/{project_id}/folders", response={201: FolderOut}, summary="Create a folder")
def create_folder(request: HttpRequest, project_id: UUID, payload: FolderIn) -> Status[Folder]:
    user = caller(request)
    found = project(user, project_id, Action.PROJECT_EDIT)
    return Status(201, folders.create(user, found, payload.name, payload.parent, payload.position))


@router.patch(
    "/projects/{project_id}/folders/{folder_id}", response=FolderOut, summary="Rename a folder"
)
def rename_folder(
    request: HttpRequest, project_id: UUID, folder_id: UUID, payload: FolderRenameIn
) -> Folder:
    user = caller(request)
    found = project(user, project_id, Action.PROJECT_EDIT)
    return folders.rename(user, found, folder_id, payload.name)


@router.post(
    "/projects/{project_id}/folder-moves", response=FolderMoveOut, summary="Move or reorder folders"
)
def move_folders(
    request: HttpRequest, project_id: UUID, payload: FolderMoveIn
) -> dict[str, list[Folder]]:
    """Move one or more folders to a common parent in one transaction."""
    user = caller(request)
    found = project(user, project_id, Action.PROJECT_EDIT)
    moves = [folders.FolderMove(folder.id, folder.position) for folder in payload.folders]
    return {"folders": folders.move_folders(user, found, moves, payload.parent)}


@router.post(
    "/projects/{project_id}/folder-placements",
    response=PlacementChangeOut,
    summary="Add, remove or move records between folders",
)
def change_folder_placements(
    request: HttpRequest, project_id: UUID, payload: PlacementChangeIn
) -> dict[str, list[UUID]]:
    """Apply the same placement change to one or more records in one transaction. Each move
    changes the specified source and destination only. Other placements stay as they are.
    A move to a folder that already holds the record removes just the source placement.
    With only, each record leaves every other folder here and is filed in the destination:
    a move from wherever it is, recorded as a move from each folder it leaves.
    """
    user = caller(request)
    found = project(user, project_id, Action.PROJECT_EDIT)
    ids = resolve.record_ids(user, payload.entities, project_id)
    changed = folders.change_placements(
        user,
        found,
        [ids[r] for r in payload.entities],
        payload.from_folder,
        payload.to_folder,
        only=payload.only,
    )
    return {"entities": changed}


@router.delete(
    "/projects/{project_id}/folders/{folder_id}",
    response={204: None},
    summary="Delete a project folder",
)
def delete_folder(
    request: HttpRequest,
    project_id: UUID,
    folder_id: UUID,
    mode: folders.DeleteMode = "empty",
) -> Status[None]:
    """empty refuses nonempty folders. move_up keeps children and files directly held records
    in the parent, or removes those placements at the project root. remove_tree deletes the
    subtree and its placements. Every mode keeps the records.
    """
    user = caller(request)
    found = project(user, project_id, Action.PROJECT_EDIT)
    folders.delete(user, found, folder_id, mode)
    return Status(204, None)


@router.get(
    "/entities/{ref}/folders",
    response=Page[FolderMembership],
    summary="List the record's folder breadcrumbs",
)
def list_entity_folders(
    request: HttpRequest, ref: str, params: Query[FolderEntityParams]
) -> dict[str, Any]:
    """One path for each placement in the caller's readable projects. The project query
    parameter resolves a record with an ambiguous HRID, and all its readable paths are returned.
    """
    user = caller(request)
    record = resolve.find(user, ref, params.project)
    found = page(folders.placements(user, record), params)
    return {**found, "items": placement_paths(found["items"])}


def placement_paths(placements: list[FolderPlacement]) -> list[dict[str, Any]]:
    """The readable placements whose folders still exist, in placement order."""
    breadcrumbs = folders.paths(placement.folder_id for placement in placements)
    return [
        {"project": placement.project, "breadcrumb": breadcrumbs[placement.folder_id]}
        for placement in placements
        if breadcrumbs[placement.folder_id]
    ]
