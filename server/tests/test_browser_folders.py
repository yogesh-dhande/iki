# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Project folders (ADR 0337) in real browsers: an Editor makes folders and nests them,
files a signed notebook entry in two folders at once, moves it, drags a protein into a
folder, and takes the entry out of one; the entry is stored once, keeps its revisions and
its signature, and its page and audit trail say where it's filed and how that changed.
Folders are deleted each of the three ways, and no record goes with them. A reader of a
shared project's folder sees only the records they can open. By role, never by label
(Firefox; see test_browser.py), and each press is the browser's own pointer."""

import re
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Page, expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)
from test_notebook_entries import AUTHOR, QA, REVIEWER, choose
from test_signatures import ready, signed

from iki_server.entities import folders, notebooks
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, Folder, FolderPlacement, Revision
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant, Project, ProjectMembership, ProjectRole
from iki_server.signatures import services as signing

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

#: Between a path's folders, as the app writes it.
SEP = "\N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK}"
#: A cloning notebook entry, as a scientist would title it.
GIBSON = "Gibson assembly of pUC19-GFP"


def notebook(world: World) -> None:
    """Notebook entries signed by their author, as the lab set them up. Made in the ORM,
    as Playwright's event loop shares this thread."""
    for who, role in (("editor", AUTHOR), ("admin", REVIEWER), ("viewer", QA)):
        membership = world.project.memberships.get(user=world.users[who])
        LabRoleGrant.objects.create(
            membership=membership, role=role, granted_by=world.users["admin"]
        )
        permissions.forget(world.users[who])
    ready(world)
    choose(world, "author_signed")


def made(
    world: World, type_name: str, values: dict[str, Any], project: Project | None = None
) -> Entity:
    saved = entities.create(world.users["editor"], type_name, project or world.project, values)
    return Entity.objects.get(pk=saved.entity.pk)


def protein(world: World, name: str = "ABL1", sequence: str = "MKVLAAGIVG") -> Entity:
    return made(world, "acme/protein.Protein", {"name": name, "sequence": sequence})


def drag(page: Page, source: Any, target: Any) -> None:
    """Drags a row onto a folder. Playwright's WebKit on Linux drags without carrying the
    page's drag data, so there the same drag events are sent with a DataTransfer of their own."""
    browser = page.context.browser
    if browser is None or browser.browser_type.name != "webkit":
        source.drag_to(target)
        return
    data = page.evaluate_handle("() => new DataTransfer()")
    source.dispatch_event("dragstart", {"dataTransfer": data})
    for event in ("dragenter", "dragover", "drop"):
        target.dispatch_event(event, {"dataTransfer": data})
    source.dispatch_event("dragend", {"dataTransfer": data})


def folders_of(page: Page, slug: str, folder: str | None = None) -> None:
    page.goto(f"/projects/{slug}/folders/" + (f"?folder={folder}" if folder else ""))


def picker(page: Page, title: str) -> Any:
    return page.get_by_role("dialog", name=title)


def choose_folder(dialog: Any, find: str, name: str) -> None:
    dialog.get_by_role("searchbox", name="Find a folder").fill(find)
    # The folders found for what's typed: until they come, those found before stay, marked
    # busy, and the list changes (and what's under it moves) when they come.
    found = dialog.get_by_role("group", name="Folder", exact=True).get_by_role("list")
    expect(found).not_to_have_attribute("aria-busy", "true")
    dialog.get_by_role("radio", name=name, exact=True).check()


