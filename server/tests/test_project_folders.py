"""Folder references organize records independently of revisioned content and access."""

import csv
import datetime as dt
import io
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from api_client import Api, problem
from django.db import IntegrityError, connection, connections, transaction
from django.http import StreamingHttpResponse
from org_world import World
from test_notebook_entries import checkpoint, draft_path, fixture_file, make, response, world
from test_signatures import signed
from test_states import reviewed
from test_views import protein, view

from iki_server.accounts.models import User
from iki_server.api import pagination
from iki_server.audit.models import AuditEvent
from iki_server.entities import folders
from iki_server.entities.models import Entity, Folder, FolderPlacement, ProjectLink, Revision
from iki_server.files.models import Blob, File, FileUse
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.signatures import services as signing
from iki_server.signatures.models import Signature

pytestmark = pytest.mark.django_db
__all__ = ["world"]


def prefix(project: Project) -> str:
    return f"/projects/{project.pk}"


def create(
    api: Api, project: Project, name: str, *, parent: str | None = None, position: int = 0
) -> str:
    return str(
        response(
            api.post(
                prefix(project) + "/folders", {"name": name, "parent": parent, "position": position}
            ),
            201,
        )["id"]
    )


def place(
    api: Api, project: Project, records: list[str], source: str | None, destination: str | None
) -> list[str]:
    return list(
        response(
            api.post(
                prefix(project) + "/folder-placements",
                {"entities": records, "from_folder": source, "to_folder": destination},
            )
        )["entities"]
    )


def contents(api: Api, project: Project, folder: str | None = None, **query: Any) -> list[str]:
    if folder is not None:
        query["folder"] = folder
    return [item["id"] for item in api.every(prefix(project) + "/folder-contents", **query)]


def membership_paths(api: Api, record: str) -> dict[str, list[str]]:
    return {
        row["breadcrumb"][-1]["id"]: [crumb["name"] for crumb in row["breadcrumb"]]
        for row in api.every(f"/entities/{record}/folders")
    }


@pytest.mark.parametrize("sort", ["position", "name", "-updated_at"])
def test_folders_keep_their_name_order_beside_records_in_hrid_order(
    world: World, sort: str
) -> None:
    """Folder names sort as words, record HRIDs by bytes (ADR 0103): each by its own column,
    so a page of both orders the folders as a page of folders alone does, a page at a time
    too, and a cursor from before HRIDs sorted by bytes starts the list again."""
    editor, viewer = Api(world.browser("editor")), Api(world.browser("viewer"))
    project = world.project
    for name in ("a-c", "ab", "a b", "Äb", "ac"):
        create(editor, project, name)
    made = [protein(editor, world, name=f"P{n}", sequence=f"MKV{n}") for n in "ACD"]
    route = prefix(project) + "/folder-contents"
    folders_alone = contents(viewer, project, kind="folder", sort=sort)
    hrid_order = [r["id"] for r in sorted(made, key=lambda r: str(r["hrid"]))]
    # Sorted by when they changed, the records come newest first.
    if sort == "-updated_at":
        hrid_order.reverse()
    assert contents(viewer, project, kind="entity", sort=sort) == hrid_order
    assert contents(viewer, project, sort=sort) == [*folders_alone, *hrid_order]
    paged, cursor = [], None
    while True:
        query: dict[str, Any] = {"cursor": cursor} if cursor else {}
        page = response(viewer.get(route, limit=1, sort=sort, **query))
        paged += [item["id"] for item in page["items"]]
        if not (cursor := page["next_cursor"]):
            break
    assert paged == [*folders_alone, *hrid_order]
    # As the list sorted before: folders and records by one label each.
    old = {
        "position": ("item_kind", "item_position", "item_label", "item_id"),
        "name": ("item_kind", "item_label", "item_id"),
        "-updated_at": ("item_kind", "-item_updated", "item_label", "item_id"),
    }[sort]
    stale = pagination._sign_values(old, [1, *(["prt-000001"] * (len(old) - 2)), made[0]["id"]])
    refused = problem(viewer.get(route, sort=sort, cursor=stale), 422, "validation_failed")
    assert refused["errors"] == [
        {"parameter": "cursor", "detail": "Not a cursor from this list, sorted so."}
    ]


