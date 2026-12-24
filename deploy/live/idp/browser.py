"""Browser journeys through Iki and the provider's hosted sign-in page."""

import hashlib
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import yaml
from onelogin.saml2.utils import OneLogin_Saml2_Utils
from onelogin.saml2.xml_utils import OneLogin_Saml2_XML
from playwright.sync_api import Browser, Error, Page, Request, sync_playwright
from playwright.sync_api import TimeoutError as BrowserTimeout

from .capture import BrowserCapture, dev_capture
from .config import DEV_URL, PREFIX, LiveIdpError, LiveIdpUnavailableError
from .entra import CA_LICENCE, Entra
from .okta import Okta

DISPLAY_NAME = "Iki live identity provider"
DevCommand = Callable[..., str]


class Provider(Protocol):
    def address(self, account: str) -> str: ...
    def set_redirect(self, callback: str) -> None: ...
    def browser_fields(self, protocol: str, base: str, callback: str) -> dict[str, str]: ...
    def hosted_login(self, page: Page, account: str, *, fresh: bool = False) -> None: ...
    def check_overage_fixture(self) -> None: ...


@contextmanager
def browser_step(label: str) -> Iterator[None]:
    try:
        yield
    except Error:
        # Playwright errors include locators' values and full navigation URLs.
        raise LiveIdpError(f"Browser check failed while {label}.") from None


def kv_form(page: Page, fields: dict[str, str]) -> None:
    for name, value in fields.items():
        field = page.locator(f'input[name="{name}"], textarea[name="{name}"]')
        field.fill(value)


def wizard(
    page: Page,
    provider: Provider,
    protocol: str,
    base: str,
    link: str,
    *,
    account: str = "",
) -> None:
    with browser_step(f"opening the {protocol.upper()} setup wizard"):
        page.goto(link)
        page.get_by_role("heading", name="Connect your identity provider").wait_for()
        page.get_by_role(
            "link", name="SAML 2.0" if protocol == "saml" else "OpenID Connect"
        ).click()
    with browser_step(f"checking the {protocol.upper()} configuration in Iki"):
        fields = provider.browser_fields(protocol, base, "")
        policy = fields.pop("signing_assurance", "re_sign_in")
        kv_form(page, {"display_name": DISPLAY_NAME, **fields})
        choice = page.locator(f'input[name="signing_assurance"][value="{policy}"]')
        if choice.count() or policy != "re_sign_in":
            choice.check()
        with page.expect_response(
            lambda response: (
                urlsplit(response.url).path == "/setup/identity-provider/"
                and response.request.method == "POST"
            )
        ) as saved:
            page.get_by_role("button", name="Check and continue").click()
        if saved.value.status != 302:
            # Report which fields failed, without the error text or field values.
            names = ("issuer", "client_id", "client_secret", "metadata_url", "metadata_xml")
            invalid = [n for n in names if page.locator(f"#id_{n}_error").count()]
            detail = f" ({', '.join(invalid)})" if invalid else ""
            raise LiveIdpError(f"Iki refused the {protocol.upper()} configuration{detail}.")
        page.get_by_role("heading", name="Sign in to finish").wait_for()
        if protocol == "oidc":
            callback = (
                page.get_by_text("Redirect URI", exact=True)
                .locator("xpath=following-sibling::dd[1]/code")
                .inner_text()
            )
            provider.set_redirect(callback.strip())
    with browser_step(f"completing {protocol.upper()} proof of connection"):
        page.get_by_role("button", name=f"Continue with {DISPLAY_NAME}").click()
        provider.hosted_login(page, account or protocol)
        page.wait_for_url(base + "/setup/complete/")
        page.get_by_role("button", name="Finish setup").click()
        page.get_by_role("heading", name="Iki is ready").wait_for()


def check_fresh_request(protocol: str, url: str) -> None:
    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    if protocol == "oidc":
        if query.get("max_age") != ["0"] or "prompt" in query:
            raise LiveIdpError("Idle sign-in did not request OIDC max_age=0 without a prompt.")
    else:
        (encoded,) = query["SAMLRequest"]
        request = OneLogin_Saml2_XML.to_etree(
            OneLogin_Saml2_Utils.decode_base64_and_inflate(encoded)
        )
        if request.get("ForceAuthn") != "true":
            raise LiveIdpError("Idle sign-in did not request SAML ForceAuthn.")


