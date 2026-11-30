# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Lab lists (ADR 0270) in real browsers: a protein core's purification methods, curated on
the list's page by its registrar (an option added with its category, relabelled from the
revision read, moved up the list by keyboard, archived), each change with a reason, and a
long one read a page at a time, an option moved to a position by keyboard; picked
from a dropdown on a prep's form, which keeps a method archived since; read by its label on
the record, in the grid, in a filter and in a sheet's dropdown cell, where a pasted code
names it too; and a mistyped method superseded, its records moved by their project. Every
step passes axe and fits a phone's width."""

import re
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, expect
from test_browser import (  # noqa: F401 - fixtures
    PAGE_ERRORS,
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.entities import entries, lists
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, Revision
from iki_server.notifications.models import Notification
from iki_server.org import registries
from iki_server.org.models import Registry, RegistryRole

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

METHOD = "acme/protein.PurificationMethod"
PREP = "acme/protein.Prep"
LIST_PAGE = f"/types/{METHOD}/"
NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"


def checked(page: Page) -> None:
    """axe and the page's errors, as on every page."""
    assert_clean(page)


def fits_a_phone(page: Page) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL), page.url
    checked(page)
    page.set_viewport_size({"width": 1440, "height": 900})


def registrar(world: World) -> Any:
    """The auditor, appointed the default registry's registrar: they curate its lists."""
    user = world.users["auditor"]
    registries.grant_role(
        Registry.default(), RegistryRole.Role.REGISTRAR, user, by=world.users["org_admin"]
    )
    return user


def option(code: str) -> lists.Option:
    found = lists.find(Registry.default().pk, METHOD, code)
    assert found is not None, code
    return found


def prep(world: World, name: str, **values: Any) -> Entity:
    saved = entities.create(world.users["editor"], PREP, world.project, {"name": name, **values})
    return Entity.objects.get(pk=saved.entity.pk)


def values_of(record: Entity) -> dict[str, Any]:
    """A record's values now, as the database has them."""
    return entities.current_values(entities.specific(Entity.objects.get(pk=record.pk)))


def latest_reason(code: str) -> str:
    """Why the option last changed, as its history has it."""
    latest = Revision.objects.filter(entity=option(code).entry).order_by("-number").first()
    assert latest is not None, code
    return latest.reason


def reason(scope: Page | Locator) -> Locator:
    return scope.get_by_role("textbox", name=re.compile("^Reason"))


def options_table(page: Page) -> Locator:
    return page.get_by_role("table", name=re.compile("^Purification methods, in the order"))


