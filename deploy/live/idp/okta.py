"""Okta Management API setup for the dedicated live test organization."""

import fcntl
import os
import re
import secrets
import signal
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

import requests
from playwright.sync_api import Page

from .config import (
    DEV_URL,
    PREFIX,
    Credentials,
    LiveIdpError,
    https_origin,
    required,
    signal_cleanup,
)

OIDC = PREFIX + "oidc"
SAML = PREFIX + "saml"
SCIM = PREFIX + "scim"
SIGN_IN = PREFIX + "sign-in"
ENROLLMENT = PREFIX + "enrollment"
GLOBAL_SESSION = PREFIX + "session"
TEST_USERS = PREFIX + "users"
PUSH_GROUP = PREFIX + "push"
OVERAGE_PREFIX = PREFIX + "overage-"
OKTA_GROUP_LIMIT = 100
ACCOUNTS = ("oidc", "saml", "overage", "scim")
EMAIL_NAME_ID = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"


class OktaApiError(LiveIdpError):
    def __init__(self, method: str, path: str, response: requests.Response) -> None:
        self.status = response.status_code
        self.code = ""
        try:
            code = response.json().get("errorCode")
            if isinstance(code, str) and code.startswith("E") and code[1:].isdigit():
                self.code = code
        except (ValueError, AttributeError):
            pass
        # Resource IDs, tenant domain and response details stay out of diagnostic output.
        parts = urlsplit(path).path.split("/")
        endpoint = "/".join(parts[:4])
        super().__init__(
            f"Okta {method} {endpoint} returned HTTP {self.status} {self.code}".rstrip()
        )