def log_in(
    page: Page, provider: Provider, base: str, account: str, *, after_idle: bool = False
) -> dict[str, Any]:
    with browser_step(f"signing in the {account} fixture"):
        page.goto(base + "/projects/")
        button = page.get_by_role("button", name=f"Continue with {DISPLAY_NAME}")
        if after_idle:
            with page.expect_request(
                lambda req: req.is_navigation_request() and urlsplit(req.url).scheme == "https"
            ) as requested:
                button.click()
            check_fresh_request(account, requested.value.url)
        else:
            button.click()
        try:
            provider.hosted_login(page, account)
        except BrowserTimeout:
            # The provider may reuse its session without displaying a form.
            if not after_idle or page.url != base + "/projects/":
                raise
        page.wait_for_url(base + "/projects/")
        me, _ = api(page, base, "GET", "/me")
    if me["email"].casefold() != provider.address(account).casefold():
        raise LiveIdpError("Iki signed in the wrong fixture identity.")
    return me


def expire_session(user: UUID, session_key: str) -> UUID:
    """Expire just this browser's session. Never put a cookie in a command line."""
    digest = hashlib.sha256(session_key.encode()).hexdigest()
    before = dev_command(
        "shell",
        "-c",
        f"""
import hashlib
from django.utils import timezone
from iki_server.accounts.models import UserSession
from iki_server.audit.models import AuditEvent
events = AuditEvent.objects.filter(action="user.signed_in", actor_id="{user}")
event = events.latest("occurred_at", "id")
if "fresh_sign_in" in event.data:
    raise RuntimeError("Expected an ordinary sign-in")
sessions = UserSession.objects.filter(user_id="{user}", expire_date__gt=timezone.now())
key, = (k for k in sessions.values_list("pk", flat=True)
        if hashlib.sha256(k.encode()).hexdigest() == "{digest}")
if sessions.filter(pk=key).update(expire_date=timezone.now()) != 1:
    raise RuntimeError("Expected one live session")
print(event.pk)
""",
    )
    return UUID(before.splitlines()[-1])


def fresh_result(user: UUID, protocol: str, before: UUID) -> str:
    outcome = dev_command(
        "shell",
        "-c",
        f"""
from iki_server.accounts.models import IdentityProvider
from iki_server.audit.models import AuditEvent
provider = IdentityProvider.objects.get(is_enabled=True, protocol={protocol!r})
events = AuditEvent.objects.filter(action="user.signed_in", actor_id="{user}")
event = events.latest("occurred_at", "id")
if str(event.pk) == "{before}" or event.data.get("identity_provider_id") != str(provider.pk):
    raise RuntimeError("Expected a new sign-in with this provider")
print(event.data.get("fresh_sign_in"))
""",
    ).splitlines()[-1]
    if outcome not in {"confirmed", "not_confirmed", "not_stated"}:
        raise LiveIdpError("The sign-in event did not record a fresh sign-in result.")
    return outcome


def check_idle(page: Page, provider: Provider, base: str, protocol: str) -> None:
    me = log_in(page, provider, base, protocol)
    user = UUID(me["id"])
    sys.stdout.write(
        f"{protocol.upper()} browser sign-in passed. Waiting past the clock allowance.\n"
    )
    with browser_step("expiring the signed-in browser's Iki session"):
        page.goto("about:blank")
        key = next(c["value"] for c in page.context.cookies(base) if c["name"] == "iki_session")
        # An immediately reused provider login would still be inside the minute
        # of permitted clock skew. Keep the provider cookies but age that login.
        time.sleep(65)
        before = expire_session(user, key)
        api(page, base, "GET", "/me", status=401)
    returned = log_in(page, provider, base, protocol, after_idle=True)
    if UUID(returned["id"]) != user:
        raise LiveIdpError("Signing in after inactivity changed the fixture identity.")
    result = fresh_result(user, protocol, before)
    sys.stdout.write(
        f"{protocol.upper()} sign-in after idle expiry passed. fresh_sign_in={result}\n"
    )


