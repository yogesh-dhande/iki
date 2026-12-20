"""Monthly run budgets on the account and service account pages (ADR 0050): a person sets,
changes and revokes one for an app, a token or a service account's token, in the web app."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone
from org_world import World, post
from preauthorisation_fixtures import priced_vm
from test_oauth import signed_in_token
from test_run_approvals import world

from iki_server.audit.models import AuditEvent
from iki_server.oauth.models import Consent
from iki_server.runs.models import RunPreauthorisation

pytestmark = pytest.mark.django_db
__all__ = ["world"]


def text(response: object) -> str:
    """The page's words, without its markup."""
    html = response.content.decode()  # type: ignore[attr-defined]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def grant_page(world: World, principal: str = "runner") -> tuple[str, str]:
    """An app the person let start runs: its grant page and its budget's form prefix."""
    signed_in_token(world, principal, scope="read write run")
    consent = Consent.objects.get(user=world.users[principal])
    return f"/account/apps/grants/{consent.grant}/", f"budget-grant-{consent.grant}"


def test_a_person_sets_changes_and_revokes_an_apps_run_budget(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    path, prefix = grant_page(world)
    browser = world.browser("runner")
    assert "Run budget: none, so costly runs it starts wait for your approval" in text(
        browser.get("/account/apps/")
    )
    page = text(browser.get(path))
    assert "No run budget, so each costly run it starts waits for your approval." in page
    assert "Iki reserves its estimated cost" in page
    assert "can be more or less than the estimate" in page
    assert "agrees, for you, to send data to the outside APIs approved for each project" in page
    key = prefix.removeprefix("budget-")

    made = post(
        browser,
        path,
        {
            "action": "set_budget",
            "credential": key,
            f"{prefix}-amount": "40",
            f"{prefix}-kinds": ["vm"],
        },
    )
    assert made.status_code == 302 and made["Location"] == f"{path}#{prefix}"
    page = text(browser.get(path))
    assert "Set a run budget of $40.00 a month for" in page
    for said in (
        "Each month $40.00",
        f"This month {timezone.now():%B %Y}, in UTC",
        "Spent $0.00",
        "Reserved $0.00 for runs still working",
        "Remaining $40.00",
        "Covers VM runs",
        f"Set by {world.users['runner'].get_full_name()}",
        "Change budget",
        "Revoke budget",
    ):
        assert said in page, said
    assert "$40.00 of $40.00 remaining in" in text(browser.get("/account/apps/"))

    changed = post(
        browser,
        path,
        {
            "action": "set_budget",
            "credential": key,
            f"{prefix}-amount": "55.50",
            f"{prefix}-kinds": ["vm", "outside_api"],
        },
    )
    assert changed.status_code == 302
    page = text(browser.get(path))
    assert "Changed the run budget for" in page and "to $55.50 a month." in page
    assert "Covers VM runs and priced outside APIs" in page

    revoked = post(browser, path, {"action": "revoke_budget", "credential": key})
    assert revoked.status_code == 302
    page = text(browser.get(path))
    assert "Revoked the run budget for" in page
    assert "No run budget, so each costly run it starts waits for your approval." in page
    assert list(
        AuditEvent.objects.filter(action__startswith="run.preauthorisation_")
        .order_by("occurred_at")
        .values_list("action", flat=True)
    ) == [
        "run.preauthorisation_set",
        "run.preauthorisation_changed",
        "run.preauthorisation_revoked",
    ]


def test_a_refused_budget_says_why_beside_its_form(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    path, prefix = grant_page(world)
    browser = world.browser("runner")
    key = prefix.removeprefix("budget-")
    for amount, kinds, said in (
        ("0", ["vm"], "Enter an amount more than zero."),
        ("12.345", ["vm"], "Give it to the cent at most, such as 49.99."),
        ("40", [], "Choose at least one kind of run."),
    ):
        answer = post(
            browser,
            path,
            {
                "action": "set_budget",
                "credential": key,
                f"{prefix}-amount": amount,
                f"{prefix}-kinds": kinds,
            },
        )
        assert answer.status_code == 200
        page = answer.content.decode()
        assert said in page and "There’s a problem" in page
        assert '<details class="run-budget-form" open>' in page
    assert not RunPreauthorisation.objects.exists()


def test_a_person_can_cover_only_what_they_may_start(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    # An Editor may not start VM runs, so their app's budget can't cover them.
    path, prefix = grant_page(world, "editor")
    answer = post(
        world.browser("editor"),
        path,
        {
            "action": "set_budget",
            "credential": prefix.removeprefix("budget-"),
            f"{prefix}-amount": "40",
            f"{prefix}-kinds": ["vm"],
        },
    )
    assert answer.status_code == 200
    assert "Choose only kinds of run that both you and it may start" in text(answer)
    assert not RunPreauthorisation.objects.exists()


def test_without_prices_a_run_budget_cannot_be_set(world: World) -> None:
    path, prefix = grant_page(world)
    browser = world.browser("runner")
    page = text(browser.get(path))
    assert "This deployment has no prices yet" in page
    assert "Set a run budget" not in page
    answer = post(
        browser,
        path,
        {
            "action": "set_budget",
            "credential": prefix.removeprefix("budget-"),
            f"{prefix}-amount": "40",
            f"{prefix}-kinds": ["vm"],
        },
    )
    assert answer.status_code == 302
    assert "Set prices for this deployment before setting a run budget." in text(browser.get(path))


def test_an_ended_budget_says_so_and_can_be_set_again(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    path, prefix = grant_page(world)
    browser = world.browser("runner")
    key = prefix.removeprefix("budget-")
    fields = {"credential": key, f"{prefix}-amount": "40", f"{prefix}-kinds": ["vm"]}
    post(browser, path, {"action": "set_budget", **fields})
    RunPreauthorisation.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
    page = text(browser.get(path))
    assert "Ended" in page and "so costly runs wait for approval again" in page
    assert "Set a new budget" in page
    assert "Run budget: ended" in text(browser.get("/account/apps/"))
    assert post(browser, path, {"action": "set_budget", **fields}).status_code == 302
    ends = RunPreauthorisation.objects.get().expires_at
    assert ends is None or ends > timezone.now()


def test_each_token_can_have_its_own_budget(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    path, _ = grant_page(world)
    browser = world.browser("runner")
    page = text(browser.get(path))
    assert "Its tokens now" in page and "Token issued" in page
    assert "No budget of its own: it uses the app’s." in page
    html = browser.get(path).content.decode()
    [token] = re.findall(r'name="credential" value="(token-\d+)"', html)
    prefix = f"budget-{token}"
    fields = {"credential": token, f"{prefix}-amount": "5", f"{prefix}-kinds": ["vm"]}
    assert post(browser, path, {"action": "set_budget", **fields}).status_code == 302
    assert "for this token of" in text(browser.get(path))
    post(browser, path, {"action": "revoke_budget", "credential": token})
    assert "Its own budget was revoked, so its costly runs wait for approval" in text(
        browser.get(path)
    )


def test_nobody_sets_a_budget_for_someone_elses_app(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    path, prefix = grant_page(world)
    answer = post(
        world.browser("admin"),
        path,
        {
            "action": "set_budget",
            "credential": prefix.removeprefix("budget-"),
            f"{prefix}-amount": "40",
            f"{prefix}-kinds": ["vm"],
        },
    )
    assert answer.status_code == 404
    assert not RunPreauthorisation.objects.exists()


def test_an_org_admin_sets_a_service_account_tokens_budget(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from test_delegation import Bot
    from test_oauth import basic, form_post

    from iki_server.org.models import ProjectMembership, ProjectRole

    priced_vm(monkeypatch, tmp_path)
    bot = Bot(world, role="runner", acts_for_people=False)
    ProjectMembership.objects.create(
        project=world.project, user=world.users["org_admin"], role=ProjectRole.RUNNER
    )
    path = f"/admin/service-accounts/{bot.account.pk}/"
    browser = world.browser("org_admin")
    assert "No tokens now." in text(browser.get(path))
    form_post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "read write run"},
        Authorization=basic(bot.client.client_id, bot.secret),
    )
    shown = browser.get(path)
    assert "Run budgets" in text(shown) and "Token issued" in text(shown)
    [token] = re.findall(r'name="credential" value="(token-\d+)"', shown.content.decode())
    prefix = f"budget-{token}"
    fields = {"credential": token, f"{prefix}-amount": "25", f"{prefix}-kinds": ["vm"]}
    made = post(browser, path, {"action": "set_budget", **fields})
    assert made.status_code == 302 and made["Location"] == f"{path}#{prefix}"
    page = text(browser.get(path))
    assert "Set a run budget of $25.00 a month for this token of Triage server" in page
    assert "Remaining $25.00" in page
    assert RunPreauthorisation.objects.get().authorised_by == world.users["org_admin"]
