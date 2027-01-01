# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Bench work from a notebook entry's step (ADR 0335) in real browsers: an author draws a
lysate for a step from the step's own menu, the draw is listed under the step and in the
tube's ledger once, and the step's analysis is launched through the run form, which says
which step it's for and records the run against it. The step's samples go to a core on a
request made and sent from the request's form, and the step lists where they are. Each page
passes axe, in both themes, and fits a phone's width."""

import re
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

import pytest
from org_world import World
from playwright.sync_api import expect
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
from test_browser_notebook import document, fits_a_phone, notebook, protocol_entry

from iki_server.amounts import services as amounts
from iki_server.amounts.models import Amount, Movement
from iki_server.entities import notebook_steps, notebooks, requests
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, NotebookStepWork
from iki_server.org.models import Project
from iki_server.runs.models import ActionRun

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

ASK = "acme/protein.AssayRequest"


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_author_draws_stock_for_a_step_and_launches_its_analysis(
    open_as: Any, world: World, color_scheme: str
) -> None:
    notebook(world)
    entry = protocol_entry(world, recorded=False)
    editor = world.users["editor"]
    lysate = cast(
        "Entity",
        entities.create(
            editor,
            "acme/protein.Sample",
            world.project,
            {"label": "HEK293 P12 lysate"},
            amount={"value": "100", "unit": "uL"},
        ).entity,
    )
    abl1 = cast(
        "Entity",
        entities.create(
            editor, "acme/protein.Protein", world.project, {"sequence": "MKVLAAGG", "name": "ABL1"}
        ).entity,
    )
    page = open_as("editor", f"/entities/{entry.hrid}/", color_scheme)
    doc = document(page, entry.title)
    steps = doc.get_by_role("group", name=re.compile(r"^Protocol step"))
    expect(steps).to_have_count(3)

    # Stock for the first step, from the step itself.
    doc.get_by_role("button", name="Bench work: Thaw one vial on ice").click()
    page.get_by_role("menuitem", name="Draw stock…").click()
    choose = page.get_by_role("alertdialog", name="Draw stock for this step")
    choose.get_by_role("combobox", name=re.compile("^Draw from")).fill(lysate.hrid)
    page.get_by_role("option", name=re.compile(lysate.hrid)).click()
    assert_clean(page)
    choose.get_by_role("button", name="Continue").click()
    dialog = page.get_by_role("alertdialog", name=f"Draw from {lysate.hrid} for this step")
    expect(dialog).to_contain_text("For the step “Thaw one vial on ice”")
    dialog.get_by_role("textbox", name="How much").fill("10")
    dialog.get_by_role("textbox", name="Reason").fill("Lysate for the viability count")
    assert_clean(page)
    dialog.get_by_role("button", name="Draw").click()
    expect(page.get_by_text(f"{lysate.hrid} has 90 μL now.", exact=False)).to_be_visible()
    done = steps.nth(0).get_by_role("list", name="Done for this step")
    expect(done).to_contain_text(f"Drew 10 μL from {lysate.hrid}")
    assert Movement.objects.filter(entity=lysate, kind="drawn").count() == 1
    assert Amount.objects.get(entity=lysate).value == Decimal(90)
    (work,) = NotebookStepWork.objects.filter(entity_id=entry.pk)
    assert work.kind == "draw"
    # The editor goes on writing over the revision the draw made.
    expect(doc.get_by_role("status")).to_have_text("All saved.")
    assert_clean(page)
    fits_a_phone(page)
    page.set_viewport_size({"width": 1280, "height": 900})

    # The analysis for the second step, through the run form.
    doc.get_by_role("button", name="Bench work: Count with trypan blue").click()
    page.get_by_role("menuitem", name="Run an analysis…").click()
    page.wait_for_url(re.compile(rf"/projects/{world.project.slug}/runs/new/\?"))
    expect(page.get_by_role("note")).to_contain_text(
        f"For the step “Count with trypan blue” in {entry.hrid}"
    )
    page.get_by_role("combobox", name="Action").select_option(
        value="acme/protein.compute_properties"
    )
    picker = page.get_by_role("combobox", name="Protein", exact=True)
    picker.fill(abl1.hrid)
    page.get_by_role("option", name=re.compile(abl1.hrid)).first.click()
    assert_clean(page)
    page.get_by_role("button", name="Start run").click()
    page.wait_for_url(re.compile(r"/runs/RUN-\d+/$"))
    run = ActionRun.objects.get()
    page.get_by_text(f"Started {run.hrid}.").wait_for()
    assert NotebookStepWork.objects.get(entity_id=entry.pk, kind="run").run_id == run.pk
    assert_clean(page)
    page.context.close()

    # Back in the entry, the step lists the run it launched.
    page = open_as("editor", f"/entities/{entry.hrid}/", color_scheme)
    doc = document(page, entry.title)
    steps = doc.get_by_role("group", name=re.compile(r"^Protocol step"))
    expect(steps.nth(1).get_by_role("list", name="Done for this step")).to_contain_text(
        f"Started {run.hrid}"
    )
    assert_clean(page)
    fits_a_phone(page)