def api(
    page: Page,
    base: str,
    method: str,
    path: str,
    body: Any = None,
    *,
    status: int = 200,
    etag: str | None = None,
) -> tuple[dict[str, Any], str]:
    headers = {}
    if method != "GET":
        headers["X-CSRFToken"] = (
            page.locator('meta[name="csrf-token"]').get_attribute("content") or ""
        )
        headers["Origin"] = base
    if etag:
        headers["If-Match"] = etag
    response = page.request.fetch(
        f"{base}/api/v1{path}", method=method, data=body, headers=headers, max_redirects=0
    )
    if response.status != status:
        # Report the route shape only. Error bodies may contain fixture identities.
        route = re.sub(r"[0-9a-f-]{32,36}", "<id>", path.partition("?")[0])
        code = ""
        if response.headers.get("content-type", "").startswith("application/json"):
            value = response.json().get("code")
            if isinstance(value, str) and re.fullmatch(r"[a-z_]{1,64}", value):
                code = f" ({value})"
        raise LiveIdpError(f"Iki {method} /api/v1{route} returned HTTP {response.status}{code}.")
    return response.json(), response.headers.get("etag", "")


def signing_sample(page: Page, base: str) -> dict[str, Any]:
    """Prepare a research sample for authorship through the normal product API."""
    page.goto(base + "/projects/")
    me, _ = api(page, base, "GET", "/me")
    name = PREFIX + datetime.now(UTC).strftime("signing-%Y%m%d-%H%M%S-%f")
    team, _ = api(page, base, "POST", "/teams", {"name": name}, status=201)
    api(page, base, "PUT", f"/teams/{team['id']}/members/{me['id']}")
    project, _ = api(
        page, base, "POST", "/projects", {"name": name, "team": team["id"]}, status=201
    )
    members_url = f"/projects/{project['id']}/members"
    members, _ = api(page, base, "GET", members_url)
    member = next(item for item in members["items"] if item["user"]["id"] == me["id"])
    api(
        page,
        base,
        "PUT",
        f"{members_url}/{member['id']}/lab-roles",
        {"roles": ["iki/lab_roles.analyst"]},
    )
    certification, _ = api(page, base, "GET", "/signatures/certification")
    if certification["certification"] is None:
        api(
            page,
            base,
            "POST",
            "/signatures/certification",
            {"submitted_on": datetime.now(UTC).date().isoformat(), "reference": "iki-live-signing"},
        )

    def create(kind: str, values: dict[str, Any], **extra: Any) -> dict[str, Any]:
        result, _ = api(
            page,
            base,
            "POST",
            "/entities",
            {"type": kind, "project": project["id"], "values": values, **extra},
            status=201,
        )
        return result

    protein = create("iki/protein.Protein", {"name": name, "sequence": "MPEPTIDE"})
    tube = create(
        "iki/inventory.Tube",
        {"name": name, "contents": protein["id"]},
        amount={"value": 10, "unit": "uL"},
    )
    work = create("iki/requests.Request", {"title": name})
    sample = create("iki/samples.ReviewedSample", {"source": tube["id"], "purpose": work["id"]})
    api(
        page,
        base,
        "POST",
        f"/entities/{tube['id']}/amount/draw",
        {"amount": {"value": 1, "unit": "uL"}, "used_in": sample["id"], "confirm": tube["hrid"]},
    )
    path = f"/entities/{sample['id']}"
    for state, reason in (("received", ""), ("in_testing", "Start live signing check")):
        _, etag = api(page, base, "GET", path)
        api(
            page,
            base,
            "POST",
            path + "/states/status",
            {"state": state, "reason": reason},
            etag=etag,
        )
    _, etag = api(page, base, "GET", path)
    api(
        page,
        base,
        "PATCH",
        path,
        {"values": {"measurements": [{"method": "Live test observation", "value": "clear"}]}},
        etag=etag,
    )
    return sample


