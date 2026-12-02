"""Real outbound SCIM through the optional stage of the GCP live suite."""

import sys
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Protocol

import requests
from playwright.sync_api import Browser, sync_playwright

from .browser import DevCommand, Provider, browser_step, log_in, setup_link, wizard
from .capture import server_capture, store
from .config import Keychain, LiveIdpError, configure, https_origin
from .okta import PUSH_GROUP

TOKEN_ACCOUNT = "iki-live-gcp-scim"


class ScimFixture(Protocol):
    group_skip: str

    def assign(self, active: bool) -> None: ...
    def surname(self, value: str) -> None: ...
    def push_member(self, present: bool) -> None: ...


class ScimProvider(Provider, Protocol):
    def scim(self, base: str, token: str) -> AbstractContextManager[ScimFixture]: ...


class Observation:
    """Read Iki's SCIM resources. Every write comes from the real provider."""

    def __init__(self, base: str, token: str, provider: ScimProvider) -> None:
        self.base = base + "/scim/v2/"
        self.http = requests.Session()
        self.http.trust_env = False
        self.http.headers.update(
            Authorization=f"Bearer {token}",
            Accept="application/scim+json",
            **{"X-Iki-Live-Observation": "1"},
        )
        self.address = provider.address("scim")

    def one(self, kind: str, expression: str) -> dict[str, Any] | None:
        try:
            response = self.http.get(
                self.base + kind, params={"filter": expression}, timeout=20, allow_redirects=False
            )
        except requests.RequestException:
            raise LiveIdpError("Could not reach the live Iki SCIM endpoint.") from None
        if response.status_code != 200:
            raise LiveIdpError(f"Iki's SCIM read returned HTTP {response.status_code}.")
        found = response.json()["Resources"]
        if len(found) > 1:
            raise LiveIdpError("Iki returned duplicate SCIM resources for a fixture.")
        return found[0] if found else None

    def person(self) -> dict[str, Any]:
        return self.one("Users", f'userName eq "{self.address}"') or {}

    def group(self) -> dict[str, Any]:
        return self.one("Groups", f'displayName eq "{PUSH_GROUP}"') or {}


def waited[T](label: str, read: Callable[[], T], within: float = 180) -> T:
    deadline = time.monotonic() + within
    while True:
        value = read()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise LiveIdpError(f"Timed out waiting for the provider to {label}.")
        time.sleep(3)


def provisioned(obs: Observation, *, active: bool, surname: str = "") -> dict[str, Any]:
    user = obs.person()
    if user.get("active") is active and (
        not surname or user.get("name", {}).get("familyName") == surname
    ):
        return user
    return {}


def check_group_membership(observed: Observation, fixture: ScimFixture, user_id: str) -> None:
    for present in (True, False):
        fixture.push_member(present)

        def has_membership(present: bool = present) -> bool:
            group = observed.group()
            member_ids = {member["value"] for member in group.get("members", [])}
            return bool(group) and ((user_id in member_ids) is present)

        waited("push the changed group membership", has_membership)


def check_lifecycle(base: str, token: str, browser: Browser, provider: ScimProvider) -> None:
    observed = Observation(base, token, provider)
    with provider.scim(base, token) as fixture:
        if observed.person():
            raise LiveIdpError("The live SCIM fixture must begin on a fresh Iki deployment.")
        fixture.assign(True)
        account = waited("provision a user", lambda: provisioned(observed, active=True))
        page = browser.new_page()
        linked = log_in(page, provider, base, "scim")
        if account["id"] != linked["id"]:
            raise LiveIdpError("First sign-in did not link the SCIM-provisioned account.")

        name = "Updated Live Fixture"
        fixture.surname(name)
        waited("update a SCIM user", lambda: provisioned(observed, active=True, surname=name))
        if fixture.group_skip:
            sys.stdout.write(f"Skipped SCIM group provisioning. {fixture.group_skip}\n")
        else:
            check_group_membership(observed, fixture, account["id"])

        session = page.request
        if session.get(base + "/api/v1/me", max_redirects=0).status != 200:
            raise LiveIdpError("The browser session vanished before SCIM deactivation.")
        fixture.assign(False)
        waited("deactivate the SCIM user", lambda: provisioned(observed, active=False))
        if session.get(base + "/api/v1/me", max_redirects=0).status != 401:
            raise LiveIdpError("The SCIM-deactivated user still has an Iki session.")

        fixture.assign(True)
        reactivated = waited("reactivate the SCIM user", lambda: provisioned(observed, active=True))
        if reactivated["id"] != account["id"]:
            raise LiveIdpError("SCIM reactivation created a different Iki user.")
        if session.get(base + "/api/v1/me", max_redirects=0).status != 401:
            raise LiveIdpError("The revoked session returned after SCIM reactivation.")
        if log_in(browser.new_page(), provider, base, "scim")["id"] != account["id"]:
            raise LiveIdpError("The reactivated user did not sign into the same Iki account.")


def check_gcp(
    provider_name: str,
    public_origin: str,
    command: DevCommand,
    kubectl: Callable[..., str],
) -> None:
    captured: list[dict[str, Any]] = []
    try:
        with server_capture(kubectl) as captured:
            _check_gcp(provider_name, public_origin, command)
    finally:
        store(provider_name, "scim", captured)


def _check_gcp(provider_name: str, public_origin: str, command: DevCommand) -> None:
    configure(provider_name)
    base = https_origin(public_origin, "IKI_LIVE_IDP_PUBLIC_ORIGIN")
    provider: ScimProvider
    keychain: Keychain | None = None
    if provider_name == "okta":
        from .okta import Okta

        provider = Okta()
    else:
        from .entra import Entra

        provider = Entra()

    with sync_playwright() as playwright, browser_step("running the GCP SCIM checks"):
        browser = playwright.chromium.launch()
        admin = browser.new_page()
        wizard(admin, provider, "saml", base, setup_link(command, base))
        admin.goto(base + "/admin/sign-in/")
        admin.get_by_role("button", name="Turn on provisioning").click()
        token = admin.locator("#scim-token").inner_text()
        if provider_name == "okta":
            keychain = Keychain(provider_name)
            keychain.store(TOKEN_ACCOUNT, token)
            sys.stdout.write("Okta needs its SCIM connection configured in the Admin Console.\n")
            sys.stdout.flush()
        try:
            if provider_name == "okta":
                token_times = admin.get_by_role("list", name="SCIM tokens").locator("time")

                def connector_used_token() -> bool:
                    admin.reload()
                    return token_times.count() > 1

                waited("test the new Okta connector credentials", connector_used_token, within=600)
            check_lifecycle(base, token, browser, provider)
        finally:
            if keychain is not None:
                keychain.remove(TOKEN_ACCOUNT)
            browser.close()
