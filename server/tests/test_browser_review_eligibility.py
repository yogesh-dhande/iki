# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Two review jobs in real browsers, start to finish (ADRs 0335, 0340).

Under Regulated QC, an author submits a note with no method, which a note doesn't need,
naming its reviewer and QA as they sign; the reviewer and QA find it in My work and sign
it through to release. A template manager names the template's approver on its draft
edition, which the approver can't read yet; once it's submitted, it's in the approver's
My work, and they approve it. Each page passes axe, keeps its targets 24 pixels at least,
and fits a phone's width."""

import re
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, expect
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
from test_browser_collection_rules import big_enough, fits, holds_still
from test_browser_review_assignments import choose, sign_in_again
from test_notebook_templates import APPROVER, MANAGER, choose_template
from test_signatures import provider, ready

from iki_plugin_iki__core.models import NotebookEntry, NotebookTemplate
from iki_server.entities import notebook_templates, notebooks
from iki_server.entities import services as entities
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant
from iki_server.reviews import choices
from iki_server.reviews.models import Assignment

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

AUTHOR = "iki/core.notebook_author"
REVIEWER = "iki/core.notebook_reviewer"
QA = "iki/core.notebook_qa"


def signing_at(world: World, fake_idp: Any) -> None:
    """Everyone signs again at the fake identity provider, with a second factor."""
    from allauth.socialaccount.models import SocialAccount

    from iki_server.accounts.models import IdentityProvider

    IdentityProvider.objects.all().delete()
    SocialAccount.objects.all().delete()
    found = provider(
        fake_idp.issuer,
        client_id=fake_idp.client_id,
        authorization_endpoint=fake_idp.discovery()["authorization_endpoint"],
    )
    found.client_secret = fake_idp.client_secret
    found.signing_assurance = "oidc_amr"
    found.signing_contexts = []
    found.save()
    ready(world, found)


def grant(world: World, **held: tuple[str, ...]) -> None:
    """Granted here, not through the API: its test client can't run beside Playwright's."""
    for who, roles in held.items():
        for role in roles:
            LabRoleGrant.objects.create(
                membership=world.project.memberships.get(user=world.users[who]),
                role=role,
                granted_by=world.users["org_admin"],
            )
        permissions.forget(world.users[who])


def signatures(page: Page) -> Locator:
    return page.get_by_role("region", name="Signatures")


def review_from_my_work(page: Page, hrid: str, stage: str) -> None:
    """Opens the review from My work → Reviews, where it's waiting."""
    inbox = page.get_by_role("list", name="Your reviews")
    row = inbox.get_by_role("listitem").filter(has_text=hrid)
    expect(row).to_contain_text(stage)
    assert_clean(page)
    fits(page)
    row.get_by_role("link").click()
    page.wait_for_url(re.compile(rf"/entities/{hrid}/.*#signatures$"))