def test_contents_sort_page_and_filter_without_creating_entity_rows(world: World) -> None:
    editor, viewer = Api(world.browser("editor")), Api(world.browser("viewer"))
    project = world.project
    before = Entity.objects.count()
    b = create(editor, project, " beta ", position=1)
    a = create(editor, project, "Alpha", position=2)
    sub = create(editor, project, "Nested", parent=b)
    assert Entity.objects.count() == before
    note = make(world, title="Notes")
    sequence = protein(editor, world)
    ref = note["id"]
    route = prefix(project) + "/folder-contents"
    assert contents(viewer, project) == [b, a, ref, sequence["id"]]
    assert contents(viewer, project, kind="folder", sort="name") == [a, b]
    assert contents(viewer, project, kind="folder", sort="-created_at") == [a, b]
    assert contents(viewer, project, type="iki/core.Sequence") == [b, a, sequence["id"]]
    assert contents(viewer, project, kind="entity", type="iki/core.Sequence", exact_type=True) == []
    assert contents(viewer, project, type="iki/core.SomeRemovedType") == [b, a]
    cursor: str | None = None
    paged = []
    for _ in range(4):
        query: dict[str, Any] = {"cursor": cursor} if cursor else {}
        page = response(viewer.get(route, limit=1, **query))
        paged.append(page["items"][0]["id"])
        cursor = page["next_cursor"]
    assert paged == [b, a, ref, sequence["id"]] and cursor is None
    page = response(viewer.get(route, folder=b))
    assert page["items"] == [
        {
            "kind": "folder",
            "id": sub,
            "name": "Nested",
            "parent_id": b,
            "position": 0,
            "has_subfolders": False,
        }
    ]
    assert [
        (row["id"], row["has_subfolders"])
        for row in viewer.every(route, kind="folder", sort="name")
    ] == [(a, False), (b, True)]
    assert page["breadcrumb"] == [{"id": b, "name": "beta"}]
    assert b not in {row["id"] for row in viewer.every("/entities", project=str(project.pk))}
    problem(editor.post(prefix(project) + "/folders", {"name": " \n "}), 422, "validation_failed")


def test_records_say_when_they_changed_and_sort_last_changed_first(world: World) -> None:
    editor = Api(world.browser("editor"))
    project = world.project
    folder = create(editor, project, "Plasmid maps")
    older = make(world, title="Gibson assembly of pUC19-GFP")
    newer = protein(editor, world)
    Entity.objects.filter(pk=older["id"]).update(updated_at=dt.datetime(2026, 11, 2, tzinfo=dt.UTC))
    Entity.objects.filter(pk=newer["id"]).update(updated_at=dt.datetime(2026, 11, 3, tzinfo=dt.UTC))
    assert contents(editor, project, sort="-updated_at") == [folder, newer["id"], older["id"]]
    paged, cursor = [], None
    for _ in range(3):
        query: dict[str, Any] = {"cursor": cursor} if cursor else {}
        found = response(
            editor.get(prefix(project) + "/folder-contents", sort="-updated_at", limit=1, **query)
        )
        paged.append(found["items"][0]["id"])
        cursor = found["next_cursor"]
    assert paged == [folder, newer["id"], older["id"]] and cursor is None
    row = response(
        editor.get(prefix(project) + "/folder-contents", kind="entity", sort="-updated_at")
    )["items"][1]
    assert (row["id"], row["locked"], row["updated_at"]) == (
        older["id"],
        False,
        "2026-11-02T00:00:00Z",
    )


