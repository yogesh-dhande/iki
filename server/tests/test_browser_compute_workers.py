# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Compute → Workers in real browsers (ADR 0348, 0404): a plate reader's collector in Lab 3
has registered, with a token another Compute admin made, and waits for approval. A Compute
admin compares the fingerprint it printed with Iki's, refuses one that differs, and
approves it with a reason, from the keyboard. A PC that went quiet for a lab move is
released from quarantine with a reason. A Compute admin makes a self-hosted token, the only
kind the page makes, and the machines from it wait for someone else's approval. An admin
who is also an Organization admin lowers the cap below the approved count, and is told the
approved ones stay. Each passes axe in both themes, keeps its targets at least 24 pixels
and fits a phone's width."""

from datetime import timedelta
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

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.org.models import OrgRole, OrgRoleAssignment
from iki_server.runs import workers
from iki_server.runs.models import RegistrationToken, Worker, WorkerAdmission, WorkerFleet

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
SIZES = [(390, 844), (1440, 900)]
FINGERPRINT = "q3J8mZp1Xc7Vb2Nw5Ty9Rk4Lh6Gd0Fs8Ae3Uo1Ii7Pe"
OTHER = "Z9J8mZp1Xc7Vb2Nw5Ty9Rk4Lh6Gd0Fs8Ae3Uo1Ii7Pe"
REASON = "Matched the fingerprint on the plate reader PC; change CC-2291."


def grace() -> User:
    """A second Compute admin, who made Lab 3's tokens."""
    user, made = User.objects.get_or_create(
        email="grace@example.com", defaults={"name": "Grace Hopper"}
    )
    if made:
        OrgRoleAssignment.objects.create(user=user, role=OrgRole.COMPUTE_ADMIN)
    return user


def machine(
    world: World,
    name: str,
    fingerprint: str,
    admission: str,
    *,
    by: User | None = None,
    **fields: Any,
) -> Worker:
    """A self-hosted machine from a Lab 3 collector token, as it registered: Grace's token,
    unless ``by`` made it."""
    token, _ = workers.create_registration(
        label="Lab 3 plate readers",
        tier="self_hosted",
        by=by or grace(),
        scope=workers.make_scope([world.team.pk], []),
        labels=["lab-3", "envision"],
        collection_only=True,
    )
    worker = Worker.objects.create(
        name=name,
        tier="self_hosted",
        collection_only=True,
        registration=token,
        admission=admission,
        key_fingerprint=fingerprint,
        key_created_at=fields.pop("key_created_at", None),
        hostname=f"LAB3-{name.upper()}",
        operating_system="windows",
        source_ip="10.20.3.41",
        version="0.9.2",
        labels=["envision", "lab-3"],
        **fields,
    )
    worker.teams.set([world.team])
    return worker


def fits(page: Page) -> None:
    for width, height in SIZES:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("() => new Promise((done) => requestAnimationFrame(() => done(true)))")
        assert page.evaluate(NO_SIDEWAYS_SCROLL), (width, height)
    page.set_viewport_size({"width": 1440, "height": 900})