def labels(page: Page) -> list[str]:
    """The table's options, by label, in its order: each row's header's first line."""
    return [
        text.strip()
        for text in options_table(page).get_by_role("rowheader").locator("a").all_text_contents()
    ]


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_lists_registrar_curates_its_options_on_its_page(
    open_as: Any, world: World, color_scheme: str
) -> None:
    registrar(world)
    page = open_as("auditor", LIST_PAGE, color_scheme)
    page.set_viewport_size({"width": 1440, "height": 900})
    expect(options_table(page)).to_be_visible()
    assert labels(page) == ["Protein A affinity", "Size exclusion", "Dialysis"]
    # Its curators see how many records name each option, never which.
    expect(page.get_by_role("columnheader", name="Records")).to_be_visible()
    checked(page)
    fits_a_phone(page)

    # Added, with a category from another list, at the end.
    page.get_by_role("button", name="Add an option").click()
    dialog = page.get_by_role("dialog", name="Add an option to purification methods")
    dialog.get_by_role("textbox", name="Code").fill("imac")
    dialog.get_by_role("textbox", name="Label").fill("Ni-NTA affinity")
    dialog.get_by_role("textbox", name=re.compile("^Description")).fill(
        "His-tagged protein captured on Ni-NTA resin and eluted with imidazole."
    )
    dialog.get_by_role("combobox", name=re.compile("^Category")).select_option(
        label="Chromatography"
    )
    checked(page)
    dialog.get_by_role("button", name="Add option").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(re.compile("Added Ni-NTA affinity"))).to_be_visible()
    assert labels(page)[-1] == "Ni-NTA affinity"

    # Relabelled, with a reason; its code stays.
    page.get_by_role("button", name="Change Size exclusion").click()
    page.get_by_role("menuitem", name="Edit…").click()
    dialog = page.get_by_role("dialog", name="Edit Size exclusion")
    expect(dialog.get_by_role("textbox", name="Code")).to_have_count(0)
    dialog.get_by_role("textbox", name="Label").fill("Gel filtration")
    dialog.get_by_role("button", name="Save").click()
    expect(reason(dialog)).to_have_attribute("aria-invalid", "true")
    expect(reason(dialog)).to_be_focused()
    reason(dialog).fill("What the core calls it")
    dialog.get_by_role("button", name="Save").click()
    expect(dialog).to_be_hidden()
    expect(options_table(page).get_by_role("link", name="Gel filtration")).to_be_visible()
    assert option("sec").label == "Gel filtration"
    assert latest_reason("sec") == "What the core calls it"

    # Moved up by keyboard, two places, saying where it went each time.
    page.get_by_role("button", name="Reorder").click()
    up = page.get_by_role("button", name="Move Ni-NTA affinity up")
    up.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_text("Moved Ni-NTA affinity to position 3 of 4.")).to_be_attached()
    expect(up).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_text("Moved Ni-NTA affinity to position 2 of 4.")).to_be_attached()
    checked(page)
    reason(page).fill("Most used first")
    page.get_by_role("button", name="Save order").click()
    expect(page.get_by_text(re.compile("Saved the order of purification methods"))).to_be_visible()
    assert labels(page) == ["Protein A affinity", "Ni-NTA affinity", "Gel filtration", "Dialysis"]
    # Stored in that order, each option that moved with the reason in its history.
    order = ["protein_a", "imac", "sec", "dialysis"]
    assert [option(code).position for code in order] == [1, 2, 3, 4]
    assert [latest_reason(code) for code in order[1:]] == ["Most used first"] * 3
    assert latest_reason("protein_a") != "Most used first"

    # Archived, with a reason: it's off the list until asked for.
    page.get_by_role("button", name="Change Dialysis").click()
    page.get_by_role("menuitem", name="Archive…").click()
    dialog = page.get_by_role("dialog", name="Archive Dialysis?")
    reason(dialog).fill("Buffer exchange is by desalting column now")
    dialog.get_by_role("button", name="Archive").click()
    expect(dialog).to_be_hidden()
    expect(options_table(page).get_by_role("link", name="Dialysis")).to_have_count(0)
    # Its row is gone: focus goes to the option before it, the last one now.
    expect(page.get_by_role("button", name="Change Gel filtration")).to_be_focused()
    assert latest_reason("dialysis") == "Buffer exchange is by desalting column now"
    page.get_by_role("checkbox", name=re.compile("^Show archived and superseded options")).check()
    expect(options_table(page).get_by_role("link", name="Dialysis")).to_be_visible()
    expect(options_table(page).get_by_text("Archived", exact=True)).to_be_visible()
    assert option("dialysis").archived
    checked(page)
    fits_a_phone(page)


def test_a_colleagues_change_comes_into_an_open_edit_and_nothing_is_lost(
    open_as: Any, world: World
) -> None:
    """Two registrars at once (ADR 0300): one relabels an option while the other has it
    open to describe it. Saving refuses the old revision, brings the new label in, keeps
    what was typed and the reason, and saving again makes both changes."""
    registrar(world)
    colleague = world.users["org_admin"]
    registries.grant_role(Registry.default(), RegistryRole.Role.REGISTRAR, colleague, by=colleague)
    page = open_as("auditor", LIST_PAGE)
    page.set_viewport_size({"width": 1440, "height": 900})
    expect(options_table(page)).to_be_visible()

    page.get_by_role("button", name="Change Size exclusion").click()
    page.get_by_role("menuitem", name="Edit…").click()
    dialog = page.get_by_role("dialog", name="Edit Size exclusion")
    described = "Superdex 200 Increase 10/300 GL, in PBS at 0.5 mL/min."
    dialog.get_by_role("textbox", name=re.compile("^Description")).fill(described)
    reason(dialog).fill("Which column the core runs")
    read = option("sec").entry
    lists.change(
        colleague,
        read,
        {"label": "Gel filtration"},
        reason="What the core calls it",
        expected_revision=Entity.objects.get(pk=read.pk).revision,
    )
    dialog.get_by_role("button", name="Save").click()

    alert = dialog.get_by_role("alert")
    expect(alert).to_contain_text("Someone changed Size exclusion while you were editing")
    expect(alert).to_contain_text("Label now has its new value.")
    expect(dialog.get_by_role("textbox", name="Label")).to_have_value("Gel filtration")
    expect(dialog.get_by_role("textbox", name=re.compile("^Description"))).to_have_value(described)
    expect(reason(dialog)).to_have_value("Which column the core runs")
    assert option("sec").description != described
    # Chromium and WebKit log the refusal's 412 as a failed load: that, and nothing else.
    PAGE_ERRORS[page][:] = [
        e for e in PAGE_ERRORS[page] if "status of 412 (Precondition Failed)" not in e
    ]
    checked(page)

    dialog.get_by_role("button", name="Save").click()
    expect(dialog).to_be_hidden()
    expect(options_table(page).get_by_role("link", name="Gel filtration")).to_be_visible()
    saved = option("sec")
    assert (saved.label, saved.description) == ("Gel filtration", described)