def test_a_regulated_qc_note_is_signed_through_to_its_release(
    open_as: Any, world: World, fake_idp: Any
) -> None:
    signing_at(world, fake_idp)
    grant(world, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=notebooks.ENTRY,
        procedure="iki/core.notebook_review@4",
        flow="regulated_qc",
        binding={"author": AUTHOR, "reviewer": REVIEWER, "qa": QA},
    )
    made = entities.create(
        world.users["editor"],
        notebooks.ENTRY,
        world.project,
        {
            "title": "Plate reader lamp hours check, Dec",
            "body": [
                {
                    "kind": "prose",
                    "prose": [
                        {"text": "Lamp at 1,812 hours; the vendor replaces it at 2,000 hours."}
                    ],
                }
            ],
        },
    )
    note = NotebookEntry.objects.get(pk=made.entity.pk)
    assert note.entry_kind == "note"

    # The author signs it and submits it, naming its reviewer and QA: a note needs no method.
    page = open_as("editor", f"/entities/{note.hrid}/", "light", "UTC")
    holds_still(page, "Signatures")
    expect(page.get_by_role("region", name="Method")).to_have_count(0)
    sign = signatures(page).get_by_role("button", name="Sign: Authorship")
    expect(sign).to_be_enabled()
    sign.click()
    dialog = page.get_by_role("alertdialog", name=f"Sign {note.hrid}: Authorship")
    route = dialog.get_by_role("region", name="Who reviews it")
    reviewed = route.get_by_role("group", name="Independently reviewed")
    released = route.get_by_role("group", name="QA released")
    choose(reviewed, "Reviewer for", "Admin")
    reviewed.get_by_label("Due date for Independently reviewed").fill("2099-01-15")
    choose(released, "Reviewer for", "Viewer")
    released.get_by_label("Due date for QA released").fill("2099-01-20")
    assert_clean(page)
    big_enough(page, "Sign in again to sign", "Cancel")
    sign_in_again(page, dialog, fake_idp, "editor", first=True)
    page.get_by_text(f"You signed {note.hrid}. Its Review is Submitted now.").wait_for()
    assert_clean(page)
    page.context.close()

    # The reviewer finds it in My work and signs the review.
    page = open_as("admin", "/work/reviews/", "light", "UTC")
    review_from_my_work(page, note.hrid, "Independently reviewed")
    signatures(page).get_by_role("button", name=re.compile("^Sign: Review")).click()
    dialog = page.get_by_role("alertdialog", name=re.compile(f"^Sign {note.hrid}"))
    sign_in_again(page, dialog, fake_idp, "admin", first=True)
    page.get_by_text(f"You signed {note.hrid}.").wait_for()
    assert_clean(page)
    page.context.close()

    # QA finds it in My work and releases it.
    page = open_as("viewer", "/work/reviews/", "light", "UTC")
    review_from_my_work(page, note.hrid, "QA released")
    signatures(page).get_by_role("button", name=re.compile("^Sign: Approval")).click()
    dialog = page.get_by_role("alertdialog", name=re.compile(f"^Sign {note.hrid}"))
    sign_in_again(page, dialog, fake_idp, "viewer", first=True)
    page.get_by_text(f"You signed {note.hrid}. Its Review is QA released now.").wait_for()
    given = page.get_by_role("list", name="Signatures given")
    expect(given.get_by_role("listitem")).to_have_count(3)
    assert_clean(page)
    fits(page)
    note.refresh_from_db()
    assert note.review == "released"
    assert all(row.completed_revision is not None for row in Assignment.objects.filter(entity=note))


def test_a_template_approver_is_named_on_the_draft_and_approves_it_from_my_work(
    open_as: Any, world: World, fake_idp: Any
) -> None:
    signing_at(world, fake_idp)
    grant(world, editor=(MANAGER,), admin=(APPROVER,))
    choose_template(world, "regulated_qc")
    made = entities.create(
        world.users["editor"],
        notebook_templates.TYPE,
        world.project,
        {
            "title": "Kinase activity assay (ADP-Glo)",
            "entry_kind": "experiment",
            "body": [
                {"kind": "prompt", "prompt_label": "ATP concentration (µM)"},
                {"kind": "prompt", "prompt_label": "Incubation time (min)"},
            ],
        },
    )
    template = NotebookTemplate.objects.get(pk=made.entity.pk)

    # Its manager names the approver as they submit it, while only managers read the draft.
    page = open_as("editor", f"/entities/{template.hrid}/", "light", "UTC")
    holds_still(page, "Signatures")
    signatures(page).get_by_role("button", name="Sign: Authorship").click()
    dialog = page.get_by_role("alertdialog", name=f"Sign {template.hrid}: Authorship")
    approved = dialog.get_by_role("region", name="Who reviews it")
    expect(approved).not_to_contain_text("Nobody here can review")
    choose(approved, "Reviewer", "Admin")
    approved.get_by_label(re.compile("^Due date")).fill("2099-01-15")
    assert_clean(page)
    big_enough(page, "Sign in again to sign", "Cancel")
    fits(page)
    sign_in_again(page, dialog, fake_idp, "editor", first=True)
    page.get_by_text(f"You signed {template.hrid}. Its Review is Submitted now.").wait_for()
    named = Assignment.objects.get(entity=template, stage="approved")
    assert named.assignee == world.users["admin"] and named.active
    page.context.close()

    # The approver finds it in My work, and approves and publishes it.
    page = open_as("admin", "/work/reviews/", "light", "UTC")
    review_from_my_work(page, template.hrid, "Approved and published")
    signatures(page).get_by_role("button", name=re.compile("^Sign: Approval")).click()
    dialog = page.get_by_role("alertdialog", name=re.compile(f"^Sign {template.hrid}"))
    assert_clean(page)
    sign_in_again(page, dialog, fake_idp, "admin", first=True)
    page.get_by_text(f"You signed {template.hrid}.").wait_for()
    assert_clean(page)
    page.goto("/work/reviews/")
    page.get_by_role("heading", name="No reviews for you").wait_for()
    assert_clean(page)
    template.refresh_from_db()
    assert template.review == "approved"
    named.refresh_from_db()
    assert named.completed_revision is not None
