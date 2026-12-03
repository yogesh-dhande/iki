"""Transfer sanitized captures from web pods and refresh their checked-in fixtures."""

import json
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from playwright.sync_api import Browser, Page, Request

from iki_server.accounts import live_capture

from .config import LiveIdpError

FIXTURES = Path(__file__).resolve().parents[3] / "server" / "tests" / "data" / "live_idp"
CAPTURE_FILES = "from iki_server.accounts.live_capture import ARM, EVENTS\n"
START = CAPTURE_FILES + "EVENTS.unlink(missing_ok=True)\nARM.touch(mode=0o600)\n"
COLLECT = CAPTURE_FILES + ("if EVENTS.exists():\n    print(EVENTS.read_text(), end='')\n")
STOP = CAPTURE_FILES + "ARM.unlink(missing_ok=True)\nEVENTS.unlink(missing_ok=True)\n"


def store(provider: str, stage: str, events: list[dict[str, Any]]) -> None:
    ordered: list[dict[str, Any]] = []
    seen = set()
    for event in sorted(events, key=lambda e: e["at"]):
        data = {"kind": event["kind"], "data": event["data"]}
        if not data["data"]:
            continue
        key = json.dumps(data, sort_keys=True)
        if data["kind"] == "scim" or key not in seen:
            ordered.append(data)
        seen.add(key)
    if not ordered:
        return
    suffix = FIXTURES / f"{provider}-{stage}.json"
    previous = json.loads(suffix.read_text()) if suffix.exists() else {}
    fixture = {
        "provider": provider,
        "stage": stage,
        "captured_on": datetime.now(UTC).date().isoformat(),
        "events": ordered,
    }
    if previous.get("events") == ordered:
        return
    FIXTURES.mkdir(parents=True, exist_ok=True)
    staging = suffix.with_suffix(".tmp")
    staging.write_text(json.dumps(fixture, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    staging.replace(suffix)


def pod_shell(kubectl: Callable[..., str], pod: str, code: str) -> str:
    return kubectl("exec", pod, "-c", "web", "--", "iki-server", "shell", "-c", code)


@contextmanager
def server_capture(kubectl: Callable[..., str]) -> Iterator[list[dict[str, Any]]]:
    pods = kubectl(
        "get",
        "pods",
        "-l",
        "app.kubernetes.io/component=web",
        "--field-selector=status.phase=Running",
        "-o",
        "name",
    ).splitlines()
    if not pods:
        raise LiveIdpError("No running Iki web pod could record the provider exchange.")
    started = []
    captured: list[dict[str, Any]] = []
    try:
        for pod in pods:
            pod_shell(kubectl, pod, START)
            started.append(pod)
        yield captured
    finally:
        for pod in started:
            try:
                out = pod_shell(kubectl, pod, COLLECT)
                captured.extend(
                    json.loads(line) for line in out.splitlines() if line.startswith('{"kind"')
                )
            finally:
                pod_shell(kubectl, pod, STOP)


class BrowserCapture:
    """Capture SAML directly when the local dev image predates the pod hooks."""

    def __init__(
        self, browser: Browser, base: str, events: list[dict[str, Any]] | None = None
    ) -> None:
        self.browser = browser
        self.base = base
        self.events = events if events is not None else []

    def _request(self, request: Request) -> None:
        if request.method != "POST" or request.url != self.base + "/accounts/saml/sso/acs/":
            return
        payload = parse_qs(request.post_data or "")
        encoded = payload.get("SAMLResponse", [""])[0]
        shape = live_capture.saml_shape(encoded)
        if shape:
            self.events.append({"at": time.time_ns(), "kind": "saml", "data": shape})

    def new_page(self) -> Page:
        page = self.browser.new_page()
        page.on("request", self._request)
        return page

    def known_claims(self, command: Callable[..., str]) -> None:
        # The fallback reads allauth's decoded data only into this process,
        # with subprocess output captured. Only redacted data goes to the file.
        read = command(
            "shell",
            "-c",
            """
import json
from allauth.socialaccount.models import SocialAccount
from iki_server.accounts.models import IdentityProvider
by = IdentityProvider.objects.filter(is_enabled=True, protocol="oidc").first()
if by:
    data = SocialAccount.objects.filter(
        provider=by.provider_id, user__email__startswith="iki-live-",
    ).order_by("user__email").values_list("extra_data", flat=True)
    print(json.dumps(list(data)))
else:
    print("[]")
""",
        )
        for shape in json.loads(read.splitlines()[-1]):
            safe = {
                key: live_capture.claims(shape[key], pairwise="oid" in shape.get("id_token", {}))
                for key in ("id_token", "userinfo")
                if key in shape
            }
            if safe:
                self.events.append({"at": time.time_ns(), "kind": "oidc", "data": safe})


def _check_group_overage(provider: str, events: list[dict[str, Any]]) -> None:
    if provider != "entra":
        return
    for event in events:
        if event["kind"] != "oidc":
            continue
        claims = event["data"].get("id_token", {})
        source = claims.get("_claim_names", {}).get("groups")
        if source and source in claims.get("_claim_sources", {}):
            sys.stdout.write("Entra's ID token contained the groups overage reference.\n")
            return
    raise LiveIdpError("Entra's captured ID tokens did not contain the groups overage reference.")


@contextmanager
def dev_capture(
    provider: str,
    base: str,
    browser: Browser,
    kubectl: Callable[..., str],
    command: Callable[..., str],
) -> Iterator[Browser | BrowserCapture]:
    try:
        command("shell", "-c", "from iki_server.accounts import live_capture")
    except LiveIdpError:
        capture = BrowserCapture(browser, base)
        sys.stdout.write(
            "Dev image predates capture hooks. Recording browser SAML and stored claims.\n"
        )
        try:
            yield capture
        finally:
            with suppress(LiveIdpError):
                capture.known_claims(command)
            store(provider, "dev", capture.events)
        _check_group_overage(provider, capture.events)
        return
    captured: list[dict[str, Any]] = []
    try:
        with server_capture(kubectl) as captured:
            yield browser
    finally:
        store(provider, "dev", captured)
    _check_group_overage(provider, captured)