def test_a_long_list_is_read_a_page_at_a_time_and_an_option_moved_to_a_position(
    open_as: Any, world: World
) -> None:
    """A core's resin catalogue of 150: its page reads and shows a hundred at a time, finds
    one by its code with the API, and shows the one a record's link names above its first
    page; its registrar moves one to the top by keyboard, the whole order read only then; a
    prep's dropdown shows the first fifty and says there are more, then asks the API for
    what's typed."""
    curator = registrar(world)
    registry = Registry.default()
    for n in range(1, 148):
        lists.add(curator, registry, METHOD, {"code": f"resin_{n}", "label": f"Resin {n:03d}"})
    page = open_as("auditor", LIST_PAGE)
    page.set_viewport_size({"width": 1440, "height": 900})
    pages = page.get_by_role("navigation", name="Pages of options")
    # The page as opened reads its options only once it has its registry, after its heading
    # is drawn: listened for from here, its read can't be taken for the reloaded page's.
    expect(pages.get_by_role("status")).to_have_text("1–100 of 150")
    asked: list[str] = []
    page.on(
        "request",
        lambda request: (
            asked.append(request.url) if f"/api/v1/lists/{METHOD}/options?" in request.url else None
        ),
    )
    page.reload()
    expect(pages.get_by_role("status")).to_have_text("1–100 of 150")
    expect(options_table(page).get_by_role("rowheader")).to_have_count(100)
    # Its first page alone: nothing reads the list whole.
    assert len(asked) == 1 and "limit=100" in asked[0] and "cursor" not in asked[0], asked
    checked(page)
    fits_a_phone(page)
    pages.get_by_role("button", name="Next 50").click()
    expect(pages.get_by_role("status")).to_have_text("101–150 of 150")
    assert labels(page)[-1] == "Resin 147"
    finder = page.get_by_role("searchbox", name="Find an option, by its label or code")
    finder.fill("resin_14")
    expect(options_table(page).get_by_role("rowheader").locator("a")).to_have_text(
        ["Resin 014", *(f"Resin {n}" for n in range(140, 148))]
    )
    assert "q=resin_14" in asked[-1], asked
    finder.fill("")
    expect(pages.get_by_role("status")).to_have_text("1–100 of 150")
    assert not any("archived=true" in url for url in asked), asked

    # A record's link to one past the first page: shown above it, read by its code.
    page.goto(f"{LIST_PAGE}?registry={registry.pk}#option-resin_140")
    linked = page.get_by_role("table", name="The option a record’s link names")
    expect(linked.get_by_role("row", name=re.compile("Resin 140"))).to_have_attribute(
        "aria-current", "true"
    )
    expect(pages.get_by_role("status")).to_have_text("1–100 of 150")
    checked(page)
    page.goto(LIST_PAGE)
    expect(pages.get_by_role("status")).to_have_text("1–100 of 150")
    asked.clear()

    # Moved to the top by keyboard, from the order's last page: the whole order, every
    # option, read now, as Reorder opens.
    page.get_by_role("button", name="Reorder").click()
    expect(page.get_by_role("navigation", name="Pages of the order")).to_be_visible()
    assert sum("archived=true" in url for url in asked) == 2, asked
    page.get_by_role("navigation", name="Pages of the order").get_by_role(
        "button", name="Next 50"
    ).click()
    move = page.get_by_role("button", name="Move Resin 147 to a position")
    move.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Move Resin 147")
    position = dialog.get_by_role("textbox", name="New position")
    expect(position).to_be_focused()
    checked(page)
    position.fill("1")
    page.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Moved Resin 147 to position 1 of 150.")).to_be_attached()
    expect(move).to_be_focused()
    checked(page)
    fits_a_phone(page)
    reason(page).fill("The core's most used resin first")
    page.get_by_role("button", name="Save order").click()
    expect(page.get_by_text(re.compile("Saved the order of purification methods"))).to_be_visible()
    assert option("resin_147").position == 1
    assert option("protein_a").position == 2
    assert latest_reason("resin_147") == "The core's most used resin first"

    # A prep's dropdown of it: its first fifty, in its order, and that there are more.
    page = open_as("editor", f"/projects/kinase-atlas/entities/new/?type={PREP}")
    page.set_viewport_size({"width": 1440, "height": 900})
    method = page.get_by_role("combobox", name=re.compile("^Method"))
    method.click()
    found = page.get_by_role("listbox").get_by_role("option")
    expect(found).to_have_count(50)
    expect(found.first).to_contain_text("Resin 147")
    expect(page.get_by_text("Showing the first 50. Type to narrow them.")).to_be_visible()
    method.fill("Resin 14")
    expect(found).to_have_count(8)
    found.filter(has_text="Resin 145").click()
    expect(method).to_have_value("Resin 145")
    # Checked once its list closes, as React Aria hides the rest of the page while it's open.
    page.get_by_role("listbox").wait_for(state="hidden")
    checked(page)