def test_an_editor_files_a_signed_entry_in_two_folders_and_nothing_in_it_changes(
    open_as: Any, world: World
) -> None:
    notebook(world)
    entry = made(world, notebooks.ENTRY, {"title": GIBSON})
    seal = signed(world, "editor", str(entry.pk), "signed", field="review").signature
    assert seal is not None
    abl1 = protein(world)
    revisions = Revision.objects.filter(entity_id=entry.pk).count()
    slug = world.project.slug

    page: Page = open_as("editor", f"/projects/{slug}/folders/")
    table = page.get_by_role("table", name="Top level")
    # Filed in no folder, it's at the top level.
    table.get_by_role("link", name=f"{GIBSON} {entry.hrid}").wait_for()

    # Folders, one inside another.
    page.get_by_role("button", name="New folder").click()
    dialog = page.get_by_role("dialog", name="New folder")
    dialog.get_by_role("textbox", name="Name").fill("Cloning")
    dialog.get_by_role("button", name="Create folder").click()
    page.get_by_text("Created Cloning at the top level.").wait_for()
    page.get_by_role("button", name="New folder").click()
    dialog.get_by_role("textbox", name="Name").fill("Plasmid maps")
    dialog.get_by_role("button", name="Create folder").click()
    page.get_by_text("Created Plasmid maps at the top level.").wait_for()
    table.get_by_role("link", name="Cloning", exact=True).click()
    page.get_by_role("heading", name="Cloning", exact=True).wait_for()
    page.get_by_text("This folder is empty.").wait_for()
    page.get_by_role("button", name="New folder").click()
    dialog.get_by_role("textbox", name="Name").fill("Round 2 minipreps")
    dialog.get_by_role("button", name="Create folder").click()
    page.get_by_text("Created Round 2 minipreps in Cloning.").wait_for()
    tree = page.get_by_role("navigation", name="Folders")
    tree.get_by_role("link", name="Round 2 minipreps").wait_for()
    assert_clean(page)

    # The signed entry into two folders: filed, it's no longer at the top level.
    tree.get_by_role("link", name="Top level").click()
    table.get_by_role("checkbox", name=f"Select {GIBSON} ({entry.hrid})").check()
    # At the top level a record is in no folder: it's moved into one, not added.
    expect(page.get_by_role("button", name="Add to folder…")).to_have_count(0)
    page.get_by_role("button", name="Move to…").click()
    moving = picker(page, f"Move {entry.hrid} to")
    choose_folder(moving, "round", "Round 2 minipreps in Cloning")
    moving.get_by_role("button", name="Move").click()
    page.get_by_text(f"Moved {entry.hrid} to Round 2 minipreps.").wait_for()
    expect(table.get_by_role("link", name=f"{GIBSON} {entry.hrid}")).to_have_count(0)
    tree.get_by_role("link", name="Round 2 minipreps").click()
    here = page.get_by_role("table", name="Round 2 minipreps")
    here.get_by_role("button", name=f"Actions for {entry.hrid}").click()
    page.get_by_role("menuitem", name="Add to folder…").click()
    adding = picker(page, f"Add {entry.hrid} to a folder")
    expect(adding).to_contain_text("It stays in Round 2 minipreps too.")
    choose_folder(adding, "maps", "Plasmid maps")
    adding.get_by_role("button", name="Add to folder").click()
    page.get_by_text(f"Added {entry.hrid} to Plasmid maps.").wait_for()
    here.get_by_role("link", name=f"{GIBSON} {entry.hrid}").wait_for()
    assert_clean(page)

    tree.get_by_role("link", name="Top level").click()
    # A protein dragged onto a folder in the table is moved into it.
    drag(
        page,
        table.get_by_role("row", name=abl1.hrid),
        table.get_by_role("row", name="Plasmid maps"),
    )
    page.get_by_text(f"Moved {abl1.hrid} to Plasmid maps.").wait_for()
    assert set(
        FolderPlacement.objects.filter(membership__entity_id=abl1.pk).values_list(
            "folder__name", flat=True
        )
    ) == {"Plasmid maps"}

    # Stored once, in both.
    assert set(
        FolderPlacement.objects.filter(membership__entity_id=entry.pk).values_list(
            "folder__name", flat=True
        )
    ) == {"Round 2 minipreps", "Plasmid maps"}
    assert Entity.objects.filter(hrid=entry.hrid).count() == 1

    # Its page says where it's filed; moved from one folder to another.
    page.goto(f"/entities/{entry.hrid}/")
    filed = page.get_by_role("list", name=re.compile(r"^In folders?$"))
    filed.get_by_role("link", name=f"Cloning {SEP} Round 2 minipreps").wait_for()
    filed.get_by_role("link", name="Plasmid maps").wait_for()
    page.get_by_role("button", name=f"More actions for {entry.hrid}").click()
    page.get_by_role("menuitem", name="Move to folder…").click()
    moving = picker(page, f"Move {entry.hrid} to a folder")
    expect(moving).to_contain_text("no new revision is made")
    moving.get_by_role("group", name="Move it from").get_by_role(
        "radio", name="Plasmid maps", exact=True
    ).check()
    choose_folder(moving, "clon", "Cloning")
    moving.get_by_role("button", name="Move").click()
    page.get_by_text(f"Moved {entry.hrid} to Cloning.").wait_for()
    filed.get_by_role("link", name="Cloning", exact=True).wait_for()
    expect(filed.get_by_role("link", name="Plasmid maps")).to_have_count(0)

    # Taken out of one: the record stays.
    filed.get_by_role("button", name="Remove from Cloning", exact=True).click()
    page.get_by_text(f"Removed {entry.hrid} from Cloning. It’s still in Kinase Atlas.").wait_for()
    expect(filed.get_by_role("link")).to_have_count(1)
    assert_clean(page)

    # Its audit trail: folder changes apart from its revisions, and no revision for them.
    page.get_by_role("link", name=re.compile(r"^Audit trail ")).click()
    changes = page.get_by_role("region", name="Folder changes")
    expect(changes).to_contain_text("Filing isn’t a revision.")
    expect(changes).to_contain_text("Removed from Cloning")
    expect(changes).to_contain_text("Moved from Plasmid maps to Cloning")
    expect(changes).to_contain_text(f"Added to Cloning {SEP} Round 2 minipreps")
    assert_clean(page)
    assert Revision.objects.filter(entity_id=entry.pk).count() == revisions
    seal.refresh_from_db()
    assert all(check.ok for check in signing.verify(seal))
    page.context.close()