def test_filing_in_one_folder_only_moves_each_record_from_wherever_it_was(world: World) -> None:
    editor = Api(world.browser("editor"))
    project = world.project
    elisa, western, final = (create(editor, project, n) for n in ("ELISA", "Western", "Final"))
    twice, there, unfiled, done = (make(world, title=t)["id"] for t in ("A", "B", "C", "D"))
    place(editor, project, [twice], None, elisa)
    place(editor, project, [twice], None, western)
    place(editor, project, [there], None, final)
    place(editor, project, [there], None, elisa)
    place(editor, project, [done], None, final)
    route = prefix(project) + "/folder-placements"
    name = response(editor.get(f"/entities/{twice}"))["hrid"]
    body = {"entities": [name, there, unfiled, done], "from_folder": None, "to_folder": final}
    assert response(editor.post(route, {**body, "only": True}))["entities"] == [
        twice,
        there,
        unfiled,
    ]
    assert contents(editor, project, final) == [twice, there, unfiled, done]
    assert contents(editor, project, elisa) == contents(editor, project, western) == []
    trail = {
        record: [
            (e["action"], [c["name"] for c in e["before"]], [c["name"] for c in e["after"]])
            for e in reversed(editor.every(f"/entities/{record}/organization-events"))
        ][-2:]
        for record in (twice, there, unfiled)
    }
    first, second = sorted([elisa, western])
    names = {elisa: "ELISA", western: "Western"}
    assert trail[twice] == [
        ("folder.entity_moved", [names[first]], ["Final"]),
        ("folder.entity_moved", [names[second]], ["Final"]),
    ]
    assert trail[there][-1] == ("folder.entity_removed", ["ELISA"], [])
    assert trail[unfiled] == [("folder.entity_added", [], ["Final"])]
    problem(
        editor.post(route, {**body, "from_folder": elisa, "only": True}), 422, "validation_failed"
    )
    problem(editor.post(route, {**body, "to_folder": None, "only": True}), 422, "validation_failed")


def test_folders_are_found_by_name_with_their_paths(world: World) -> None:
    editor, viewer = Api(world.browser("editor")), Api(world.browser("viewer"))
    outsider = Api(world.browser("outsider"))
    project = world.project
    cloning = create(editor, project, "Cloning")
    round_two = create(editor, project, "Round 2 minipreps", parent=cloning)
    assays = create(editor, project, "Assays")
    route = prefix(project) + "/folders"
    assert [(row["id"], [c["name"] for c in row["path"]]) for row in viewer.every(route)] == [
        (assays, ["Assays"]),
        (cloning, ["Cloning"]),
        (round_two, ["Cloning", "Round 2 minipreps"]),
    ]
    assert [row["id"] for row in viewer.every(route, q="  MINIPREP ")] == [round_two]
    assert viewer.every(route, q="sequencing") == []
    first = response(viewer.get(route, limit=2))
    rest = response(viewer.get(route, limit=2, cursor=first["next_cursor"]))
    assert [r["id"] for r in first["items"] + rest["items"]] == [assays, cloning, round_two]
    problem(outsider.get(route), 404, "not_found")