def test_a_lists_members_read_it_and_cant_change_it(open_as: Any, world: World) -> None:
    page = open_as("editor", LIST_PAGE)
    expect(options_table(page)).to_be_visible()
    expect(page.get_by_role("button", name="Add an option")).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("^Change "))).to_have_count(0)
    expect(page.get_by_role("columnheader", name="Records")).to_have_count(0)
    checked(page)


def test_a_prep_picks_its_method_and_everyone_reads_it_by_its_label(
    open_as: Any, world: World
) -> None:
    curator = registrar(world)
    held = prep(world, "Anti-HER2 prep 11", method=str(option("dialysis").entry.pk))
    dialysis = option("dialysis").entry
    lists.archive(
        curator, dialysis, expected_revision=dialysis.revision, reason="Desalting columns now"
    )

    page = open_as("editor", f"/projects/kinase-atlas/entities/new/?type={PREP}")
    page.set_viewport_size({"width": 1440, "height": 900})
    method = page.get_by_role("combobox", name=re.compile("^Method"))
    # The list's active options, in its order, by label: an archived one isn't offered.
    expect(method.get_by_role("option")).to_have_text(
        ["Not set", "Protein A affinity", "Size exclusion"]
    )
    page.get_by_role("textbox", name="Name").fill("Anti-HER2 prep 12")
    method.select_option(label="Protein A affinity")
    page.get_by_role("button", name="Add Polishing").click()
    page.get_by_role("combobox", name="Polishing, item 1").select_option(label="Size exclusion")
    checked(page)
    page.get_by_role("button", name="Create prep").click()

    # The record reads it by its label, and leads to the list, at its option.
    expect(
        page.get_by_role("heading", level=1, name=re.compile("Anti-HER2 prep 12"))
    ).to_be_visible()
    link = page.get_by_role("region", name="Values").get_by_role("link", name="Protein A affinity")
    expect(link).to_be_visible()
    # Its lineage names the option too, as people read it, leading to the same place.
    rail = page.get_by_role("complementary", name="About this record")
    expect(rail.get_by_role("link", name="Protein A affinity")).to_have_attribute(
        "href", re.compile(rf"/types/{re.escape(METHOD)}/\?project=kinase-atlas#option-protein_a$")
    )
    expect(rail.get_by_text("PUM-000001")).to_have_count(0)
    checked(page)
    link.click()
    expect(page).to_have_url(
        re.compile(rf"/types/{re.escape(METHOD)}/\?project=kinase-atlas#option-protein_a$")
    )
    expect(options_table(page).locator("tr.is-target")).to_contain_text("Protein A affinity")

    # A record that names a method archived since keeps it, marked, when it's edited.
    page.goto(f"/entities/{held.hrid}/edit/")
    method = page.get_by_role("combobox", name=re.compile("^Method"))
    expect(method).to_have_value(str(option("dialysis").entry.pk))
    expect(method.locator("option:checked")).to_have_text("Dialysis (archived)")
    page.get_by_role("textbox", name="Name").fill("Anti-HER2 prep 11b")
    page.get_by_role("button", name=re.compile("^Save")).click()
    expect(
        page.get_by_role("heading", level=1, name=re.compile("Anti-HER2 prep 11b"))
    ).to_be_visible()
    assert str(values_of(held)["method"]) == str(option("dialysis").entry.pk)

    # In the grid, by label; filtered by it, every option is offered, archived ones too.
    page.goto(f"/projects/kinase-atlas/entities/?type={PREP}")
    grid = page.get_by_role("table", name="2 preps")
    expect(grid.get_by_role("cell", name="Dialysis (archived)")).to_be_visible()
    page.get_by_role("button", name="Filter", exact=True).click()
    page.get_by_role("menu", name="Filter").get_by_role(
        "menuitem", name=re.compile("^Method")
    ).click()
    editor = page.get_by_role("dialog", name=re.compile(r"^Filter 1: Method"))
    value = editor.get_by_role("combobox", name="Filter 1: value")
    expect(value.get_by_role("option")).to_have_text(
        ["Choose one", "Protein A affinity", "Size exclusion", "Dialysis (archived)"]
    )
    value.select_option(label="Dialysis (archived)")
    editor.get_by_role("button", name="Done").click()
    expect(
        page.get_by_role("group", name="Filters").get_by_role(
            "button", name="Filter 1: Method is Dialysis (archived)", exact=True
        )
    ).to_be_visible()
    expect(page.get_by_text("Anti-HER2 prep 11b")).to_be_visible()
    expect(page.get_by_text("Anti-HER2 prep 12", exact=True)).to_have_count(0)
    checked(page)


