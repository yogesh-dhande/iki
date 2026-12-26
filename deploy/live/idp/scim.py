"""Real outbound SCIM against a disposable dev cluster."""

import hashlib
import json
import secrets
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, Protocol

import requests
from playwright.sync_api import sync_playwright

from .browser import (
    Provider,
    api,
    browser_step,
    dev_command,
    dev_egress,
    log_in,
    restore_dev_provider,
    setup_link,
    wizard,
)
from .capture import BrowserCapture, store
from .config import DEV_URL, LiveIdpError
from .okta import PUSH_GROUP
from .tunnel import quick_tunnel


class ScimFixture(Protocol):
    group_skip: str

    def assign(self, active: bool) -> None: ...
    def surname(self, value: str) -> None: ...
    def push_member(self, present: bool) -> None: ...


class ScimProvider(Provider, Protocol):
    def scim(
        self, base: str, token: str, *, connection_seen: Callable[[], bool]
    ) -> AbstractContextManager[ScimFixture]: ...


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


def check_lifecycle(
    public: str,
    token: str,
    browser: BrowserCapture,
    provider: ScimProvider,
    *,
    connection_seen: Callable[[], bool],
) -> None:
    base = DEV_URL
    with provider.scim(public, token, connection_seen=connection_seen) as fixture:
        observed = Observation(base, token, provider)
        if observed.person():
            raise LiveIdpError("The new SCIM fixture already exists in Iki.")
        fixture.assign(True)
        try:
            account = waited(
                "provision a user", lambda: provisioned(observed, active=True), within=20
            )
        except LiveIdpError:
            # The console can test the connection before To App starts sending
            # assignments. Reassign the fixture once those settings are saved.
            fixture.assign(False)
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


@contextmanager
def dev_scim_token(admin: str) -> Iterator[str]:
    # The test token is independently expiring, so the test does not shorten
    # another local connector's lifetime through ordinary token rotation.
    token = "iki_scim_" + secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    result = dev_command(
        "shell",
        "-c",
        f"""
import json
from datetime import timedelta
from django.db import transaction
from django.utils import timezone
from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.scim.models import ScimToken

admin = User.objects.get(pk={admin!r})
expiry = {{}}
if any(field.name == "expires_at" for field in ScimToken._meta.concrete_fields):
    expiry["expires_at"] = timezone.now() + timedelta(minutes=45)
approval = {{}}
if any(field.name == "approved_at" for field in ScimToken._meta.concrete_fields):
    # Made from the cluster, as the operator: it works without a second Org Admin.
    approval["approved_at"] = timezone.now()
with audit.cli(), transaction.atomic():
    suspended = []
    if not expiry:
        # Older disposable dev images allow a single live token. Restore the
        # existing fixture token when the quick-tunnel token is revoked.
        current = list(ScimToken.objects.select_for_update().filter(revoked_at__isnull=True))
        for previous in current:
            suspended.append(str(previous.pk))
            previous.revoked_at = timezone.now()
            previous.save(update_fields=["revoked_at"])
    fixture = ScimToken.objects.create(
        token_hash={digest!r}, hint="test", created_by=admin, **expiry, **approval,
    )
    audit.record("scim.token_created", actor=admin, target=fixture,
                 data={{"reason": "Temporary dev live identity-provider check"}})
print(json.dumps([str(fixture.pk), suspended]))
""",
    )
    ident, suspended = json.loads(result.splitlines()[-1])
    try:
        yield token
    finally:
        dev_command(
            "shell",
            "-c",
            f"""
from django.db import transaction
from django.utils import timezone
from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.scim.models import ScimToken
with audit.cli(), transaction.atomic():
    fixture = ScimToken.objects.select_for_update().get(pk={ident!r})
    fixture.revoked_at = timezone.now()
    fixture.save(update_fields=["revoked_at"])
    audit.record("scim.token_revoked", actor=User.objects.get(pk={admin!r}), target=fixture)
    ScimToken.objects.filter(pk__in={suspended!r}).update(revoked_at=None)
""",
        )


def check_dev_scim(provider_name: str, provider: ScimProvider) -> None:
    events: list[dict[str, Any]] = []
    try:
        with (
            dev_egress(),
            restore_dev_provider(),
            sync_playwright() as playwright,
            browser_step("running the dev SCIM session and provisioning checks"),
        ):
            browser = playwright.chromium.launch()
            capture = BrowserCapture(browser, DEV_URL, events)
            admin = capture.new_page()
            wizard(admin, provider, "saml", DEV_URL, setup_link(dev_command, DEV_URL))
            identity, _ = api(admin, DEV_URL, "GET", "/me")
            with dev_scim_token(identity["id"]) as token, quick_tunnel(token, events) as public:
                check_lifecycle(
                    public,
                    token,
                    capture,
                    provider,
                    connection_seen=lambda: any(
                        item["kind"] == "scim" and 200 <= item["data"]["status"] < 300
                        for item in events
                    ),
                )
            browser.close()
            sys.stdout.write("Temporary SCIM connection, provisioning and session checks passed.\n")
    finally:
        if any(event["kind"] == "scim" for event in events):
            store(provider_name, "scim", events)
