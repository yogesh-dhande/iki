"""A personal installation's owner links (``iki-server owner_link``) in the browser: a
scientist trying Iki on their own computer opens the link the installer printed, creates a
passkey, finds personal mode under Admin → Sign-in and provisioning, then, after losing
that passkey, opens the replacement link and is signed out everywhere else. Each page
passes axe in both themes and fits a phone's width without scrolling sideways."""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import pytest
from deploy.dev.virtual_passkey import VirtualPasskey
from playwright.sync_api import Browser, BrowserContext, Page, ViewportSize, expect
from real_server import app_role, manage, quiet, serve, server_env
from test_browser import WATCH_CSP, _orm_beside_playwright, browser, playwright
from test_browser_passkeys import SOFTWARE_AUTHENTICATOR, check_accessible, virtual_authenticator

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

__all__ = ["_orm_beside_playwright", "browser", "playwright"]


#: A phone's width: the pages fit it without scrolling sideways.
PHONE: ViewportSize = {"width": 390, "height": 844}
NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
#: Where screenshots go, when a run asks for them.
SHOTS = os.environ.get("IKI_PASSKEY_SCREENSHOTS")


def opened(context: BrowserContext, origin: str, errors: list[str]) -> Page:
    """A page in ``context`` with its own new passkey authenticator, watching for errors."""
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(WATCH_CSP)
    if context.browser and context.browser.browser_type.name == "chromium":
        virtual_authenticator(page, origin)
    else:
        key = VirtualPasskey(origin)

        def respond(_: Any, step: str, options: dict[str, Any]) -> dict[str, Any]:
            return key.register(options) if step == "create" else key.assert_key(options)

        page.expose_binding("softwarePasskey", respond)
        page.add_init_script(SOFTWARE_AUTHENTICATOR)
    return page


def signed_in(origin: str) -> Callable[[str], bool]:
    """Past the passkey page, in Iki."""
    return lambda url: url.startswith(origin) and "/accounts/" not in url and "/login" not in url


def shot(page: Page, name: str) -> None:
    # Not in WebKit: Playwright adds an inline style there to take one, which the CSP refuses.
    browser_name = page.context.browser.browser_type.name if page.context.browser else ""
    if SHOTS and browser_name != "webkit":
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}-{browser_name}.png"), full_page=True)


def link(origin: str, path: Path) -> str:
    return f"{origin}/accounts/passkey/setup/#code={path.read_text().strip()}"


def follow(page: Page, origin: str, url: str, heading: str) -> None:
    """Opens an invitation link: the page takes the code from the fragment and drops it."""
    page.goto(url)
    expect(page.get_by_role("heading", name=heading)).to_be_visible()
    expect(page.get_by_role("status")).to_have_text(
        "Your invitation link is ready. Create a passkey to continue."
    )
    assert page.url == f"{origin}/accounts/passkey/setup/"
    assert page.evaluate("window.location.hash") == ""
    expect(page.get_by_label("Invitation code")).to_be_hidden()
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    check_accessible(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_the_owner_follows_links_to_set_up_and_replace_a_passkey(
    django_db_setup: None,
    browser: Browser,
    browser_app_assets: None,
    tmp_path: Path,
    color_scheme: Literal["light", "dark"],
) -> None:
    """A scientist trying Iki on their own computer opens the link the installer printed,
    creates a passkey, finds personal mode under Admin → Sign-in and provisioning, then,
    after losing that passkey, opens the replacement link the operator made."""
    config = tmp_path / "personal.json"
    config.write_text(
        json.dumps(
            {
                "profile": "personal",
                "organization_name": "Kinase screening notebook",
                "time_zone": "Asia/Tokyo",
                "admin_name": "Priya Raman",
                "admin_email": "priya.raman@lab.example.org",
            }
        )
    )
    static_root = tmp_path / "static"
    with app_role() as role:
        env = server_env(role, static_root, IKI_ALLOWED_HOSTS="localhost,127.0.0.1")
        origin = f"http://localhost:{env['IKI_PORT']}"
        env["IKI_PUBLIC_URL"] = origin
        for command in (
            ("collectstatic", "--noinput"),
            (
                "operator_bootstrap",
                "--operator",
                "Ada",
                "--config",
                str(config),
                "--invitation-out",
                str(tmp_path / "a"),
            ),
            ("owner_link", "--operator", "Ada", "--invitation-out", str(tmp_path / "first")),
        ):
            done = manage(*command, env=env)
            assert done.returncode == 0, done.stdout + done.stderr
        with serve(env):
            laptop = browser.new_context(color_scheme=color_scheme, viewport=PHONE)
            # Where the owner opens the replacement link: a new browser, or the same one
            # with the passkey gone.
            other = browser.new_context(color_scheme=color_scheme, viewport=PHONE)
            errors: list[str] = []
            try:
                page = opened(laptop, origin, errors)
                follow(page, origin, link(origin, tmp_path / "first"), "Set up your passkey")
                shot(page, f"passkey-setup-{color_scheme}")
                page.get_by_role("button", name="Create a passkey").press("Enter")
                expect(page.get_by_role("status")).to_contain_text("Passkey created")
                page.get_by_role("button", name="Sign in with your passkey").press("Enter")
                page.wait_for_url(signed_in(origin))
                owner = User.objects.get()
                assert owner.name == "Priya Raman"

                page.goto(f"{origin}/admin/sign-in/")
                card = page.get_by_role("region", name="How people sign in")
                expect(card).to_contain_text("Personal mode.")
                expect(card).to_contain_text("Priya Raman (priya.raman@lab.example.org)")
                expect(card).to_contain_text(origin)
                expect(card).to_contain_text("This computer only.")
                expect(card).to_contain_text("install.py owner-reset")
                expect(card.get_by_role("link", name="See it in the audit log")).to_be_visible()
                expect(page.get_by_role("heading", name="SCIM provisioning")).to_have_count(0)
                assert page.evaluate(NO_SIDEWAYS_SCROLL)
                check_accessible(page)
                shot(page, f"admin-sign-in-personal-{color_scheme}")

                done = manage(
                    "owner_link",
                    "--operator",
                    "Ada",
                    "--invitation-out",
                    str(tmp_path / "again"),
                    env=env,
                )
                assert done.returncode == 0, done.stdout + done.stderr
                fresh = opened(other, origin, errors)
                follow(fresh, origin, link(origin, tmp_path / "again"), "Replace your passkey")
                expect(
                    fresh.get_by_text("The passkey you used before stops working")
                ).to_be_visible()
                shot(fresh, f"passkey-replace-{color_scheme}")
                fresh.get_by_role("button", name="Create a passkey").press("Enter")
                expect(fresh.get_by_role("status")).to_contain_text("Passkey created")
                fresh.get_by_role("button", name="Sign in with your passkey").press("Enter")
                fresh.wait_for_url(signed_in(origin))
                assert AuditEvent.objects.filter(
                    action="setup.owner_passkey_replaced", actor=owner
                ).exists()
                # The laptop's session ended with the old passkey.
                page.goto(f"{origin}/admin/sign-in/")
                page.wait_for_url(lambda url: url.startswith(f"{origin}/login/"))
                for each in (page, fresh):
                    assert each.evaluate("window.__cspViolations") == []
                assert errors == [], browser.browser_type.name
            finally:
                laptop.close()
                other.close()
                quiet()