def big_enough(page: Page, *names: str) -> None:
    """WCAG 2.5.8: each control is a 24 pixel target at least."""
    for name in names:
        box = page.get_by_role("button", name=name, exact=True).bounding_box()
        assert box is not None and box["width"] >= 24 and box["height"] >= 24, (name, box)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_compute_admin_compares_the_fingerprint_and_approves_a_machine(
    open_as: Any, world: World, color_scheme: str
) -> None:
    pending = machine(world, "pr12", FINGERPRINT, WorkerAdmission.PENDING)
    page = open_as("compute_admin", "/admin/compute/workers/", color_scheme)
    workers_card = page.get_by_role("region", name="Workers")
    # The card has a status of its own for the cap on self-hosted workers, which can still
    # be loading when the list and the machines waiting for approval are in.
    waiting = workers_card.get_by_role("status").filter(has_text="waiting for approval")
    expect(waiting).to_contain_text("1 machine is waiting for approval.")
    fits(page)
    assert_clean(page)
    workers_card.get_by_role("link", name="Show it").click()
    page.wait_for_url("**/admin/compute/workers/?state=pending")
    row = workers_card.get_by_role("row", name="pr12")
    expect(row).to_contain_text("Pending approval")
    expect(row).to_contain_text("Instrument collection only")
    big_enough(page, "Approve pr12", "Reject pr12", "Revoke pr12")

    # From the keyboard: the row's Approve, then Enter.
    row.get_by_role("button", name="Approve pr12").press("Enter")
    dialog = page.get_by_role("dialog", name="Approve pr12?")
    expect(dialog).to_contain_text("iki-collector status")
    shown = dialog.locator(".fingerprint")
    expect(shown).to_have_text(FINGERPRINT)
    # In groups of four, to read out, and copied whole.
    assert shown.locator("span").count() == 11
    assert_clean(page)

    # Another machine's fingerprint, pasted: Approve can't be pressed, and says why, so
    # nothing is sent.
    pasted = dialog.get_by_role("textbox", name="Fingerprint the machine shows (optional)")
    pasted.fill(OTHER)
    mismatch = (
        "They don’t match, so it can’t be approved. Check you pasted all of it, or reject "
        "the machine."
    )
    expect(dialog.get_by_role("status").filter(has_text="match")).to_have_text(mismatch)
    dialog.get_by_role("textbox", name="Why approve it?").fill(REASON)
    approve = dialog.get_by_role("button", name="Approve", exact=True)
    expect(approve).to_have_attribute("aria-disabled", "true")
    expect(approve).to_have_accessible_description(mismatch)
    # Exercise the click handler even though Playwright won't activate an aria-disabled
    # button. Dispatch the click on the button without sampling its position mid-layout.
    approve.dispatch_event("click")
    pasted.press("Enter")
    expect(dialog).to_be_visible()
    pending.refresh_from_db()
    assert pending.admission == WorkerAdmission.PENDING
    assert_clean(page)

    pasted.fill(FINGERPRINT)
    expect(dialog.get_by_role("status").filter(has_text="match")).to_have_text("They match.")
    expect(approve).to_be_enabled()
    approve.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Approved pr12. It can take work now.")).to_be_visible()
    pending.refresh_from_db()
    assert pending.admission == WorkerAdmission.APPROVED
    event = AuditEvent.objects.get(action="worker.approved", target_id=str(pending.pk))
    assert (event.actor, event.data["reason"], event.data["fingerprint"]) == (
        world.users["compute_admin"],
        REASON,
        FINGERPRINT,
    )
    expect(workers_card.get_by_text("No machines are waiting for approval.")).to_be_visible()
    assert_clean(page)
    page.context.close()


def test_a_quiet_machine_is_released_from_quarantine_with_a_reason(
    open_as: Any, world: World
) -> None:
    quiet = machine(
        world,
        "hplc7",
        FINGERPRINT,
        WorkerAdmission.QUARANTINED,
        key_created_at="2026-08-01T09:00:00Z",
        duplicate_key_at="2026-11-02T10:00:00Z",
    )
    Worker.objects.filter(pk=quiet.pk).update(last_seen_at=quiet.registered_at - timedelta(days=40))
    OrgRoleAssignment.objects.create(user=world.users["compute_admin"], role=OrgRole.AUDITOR)
    page = open_as("compute_admin", "/admin/compute/workers/?state=quarantined")
    row = page.get_by_role("region", name="Workers").get_by_role("row", name="hplc7")
    expect(row).to_contain_text("Quarantined")
    expect(row).to_contain_text("Key seen on two hosts")
    expect(row).to_contain_text("Machine key")
    expect(row.get_by_role("button", name="Approve hplc7")).to_have_count(0)
    expect(row.get_by_role("link", name="Audit log for hplc7")).to_have_attribute(
        "href", f"/admin/audit/?record_type=worker&target={quiet.pk}"
    )
    big_enough(page, "Release hplc7", "Revoke hplc7")
    assert_clean(page)

    row.get_by_role("button", name="Release hplc7").click()
    dialog = page.get_by_role("dialog", name="Release hplc7 from quarantine?")
    expect(dialog).to_contain_text("Its key was used from two hosts at once")
    dialog.get_by_role("button", name="Release", exact=True).click()
    field = dialog.get_by_role("textbox", name="Why release it?")
    expect(field).to_be_focused()
    assert_clean(page)
    field.fill("Instrument PC was off for the lab move.")
    dialog.get_by_role("button", name="Release", exact=True).click()
    expect(page.get_by_text("Released hplc7. It can take work again.")).to_be_visible()
    quiet.refresh_from_db()
    assert quiet.admission == WorkerAdmission.APPROVED
    event = AuditEvent.objects.get(action="worker.released")
    assert event.data["reason"] == "Instrument PC was off for the lab move."

    # Its entries in the audit log, where an Auditor reads them.
    page.goto(f"/admin/audit/?record_type=worker&target={quiet.pk}")
    expect(page.get_by_text("Released a worker from quarantine: hplc7")).to_be_visible()
    page.context.close()