def test_a_record_made_in_a_folder_is_filed_there_at_its_first_revision(world: World) -> None:
    editor = Api(world.browser("editor"))
    project = world.project
    cloning = create(editor, project, "Cloning")
    round_two = create(editor, project, "Round 2 minipreps", parent=cloning)
    entry = make(world, title="Gibson assembly of pUC19-GFP")
    filed = response(
        editor.post(
            "/entities",
            {
                "project": str(project.pk),
                "type": "iki/core.NotebookEntry",
                "values": {"title": "Colony PCR of pUC19-GFP clones"},
                "folder": round_two,
            },
        ),
        201,
    )
    assert filed["revision"] == 1 and "folder" not in filed["values"]
    assert contents(editor, project, round_two) == [filed["id"]]
    assert membership_paths(editor, filed["id"]) == {round_two: ["Cloning", "Round 2 minipreps"]}
    assert entry["id"] not in contents(editor, project, round_two)
    assert AuditEvent.objects.filter(action="folder.entity_added", target_id=filed["id"]).exists()

    # A folder of another project: refused, and nothing is made.
    other = Project.objects.create(team=world.team, name="Other")
    ProjectMembership.objects.create(
        project=other, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    elsewhere = create(editor, other, "Elsewhere")
    before = Entity.objects.count()
    problem(
        editor.post(
            "/entities",
            {
                "project": str(project.pk),
                "type": "iki/core.NotebookEntry",
                "values": {"title": "Transformation of DH5a"},
                "folder": elsewhere,
            },
        ),
        404,
        "not_found",
    )
    assert Entity.objects.count() == before


def test_placements_follow_project_membership_and_readability(world: World) -> None:
    editor, viewer = Api(world.browser("editor")), Api(world.browser("viewer"))
    outsider = Api(world.browser("outsider"))
    local = world.project
    other = Project.objects.create(team=world.team, name="Shared")
    for who, role in (("editor", ProjectRole.EDITOR), ("outsider", ProjectRole.VIEWER)):
        ProjectMembership.objects.create(project=other, user=world.users[who], role=role)
    local.allow_sharing = True
    local.save(update_fields=["allow_sharing"])
    visible = make(world, title="Shared note")
    target = protein(editor, world)
    private_view = response(view(editor, world, target["id"]), 201)
    local_folder = create(editor, local, "Local path")
    other_folder = create(editor, other, "Shared path")
    for record in (visible, private_view):
        assert editor.put(f"/entities/{record['id']}/projects/{other.pk}").status_code == 201
        assert place(editor, local, [record["id"]], None, local_folder) == [record["id"]]
    assert contents(outsider, other) == [other_folder, visible["id"]]
    assert place(editor, other, [visible["id"], private_view["id"]], None, other_folder) == [
        visible["id"],
        private_view["id"],
    ]
    assert contents(outsider, other, other_folder) == [visible["id"]]
    assert contents(editor, other, other_folder) == [visible["id"], private_view["id"]]
    problem(outsider.get(f"/entities/{private_view['id']}"), 404, "not_found")
    problem(outsider.get(f"/entities/{private_view['id']}/folders"), 404, "not_found")
    problem(outsider.get(prefix(local) + "/folder-contents"), 404, "not_found")
    problem(viewer.post(prefix(local) + "/folders", {"name": "Wrong role"}), 403, "forbidden")
    problem(
        editor.post(prefix(world.archived) + "/folders", {"name": "Archived"}), 403, "forbidden"
    )
    assert membership_paths(editor, visible["id"]) == {
        local_folder: ["Local path"],
        other_folder: ["Shared path"],
    }
    assert membership_paths(viewer, visible["id"]) == {local_folder: ["Local path"]}
    assert membership_paths(outsider, visible["id"]) == {other_folder: ["Shared path"]}
    assert [
        row["after"][-1]["name"]
        for row in viewer.every(f"/entities/{visible['id']}/organization-events")
    ] == ["Local path"]

    denied = editor.post(
        prefix(other) + "/folder-placements",
        {"entities": [visible["id"], target["id"]], "from_folder": other_folder, "to_folder": None},
    )
    problem(denied, 404, "not_found")
    assert contents(editor, other, other_folder) == [visible["id"], private_view["id"]]
    # An owner Editor may still unshare from a destination where they only have Viewer.
    ProjectMembership.objects.filter(project=other, user=world.users["editor"]).update(
        role=ProjectRole.VIEWER
    )
    assert editor.delete(f"/entities/{visible['id']}/projects/{other.pk}").status_code == 204
    assert membership_paths(editor, visible["id"]) == {local_folder: ["Local path"]}
    assert not FolderPlacement.objects.filter(
        folder_id=other_folder, membership__entity_id=visible["id"]
    ).exists()
    assert AuditEvent.objects.filter(
        target_id=visible["id"], project=other, action="folder.entity_removed"
    ).exists()


def test_folder_tree_rejects_cycles_and_cross_project_edges(world: World) -> None:
    editor = Api(world.browser("editor"))
    project = world.project
    other = Project.objects.create(team=world.team, name="Other")
    ProjectMembership.objects.create(
        project=other, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    first = create(editor, project, "Root")
    child = create(editor, project, "Child", parent=first)
    sibling = create(editor, project, "Sibling")
    away = create(editor, other, "Away")
    route = prefix(project) + "/folder-moves"
    problem(
        editor.post(route, {"folders": [{"id": first}, {"id": sibling}], "parent": child}),
        409,
        "refused",
    )
    assert contents(editor, project, kind="folder") == [first, sibling]
    problem(editor.post(route, {"folders": [{"id": first}], "parent": first}), 409, "refused")
    problem(editor.post(route, {"folders": [{"id": first}], "parent": away}), 404, "not_found")
    problem(
        editor.post(prefix(project) + "/folders", {"name": "No", "parent": away}), 404, "not_found"
    )
    problem(editor.post(route, {"folders": [{"id": away}], "parent": first}), 404, "not_found")
    note = make(world, title="Note")
    problem(
        editor.post(
            prefix(project) + "/folder-placements",
            {"entities": [note["id"]], "from_folder": None, "to_folder": away},
        ),
        404,
        "not_found",
    )

    membership = ProjectLink.objects.get(project=project, entity_id=note["id"])
    invalid: list[tuple[str, Callable[[], object]]] = [
        (
            "iki_folder_parent_project",
            lambda: Folder.objects.filter(pk=first).update(parent_id=away),
        ),
        (
            "iki_placement_folder_project",
            lambda: FolderPlacement.objects.create(
                project=project,
                folder_id=away,
                membership=membership,
            ),
        ),
        (
            "iki_placement_record_project",
            lambda: FolderPlacement.objects.create(
                project=other,
                folder_id=away,
                membership=membership,
            ),
        ),
    ]
    for constraint, mutate in invalid:
        with (
            pytest.raises(IntegrityError, match=constraint),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            mutate()
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    moved = response(
        editor.post(
            route,
            {
                "folders": [{"id": sibling, "position": 3}, {"id": child, "position": 2}],
                "parent": None,
            },
        )
    )["folders"]
    assert [(r["id"], r["position"]) for r in moved] == [(sibling, 3), (child, 2)]
    assert contents(editor, project, kind="folder") == [first, child, sibling]


def test_delete_moves_up_or_drops_references_and_never_deletes_records(world: World) -> None:
    editor = Api(world.browser("editor"))
    project = world.project
    a = create(editor, project, "A")
    b = create(editor, project, "B", parent=a)
    c = create(editor, project, "C", parent=b)
    keep = create(editor, project, "Keep")
    note, other = (make(world, title=title)["id"] for title in ("Note", "Other"))
    place(editor, project, [note, other], None, b)
    place(editor, project, [note], None, a)
    place(editor, project, [other], None, c)
    place(editor, project, [note], None, keep)
    route = prefix(project) + "/folders"
    problem(editor.delete(f"{route}/{b}"), 409, "refused")
    assert editor.delete(f"{route}/{b}", mode="move_up").status_code == 204
    assert membership_paths(editor, note) == {a: ["A"], keep: ["Keep"]}
    assert membership_paths(editor, other) == {a: ["A"], c: ["A", "C"]}
    assert editor.delete(f"{route}/{a}", mode="remove_tree").status_code == 204
    assert membership_paths(editor, note) == {keep: ["Keep"]}
    assert membership_paths(editor, other) == {}
    assert contents(editor, project) == [keep, other]
    assert sorted(
        AuditEvent.objects.filter(action="folder.deleted").values_list("target_id", flat=True)
    ) == sorted([a, b, c])
    assert (
        AuditEvent.objects.filter(
            action="folder.entity_removed", target_id=other, project=project
        ).count()
        == 2
    )
    assert AuditEvent.objects.filter(action="folder.moved", target_id=c).exists()
    assert editor.delete(f"{route}/{keep}", mode="move_up").status_code == 204
    assert set(contents(editor, project)) == {note, other}
    empty = create(editor, project, "Empty")
    assert editor.delete(f"{route}/{empty}").status_code == 204
    assert editor.get(f"/entities/{note}").status_code == 200
    assert editor.get(f"/entities/{other}").status_code == 200


def test_moving_signed_and_locked_records_keeps_history_files_and_signatures(world: World) -> None:
    editor = Api(world.browser("editor"))
    project = world.project
    attachment = fixture_file(world, "text/plain", "e")
    created = make(
        world,
        title="Signed",
        body=[
            {"kind": "file", "file": str(attachment.pk), "caption": "Signed evidence"},
        ],
    )
    url = draft_path(created)
    checkpoint(editor, url, response(editor.get(url + "/draft")), "sign")
    note = created["id"]
    seal = signed(world, "editor", note, "signed", field="review").signature
    assert seal is not None
    locked = reviewed(world)
    assert locked["locked"]
    ids = [note, locked["id"]]

    def snapshot() -> tuple[Any, ...]:
        return (
            list(Entity.objects.filter(pk__in=ids).order_by("pk").values()),
            list(Revision.objects.filter(entity_id__in=ids).order_by("pk").values()),
            list(Signature.objects.order_by("pk").values()),
            list(FileUse.objects.filter(entity_id__in=ids).order_by("pk").values()),
            list(File.objects.order_by("pk").values()),
            list(Blob.objects.order_by("pk").values()),
        )

    before = snapshot()
    a = create(editor, project, "Old")
    b = create(editor, project, "New")
    c = create(editor, project, "Also here", parent=b)
    assert place(editor, project, ids, None, a) == ids
    assert place(editor, project, ids, None, a) == []
    assert place(editor, project, ids, None, c) == ids
    assert place(editor, project, [note], None, b) == [note]
    assert place(editor, project, ids, a, b) == ids
    assert place(editor, project, ids, a, b) == []
    assert place(editor, project, ids, a, None) == []
    assert contents(editor, project, a) == []
    assert contents(editor, project, c) == ids
    assert place(editor, project, ids, b, None) == ids
    folder = prefix(project) + f"/folders/{b}"
    assert response(editor.patch(folder, {"name": "Renamed"}))["name"] == "Renamed"
    assert membership_paths(editor, note) == {c: ["Renamed", "Also here"]}
    assert snapshot() == before
    seal.refresh_from_db()
    assert all(check.ok for check in signing.verify(seal))

    events = editor.every(f"/entities/{note}/organization-events")
    assert [e["action"] for e in events] == [
        "folder.path_changed",
        "folder.entity_removed",
        "folder.entity_moved",
        "folder.entity_added",
        "folder.entity_added",
        "folder.entity_added",
    ]
    assert all(e["actor_id"] == str(world.users["editor"].pk) and e["occurred_at"] for e in events)
    assert events[0]["before"] == [{"id": b, "name": "New"}]
    assert events[0]["after"] == [{"id": b, "name": "Renamed"}]
    assert events[2]["before"] == [{"id": a, "name": "Old"}]
    assert events[2]["after"] == [{"id": b, "name": "New"}]
    assert AuditEvent.objects.filter(
        target_id=b, action="folder.renamed", actor=world.users["editor"]
    ).exists()
    assert AuditEvent.objects.filter(
        target_id=b, action="folder.created", actor=world.users["editor"]
    ).exists()
    download = editor.get(f"/entities/{note}/revisions.csv")
    assert download.status_code == 200
    streamed = cast("StreamingHttpResponse", download)
    raw = b"".join(cast("Iterator[bytes]", streamed.streaming_content)).decode()
    rows = list(csv.DictReader(io.StringIO(raw)))
    organization = [row for row in rows if row["Of"] == "Organization"]
    assert len(organization) == len(events)
    assert all(
        row["Revision"] == "" and row["Email"] == world.users["editor"].email
        for row in organization
    )
    assert any(row["Signatures"] and row["Revision"] for row in rows)


def test_missing_source_refuses_the_entire_move_and_noop_input_is_invalid(world: World) -> None:
    editor = Api(world.browser("editor"))
    project = world.project
    a, b = (create(editor, project, name) for name in ("Source", "Destination"))
    one, two = (make(world, title=title)["id"] for title in ("One", "Two"))
    place(editor, project, [one], None, a)
    path = prefix(project) + "/folder-placements"
    problem(
        editor.post(path, {"entities": [one, two], "from_folder": a, "to_folder": b}),
        409,
        "refused",
    )
    assert contents(editor, project, a) == [one]
    assert contents(editor, project, b) == []
    for records, source, destination in (
        ([one], a, a),
        ([one], None, None),
        ([one, one], None, b),
        ([str(uuid4())], None, b),
    ):
        request = editor.post(
            path, {"entities": records, "from_folder": source, "to_folder": destination}
        )
        if records[0] == one:
            problem(request, 422, "validation_failed")
        else:
            problem(request, 404, "not_found")


@pytest.mark.django_db(transaction=True)
def test_concurrent_folder_moves_cannot_create_a_cycle(world: World) -> None:
    project = world.project
    first, second = [
        Folder.objects.create(project=project, name=name).pk for name in ("First", "Second")
    ]
    editor = world.users["editor"].pk
    together = Barrier(2)

    def move(child: UUID, parent: UUID) -> bool:
        user = User.objects.get(pk=editor)
        together.wait(timeout=10)
        try:
            folders.move_folders(user, project, [folders.FolderMove(child)], parent)
        except Refused:
            return False
        finally:
            connections.close_all()
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(move, first, second)
        b = pool.submit(move, second, first)
        assert sorted((a.result(timeout=15), b.result(timeout=15))) == [False, True]
    paths = folders.paths([first, second])
    assert sorted(len(path) for path in paths.values()) == [1, 2]
    assert AuditEvent.objects.filter(action="folder.moved", project=project).count() == 1
