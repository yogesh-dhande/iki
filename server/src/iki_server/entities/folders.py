"""Project organization. Only folders, placements and audit events change here."""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, TypedDict
from uuid import UUID

from django.db import transaction
from django.db.models import Exists, OuterRef, QuerySet
from django.http import Http404

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.core.postgresql import cursors
from iki_server.entities import access
from iki_server.entities.models import Entity, Folder, FolderPlacement, ProjectLink
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.permissions import Action
from iki_server.org.services import Refused

MAX_BATCH = 100

DeleteMode = Literal["empty", "move_up", "remove_tree"]
OrganizationAction = Literal[
    "folder.record_added",
    "folder.record_removed",
    "folder.record_moved",
    "folder.path_changed",
]
ORGANIZATION_ACTIONS: tuple[OrganizationAction, ...] = (
    "folder.record_added",
    "folder.record_removed",
    "folder.record_moved",
    "folder.path_changed",
)


class Crumb(TypedDict):
    id: str
    name: str


@dataclass(frozen=True)
class FolderMove:
    id: UUID
    position: int | None = None


def lock_project(project: Project) -> Project:
    """Serialize tree and placement changes, including unlink, against project archival.

    The no-key lock leaves inserts that reference the project free to run. All lookups
    used to validate topology or edit a placement follow this lock.
    """
    return Project.objects.select_for_update(no_key=True).get(pk=project.pk)


def lock_for_edit(user: User, project: Project) -> Project:
    found = lock_project(project)
    permissions.require(user, Action.PROJECT_EDIT, found)
    return found


def get(project: Project, folder_id: UUID | None) -> Folder | None:
    if folder_id is None:
        return None
    folder = Folder.objects.filter(project=project, pk=folder_id).first()
    if folder is None:
        raise Http404("No such folder in this project.")
    return folder


def paths(ids: Iterable[UUID]) -> dict[UUID, list[Crumb]]:
    """Read each folder's ancestors once, returning paths from the root down."""
    leaves = set(ids)
    if not leaves:
        return {}
    # Read in one snapshot. Two separate ancestor reads can straddle a move and
    # combine parent links that never coexisted.
    ancestors = Folder.objects.raw(
        """
        WITH RECURSIVE ancestors AS (
            SELECT * FROM iki_folder WHERE id = ANY(%s)
            UNION
            SELECT f.* FROM iki_folder f
            JOIN ancestors a ON f.id = a.parent_id AND f.project_id = a.project_id
        )
        SELECT * FROM ancestors
        """,
        [list(leaves)],
    )
    tree = {folder.pk: folder for folder in ancestors}
    result: dict[UUID, list[Crumb]] = {}
    for leaf in leaves:
        crumbs: list[Crumb] = []
        current = tree.get(leaf)
        seen = set()
        while current is not None and current.pk not in seen:
            seen.add(current.pk)
            crumbs.append({"id": str(current.pk), "name": current.name})
            parent_id = current.parent_id
            current = tree.get(parent_id) if parent_id else None
        result[leaf] = crumbs[::-1]
    return result


def holding(project: Project, entity_ids: Collection[UUID]) -> set[UUID]:
    """The project's folders that hold any of the records, with their ancestors: the folders
    a bundle of them carries (ADR 0378)."""
    held = set(
        FolderPlacement.objects.filter(
            folder__project=project, membership__entity_id__in=list(entity_ids)
        ).values_list("folder_id", flat=True)
    )
    return {UUID(crumb["id"]) for path in paths(held).values() for crumb in path}


def records(user: User, project: Project, folder: Folder | None) -> QuerySet[Entity]:
    """The visible records here, with no placements in this project at its root."""
    membership = ProjectLink.objects.filter(project=project, entity=OuterRef("pk"))
    if folder is None:
        membership = membership.filter(
            ~Exists(FolderPlacement.objects.filter(membership_id=OuterRef("pk")))
        )
    else:
        membership = membership.filter(folder_placements__folder=folder)
    return access.visible(user).filter(Exists(membership))


def placements(user: User, record: Entity) -> QuerySet[FolderPlacement]:
    return FolderPlacement.objects.filter(
        membership__entity=record, project__in=access.readable_projects(user).values("pk")
    ).select_related("folder", "project")


def events(user: User, record: Entity) -> QuerySet[AuditEvent]:
    """Hide paths and actors in projects whose folders the caller cannot read."""
    return AuditEvent.objects.filter(
        target_type="entity",
        target_id=str(record.pk),
        action__in=ORGANIZATION_ACTIONS,
        project__in=access.readable_projects(user).values("pk"),
    ).select_related("actor", "project")


@transaction.atomic
def create(
    user: User, project: Project, name: str, parent_id: UUID | None, position: int
) -> Folder:
    project = lock_for_edit(user, project)
    folder = Folder.objects.create(
        project=project, name=name, parent=get(project, parent_id), position=position
    )
    audit.record(
        "folder.created",
        actor=user,
        target=folder,
        project=project,
        data={"after": paths([folder.pk])[folder.pk], "position": position},
    )
    return folder


