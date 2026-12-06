# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A notebook template's editions (ADR 0335) in real browsers: a Template manager drafts the
next edition of the one in use, changes it and compares it with the one before; once it's
signed it's in use, an entry started from the earlier edition says so and keeps its own,
and retiring the edition in use takes a reason. A retired template is found under Retired
with why, and drafted again. Under Regulated QC, a draft returned for
correction is changed with a reason and sent to its approver to sign. Each page passes axe,
in light and dark, and fits a phone's width without moving once it's shown."""

import datetime as dt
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
from test_browser_notebook import fits_a_phone, notebook
from test_notebook_entries import prose, section
from test_notebook_templates import APPROVER, MANAGER, choose_template
from test_signatures import signed

from iki_plugin_iki__core.models import NotebookTemplate
from iki_server.entities import notebook_templates, notebooks
from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

SHIFTS = """() => performance.getEntriesByType('layout-shift')
    .filter((e) => !e.hadRecentInput).reduce((sum, e) => sum + e.value, 0)"""


def grant(world: World, who: str, *held: str) -> None:
    """Granted here, not through the API: its test client can't run beside Playwright's."""
    for role in held:
        LabRoleGrant.objects.create(
            membership=world.project.memberships.get(user=world.users[who]),
            role=role,
            granted_by=world.users["org_admin"],
        )
    permissions.forget(world.users[who])


def transfer(world: World, who: str) -> NotebookTemplate:
    made = entities.create(
        world.users[who],
        notebook_templates.TYPE,
        world.project,
        {
            "title": "Western blot transfer",
            "entry_kind": "experiment",
            "body": [
                section("Transfer"),
                prose("Transfer to nitrocellulose at 100 V for 60 min, on ice."),
                {"kind": "prompt", "prompt_label": "Blocking buffer"},
            ],
        },
    )
    return NotebookTemplate.objects.get(pk=made.entity.pk)


def now(pk: Any) -> dict[str, Any]:
    return entities.current_values(entities.specific(Entity.objects.get(pk=pk)))


def unmoved(page: Page, engine: str) -> None:
    """Nothing moved once it was shown: Chromium alone reports layout shifts."""
    if engine == "chromium":
        assert page.evaluate(SHIFTS) == 0


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_template_manager_drafts_compares_publishes_and_retires_an_edition(
    open_as: Any, world: World, color_scheme: str, browser_name: str
) -> None:
    notebook(world)
    choose_template(world)
    grant(world, "admin", MANAGER)
    first = transfer(world, "admin")
    signed(world, "admin", str(first.pk), "signed", field="review")
    first.refresh_from_db()
    started = notebook_templates.start_from(
        world.users["editor"],
        first,
        world.project,
        notebooks.Start(
            "ABL1 knockdown lysates, blot 1", dt.date(2026, 12, 1), notebooks.ENTRY, None
        ),
    )
    templates = f"/projects/{world.project.slug}/notebook/templates/"

    page = open_as("admin", f"{templates}{first.hrid}/", color_scheme)
    table = page.get_by_role("table", name="Editions")
    expect(table.get_by_role("row")).to_have_count(2)
    expect(table).to_contain_text("Edition 1 (this one)")
    expect(table).to_contain_text("Current")
    card = page.get_by_role("region", name=re.compile("^Western blot transfer"))
    expect(card).to_contain_text("Published by its author: entries start from this edition.")
    unmoved(page, browser_name)
    assert_clean(page)

    card.get_by_role("button", name="Draft the next edition").click()
    dialog = page.get_by_role("alertdialog", name="Draft edition 2 of “Western blot transfer”?")
    expect(dialog).to_contain_text("Until it’s published, entries keep starting from edition 1.")
    assert_clean(page)
    dialog.get_by_role("button", name="Draft it").click()
    page.wait_for_url(re.compile(r"/notebook/templates/NBT-\d+/\?edit=true$"))
    second = NotebookTemplate.objects.exclude(pk=first.pk).get(owner_project=world.project)
    editor = page.get_by_role("region", name="Editing Western blot transfer")
    editor.get_by_role("textbox", name="What to record").fill("Blocking buffer and time")
    editor.get_by_role("button", name="Save template").click()
    page.wait_for_url(re.compile(rf"/notebook/templates/{second.hrid}/$"))
    card = page.get_by_role("region", name=re.compile("^Western blot transfer"))
    expect(card).to_contain_text("Edition 2")
    expect(card.get_by_role("link", name="Sign it to publish it")).to_have_attribute(
        "href", f"/entities/{second.hrid}/"
    )
    expect(page.get_by_role("table", name="Editions").get_by_role("row")).to_have_count(3)
    assert_clean(page)

    card.get_by_role("link", name="What changed since edition 1").click()
    page.wait_for_url(re.compile(rf"/{second.hrid}/compare/\?from={first.hrid}$"))
    diff = page.get_by_role("list", name="Differences, block by block")
    expect(diff.get_by_role("listitem")).to_have_count(1)
    expect(diff).to_contain_text("Edited")
    expect(diff).to_contain_text("and time")
    expect(page.get_by_role("main")).to_contain_text(
        "Its title, the entries it starts and its protocol are the same."
    )
    page.get_by_role("checkbox", name="Show unchanged blocks too").check()
    expect(diff.get_by_role("listitem")).to_have_count(3)
    unmoved(page, browser_name)
    assert_clean(page)
    fits_a_phone(page)
    page.set_viewport_size({"width": 1280, "height": 900})

    # Its author signs it on its record's page: here, as if back from the identity provider.
    signed(world, "admin", str(second.pk), "signed", field="review")
    page.goto(f"{templates}{second.hrid}/")
    table = page.get_by_role("table", name="Editions")
    expect(table.get_by_role("row", name=re.compile("^Edition 2"))).to_contain_text("Current")
    expect(table.get_by_role("row", name=re.compile("^Edition 1"))).to_contain_text("Superseded")
    assert_clean(page)

    # The entry started from edition 1 keeps it, and says which one is in use now.
    entry = open_as("editor", f"/entities/{Entity.objects.get(pk=started.entity.pk).hrid}/")
    place = entry.get_by_role("region", name="In the notebook")
    expect(
        place.get_by_role("link", name=f"{first.hrid} · Western blot transfer, edition 1")
    ).to_be_visible()
    expect(place).to_contain_text(
        f"Edition 2 is in use now: new entries start from {second.hrid}. "
        "This entry keeps the edition it started from."
    )
    assert_clean(entry)
    entry.context.close()

    page.get_by_role("button", name="Retire").click()
    dialog = page.get_by_role("alertdialog", name="Retire edition 2 of “Western blot transfer”?")
    dialog.get_by_role("button", name="Retire it").click()
    expect(dialog.get_by_text("Say why it’s retired: it’s kept in its history.")).to_be_visible()
    assert_clean(page)
    dialog.get_by_role("textbox", name="Reason").fill(
        "Transfers move to the iBlot 3 dry-transfer SOP from January."
    )
    dialog.get_by_role("button", name="Retire it").click()
    expect(dialog).to_have_count(0)
    card = page.get_by_role("region", name=re.compile("^Western blot transfer"))
    expect(card.get_by_role("heading", level=2)).to_contain_text("Retired")
    expect(card.get_by_role("button", name="Use template")).to_have_count(0)
    assert_clean(page)
    fits_a_phone(page)
    assert now(second.pk)["availability"] == "retired"


def test_a_returned_draft_edition_is_changed_with_a_reason_and_approved_independently(
    open_as: Any, world: World
) -> None:
    notebook(world, "regulated_qc")
    choose_template(world, "regulated_qc")
    grant(world, "editor", MANAGER, APPROVER)
    grant(world, "admin", APPROVER)
    draft = transfer(world, "editor")
    signed(world, "editor", str(draft.pk), "submitted", field="review")

    # Its approver is sent to the record's page to sign.
    page = open_as("admin", f"/projects/{world.project.slug}/notebook/templates/{draft.hrid}/")
    card = page.get_by_role("region", name=re.compile("^Western blot transfer"))
    expect(card).to_contain_text("Submitted.")
    expect(card.get_by_role("link", name="Review it and sign its approval")).to_have_attribute(
        "href", f"/entities/{draft.hrid}/"
    )
    assert_clean(page)
    # Where it's signed: its record's page shows the form as it's signed.
    card.get_by_role("link", name="Review it and sign its approval").click()
    page.wait_for_url(re.compile(rf"/entities/{draft.hrid}/$"))
    form = page.get_by_role("region", name="Blank form")
    expect(form).to_contain_text("Edition 1 of Western blot transfer")
    expect(form).to_contain_text("Submitted.")
    expect(form).to_contain_text("Blocking buffer")
    assert_clean(page)
    page.context.close()

    signed(
        world,
        "admin",
        str(draft.pk),
        "recorded",
        field="review",
        reason="Say which blocking buffer: BSA or milk.",
    )
    page = open_as("editor", f"/projects/{world.project.slug}/notebook/templates/{draft.hrid}/")
    card = page.get_by_role("region", name=re.compile("^Western blot transfer"))
    expect(card.get_by_role("heading", level=2)).to_contain_text("Returned")
    expect(card).to_contain_text("Returned for correction.")
    card.get_by_role("button", name="Edit", exact=True).click()
    editor = page.get_by_role("region", name="Editing Western blot transfer")
    editor.get_by_role("textbox", name="What to record").fill("Blocking buffer (5% BSA or milk)")
    editor.get_by_role("button", name="Save template").click()
    expect(
        editor.get_by_text("It was returned for correction: say what you changed and why.")
    ).to_be_visible()
    assert_clean(page)
    editor.get_by_role("textbox", name="Reason for these changes").fill(
        "Named the blocking buffers, as the approver asked."
    )
    editor.get_by_role("button", name="Save template").click()
    expect(editor).to_have_count(0)
    expect(card).to_contain_text("Blocking buffer (5% BSA or milk)")
    expect(card.get_by_role("link", name="Sign it and submit it")).to_be_visible()
    assert_clean(page)
    fits_a_phone(page)
    assert now(draft.pk)["body"][2]["prompt_label"] == "Blocking buffer (5% BSA or milk)"


RETIRED_WHY = (
    "ADP-Glo kit discontinued at our supplier; assay moves to Kinase-Glo Max (SOP change CC-2291)."
)


def kinase_assay(world: World, who: str) -> tuple[NotebookTemplate, NotebookTemplate]:
    """A kinase assay's blank form, published as edition 1 and then edition 2."""
    made = entities.create(
        world.users[who],
        notebook_templates.TYPE,
        world.project,
        {
            "title": "Kinase activity assay (ADP-Glo)",
            "entry_kind": "experiment",
            "body": [
                section("Enzyme lot and dilution"),
                prose("Dilute PKA catalytic subunit to 2 nM in kinase buffer."),
                {"kind": "prompt", "prompt_label": "Luminescence (RLU)"},
            ],
        },
    )
    first = NotebookTemplate.objects.get(pk=made.entity.pk)
    signed(world, who, str(first.pk), "signed", field="review")
    first.refresh_from_db()
    drafted = notebook_templates.new_draft(
        world.users[who],
        first,
        first.revision,
        {"body": [section("Enzyme lot and dilution"), prose("Read signal-to-background.")]},
    )
    signed(world, who, str(drafted.entity.pk), "signed", field="review")
    return first, NotebookTemplate.objects.get(pk=drafted.entity.pk)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_retired_template_is_found_under_retired_with_why_and_drafted_again(
    open_as: Any, world: World, color_scheme: str, browser_name: str
) -> None:
    notebook(world)
    choose_template(world)
    grant(world, "admin", MANAGER)
    first, second = kinase_assay(world, "admin")
    templates = f"/projects/{world.project.slug}/notebook/templates/"
    who = world.users["admin"].get_full_name()

    # Its Template manager retires the edition in use, with the lab's reason.
    page = open_as("admin", f"{templates}{second.hrid}/", color_scheme)
    card = page.get_by_role("region", name=re.compile("^Kinase activity assay"))
    card.get_by_role("button", name="Retire").click()
    dialog = page.get_by_role("alertdialog", name=re.compile("^Retire edition 2 of"))
    dialog.get_by_role("textbox", name="Reason").fill(RETIRED_WHY)
    dialog.get_by_role("button", name="Retire it").click()
    expect(dialog).to_have_count(0)
    # Its page says when, by whom and why first, and offers a new edition.
    expect(card.get_by_role("heading", level=2)).to_contain_text("Retired")
    note = card.locator(".nb-publishing")
    expect(note).to_contain_text(re.compile(rf"Retired on .+ by {re.escape(who)}\."))
    expect(note).to_contain_text(f"Reason: {RETIRED_WHY}")
    expect(card.get_by_role("button", name="Draft a new edition")).to_be_visible()
    expect(card.get_by_role("button", name="Use template")).to_have_count(0)
    assert_clean(page)
    fits_a_phone(page)
    page.set_viewport_size({"width": 1280, "height": 900})

    # It's gone from those in use, and found under Retired, and by a search.
    page.goto(templates)
    library = page.get_by_role("main")
    expect(library.get_by_text("No templates yet.")).to_be_visible()
    library.get_by_role("combobox", name="Show").select_option("retired")
    page.wait_for_url(re.compile(r"/notebook/templates/\?show=retired$"))
    expect(library.get_by_role("heading", name="Retired templates")).to_be_visible()
    row = library.get_by_role("row", name=re.compile("Kinase activity assay"))
    expect(row).to_contain_text("Retired")
    expect(row).to_contain_text(f"Reason: {RETIRED_WHY}")
    expect(row.get_by_role("button")).to_have_count(0)
    unmoved(page, browser_name)
    assert_clean(page)
    fits_a_phone(page)
    page.set_viewport_size({"width": 1280, "height": 900})
    library.get_by_role("combobox", name="Show").select_option("in_use")
    library.get_by_role("searchbox", name="Find templates by ID or title").fill(first.hrid)
    library.get_by_role("button", name="Find").click()
    expect(library.get_by_role("row", name=re.compile("Kinase activity assay"))).to_contain_text(
        "Retired"
    )
    assert_clean(page)

    # Opened from there, it drafts a new edition: the lab's replacement form.
    library.get_by_role("link", name="Kinase activity assay (ADP-Glo)").click()
    page.wait_for_url(re.compile(rf"/notebook/templates/{second.hrid}/$"))
    page.get_by_role("button", name="Draft a new edition").click()
    dialog = page.get_by_role("alertdialog", name=re.compile("^Draft edition 3 of"))
    expect(dialog).to_contain_text("Edition 2 stays retired")
    assert_clean(page)
    dialog.get_by_role("button", name="Draft it").click()
    page.wait_for_url(re.compile(r"/notebook/templates/NBT-\d+/\?edit=true$"))
    third = NotebookTemplate.objects.get(
        owner_project=world.project, original_template=first, pk__gt=second.pk
    )
    assert now(third.pk)["review"] == "recorded"
    assert now(second.pk)["availability"] == "retired"