def check_signing(page: Page, provider: Provider, base: str) -> None:
    with browser_step("preparing a research sample for signing"):
        sample = signing_sample(page, base)
    target = f"{base}/entities/{sample['hrid']}/"
    with browser_step("starting the signature from Iki"):
        path = f"/entities/{sample['id']}"
        reviewed, etag = api(page, base, "GET", path)
        entry = reviewed["entry"]
        started = datetime.now(UTC)
        signing, _ = api(
            page,
            base,
            "POST",
            path + "/signatures",
            {
                "field": "status",
                "state": "in_review",
                "acknowledge": True,
                "entry_revision": entry["revision"] if entry else None,
                "reason": "",
                "return_to": f"/entities/{sample['hrid']}/",
            },
            etag=etag,
            status=201,
        )

        def authorization(request: Request) -> bool:
            return request.is_navigation_request() and "max_age" in parse_qs(
                urlsplit(request.url).query
            )

        with page.expect_request(authorization) as requested:
            page.goto(base + signing["sign_in_url"], wait_until="commit")
        query = parse_qs(urlsplit(requested.value.url).query)
        if query.get("max_age") != ["0"] or query.get("prompt") != ["login"]:
            raise LiveIdpError("Signing did not request a fresh OIDC login.")
    with browser_step("completing fresh sign-in and verifying the signature"):
        provider.hosted_login(page, "oidc", fresh=True)
        page.wait_for_url(re.compile(re.escape(target) + r"\?[^#]*signing="))
        outcome, _ = api(page, base, "GET", f"/signings/{signing['id']}")
        if outcome["status"] != "signed":
            if isinstance(provider, Entra) and "auth_time" in outcome.get("message", ""):
                raise LiveIdpUnavailableError(
                    "Entra returned no signed auth_time for forced OIDC reauthentication."
                )
            raise LiveIdpError("Iki refused the provider's signing evidence.")
        result, _ = api(page, base, "GET", f"/entities/{sample['id']}/signatures?verify=true")
    signatures = result["signatures"]
    if len(signatures) != 1 or not signatures[0]["verification"]["valid"]:
        raise LiveIdpError("Iki did not record one valid signature.")
    evidence = signatures[0]["authentication"]
    if datetime.fromisoformat(evidence["authenticated_at"]).timestamp() < started.timestamp() - 5:
        raise LiveIdpError("Iki recorded authentication from before the signing began.")


def dev_kubectl(*args: str, data: str | None = None) -> str:
    try:
        result = subprocess.run(  # noqa: S603 - fixed dev-cluster context
            ["kubectl", "--context", "kind-iki", "-n", "iki", *args],  # noqa: S607
            input=data,
            capture_output=True,
            text=True,
            check=False,
            timeout=65,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise LiveIdpError("Could not connect to the kind-iki development cluster.") from None
    if result.returncode:
        raise LiveIdpError("An Iki operator command failed on the development cluster.")
    return result.stdout


def dev_command(*args: str) -> str:
    return dev_kubectl("exec", "deploy/iki-web", "-c", "web", "--", "iki-server", *args)


@contextmanager
def dev_egress() -> Iterator[None]:
    """Add the chart's production public HTTPS rule beside the dev Keycloak rule."""
    name = "iki-live-idp-egress"
    existing = json.loads(dev_kubectl("get", "netpol", "iki-web-identity-provider", "-o", "json"))
    defaults = Path(__file__).resolve().parents[2] / "helm" / "iki" / "values.yaml"
    provider = yaml.safe_load(defaults.read_text())["networkPolicy"]["egress"]["identityProvider"]
    policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name},
        "spec": {
            "podSelector": existing["spec"]["podSelector"],
            "policyTypes": ["Egress"],
            "egress": [
                {
                    "to": provider["to"],
                    "ports": [{"protocol": "TCP", "port": port} for port in provider["ports"]],
                }
            ],
        },
    }
    dev_kubectl("create", "-f", "-", data=json.dumps(policy))
    try:
        yield
    finally:
        dev_kubectl("delete", "netpol", name)


def setup_link(command: DevCommand, base: str) -> str:
    found = re.search(
        re.escape(base) + r"/setup/#[^\s]+",
        command("setup_link", "--operator", "iki-live-test", "--recover", "--url", base),
    )
    if not found:
        raise LiveIdpError("Iki did not issue a one-time setup link.")
    return found.group()