def test_a_compute_admin_makes_self_hosted_tokens_and_leaves_their_machines_to_another(
    open_as: Any, world: World
) -> None:
    me = world.users["compute_admin"]
    machine(world, "pr21", FINGERPRINT, WorkerAdmission.PENDING, by=me)
    machine(world, "pr22", OTHER, WorkerAdmission.PENDING)
    page = open_as("compute_admin", "/admin/compute/workers/")
    tokens = page.get_by_role("region", name="Registration tokens")
    expect(tokens).to_contain_text("iki-server create_registration_token")
    # Only a self-hosted token is made here: no tier to choose, nothing approved unattended.
    expect(tokens.get_by_role("combobox", name="Tier")).to_have_count(0)
    expect(tokens.get_by_role("checkbox", name="Automatically approve workers")).to_have_count(0)

    workers_card = page.get_by_role("region", name="Workers")
    mine = workers_card.get_by_role("row", name="pr21")
    expect(mine).to_contain_text("Another Compute admin approves it")
    expect(mine.get_by_role("button", name="Approve pr21")).to_have_count(0)
    expect(mine.get_by_role("button", name="Reject pr21")).to_be_visible()
    expect(
        workers_card.get_by_role("row", name="pr22").get_by_role("button", name="Approve pr22")
    ).to_be_visible()
    fits(page)
    assert_clean(page)

    tokens.get_by_role("textbox", name="What it’s for").fill("Lab 3 HPLC PCs")
    tokens.get_by_role("checkbox", name=world.team.name, exact=True).click()
    tokens.get_by_role("button", name="Make token").click()
    expect(tokens.get_by_text("Copy the token now.")).to_be_visible()
    made = RegistrationToken.objects.get(label="Lab 3 HPLC PCs")
    assert (made.tier, made.auto_approve, made.created_by) == ("self_hosted", False, me)
    assert list(made.teams.all()) == [world.team]
    assert_clean(page)
    page.context.close()


def test_lowering_the_cap_says_the_approved_machines_stay(open_as: Any, world: World) -> None:
    OrgRoleAssignment.objects.create(user=world.users["compute_admin"], role=OrgRole.ORG_ADMIN)
    for n in range(3):
        machine(world, f"pc{n}", f"{FINGERPRINT[:-1]}{n}", WorkerAdmission.APPROVED)
    page = open_as("compute_admin", "/admin/compute/workers/")
    workers_card = page.get_by_role("region", name="Workers")
    expect(workers_card).to_contain_text("Approved self-hosted workers: 3, no cap.")
    big_enough(page, "Change cap")
    workers_card.get_by_role("button", name="Change cap").click()
    dialog = page.get_by_role("dialog", name="Cap self-hosted workers")
    field = dialog.get_by_role("textbox", name="Most approved self-hosted workers (optional)")
    field.fill("2")
    expect(dialog.get_by_role("status")).to_contain_text(
        "3 self-hosted workers are approved now, more than 2. They stay approved"
    )
    assert_clean(page)
    dialog.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Capped self-hosted workers at 2.")).to_be_visible()
    expect(workers_card).to_contain_text("Approved self-hosted workers: 3 of at most 2.")
    assert WorkerFleet.objects.get().max_self_hosted == 2
    assert Worker.objects.filter(admission=WorkerAdmission.APPROVED).count() == 3
    assert AuditEvent.objects.get(action="worker_fleet.limit_changed").data == {
        "before": None,
        "after": 2,
    }
    assert_clean(page)
    page.context.close()
