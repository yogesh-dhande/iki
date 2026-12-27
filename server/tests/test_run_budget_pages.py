"""Monthly run budgets on the account and service account pages (ADR 0050): a person sets,
changes and revokes one for an app, a token or a service account's token, in the web app."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from api_client import Api, problem
from django.utils import timezone
from org_world import World, post
from preauthorisation_fixtures import PATH, priced_vm
from test_oauth import signed_in_token
from test_run_approvals import world

from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.oauth.models import Consent
from iki_server.org.models import OrgRole, OrgRoleAssignment, ProjectMembership, ProjectRole
from iki_server.runs.models import RunPreauthorisation

pytestmark = pytest.mark.django_db
__all__ = ["world"]

KIND_DENIED = "Choose only kinds of run that both you and it may start in a project."
OWNER_REQUIRED = "Only the person who set this budget can change it."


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


@pytest.mark.parametrize("restricted", ["person", "credential"])
def test_a_budget_requires_both_the_person_and_the_credential_to_have_launch_rights(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, restricted: str
) -> None:
    priced_vm(monkeypatch, tmp_path)
    if restricted == "person":
        path, prefix = grant_page(world, "editor")
        browser = world.browser("editor")
    else:
        path, prefix = service_token_page(world, role="editor")
        browser = world.browser("org_admin")
    key = prefix.removeprefix("budget-")
    refused = Api(browser).put(f"{PATH}/{key}", {"amount": "40", "kinds": ["vm"]})
    assert problem(refused, 403, "forbidden")["detail"] == KIND_DENIED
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
    assert answer.status_code == 200
    assert KIND_DENIED in text(answer)
    assert OWNER_REQUIRED not in text(answer)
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


def service_token_page(world: World, role: str = "runner") -> tuple[str, str]:
    from test_delegation import Bot
    from test_oauth import basic, form_post

    bot = Bot(world, role=role, acts_for_people=False)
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
    return path, f"budget-{token}"


def test_an_org_admin_sets_a_service_account_tokens_budget(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    path, prefix = service_token_page(world)
    browser = world.browser("org_admin")
    token = prefix.removeprefix("budget-")
    fields = {"credential": token, f"{prefix}-amount": "25", f"{prefix}-kinds": ["vm"]}
    made = post(browser, path, {"action": "set_budget", **fields})
    assert made.status_code == 302 and made["Location"] == f"{path}#{prefix}"
    page = text(browser.get(path))
    assert "Set a run budget of $25.00 a month for this token of Triage server" in page
    assert "Remaining $25.00" in page
    assert RunPreauthorisation.objects.get().authorised_by == world.users["org_admin"]


def test_only_the_person_who_set_a_shared_tokens_budget_can_change_or_revoke_it(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    path, prefix = service_token_page(world)
    key = prefix.removeprefix("budget-")
    endpoint = f"{PATH}/{key}"
    owner = Api(world.browser("org_admin"))
    assert owner.put(endpoint, {"amount": "10", "kinds": ["vm"]}).status_code == 200
    # Another Org Admin who can also launch VM runs in this project.
    OrgRoleAssignment.objects.create(user=world.users["runner"], role=OrgRole.ORG_ADMIN)
    browser = world.browser("runner")
    api = Api(browser)
    refused = api.put(endpoint, {"amount": "50", "kinds": ["vm"]})
    assert problem(refused, 403, "forbidden")["detail"] == OWNER_REQUIRED
    fields = {"credential": key, f"{prefix}-amount": "50", f"{prefix}-kinds": ["vm"]}
    assert post(browser, path, {"action": "set_budget", **fields}).status_code == 302
    page = text(browser.get(path))
    assert OWNER_REQUIRED in page and KIND_DENIED not in page
    why = "Only the person who set this budget can revoke it."
    assert problem(api.delete(endpoint), 403, "forbidden")["detail"] == why
    assert post(browser, path, {"action": "revoke_budget", "credential": key}).status_code == 302
    assert why in text(browser.get(path))
    row = RunPreauthorisation.objects.get()
    assert row.amount == 10 and row.revoked_at is None
    assert row.authorised_by == world.users["org_admin"]


@pytest.mark.parametrize("page", ["grant", "service"])
def test_budget_posts_require_csrf_and_a_person_in_the_web_app(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page: str
) -> None:
    priced_vm(monkeypatch, tmp_path)
    if page == "grant":
        path, prefix = grant_page(world)
        browser = world.browser("runner")
    else:
        path, prefix = service_token_page(world)
        browser = world.browser("org_admin")
    key = prefix.removeprefix("budget-")
    fields = {"credential": key, f"{prefix}-amount": "10", f"{prefix}-kinds": ["vm"]}
    change = {"action": "set_budget", **fields}
    revoke = {"action": "revoke_budget", "credential": key}
    assert browser.get(path).status_code == 200
    assert browser.post(path, change).status_code == 403
    assert not RunPreauthorisation.objects.exists()
    assert post(browser, path, change).status_code == 302
    assert browser.post(path, revoke).status_code == 403
    # Even a valid session and CSRF token cannot authorise an agent's request.
    with monkeypatch.context() as patch:
        agent = audit.AgentInfo(client_id="client", client_name="Notebook")
        patch.setattr(audit, "current_agent_info", lambda: agent)
        assert post(browser, path, {**change, f"{prefix}-amount": "20"}).status_code == 403
        assert post(browser, path, revoke).status_code == 403
        api = Api(browser)
        assert api.put(f"{PATH}/{key}", {"amount": "20", "kinds": ["vm"]}).status_code == 403
        assert api.delete(f"{PATH}/{key}").status_code == 403
    row = RunPreauthorisation.objects.get()
    assert row.amount == 10 and row.revoked_at is None
    assert post(browser, path, revoke).status_code == 302
    row.refresh_from_db()
    assert row.revoked_at is not None