def test_an_entry_started_in_a_folder_is_filed_there(open_as: Any, world: World) -> None:
    notebook(world)
    editor = world.users["editor"]
    cloning = folders.create(editor, world.project, "Cloning", None, 0)
    slug = world.project.slug

    # The notebook leads to its entries by folder: the Folders tab, showing only entries.
    page: Page = open_as("editor", f"/projects/{slug}/notebook/")
    page.get_by_role("link", name="Browse by folder").click()
    page.get_by_role("table", name="Top level").wait_for()
    expect(page.get_by_role("combobox", name="Type")).to_have_value("iki/core.NotebookEntry")

    page.get_by_role("navigation", name="Folders").get_by_role("link", name="Cloning").click()
    page.get_by_role("heading", name="Cloning", exact=True).wait_for()
    page.get_by_text("Nothing of that type here.").wait_for()
    page.get_by_role("button", name="New entry").click()
    page.get_by_role("menuitem", name="Blank note").click()
    dialog = page.get_by_role("alertdialog", name="New note")
    expect(dialog).to_contain_text("It’s filed in Cloning.")
    dialog.get_by_role("textbox", name="Title").fill("Colony PCR of pUC19-GFP clones")
    dialog.get_by_role("button", name="Create and start writing").click()
    filed = page.get_by_role("list", name=re.compile(r"^In folders?$"))
    filed.get_by_role("link", name="Cloning", exact=True).wait_for()
    (placement,) = FolderPlacement.objects.filter(folder=cloning).select_related(
        "membership__entity"
    )
    entry = placement.membership.entity
    assert entry.type == "iki/core.NotebookEntry" and entry.revision == 1
    assert_clean(page)
    page.context.close()


