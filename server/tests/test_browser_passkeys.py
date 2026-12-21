"""The personal bootstrap page with keyboard, axe, and WebAuthn in the browser."""

import json
from pathlib import Path
from typing import Any, Literal

import pytest
from deploy.dev.virtual_passkey import VirtualPasskey
from playwright.sync_api import Browser, Page, expect
from real_server import app_role, manage, quiet, serve, server_env
from test_browser import (
    AXE,
    RUN_AXE,
    WATCH_CSP,
    WCAG_22_AA,
    _orm_beside_playwright,
    browser,
    playwright,
)
from test_passkeys import PERSONAL

from iki_server.accounts.models import User
from iki_server.org.models import OrgRole, OrgRoleAssignment

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

__all__ = ["_orm_beside_playwright", "browser", "playwright"]

SOFTWARE_AUTHENTICATOR = """
(() => {
  const encode = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer)))
    .replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
  const decode = (value) => value == null ? null : Uint8Array.from(
    atob(value.replaceAll("-", "+").replaceAll("_", "/")), (char) => char.charCodeAt(0)
  ).buffer;
  const nativeResponse = (value) => {
    if (value.cancelled) throw new DOMException("Cancelled", "NotAllowedError");
    return {
      id: value.id,
      rawId: decode(value.rawId),
      type: value.type,
      response: Object.fromEntries(
        Object.entries(value.response).map(([key, data]) => [key, decode(data)])
      ),
    };
  };
  Object.defineProperty(navigator, "credentials", {
    value: {
      create: async ({publicKey}) => nativeResponse(await softwarePasskey(
        "create", {challenge: encode(publicKey.challenge), user: {id: encode(publicKey.user.id)}}
      )),
      get: async ({publicKey}) => nativeResponse(await softwarePasskey(
        "get", {challenge: encode(publicKey.challenge)}
      )),
    },
  });
})();
"""


def virtual_authenticator(page: Page, origin: str) -> None:
    if page.context.browser and page.context.browser.browser_type.name == "chromium":
        cdp = page.context.new_cdp_session(page)
        cdp.send("WebAuthn.enable")
        cdp.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "transport": "internal",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                    "automaticPresenceSimulation": True,
                }
            },
        )
    else:
        key = VirtualPasskey(origin)
        cancelled = False

        def respond(_: Any, step: str, options: dict[str, Any]) -> dict[str, Any]:
            nonlocal cancelled
            if step == "create":
                return key.register(options)
            if not cancelled:
                cancelled = True
                return {"cancelled": True}
            return key.assert_key(options)

        page.expose_binding("softwarePasskey", respond)
        page.add_init_script(SOFTWARE_AUTHENTICATOR)


def check_accessible(page: Page) -> None:
    page.evaluate(AXE.read_text())
    assert page.evaluate(RUN_AXE, WCAG_22_AA) == []


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_first_admin_enrolls_by_keyboard(
    django_db_setup: None,
    browser: Browser,
    browser_app_assets: None,
    tmp_path: Path,
    color_scheme: Literal["light", "dark"],
) -> None:
    config = tmp_path / "personal.json"
    config.write_text(json.dumps(PERSONAL))
    invitation = tmp_path / "invite"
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
                str(invitation),
            ),
        ):
            done = manage(*command, env=env)
            assert done.returncode == 0, done.stdout + done.stderr
        with serve(env):
            context = browser.new_context(color_scheme=color_scheme)
            try:
                page = context.new_page()
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.add_init_script(WATCH_CSP)
                virtual_authenticator(page, origin)
                page.goto(f"{origin}/login/?next=/projects/")
                expect(page.get_by_role("heading", name="Set up your passkey")).to_be_visible()
                check_accessible(page)
                code = page.get_by_label("Invitation code")
                code.focus()
                code.fill(invitation.read_text().strip())
                tab = "Alt+Tab" if browser.browser_type.name == "webkit" else "Tab"
                code.press(tab)
                create = page.get_by_role("button", name="Create a passkey")
                expect(create).to_be_focused()
                page.keyboard.press("Enter")
                sign_in = page.get_by_role("button", name="Sign in with your passkey")
                expect(sign_in).to_be_focused()
                expect(page.get_by_role("status")).to_contain_text("Passkey created")
                expect(code).to_be_hidden()
                check_accessible(page)
                assert page.evaluate("window.__cspViolations") == []
                assert not User.objects.exists()
                page.keyboard.press("Enter")
                if browser.browser_type.name != "chromium":
                    expect(page.get_by_role("alert")).to_contain_text("cancelled or timed out")
                    expect(sign_in).to_be_focused()
                    page.keyboard.press("Enter")
                page.wait_for_url(f"{origin}/projects/")
                assert errors == []
                owner = User.objects.get()
                assert OrgRoleAssignment.objects.filter(user=owner, role=OrgRole.ORG_ADMIN).exists()
            finally:
                context.close()
                quiet()