class Okta:
    def __init__(self) -> None:
        self.credentials = Credentials("okta")
        self.origin = https_origin(required("IKI_LIVE_OKTA_ORG_URL"), "IKI_LIVE_OKTA_ORG_URL")
        self.scim_login = "scim"
        self._oidc_fields: dict[str, str] | None = None
        token = os.environ.get("IKI_LIVE_OKTA_API_TOKEN") or self.credentials.read("api-token")
        if not token:
            raise self.credentials.missing("api-token")
        self.http = requests.Session()
        self.http.trust_env = False
        self.http.headers.update(Authorization=f"SSWS {token}", Accept="application/json")

    def _request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        accept: str = "application/json",
        **params: str,
    ) -> requests.Response:
        url = path if path.startswith("https://") else self.origin + path
        if not url.startswith(self.origin + "/api/v1/"):
            raise LiveIdpError("Okta supplied a management link outside the configured API.")
        for _ in range(3):
            try:
                response = self.http.request(
                    method,
                    url,
                    json=body,
                    params=params,
                    timeout=30,
                    allow_redirects=False,
                    headers={"Accept": accept},
                )
            except requests.RequestException:
                raise LiveIdpError("Could not reach the Okta Management API.") from None
            if response.status_code != 429:
                break
            retry_at = response.headers.get("X-Rate-Limit-Reset", "")
            time.sleep(
                min(60, max(1, int(retry_at) - time.time() + 1)) if retry_at.isdigit() else 5
            )
        if not 200 <= response.status_code < 300:
            raise OktaApiError(method, path, response)
        return response

    def api(self, method: str, path: str, body: Any = None, **params: str) -> Any:
        response = self._request(method, path, body, **params)
        return response.json() if response.content else None

    def rows(self, path: str, **params: str) -> list[dict[str, Any]]:
        rows = []
        while path:
            response = self._request("GET", path, **params)
            rows.extend(response.json())
            path = response.links.get("next", {}).get("url", "")
            params = {}
        return rows

    def address(self, account: str) -> str:
        domain = os.environ.get("IKI_LIVE_OKTA_USER_DOMAIN", "example.test")
        return f"{PREFIX}{self.scim_login if account == 'scim' else account}@{domain}"

    def user(self, account: str) -> dict[str, Any]:
        user: dict[str, Any] = self.api("GET", f"/api/v1/users/{self.address(account)}")
        return user

    def _user(self, account: str, *, temporary: bool = False) -> str:
        address = self.address(account)
        try:
            user = self.user(account)
        except OktaApiError as error:
            if error.status != 404:
                raise
            user = None
        password, generated = self.credentials.setup_password(address, temporary=temporary)
        if user is None:
            user = self.api(
                "POST",
                "/api/v1/users",
                {
                    "profile": {
                        "firstName": PREFIX + account,
                        "lastName": "Test",
                        "login": address,
                        "email": address,
                    },
                    "credentials": {"password": {"value": password}},
                },
                activate="true",
            )
        elif generated:
            self.api(
                "POST",
                f"/api/v1/users/{user['id']}",
                {"credentials": {"password": {"value": password}}},
            )
        return str(user["id"])

    def groups(self) -> dict[str, dict[str, Any]]:
        return {
            group["profile"]["name"]: group
            for group in self.rows("/api/v1/groups")
            if group["type"] == "OKTA_GROUP" and group["profile"]["name"].startswith(PREFIX)
        }

    def _group(self, groups: dict[str, dict[str, Any]], name: str) -> str:
        if name not in groups:
            groups[name] = self.api("POST", "/api/v1/groups", {"profile": {"name": name}})
        return str(groups[name]["id"])

    def apps(self) -> dict[str, dict[str, Any]]:
        return {
            app["label"]: app
            for app in self.rows("/api/v1/apps")
            if app["label"].startswith(PREFIX)
        }

    def _app(self, name: str, body: dict[str, Any]) -> dict[str, Any]:
        body["label"] = name
        body["visibility"] = {"hide": {"web": True, "iOS": True}}
        app: dict[str, Any] = self.api("POST", "/api/v1/apps", body, activate="true")
        return app

    def oidc(self, callback: str | None = None) -> dict[str, Any]:
        app = self.apps().get(OIDC)
        desired = callback or f"{DEV_URL}/accounts/oidc/iki-live/login/callback/"
        if not app:
            return self._app(
                OIDC,
                {
                    "name": "oidc_client",
                    "signOnMode": "OPENID_CONNECT",
                    "credentials": {
                        "oauthClient": {"token_endpoint_auth_method": "client_secret_basic"}
                    },
                    "settings": {
                        "oauthClient": {
                            "application_type": "web",
                            "grant_types": ["authorization_code"],
                            "response_types": ["code"],
                            "redirect_uris": [desired],
                        }
                    },
                },
            )
        if callback:
            uris = app["settings"]["oauthClient"]["redirect_uris"]
            if callback not in uris:
                app["settings"]["oauthClient"]["redirect_uris"] = [callback]
                app = self.api("PUT", f"/api/v1/apps/{app['id']}", app)
        return app

    def saml(self, base: str = DEV_URL, *, assertion_signed: bool = True) -> dict[str, Any]:
        acs = f"{base}/accounts/saml/sso/acs/"
        sign_on = {
            "ssoAcsUrl": acs,
            "recipient": acs,
            "destination": acs,
            "audience": f"{base}/accounts/saml/sso/metadata/",
            "subjectNameIdTemplate": "${user.userName}",
            "subjectNameIdFormat": EMAIL_NAME_ID,
            "responseSigned": True,
            "assertionSigned": assertion_signed,
            "signatureAlgorithm": "RSA_SHA256",
            "digestAlgorithm": "SHA256",
            "honorForceAuthn": True,
            "requestCompressed": True,
            "authnContextClassRef": (
                "urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport"
            ),
        }
        app = self.apps().get(SAML)
        if not app:
            return self._app(
                SAML,
                {
                    "signOnMode": "SAML_2_0",
                    "settings": {"signOn": sign_on},
                },
            )
        current = app["settings"]["signOn"]
        if any(current.get(k) != v for k, v in sign_on.items()):
            current.update(sign_on)
            app = self.api("PUT", f"/api/v1/apps/{app['id']}", app)
        return app

    def _clean_secret(self, receipt: TextIO, app_id: str, path: str) -> dict[str, Any]:
        """Only the recorded temporary ID can be removed, even after an interruption."""
        receipt.seek(0)
        saved = receipt.read().split()
        rows = self.rows(path)
        if saved:
            if len(saved) != 3 or saved[0] != app_id or saved[1] == saved[2]:
                raise LiveIdpError("The temporary credential receipt does not match this app.")
            _, original, temporary = saved
            if not any(row["id"] == original and row["status"] == "ACTIVE" for row in rows):
                raise LiveIdpError("The original Okta credential is missing or inactive.")
            for row in rows:
                if row["id"] == temporary:
                    target = f"{path}/{temporary}"
                    if row["status"] == "ACTIVE":
                        self.api("POST", target + "/lifecycle/deactivate")
                    self.api("DELETE", target)
                    break
            rows = self.rows(path)
            if [row["id"] for row in rows] != [original]:
                raise LiveIdpError("Could not verify removal of the temporary Okta credential.")
            receipt.seek(0)
            receipt.truncate()
        if len(rows) >= 2:
            raise LiveIdpError("The Okta test app already has two credentials. Free a slot first.")
        if len(rows) != 1 or rows[0]["status"] != "ACTIVE":
            raise LiveIdpError("The Okta test app needs one active credential.")
        return rows[0]

    @contextmanager
    def temporary_oidc_secret(self) -> Iterator[None]:
        """Okta masks existing values. Use one additional credential for this run."""
        apps = [app for app in self.rows("/api/v1/apps") if app.get("label") == OIDC]
        if len(apps) != 1 or apps[0].get("name") != "oidc_client":
            raise LiveIdpError("Expected one dedicated iki-live-oidc app. Run Okta setup first.")
        app = apps[0]
        app_id = app["id"]
        path = f"/api/v1/apps/{app_id}/credentials/secrets"
        file = Path.home() / ".config/iki-live/okta-oidc.ids"
        file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with signal_cleanup(), file.open("a+") as receipt:
            try:
                fcntl.flock(receipt, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise LiveIdpError("Another Okta check is running.") from None
            original = self._clean_secret(receipt, app_id, path)
            try:
                # Defer interruption until the ID is durable. Never persist the value.
                mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
                try:
                    created = self.api("POST", path)
                    temporary = created["id"]
                    if temporary == original["id"] or not re.fullmatch(r"[\w-]+", temporary):
                        raise LiveIdpError("Okta returned no distinct temporary credential ID.")
                    receipt.write(f"{app_id} {original['id']} {temporary}\n")
                    receipt.flush()
                    os.fsync(receipt.fileno())
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, mask)
                secret = created.get("client_secret")
                if not secret or secret.startswith("*"):
                    raise LiveIdpError("Okta did not return a usable temporary OIDC secret.")
                self._oidc_fields = {
                    "issuer": self.origin,
                    "client_id": app["credentials"]["oauthClient"]["client_id"],
                    "client_secret": secret,
                }
                yield
            finally:
                self._oidc_fields = None
                remaining = self._clean_secret(receipt, app_id, path)
                for field in ("id", "created", "status", "secret_hash", "client_secret"):
                    if remaining.get(field) != original.get(field):
                        raise LiveIdpError("The original Okta credential changed during the check.")
                sys.stdout.write("Verified the original Okta credential is unchanged and alone.\n")

    def browser_fields(self, protocol: str, base: str, callback: str) -> dict[str, str]:
        if protocol == "saml":
            app = self.saml(base)
            metadata = app.get("_links", {}).get("metadata", {}).get("href", "")
            if not metadata.startswith(self.origin + "/"):
                raise LiveIdpError("Okta returned no SAML metadata URL for the fixture app.")
            # The management metadata link requires authentication. Pass the XML
            # through Iki's paste flow without sending the management token to Iki.
            response = self._request("GET", metadata, accept="application/xml")
            return {"metadata_xml": response.text}
        if not self._oidc_fields:
            raise LiveIdpError("Start the Okta check with a temporary OIDC credential.")
        return self._oidc_fields.copy()

    def set_redirect(self, callback: str) -> None:
        self.oidc(callback)

    def hosted_login(self, page: Page, account: str, *, fresh: bool = False) -> None:
        page.wait_for_url(lambda url: url.startswith(self.origin + "/"), wait_until="commit")
        user = page.locator('input[name="identifier"]:visible, input[name="username"]:visible')
        password = page.locator('input[type="password"]:visible')
        user.or_(password).first.wait_for()
        if user.count():
            if not page.url.startswith(self.origin + "/"):
                raise LiveIdpError("Okta's login form moved off the configured origin.")
            user.fill(self.address(account))
            if not password.count():
                page.locator(
                    'input[type="submit"]:visible, button[type="submit"]:visible'
                ).first.click()
        password.wait_for()
        if not page.url.startswith(self.origin + "/"):
            raise LiveIdpError("Okta's password form moved off the configured origin.")
        password.fill(self.credentials.password(self.address(account)))
        page.locator('input[type="submit"]:visible, button[type="submit"]:visible').first.click()

    def check_overage_fixture(self) -> None:
        user = self.user("overage")
        count = sum(
            group["profile"]["name"].startswith(OVERAGE_PREFIX)
            for group in self.rows(f"/api/v1/users/{user['id']}/groups")
        )
        if count <= OKTA_GROUP_LIMIT:
            raise LiveIdpError("The Okta overage fixture needs more than 100 groups. Run setup.")

    def policies(self, kind: str) -> list[dict[str, Any]]:
        return self.rows("/api/v1/policies", type=kind)

    def _policy(self, kind: str, name: str, **body: Any) -> str:
        path = "/api/v1/policies"
        old = next((row for row in self.policies(kind) if row["name"] == name), None)
        payload = {"name": name, "type": kind, "status": "ACTIVE", **body}
        updated = (
            self.api("PUT", f"{path}/{old['id']}", payload)
            if old
            else self.api("POST", path, payload)
        )
        return str(updated["id"])

    def _rule(self, policy: str, kind: str, name: str, **body: Any) -> None:
        path = f"/api/v1/policies/{policy}/rules"
        old = next((row for row in self.rows(path) if row["name"] == name), None)
        payload = {"name": name, "type": kind, "status": "ACTIVE", **body}
        if old:
            self.api("PUT", f"{path}/{old['id']}", payload)
        else:
            self.api("POST", path, payload)

    def _authentication(self, group: str, apps: list[dict[str, Any]]) -> None:
        people = {"people": {"groups": {"include": [group]}}}
        access = self._policy("ACCESS_POLICY", SIGN_IN)
        self._rule(
            access,
            "ACCESS_POLICY",
            PREFIX + "password",
            conditions=people,
            actions={
                "appSignOn": {
                    "access": "ALLOW",
                    "verificationMethod": {
                        "factorMode": "1FA",
                        "type": "ASSURANCE",
                        "reauthenticateIn": "PT2H",
                        "constraints": [{"knowledge": {"types": ["password"], "required": True}}],
                    },
                }
            },
        )
        session = self._policy("OKTA_SIGN_ON", GLOBAL_SESSION, priority=1, conditions=people)
        self._rule(
            session,
            "SIGN_ON",
            PREFIX + "password-session",
            actions={
                "signon": {
                    "access": "ALLOW",
                    "requireFactor": False,
                    "primaryFactor": "PASSWORD_IDP",
                    "session": {
                        "maxSessionIdleMinutes": 120,
                        "maxSessionLifetimeMinutes": 120,
                        "usePersistentCookie": False,
                    },
                }
            },
        )
        enrollment = self._policy(
            "MFA_ENROLL",
            ENROLLMENT,
            priority=1,
            conditions=people,
            settings={
                "type": "AUTHENTICATORS",
                "authenticators": [
                    {"key": "okta_password", "enroll": {"self": "REQUIRED"}},
                    {"key": "okta_verify", "enroll": {"self": "OPTIONAL"}},
                ],
            },
        )
        self._rule(
            enrollment,
            "MFA_ENROLL",
            PREFIX + "password-enrollment",
            actions={"enroll": {"self": "CHALLENGE"}},
        )
        for app in apps:
            self.api("PUT", f"/api/v1/apps/{app['id']}/policies/{access}")

    def setup(self) -> None:
        groups = self.groups()
        test_group = self._group(groups, TEST_USERS)
        self._group(groups, PUSH_GROUP)
        users = {account: self._user(account) for account in ACCOUNTS}
        existing = self.rows(f"/api/v1/groups/{test_group}/users")
        if any(row["id"] not in users.values() for row in existing):
            raise LiveIdpError("The Okta test policy group contains a non-fixture account.")
        for user in users.values():
            self.api("PUT", f"/api/v1/groups/{test_group}/users/{user}")
        # The SCIM workflow adds and removes the fixture membership through Okta.
        apps = [self.oidc(), self.saml()]
        self._authentication(test_group, apps)
        for app, accounts in zip(apps, (("oidc", "overage"), ("saml",)), strict=True):
            for account in accounts:
                self.api("POST", f"/api/v1/apps/{app['id']}/users", {"id": users[account]})
        scim = OktaScim(self, apps[1]["id"], users["scim"], groups[PUSH_GROUP]["id"])
        scim.assign(False)
        scim.push_member(False)
        overage = users["overage"]
        memberships = {row["id"] for row in self.rows(f"/api/v1/users/{overage}/groups")}
        for index in range(OKTA_GROUP_LIMIT + 1):
            group = self._group(groups, f"{OVERAGE_PREFIX}{index:03}")
            if group not in memberships:
                self.api("PUT", f"/api/v1/groups/{group}/users/{overage}")

    @contextmanager
    def scim(
        self, base: str, token: str, *, connection_seen: Callable[[], bool]
    ) -> Iterator["OktaScim"]:
        from .scim import Observation, waited

        self.scim_login = f"scim-{secrets.token_hex(4)}"
        login_app = self.saml()
        groups = self.groups()
        group = groups[PUSH_GROUP]["id"]
        user = self._user(self.scim_login, temporary=True)
        app = None
        try:
            self.api("PUT", f"/api/v1/groups/{groups[TEST_USERS]['id']}/users/{user}")
            self.api("POST", f"/api/v1/apps/{login_app['id']}/users", {"id": user})
            if SCIM in self.apps():
                raise LiveIdpError(
                    "An Okta SCIM test app already exists. Remove the stale fixture."
                )
            app = self._app(SCIM, {"name": "scim2headerauth", "signOnMode": "AUTO_LOGIN"})
            with self.credentials.scim_console_entries(base, token) as location:
                sys.stdout.write(f"Okta console window is ready. {location}\n")
                sys.stdout.flush()
                waited("pass the Okta console connector test", connection_seen, within=1800)

                path = f"/api/v1/apps/{app['id']}"
                fixture = OktaScim(self, app["id"], user, group)
                fixture.push_member(False)

                def map_group() -> bool:
                    try:
                        self.api(
                            "POST",
                            path + "/group-push/mappings",
                            {
                                "sourceGroupId": group,
                                "targetGroupName": PUSH_GROUP,
                                "status": "ACTIVE",
                            },
                        )
                    except OktaApiError as error:
                        if error.status == 400:
                            return False
                        raise
                    return True

                waited("enable Group Push in the temporary Okta app", map_group, within=1800)
                waited("push an empty group", Observation(DEV_URL, token, self).group)
                yield fixture
        finally:
            try:
                if app:
                    path = f"/api/v1/apps/{app['id']}"
                    self.api("POST", path + "/lifecycle/deactivate")
                    self.api("DELETE", path)
            finally:
                path = f"/api/v1/users/{user}"
                self.api("POST", path + "/lifecycle/deactivate", sendEmail="false")
                self.api("DELETE", path, sendEmail="false")
                self.credentials.remove(self.address("scim"))
                self.scim_login = "scim"

    def remove(self) -> None:
        for app in self.apps().values():
            path = f"/api/v1/apps/{app['id']}"
            if app["status"] != "INACTIVE":
                self.api("POST", f"{path}/lifecycle/deactivate")
            self.api("DELETE", path)
        for kind in ("ACCESS_POLICY", "OKTA_SIGN_ON", "MFA_ENROLL"):
            for policy in self.policies(kind):
                if policy["name"].startswith(PREFIX) and not policy.get("system"):
                    self.api("DELETE", f"/api/v1/policies/{policy['id']}")
        for group in self.groups().values():
            self.api("DELETE", f"/api/v1/groups/{group['id']}")
        for user in self.rows("/api/v1/users", search=f'profile.login sw "{PREFIX}"'):
            path = f"/api/v1/users/{user['id']}"
            if user["status"] != "DEPROVISIONED":
                self.api("POST", f"{path}/lifecycle/deactivate", sendEmail="false")
            self.api("DELETE", path, sendEmail="false")
            self.credentials.remove(user["profile"]["login"])
        for account in ACCOUNTS:
            self.credentials.remove(self.address(account))


class OktaScim:
    group_skip = ""

    def __init__(self, provider: Okta, app: str, user: str, group: str) -> None:
        self.provider = provider
        self.app = f"/api/v1/apps/{app}"
        self.user = user
        self.group = group

    def assign(self, active: bool) -> None:
        assigned = any(row["id"] == self.user for row in self.provider.rows(self.app + "/users"))
        if active and not assigned:
            self.provider.api("POST", self.app + "/users", {"id": self.user})
        elif assigned and not active:
            self.provider.api("DELETE", f"{self.app}/users/{self.user}")

    def surname(self, value: str) -> None:
        self.provider.api("POST", f"/api/v1/users/{self.user}", {"profile": {"lastName": value}})

    def push_member(self, present: bool) -> None:
        path = f"/api/v1/groups/{self.group}/users"
        found = any(row["id"] == self.user for row in self.provider.rows(path))
        if found != present:
            self.provider.api("PUT" if present else "DELETE", f"{path}/{self.user}")