@transaction.atomic
def rename(user: User, project: Project, folder_id: UUID, name: str) -> Folder:
    project = lock_for_edit(user, project)
    folder = Folder.objects.get(project=project, pk=folder_id)
    if folder.name != name:
        before = paths([folder.pk])[folder.pk]
        folder.name = name
        folder.save(update_fields=["name"])
        after = paths([folder.pk])[folder.pk]
        audit.record(
            "folder.renamed",
            actor=user,
            target=folder,
            project=project,
            data={"before": before, "after": after},
        )
        _path_changed(user, folder, before, after)
    return folder


@transaction.atomic
def move_folders(
    user: User, project: Project, moves: Sequence[FolderMove], parent_id: UUID | None
) -> list[Folder]:
    project = lock_for_edit(user, project)
    parent = get(project, parent_id)
    chosen = Folder.objects.filter(project=project).in_bulk(move.id for move in moves)
    if len(chosen) != len(moves):
        raise Http404("A folder does not exist in this project.")
    if parent is not None:
        destination = {crumb["id"] for crumb in paths([parent.pk])[parent.pk]}
        if any(str(folder_id) in destination for folder_id in chosen):
            raise Refused("A folder cannot be moved inside itself or one of its descendants.")
    _move_folders(user, chosen, moves, parent)
    return [chosen[move.id] for move in moves]


def _move_folders(
    user: User, chosen: Mapping[UUID, Folder], moves: Sequence[FolderMove], parent: Folder | None
) -> None:
    before = paths(chosen)
    old_positions = {folder.pk: folder.position for folder in chosen.values()}
    changed = []
    for move in moves:
        folder = chosen[move.id]
        position = folder.position if move.position is None else move.position
        if folder.parent_id != (parent.pk if parent else None) or folder.position != position:
            folder.parent = parent
            folder.position = position
            changed.append(folder)
    Folder.objects.bulk_update(changed, ["parent", "position"])
    after = paths(folder.pk for folder in changed)
    for folder in changed:
        old_path, new_path = before[folder.pk], after[folder.pk]
        audit.record(
            "folder.moved",
            actor=user,
            target=folder,
            project=folder.project,
            data={
                "before": old_path,
                "after": new_path,
                "previous_position": old_positions[folder.pk],
                "position": folder.position,
            },
        )
        if old_path != new_path:
            _path_changed(user, folder, old_path, new_path)


def _tree(folder: Folder) -> dict[UUID, Folder]:
    descendants = Folder.objects.raw(
        """
        WITH RECURSIVE descendants AS (
            SELECT * FROM iki_folder WHERE id = %s
            UNION
            SELECT f.* FROM iki_folder f
            JOIN descendants d ON f.parent_id = d.id AND f.project_id = d.project_id
        )
        SELECT * FROM descendants
        """,
        [folder.pk],
    )
    return {row.pk: row for row in descendants}


def _path_changed(user: User, folder: Folder, before: list[Crumb], after: list[Crumb]) -> None:
    records = Entity.objects.filter(
        Exists(
            FolderPlacement.objects.filter(
                membership__entity_id=OuterRef("pk"), folder_id__in=_tree(folder)
            )
        )
    )
    with cursors.rows(records) as scan:
        for record in scan:
            audit.record(
                "folder.path_changed",
                actor=user,
                target=record,
                project=folder.project,
                data={"before": before, "after": after},
            )


@transaction.atomic
def change_placements(
    user: User,
    project: Project,
    record_ids: Sequence[UUID],
    from_id: UUID | None,
    to_id: UUID | None,
    *,
    only: bool = False,
) -> list[UUID]:
    project = lock_for_edit(user, project)
    if from_id == to_id:
        raise Refused("Choose different source and destination folders.")
    if only and (from_id is not None or to_id is None):
        raise Refused("Filing a record in one folder only takes a destination, not a source.")
    source, destination = get(project, from_id), get(project, to_id)
    visible = access.visible(user).filter(pk__in=record_ids)
    memberships = ProjectLink.objects.filter(project=project, entity__in=visible).select_related(
        "entity", "project"
    )
    by_record = {membership.entity_id: membership for membership in memberships}
    if len(by_record) != len(record_ids):
        raise Http404("A record does not belong to this project or cannot be read.")
    chosen = [by_record[pk] for pk in record_ids]
    if only and destination is not None:
        return _file_only_in(user, chosen, destination)
    return _change_placements(user, chosen, source, destination)


