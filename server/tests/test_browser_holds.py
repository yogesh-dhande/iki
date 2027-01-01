# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Holds (ADR 0321) and the guards that read them, in real browsers: QA withdraws a retain
tube after a fridge excursion, saying why, and its page says who held it, as which lab role,
why, what it stops and who lifts it. A draw from it and a transfer into it are refused in
the hold's own words; an analyst, who may not lift QA's hold, has no Lift; QA lifts it with
a reason, and it can be drawn from again. A batch QA holds isn't released: its guard says to
lift the hold first, and once QA has, it's released. By role, never by label (Firefox; see
test_browser.py), and each press is the browser's own pointer, as a person's is."""

import re
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Page, expect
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

from iki_server.amounts.models import Amount
from iki_server.audit.models import AuditEvent
from iki_server.entities import holding
from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

RETAIN_TUBE, TUBE, BATCH = (f"acme/protein.{t}" for t in ("RetainTube", "Tube", "Batch"))
#: A 2–8 °C fridge's alarm, as the deviation that withdrew its retains records it.
EXCURSION = "Fridge FR-04 (2–8 °C) alarmed at 14 °C for 3 h overnight; DEV-2026-041 open."
#: What QA found, lifting the hold.
CLEARED = "DEV-2026-041 closed: stability data cover 3 h at 14 °C. Retain fit for use."


def grant(world: World, **given: tuple[str, ...]) -> None:
    """Each person's lab roles in the Kinase Atlas, granted by its Admin."""
    for who, roles in given.items():
        membership = world.project.memberships.get(user=world.users[who])
        for role in roles:
            LabRoleGrant.objects.create(
                membership=membership, role=f"acme/protein.{role}", granted_by=world.users["admin"]
            )
        permissions.forget(world.users[who])


def made(world: World, type_name: str, values: dict[str, Any], **kw: Any) -> Entity:
    saved = entities.create(world.users["admin"], type_name, world.project, values, **kw)
    return Entity.objects.get(pk=saved.entity.pk)


def expected_refusals(page: Page) -> None:
    """Chromium and WebKit log a refusal the test expects as a failed load: that, and
    nothing else, is left out of the errors `assert_clean` looks for."""
    PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 422" not in e]


def banner(page: Page) -> Any:
    return page.get_by_role("region", name="On hold", exact=True)