@contextmanager
def restore_dev_provider() -> Iterator[None]:
    before = dev_command(
        "shell",
        "-c",
        """
import json
from iki_server.accounts.models import IdentityProvider
print(json.dumps(list(IdentityProvider.objects.filter(is_enabled=True)
    .values("pk", "enabled_at", "updated_at")), default=str))
""",
    )
    rows = json.loads(before.splitlines()[-1])
    if len(rows) != 1:
        raise LiveIdpError("Set up the dev cluster with Keycloak before running the live checks.")
    original = rows[0]
    try:
        yield
    finally:
        dev_command(
            "shell",
            "-c",
            f"""
from django.db import transaction
from iki_server.accounts.models import IdentityProvider
from iki_server.audit import log as audit
with audit.cli(), transaction.atomic():
    old = {original!r}
    active = IdentityProvider.objects.select_for_update().get(is_enabled=True)
    if str(active.pk) != old["pk"]:
        if active.display_name != {DISPLAY_NAME!r}:
            raise RuntimeError("The active provider changed outside the live test")
        IdentityProvider.objects.filter(pk=active.pk).update(is_enabled=False, enabled_at=None)
        IdentityProvider.objects.filter(pk=old["pk"]).update(
            is_enabled=True, enabled_at=old["enabled_at"], updated_at=old["updated_at"])
        audit.record("identity_provider.enabled", target=IdentityProvider.objects.get(pk=old["pk"]),
                     data={{"reason": "Restored development provider after the live IdP check"}})
""",
        )


def check_unsigned(browser: Browser | BrowserCapture, provider: Okta, base: str) -> None:
    # Okta can sign just the envelope. Iki specifically requires a signed assertion.
    provider.saml(base, assertion_signed=False)
    try:
        with browser_step("checking refusal of an unsigned SAML assertion"):
            page = browser.new_page()
            page.goto(base + "/projects/")
            page.get_by_role("button", name=f"Continue with {DISPLAY_NAME}").click()
            with page.expect_response(
                lambda r: r.url == base + "/accounts/saml/sso/acs/" and r.request.method == "POST"
            ):
                provider.hosted_login(page, "saml")
            page.get_by_role("heading", name="Couldn’t sign you in").wait_for()
            response = page.request.get(base + "/api/v1/me", max_redirects=0)
            if response.status != 401:
                raise LiveIdpError("Iki authenticated the response with an unsigned assertion.")
            page.close()
    finally:
        provider.saml(base, assertion_signed=True)


def check_dev(provider: Provider, provider_name: str) -> None:
    base = DEV_URL
    with (
        dev_egress(),
        restore_dev_provider(),
        sync_playwright() as playwright,
        browser_step("launching Chromium"),
    ):
        browser = playwright.chromium.launch()
        try:
            with dev_capture(provider_name, base, browser, dev_kubectl, dev_command) as capture:
                check_browser(capture, provider, base)
        finally:
            browser.close()


def check_browser(browser: Browser | BrowserCapture, provider: Provider, base: str) -> None:
    wizard(browser.new_page(), provider, "saml", base, setup_link(dev_command, base))
    check_idle(browser.new_page(), provider, base, "saml")
    if isinstance(provider, Okta):
        check_unsigned(browser, provider, base)
        sys.stdout.write("Iki refused Okta's response with an unsigned assertion.\n")
    admin = browser.new_page()
    wizard(admin, provider, "oidc", base, setup_link(dev_command, base))
    page = browser.new_page()
    check_idle(page, provider, base, "oidc")
    if isinstance(provider, Entra) and not provider.premium:
        sys.stdout.write(f"Skipped Conditional Access signing. {CA_LICENCE}\n")
    try:
        check_signing(page, provider, base)
    except LiveIdpUnavailableError as error:
        sys.stdout.write(f"Skipped successful OIDC signing. {error}\n")
    else:
        sys.stdout.write("Fresh OIDC sign-in and signature verification passed.\n")
    provider.check_overage_fixture()
    if (
        dev_command(
            "shell",
            "-c",
            "from iki_server.scim.tokens import scim_enabled; print(scim_enabled())",
        ).splitlines()[-1]
        == "True"
    ):
        # A seeded dev cluster can already require provisioning. Use the
        # same recovery proof to introduce this account without changing
        # its tokens or SCIM enforcement, then revoke the wizard's role.
        enrolled = browser.new_page()
        wizard(
            enrolled,
            provider,
            "oidc",
            base,
            setup_link(dev_command, base),
            account="overage",
        )
        identity, _ = api(enrolled, base, "GET", "/me")
        api(page, base, "PUT", f"/users/{identity['id']}/org-roles", {"roles": []})
        enrolled.close()
    overage = browser.new_page()
    profile = log_in(overage, provider, base, "overage")
    if profile["org_roles"]:
        raise LiveIdpError("Group membership at the provider granted an Iki role.")
    sys.stdout.write("Large-group account signed in without gaining Iki roles.\n")