def test_a_folder_is_deleted_each_way_and_no_record_with_it(open_as: Any, world: World) -> None:
    editor = world.users["editor"]
    project = world.project
    # Each kinase's own N-terminus, so each is a record of its own.
    kept = [
        protein(world, name=name, sequence=start)
        for name, start in (("ABL1", "MLEICLKLVG"), ("EGFR", "MRPSGTAGAA"), ("SRC", "MGSNKSKPKD"))
    ]
    assert len({m.pk for m in kept}) == 3
    empty = folders.create(editor, project, "Old screens", None, 0)
    assays = folders.create(editor, project, "Assays", None, 0)
    elisa = folders.create(editor, project, "ELISA", assays.pk, 0)
    archive = folders.create(editor, project, "Archive 2025", None, 0)
    inside = folders.create(editor, project, "Q4", archive.pk, 0)
    folders.change_placements(editor, project, [kept[0].pk], None, assays.pk)
    folders.change_placements(editor, project, [kept[1].pk], None, elisa.pk)
    folders.change_placements(editor, project, [kept[2].pk], None, inside.pk)
    slug = project.slug

    page: Page = open_as("editor", f"/projects/{slug}/folders/?folder={empty.pk}")
    page.get_by_role("button", name="Actions for Old screens").click()
    page.get_by_role("menuitem", name="Delete…").click()
    deleting = page.get_by_role("alertdialog", name="Delete Old screens?")
    expect(deleting).to_contain_text("Deleting a folder never deletes a record.")
    expect(deleting.get_by_role("radio")).to_have_count(0)
    deleting.get_by_role("button", name="Delete folder").click()
    page.get_by_text("Deleted Old screens. No records were deleted.").wait_for()
    page.get_by_role("table", name="Top level").wait_for()
    assert_clean(page)

    # Its contents up a level: ELISA and ABL1 go to the top level.
    folders_of(page, slug, str(assays.pk))
    page.get_by_role("button", name="Actions for Assays").click()
    page.get_by_role("menuitem", name="Delete…").click()
    deleting = page.get_by_role("alertdialog", name="Delete Assays?")
    expect(
        deleting.get_by_role("radio", name="Move its contents to the top level", exact=False)
    ).to_be_checked()
    deleting.get_by_role("button", name="Delete folder").click()
    page.get_by_text("Deleted Assays. No records were deleted.").wait_for()
    top = page.get_by_role("table", name="Top level")
    top.get_by_role("link", name="ELISA", exact=True).wait_for()
    top.get_by_role("link", name=f"ABL1 {kept[0].hrid}").wait_for()

    # It and every folder in it: SRC leaves Q4, and shows at the top level.
    folders_of(page, slug, str(archive.pk))
    page.get_by_role("button", name="Actions for Archive 2025").click()
    page.get_by_role("menuitem", name="Delete…").click()
    deleting = page.get_by_role("alertdialog", name="Delete Archive 2025?")
    deleting.get_by_role("radio", name="Delete it and every folder inside it", exact=False).check()
    deleting.get_by_role("button", name="Delete folder").click()
    page.get_by_text("Deleted Archive 2025. No records were deleted.").wait_for()
    assert set(Folder.objects.filter(project=project).values_list("name", flat=True)) == {"ELISA"}
    assert not FolderPlacement.objects.filter(membership__entity_id=kept[2].pk).exists()
    top.get_by_role("link", name=f"SRC {kept[2].hrid}").wait_for()
    assert_clean(page)
    assert Entity.objects.filter(pk__in=[m.pk for m in kept]).count() == 3
    page.context.close()


def test_a_folder_lists_only_what_its_reader_can_open(open_as: Any, world: World) -> None:
    local = world.project
    shared = Project.objects.create(team=world.team, name="Kinase screening core")
    for who, role in (("editor", ProjectRole.EDITOR), ("outsider", ProjectRole.VIEWER)):
        ProjectMembership.objects.create(project=shared, user=world.users[who], role=role)
    local.allow_sharing = True
    local.save(update_fields=["allow_sharing"])
    target = protein(world)
    seen = protein(world, name="EGFR", sequence="MRPSGTAGAA")
    # A view of a protein the shared project's people can't read: they can't open it either.
    hidden = made(
        world,
        "iki/core.View",
        {
            "name": "ABL1, start to finish",
            "targets": [str(target.pk)],
            "target_revisions": [1],
            "viewers": ["sequence"],
            "state": {"version": 1},
        },
    )
    for record in (seen, hidden):
        entities.link(world.users["editor"], record, shared)
    hits = folders.create(world.users["editor"], shared, "Hits to confirm", None, 0)
    folders.change_placements(world.users["editor"], shared, [seen.pk, hidden.pk], None, hits.pk)
    private = folders.create(world.users["editor"], local, "Private triage", None, 0)
    folders.change_placements(world.users["editor"], local, [seen.pk], None, private.pk)

    page: Page = open_as("outsider", f"/projects/{shared.slug}/folders/?folder={hits.pk}")
    table = page.get_by_role("table", name="Hits to confirm")
    table.get_by_role("link", name=f"EGFR {seen.hrid}").wait_for()
    expect(table.get_by_role("row")).to_have_count(2)
    expect(page.get_by_text(hidden.hrid)).to_have_count(0)
    # A Viewer here: nothing to pick, make or move.
    expect(page.get_by_role("checkbox")).to_have_count(0)
    expect(page.get_by_role("button", name="New folder")).to_have_count(0)
    page.get_by_text("Folders list only the records you can open.", exact=False).wait_for()
    table.get_by_role("link", name=f"EGFR {seen.hrid}").click()
    filed = page.get_by_role("list", name="In folder")
    expect(filed.get_by_role("link", name="Hits to confirm")).to_be_visible()
    expect(filed.get_by_role("link")).to_have_count(1)
    expect(filed.get_by_role("button")).to_have_count(0)
    page.get_by_role("button", name=f"More actions for {seen.hrid}").click()
    expect(page.get_by_role("menuitem", name="Add to folder…")).to_have_count(0)
    assert_clean(page)
    page.context.close()