def test_qa_holds_a_retain_tube_and_only_qa_lifts_it(open_as: Any, world: World) -> None:
    # The analyst draws at the bench; QA withdraws stock after a deviation.
    grant(world, editor=("analyst",), admin=("qa",))
    retain = made(world, RETAIN_TUBE, {"barcode": "RT-0417"}, amount={"value": 50, "unit": "uL"})
    stock = made(world, TUBE, {"barcode": "LB-0233"}, amount={"value": 200, "unit": "uL"})

    # At the bench, a draw from the retain begun before the hold.
    bench: Page = open_as("editor", f"/entities/{retain.hrid}/")
    volume = bench.get_by_role("region", name="Volume")
    volume.get_by_role("button", name="Draw").click()
    draw = bench.get_by_role("dialog", name=f"Draw from {retain.hrid}")
    draw.get_by_role("textbox", name="How much").fill("10")
    draw.get_by_role("textbox", name="Scan its label").fill("RT-0417")

    # QA puts it on hold, as QA, the one role they hold that does.
    qa: Page = open_as("admin", f"/entities/{retain.hrid}/")
    qa.get_by_role("button", name=f"More actions for {retain.hrid}").click()
    qa.get_by_role("menuitem", name="Put on hold…").click()
    holding_it = qa.get_by_role("alertdialog", name=f"Put {retain.hrid} on hold")
    holding_it.get_by_text("You hold it as QA, which decides who lifts the hold.").wait_for()
    # Not without a reason: the dialog says so, and focus goes to the reason.
    holding_it.get_by_role("button", name="Put on hold").click()
    expect(holding_it.get_by_role("alert").first).to_have_text("Check the highlighted fields.")
    reason = holding_it.get_by_role("textbox", name="Reason")
    expect(reason).to_be_focused()
    expect(reason).to_have_accessible_description(re.compile("^Say why it’s put on hold."))
    assert_clean(qa)
    holding_it.get_by_role("textbox", name="Reason").fill(EXCURSION)
    holding_it.get_by_role("button", name="Put on hold").click()
    qa.get_by_text(f"{retain.hrid} is on hold now.").wait_for()

    # Its page says who held it, as which role, why, what it stops and who lifts it.
    held = banner(qa)
    held.get_by_text(f"“{EXCURSION}”").wait_for()
    expect(held).to_contain_text("Put on hold by Admin, as QA, in the web app,")
    expect(held).to_contain_text(
        "It can’t be drawn from, transferred or split until its hold is lifted."
    )
    held.get_by_text("Lifted by QA.").wait_for()
    held.get_by_role("button", name="Lift hold").wait_for()
    assert_clean(qa)
    values = entities.current_values_of([retain])[retain.pk]
    assert (values["on_hold"], values["hold_reason"], values["held_as"]) == (
        True,
        EXCURSION,
        "acme/protein.qa",
    )

    # The draw begun before it is refused, in the hold's words.
    draw.get_by_role("button", name="Draw").click()
    draw.get_by_text(
        f"{retain.hrid} is on hold: {EXCURSION.rstrip('.')}. Until its hold is lifted, "
        "none of it can be drawn."
    ).wait_for()
    assert Amount.objects.get(entity=retain).value == 50
    expected_refusals(bench)
    assert_clean(bench)
    draw.get_by_role("button", name="Cancel").click()

    # The analyst sees the hold, and why, but may not lift QA's: no Lift. Nothing can be
    # taken from it, and the page says why.
    bench.reload()
    seen = banner(bench)
    seen.get_by_text(f"“{EXCURSION}”").wait_for()
    seen.get_by_text("Lifted by QA.").wait_for()
    assert seen.get_by_role("button", name="Lift hold").count() == 0
    for name in ("Draw", "Transfer", "Split into aliquots"):
        button = volume.get_by_role("button", name=name)
        expect(button).to_be_disabled()
        expect(button).to_have_accessible_description(
            "On hold. It can’t be drawn from, transferred or split until its hold is lifted."
        )
    bench.get_by_role("button", name=f"More actions for {retain.hrid}").click()
    menu = bench.get_by_role("menu", name=f"More actions for {retain.hrid}")
    menu.get_by_role("menuitem", name="Download audit trail (CSV)").wait_for()
    # It's on hold already: not put on hold again.
    assert menu.get_by_role("menuitem", name="Put on hold…").count() == 0
    bench.keyboard.press("Escape")
    assert_clean(bench)

    # Nor is anything transferred into it: refused, with the hold's reason.
    bench.goto(f"/entities/{stock.hrid}/")
    bench.get_by_role("region", name="Volume").get_by_role("button", name="Transfer").click()
    transfer = bench.get_by_role("dialog", name=f"Transfer from {stock.hrid}")
    transfer.get_by_role("textbox", name="To").fill(retain.hrid)
    transfer.get_by_role("textbox", name="How much").fill("20")
    transfer.get_by_role("button", name="Transfer").click()
    transfer.get_by_text(
        f"{retain.hrid} is on hold: {EXCURSION.rstrip('.')}. Until its hold is lifted, "
        "nothing is transferred out of it or into it."
    ).wait_for()
    expect(transfer.get_by_role("textbox", name="To")).to_have_attribute("aria-invalid", "true")
    assert Amount.objects.get(entity=stock).value == 200
    expected_refusals(bench)
    assert_clean(bench)
    bench.context.close()

    # QA lifts it, saying why: its banner goes, and it can be drawn from again.
    held.get_by_role("button", name="Lift hold").click()
    lifting = qa.get_by_role("dialog", name=f"Lift the hold on {retain.hrid}")
    expect(lifting).to_contain_text(f"Held by Admin, as QA, in the web app: “{EXCURSION}”.")
    lifting.get_by_role("button", name="Lift hold").click()
    expect(lifting.get_by_role("alert").first).to_have_text("Check the highlighted fields.")
    expect(lifting.get_by_role("textbox", name="Reason")).to_be_focused()
    lifting.get_by_text("Say why its hold is lifted.").wait_for()
    lifting.get_by_role("textbox", name="Reason").fill(CLEARED)
    lifting.get_by_role("button", name="Lift hold").click()
    qa.get_by_text(f"The hold on {retain.hrid} is lifted.").wait_for()
    expect(banner(qa)).to_have_count(0)
    expect(
        qa.get_by_role("region", name="Volume").get_by_role("button", name="Draw")
    ).to_be_enabled()
    assert_clean(qa)
    assert entities.current_values_of([retain])[retain.pk]["on_hold"] is False
    events = AuditEvent.objects.filter(
        target_id=str(retain.pk), action__in=["entity.put_on_hold", "entity.hold_lifted"]
    )
    assert [(e.action, e.actor_id, e.data["reason"]) for e in events.order_by("pk")] == [
        ("entity.put_on_hold", world.users["admin"].pk, EXCURSION),
        ("entity.hold_lifted", world.users["admin"].pk, CLEARED),
    ]
    qa.context.close()


def test_a_held_batch_isnt_released_till_qa_lifts_its_hold(open_as: Any, world: World) -> None:
    """A guard that reads the hold (ADR 0128, ADR 0321): QA held the batch while its purity
    result is looked into, so Released is refused, in the guard's words. Once QA lifts the
    hold, saying why, it's released."""
    grant(world, admin=("qa",))
    batch = made(world, BATCH, {"name": "L-12", "purity": 96.5, "result": "pass"})
    holding.hold(
        world.users["admin"],
        batch,
        "Purity by SEC-HPLC re-run pending: column lot changed mid-sequence.",
        expected_revision=batch.revision,
    )

    page: Page = open_as("admin", f"/entities/{batch.hrid}/")
    banner(page).get_by_text("Lifted by QA.").wait_for()
    states = page.get_by_role("region", name="States")
    states.get_by_text("Status: In testing").wait_for()
    # Released is the one state QA may set it to, and its guard refuses it: the control
    # says so, in the guard's words.
    set_status = states.get_by_role("button", name="Set Status")
    expect(set_status).to_have_attribute("aria-disabled", "true")
    expect(set_status).to_have_accessible_description(
        re.compile(r"Lift its hold, saying why, before releasing it\.")
    )
    assert_clean(page)

    banner(page).get_by_role("button", name="Lift hold").click()
    lifting = page.get_by_role("dialog", name=f"Lift the hold on {batch.hrid}")
    lifting.get_by_role("textbox", name="Reason").fill(
        "Re-run on the original column lot: 96.4% monomer, within specification."
    )
    lifting.get_by_role("button", name="Lift hold").click()
    page.get_by_text(f"The hold on {batch.hrid} is lifted.").wait_for()
    states.get_by_role("button", name="Set Status").click()
    dialog = page.get_by_role("dialog", name=f"Set Status of {batch.hrid}")
    dialog.get_by_role("radio", name=re.compile("^Released")).check()
    dialog.get_by_role("button", name="Set Status").click()
    page.get_by_text(f"{batch.hrid}’s Status is Released now.").wait_for()
    states.get_by_text("Status: Released").wait_for()
    assert_clean(page)
    page.context.close()