def sheet_cell(page: Page, row: int, column: str) -> Locator:
    """A sheet's cell, by its row (0 the first under the headings) and its column's name."""
    headers = page.get_by_role("columnheader").all_text_contents()
    return page.locator(f'[data-cell="{row}:{headers.index(column)}"]')


def settled(page: Page) -> None:
    """Every change is checked."""
    expect(page.get_by_role("status").filter(has_text="checking")).to_have_count(0, timeout=15_000)
    page.wait_for_timeout(500)
    expect(page.get_by_role("status").filter(has_text="checking")).to_have_count(0, timeout=15_000)


def test_a_sheets_method_cell_is_a_dropdown_and_takes_a_pasted_code(
    open_as: Any, world: World
) -> None:
    made = prep(world, "Anti-HER2 prep 12", method=str(option("sec").entry.pk))
    page = open_as("editor", f"/projects/kinase-atlas/entities/?type={PREP}")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.get_by_role("button", name="Edit as sheet").click()
    page.get_by_role("grid", name="Editing preps as a sheet").wait_for()
    method = sheet_cell(page, 0, "Method")
    expect(method).to_have_text("Size exclusion")

    # Alt+Down opens its options, as a spreadsheet's dropdown cell does; typed, they narrow.
    method.click()
    page.keyboard.press("Alt+ArrowDown")
    box = page.get_by_role("combobox", name=f"Method, {made.hrid}")
    expect(box).to_be_focused()
    options = page.get_by_role("listbox", name="Purification methods")
    expect(options.get_by_role("option")).to_have_count(3)
    checked(page)
    box.fill("affin")
    expect(options.get_by_role("option")).to_have_count(1)
    page.keyboard.press("Enter")
    expect(method).to_have_text("Protein A affinity")

    # A pasted code names its option, as its label does.
    polishing = sheet_cell(page, 0, "Polishing")
    browser = page.context.browser
    if browser is not None and browser.browser_type.name == "firefox":
        # Firefox hands a script's paste event no data: typed, as the sheet's test does.
        polishing.click()
        page.keyboard.type("dialysis")
        page.keyboard.press("Escape")
        page.keyboard.press("Tab")
    else:
        polishing.click()
        polishing.evaluate(
            """(el) => {
                const data = new DataTransfer();
                data.setData("text/plain", "dialysis");
                const init = { clipboardData: data, bubbles: true, cancelable: true };
                el.dispatchEvent(new ClipboardEvent("paste", init));
            }"""
        )
    settled(page)
    expect(page.get_by_role("region", name=re.compile("problems? to put right"))).to_have_count(0)
    page.get_by_role("button", name="Review and save").click()
    dialog = page.get_by_role("alertdialog", name="Save 1 row?")
    expect(dialog).to_contain_text("Size exclusion")
    expect(dialog).to_contain_text("Protein A affinity")
    expect(dialog).to_contain_text("Dialysis")
    dialog.get_by_role("textbox", name="Reason").fill("Polished by dialysis")
    dialog.get_by_role("button", name="Save 1 row").click()
    expect(dialog).to_be_hidden()
    assert str(values_of(made)["method"]) == str(option("protein_a").entry.pk)
    assert [str(i) for i in values_of(made)["polishing"]] == [str(option("dialysis").entry.pk)]