def _file_only_in(
    user: User, memberships: Sequence[ProjectLink], destination: Folder
) -> list[UUID]:
    """File each record in the destination alone: a move from each other folder it was in,
    or an addition if it was in none. A record filed there only already is unchanged."""
    held: dict[UUID, list[UUID]] = {m.pk: [] for m in memberships}
    for membership_id, folder_id in (
        FolderPlacement.objects.filter(membership__in=memberships)
        .order_by("folder_id")
        .values_list("membership_id", "folder_id")
    ):
        held[membership_id].append(folder_id)
    places = paths({destination.pk, *(f for found in held.values() for f in found)})
    FolderPlacement.objects.bulk_create(
        FolderPlacement(project_id=m.project_id, folder=destination, membership=m)
        for m in memberships
        if destination.pk not in held[m.pk]
    )
    FolderPlacement.objects.filter(membership__in=memberships).exclude(folder=destination).delete()
    changed = []
    for m in memberships:
        others = [f for f in held[m.pk] if f != destination.pk]
        if not others and destination.pk in held[m.pk]:
            continue
        changed.append(m.entity_id)
        if not others:
            _placement_event(user, m, "folder.record_added", [], places[destination.pk])
        for folder_id in others:
            # Moved from each folder it leaves; already there, it only leaves the others.
            action: OrganizationAction = (
                "folder.record_removed" if destination.pk in held[m.pk] else "folder.record_moved"
            )
            after = [] if action == "folder.record_removed" else places[destination.pk]
            _placement_event(user, m, action, places[folder_id], after)
    return changed


def _placement_event(
    user: User,
    membership: ProjectLink,
    action: OrganizationAction,
    before: list[Crumb],
    after: list[Crumb],
) -> None:
    audit.record(
        action,
        actor=user,
        target=membership.entity,
        project=membership.project,
        data={"before": before, "after": after},
    )


def _change_placements(
    user: User,
    memberships: Sequence[ProjectLink],
    source: Folder | None,
    destination: Folder | None,
) -> list[UUID]:
    found = FolderPlacement.objects.filter(membership__in=memberships)
    from_folder = found.filter(folder=source) if source else found.none()
    held = set(from_folder.values_list("membership_id", flat=True))
    already = (
        set(found.filter(folder=destination).values_list("membership_id", flat=True))
        if destination
        else set()
    )
    if source and destination and not held.union(already).issuperset(m.pk for m in memberships):
        raise Refused("A record is missing from the source folder.")
    if destination is not None:
        FolderPlacement.objects.bulk_create(
            FolderPlacement(project_id=m.project_id, folder=destination, membership=m)
            for m in memberships
            if m.pk not in already and (source is None or m.pk in held)
        )
    from_folder.delete()
    changed = [m for m in memberships if m.pk in held or (source is None and m.pk not in already)]
    _placement_events(user, changed, source, destination)
    return [m.entity_id for m in changed]


def _placement_events(
    user: User,
    memberships: Iterable[ProjectLink],
    source: Folder | None,
    destination: Folder | None,
) -> None:
    places = paths(folder.pk for folder in (source, destination) if folder is not None)
    action: OrganizationAction
    if source is None:
        action = "folder.record_added"
    elif destination is None:
        action = "folder.record_removed"
    else:
        action = "folder.record_moved"
    data = {
        "before": places[source.pk] if source else [],
        "after": places[destination.pk] if destination else [],
    }
    for membership in memberships:
        audit.record(
            action, actor=user, target=membership.entity, project=membership.project, data=data
        )


def _members(folder: Folder) -> QuerySet[ProjectLink]:
    return ProjectLink.objects.filter(folder_placements__folder=folder).select_related(
        "entity", "project"
    )


@transaction.atomic
def delete(user: User, project: Project, folder_id: UUID, mode: DeleteMode) -> None:
    project = lock_for_edit(user, project)
    folder = Folder.objects.get(project=project, pk=folder_id)
    if mode == "empty" and (folder.children.exists() or folder.placements.exists()):
        raise Refused("Choose what to do with the contents of this folder before deleting it.")
    if mode == "move_up":
        parent = folder.parent
        children = {child.pk: child for child in folder.children.all()}
        _move_folders(user, children, [FolderMove(pk) for pk in children], parent)
        _change_placements(user, list(_members(folder)), folder, parent)
    nodes = _tree(folder) if mode == "remove_tree" else {folder.pk: folder}
    before = paths(nodes)
    for node in nodes.values():
        if mode == "remove_tree":
            with cursors.rows(_members(node)) as scan:
                _placement_events(user, scan, node, None)
        audit.record(
            "folder.deleted",
            actor=user,
            target=node,
            project=project,
            data={"before": before[node.pk], "mode": mode},
        )
    Folder.objects.filter(pk__in=nodes).delete()


def remove_for_unlink(user: User, membership: ProjectLink) -> None:
    """Audit the folder links that removing a record from a project will cascade."""
    held = Folder.objects.filter(placements__membership=membership)
    with cursors.rows(held) as scan:
        for folder in scan:
            _placement_events(user, [membership], folder, None)