def test_a_reader_sees_what_each_step_did_and_records_nothing(open_as: Any, world: World) -> None:
    notebook(world)
    entry = protocol_entry(world, recorded=False)
    editor = world.users["editor"]
    lysate = cast(
        "Entity",
        entities.create(
            editor,
            "acme/protein.Sample",
            world.project,
            {"label": "HEK293 P12 lysate"},
            amount={"value": "100", "unit": "uL"},
        ).entity,
    )
    thaw = next(b for b in notebooks.draft(entry)[1] if b["kind"] == "step")
    step = notebook_steps.Step(entry, UUID(thaw["block_id"]))
    notebook_steps.draw(
        editor,
        step,
        lambda into: amounts.draw(
            editor,
            lysate,
            amounts.Given(Decimal(15), "uL"),
            used_in=into,
            step=step.block_id,
        ),
    )
    page = open_as("viewer", f"/entities/{entry.hrid}/")
    doc = document(page, entry.title)
    # A reader's entry is the document as written, each step with what it did.
    expect(doc.get_by_role("list", name="Done for this step")).to_contain_text(
        f"Drew 15 μL from {lysate.hrid}"
    )
    expect(doc.get_by_role("button", name=re.compile("^Bench work"))).to_have_count(0)
    assert_clean(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_author_sends_a_steps_samples_to_a_core_and_follows_them(
    open_as: Any, world: World, color_scheme: str
) -> None:
    notebook(world)
    entry = protocol_entry(world, recorded=False)
    editor = world.users["editor"]
    core = Project.objects.create(team=world.team, name="Protein Core", description="Assays")
    requests.set_intake(
        core, types=[ASK], from_registry=True, sources=[], by=world.users["org_admin"]
    )
    lysate = cast(
        "Entity",
        entities.create(
            editor, "acme/protein.Sample", world.project, {"label": "HEK293 P12 lysate"}
        ).entity,
    )
    page = open_as("editor", f"/entities/{entry.hrid}/", color_scheme)
    doc = document(page, entry.title)
    doc.get_by_role("button", name="Bench work: Count with trypan blue").click()
    page.get_by_role("menuitem", name="Send samples to a service…").click()
    page.wait_for_url(re.compile(rf"/projects/{world.project.slug}/entities/new/\?"))
    expect(page.get_by_role("note")).to_contain_text(
        f"For the step “Count with trypan blue” in {entry.hrid}"
    )
    # Only the kinds of request a service takes are offered for a step's samples.
    page.get_by_role("combobox", name="Type").fill("Assay")
    page.get_by_role("option", name="Assay request", exact=True).click()
    page.get_by_role("button", name="Continue").click()
    # Continue gives way to the form: its first field has the focus, not the page.
    title = page.get_by_role("textbox", name=re.compile("^Title"))
    expect(title).to_be_focused()
    assert page.evaluate("document.activeElement !== document.body")
    title.fill("Viability of the P12 lysate")
    page.get_by_role("button", name="Add Samples").click()
    page.get_by_role("combobox", name="Samples, item 1").fill(lysate.hrid)
    page.get_by_role("option", name=re.compile(lysate.hrid)).first.click()
    # The one core that takes assay requests is chosen.
    expect(page.get_by_role("radio", name=re.compile("^Protein Core"))).to_be_checked()
    assert_clean(page)
    fits_a_phone(page)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("button", name="Send to Protein Core").click()
    page.wait_for_url(re.compile(r"/entities/ARQ-\d+/$"))
    made = Entity.objects.get(type=ASK)
    page.get_by_text(f"Sent {made.hrid} to Protein Core.").wait_for()
    assert NotebookStepWork.objects.get(entity_id=entry.pk, kind="request").request_id == made.pk
    # The request names the step it came from, and its sample's line.
    lines = page.get_by_role("region", name="Samples")
    expect(lines).to_contain_text(f"Sent from the step “Count with trypan blue” in {entry.hrid}.")
    expect(lines).to_contain_text(lysate.hrid)
    assert_clean(page)
    page.context.close()

    # Back in the entry, the step lists the request and where its sample is.
    page = open_as("editor", f"/entities/{entry.hrid}/", color_scheme)
    doc = document(page, entry.title)
    steps = doc.get_by_role("group", name=re.compile(r"^Protocol step"))
    expect(steps.nth(1).get_by_role("list", name="Done for this step")).to_contain_text(
        f"Sent {made.hrid} to Protein Core: 1 expected"
    )
    assert_clean(page)
    fits_a_phone(page)