def test_a_sheets_cell_opens_on_its_own_option_behind_fifty_that_partly_match(
    open_as: Any, world: World
) -> None:
    """A core's sixty Ni-NTA columns, each with "Ni-NTA affinity" in its label, come before
    the plain one in the list: the cell of a prep that names the plain one shows it first,
    chosen, though a search for its label gives fifty others."""
    curator = registrar(world)
    registry = Registry.default()
    for n in range(1, 61):
        lists.add(
            curator, registry, METHOD, {"code": f"ni_nta_{n}", "label": f"Ni-NTA affinity, {n} mL"}
        )
    imac = lists.add(curator, registry, METHOD, {"code": "imac", "label": "Ni-NTA affinity"})
    made = prep(world, "Anti-HER2 prep 14", method=str(imac.entry.pk))
    page = open_as("editor", f"/projects/kinase-atlas/entities/?type={PREP}")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.get_by_role("button", name="Edit as sheet").click()
    page.get_by_role("grid", name="Editing preps as a sheet").wait_for()
    method = sheet_cell(page, 0, "Method")
    expect(method).to_have_text("Ni-NTA affinity")
    method.click()
    page.keyboard.press("Alt+ArrowDown")
    box = page.get_by_role("combobox", name=f"Method, {made.hrid}")
    options = page.get_by_role("listbox", name="Purification methods")
    own = options.get_by_role("option").first
    expect(own).to_have_text("Ni-NTA affinity imac")
    expect(own).to_have_attribute("aria-selected", "true")
    expect(box).to_have_attribute("aria-activedescendant", own.get_attribute("id") or "")
    # Enter keeps it, as it was. Checked once its list closes: it scrolls, and the input
    # keeps focus (aria-activedescendant), as the combo box pattern has it.
    page.keyboard.press("Enter")
    expect(method).to_have_text("Ni-NTA affinity")
    checked(page)


def test_a_projects_records_move_off_a_superseded_option(open_as: Any, world: World) -> None:
    curator = registrar(world)
    registry = Registry.default()
    wrong = lists.add(curator, registry, METHOD, {"code": "protien_g", "label": "Protein G (typo)"})
    right = lists.add(curator, registry, METHOD, {"code": "protein_g", "label": "Protein G"})
    made = prep(world, "Anti-TNF prep 3", method=str(wrong.entry.pk))
    entries.supersede(
        curator,
        wrong.entry,
        right.entry,
        expected_revision=wrong.entry.revision,
        reason="Added twice, once misspelled",
    )

    # The project's Admins are told, and the notice opens the option's page for the project.
    notice = Notification.objects.get(recipient=world.users["admin"])
    assert notice.title == "Purification method “Protein G (typo)” was superseded by “Protein G”"
    page = open_as("admin", notice.path)
    expect(
        page.get_by_role("heading", level=1, name=re.compile(r"Protein G \(typo\)"))
    ).to_be_visible()
    expect(page.get_by_role("note")).to_contain_text("Dropdowns offer Protein G instead")
    checked(page)
    move = page.get_by_role("button", name="Move Kinase Atlas’s records")
    move.click()
    expect(reason(page)).to_be_focused()
    reason(page).fill("Protein G (typo) was a duplicate")
    move.click()
    expect(
        page.get_by_text(re.compile("Moved 1 of Kinase Atlas’s records to Protein G"))
    ).to_be_visible()
    assert str(values_of(made)["method"]) == str(right.entry.pk)
    checked(page)
