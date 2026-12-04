"""Entra test-tenant configuration, through the operator's Azure CLI session."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode
from uuid import UUID

from playwright.sync_api import Page, TimeoutError

from .config import DEV_URL, PREFIX, Credentials, LiveIdpError, LiveIdpUnavailableError, required
from .okta import ACCOUNTS, OIDC, OVERAGE_PREFIX, PUSH_GROUP, SAML, TEST_USERS

GRAPH = "https://graph.microsoft.com"
LOGIN = "https://login.microsoftonline.com"
APPLICATION_TEMPLATE = "8adf8e6e-67b2-4cf2-a259-e3dc5476c621"
DEFAULT_APP_ROLE = "00000000-0000-0000-0000-000000000000"
CA = "/identity/conditionalAccess"
CONTEXTS = CA + "/authenticationContextClassReferences"
POLICIES = CA + "/policies"
SIGNING = PREFIX + "signing"
CA_LICENCE = "Conditional Access authentication context needs an Entra ID P1 licence."
GROUP_LICENCE = "Automated group provisioning needs an Entra ID P1 licence."
CA_SCOPES = ("Policy.Read.All", "Policy.ReadWrite.ConditionalAccess")
ENTRA_GROUP_LIMIT = 200
SCOPES = (
    "Application.ReadWrite.All",
    "AppRoleAssignment.ReadWrite.All",
    "Group.ReadWrite.All",
    "User.ReadWrite.All",
)


def fixture_user_role(roles: list[dict[str, Any]]) -> str:
    # Graph accepts the zero role only for applications that define no roles.
    if not roles:
        return DEFAULT_APP_ROLE
    available = {
        role["displayName"]: role["id"]
        for role in roles
        if role["isEnabled"] and "User" in role["allowedMemberTypes"]
    }
    for name in ("User", "msiam_access"):
        if name in available:
            return str(available[name])
    raise LiveIdpError("The Entra application has no enabled fixture user role.")


def code_for_seed(seed: str, at: float) -> str:
    key = base64.b32decode(seed.replace(" ", "").upper(), casefold=True)
    digest = hmac.digest(key, struct.pack(">Q", int(at) // 30), hashlib.sha1)
    index = digest[-1] & 15
    return f"{(int.from_bytes(digest[index : index + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06}"


class Entra:
    def __init__(self) -> None:
        self.credentials = Credentials("entra")
        try:
            self.tenant = str(UUID(required("IKI_LIVE_ENTRA_TENANT_ID")))
        except ValueError:
            raise LiveIdpError("IKI_LIVE_ENTRA_TENANT_ID must be a tenant UUID.") from None
        self.domain = required("IKI_LIVE_ENTRA_PRIMARY_DOMAIN")
        if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]+", self.domain, re.I):
            raise LiveIdpError("IKI_LIVE_ENTRA_PRIMARY_DOMAIN must be a DNS name.")
        self.scim_login = "scim"
        self.premium = os.environ.get("IKI_LIVE_ENTRA_P1", "") == "1"
        self.conditional_access = False
        az = shutil.which("az")
        if az is None:
            raise LiveIdpError("Install the Azure CLI and sign in to the test tenant first.")
        self.az = az
        account = self._az("account", "show")
        if account.get("tenantId", "").lower() != self.tenant:
            raise LiveIdpError("Azure CLI is signed in to a different tenant.")

    def _az(self, *args: str, data: Any = None) -> Any:
        try:
            result = subprocess.run(  # noqa: S603 - Azure CLI with fixed argv structure
                [self.az, *args, "--only-show-errors", "--output", "json"],
                input=json.dumps(data) if data is not None else None,
                capture_output=True,
                text=True,
                check=False,
                timeout=90,
                env={
                    **os.environ,
                    "AZURE_CORE_COLLECT_TELEMETRY": "no",
                    "AZURE_LOGGING_ENABLE_LOG_FILE": "false",
                },
            )
        except (OSError, subprocess.TimeoutExpired):
            raise LiveIdpError("Azure CLI could not complete a live IdP request.") from None
        if result.returncode:
            if args[:2] == ("account", "show"):
                raise LiveIdpError("Sign in to the test tenant with Azure CLI first.")
            detail = result.stderr.casefold()
            target = args[4] if args[:1] == ("rest",) else ""
            if any(
                term in detail
                for term in (
                    "does not have a premium license",
                    "requires a premium license",
                    "requires a valid license",
                    "featurerequirespremium",
                    "tenantnotlicensed",
                    "not licensed to use",
                )
            ):
                if CA in target:
                    raise LiveIdpUnavailableError(CA_LICENCE)
                if "/synchronization" in target:
                    raise LiveIdpUnavailableError(
                        "Graph provisioning needs an Entra ID P1 licence."
                    )
            if (
                "Insufficient privileges" in result.stderr
                or "Authorization_RequestDenied" in result.stderr
            ):
                scopes: tuple[str, ...] = SCOPES
                if CA in target:
                    scopes = CA_SCOPES
                elif "/synchronization" in target:
                    scopes = ("Synchronization.ReadWrite.All",)
                raise LiveIdpError(
                    "Graph denied the request. Check the delegated scopes and tenant role. "
                    "Expected scopes: " + ", ".join(scopes) + "."
                )
            endpoint = args[4].removeprefix(GRAPH + "/v1.0/").split("/")[0].split("?")[0]
            label = re.sub(r"[^a-zA-Z]", "", endpoint)
            raise LiveIdpError(f"Azure CLI failed on Graph {args[2].upper()} {label}.")
        try:
            return json.loads(result.stdout) if result.stdout.strip() else None
        except ValueError:
            raise LiveIdpError("Azure CLI returned invalid JSON.") from None

    def api(self, method: str, path: str, body: Any = None) -> Any:
        url = path if path.startswith("https://") else GRAPH + "/v1.0" + path
        if not url.startswith(GRAPH + "/v1.0/"):
            raise LiveIdpError("Microsoft Graph returned an unexpected pagination origin.")
        args = ["rest", "--method", method, "--url", url]
        if body is not None:
            args += ["--headers", "Content-Type=application/json", "--body", "@/dev/stdin"]
        return self._az(*args, data=body)

    def rows(self, path: str, query: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if query:
            path += "?" + urlencode(query, quote_via=quote)
        result = []
        while path:
            found = self.api("get", path)
            result.extend(found["value"])
            path = found.get("@odata.nextLink", "")
        return result

    def fixtures(self, path: str) -> dict[str, dict[str, Any]]:
        return {
            row["displayName"]: row
            for row in self.rows(path, {"$filter": f"startswith(displayName,'{PREFIX}')"})
            if row["displayName"].startswith(PREFIX)
        }

    def address(self, account: str) -> str:
        return f"{PREFIX}{self.scim_login if account == 'scim' else account}@{self.domain}"

    def _user(
        self, account: str, users: dict[str, dict[str, Any]], *, temporary: bool = False
    ) -> str:
        name = PREFIX + account
        address = self.address(account)
        old = users.get(name)
        password, generated = self.credentials.setup_password(address, temporary=temporary)
        credentials = {"password": password, "forceChangePasswordNextSignIn": False}
        if old:
            if old["userPrincipalName"].lower() != address.lower():
                raise LiveIdpError("An Entra fixture name belongs to an unexpected user.")
            if generated:
                self.api("patch", f"/users/{old['id']}", {"passwordProfile": credentials})
            return str(old["id"])
        made = self.api(
            "post",
            "/users",
            {
                "accountEnabled": True,
                "displayName": name,
                "givenName": name,
                "surname": "Test",
                "mail": address,
                "mailNickname": name,
                "userPrincipalName": address,
                "passwordProfile": credentials,
            },
        )
        return str(made["id"])

    def _group(self, name: str, groups: dict[str, dict[str, Any]]) -> str:
        if name not in groups:
            groups[name] = self.api(
                "post",
                "/groups",
                {
                    "displayName": name,
                    "mailEnabled": False,
                    "mailNickname": name,
                    "securityEnabled": True,
                },
            )
        return str(groups[name]["id"])

    def _members(self, group: str) -> set[str]:
        return {row["id"] for row in self.rows(f"/groups/{group}/members", {"$select": "id"})}

    def _add_member(self, group: str, user: str) -> None:
        if user not in self._members(group):
            self.api(
                "post",
                f"/groups/{group}/members/$ref",
                {"@odata.id": f"{GRAPH}/v1.0/directoryObjects/{user}"},
            )

    def _app(self, protocol: str, base: str = DEV_URL) -> tuple[dict[str, Any], dict[str, Any]]:
        name = SAML if protocol == "saml" else OIDC
        application = self.fixtures("/applications").get(name)
        principal = self.fixtures("/servicePrincipals").get(name)
        if not application and protocol == "saml":
            result = self.api(
                "post",
                f"/applicationTemplates/{APPLICATION_TEMPLATE}/instantiate",
                {"displayName": name},
            )
            application, principal = result["application"], result["servicePrincipal"]
        elif not application:
            application = self.api(
                "post",
                "/applications",
                {
                    "displayName": name,
                    "signInAudience": "AzureADMyOrg",
                    "groupMembershipClaims": "SecurityGroup",
                    "web": {"redirectUris": [base + "/accounts/oidc/iki-live/login/callback/"]},
                    "optionalClaims": {"idToken": [{"name": "auth_time"}, {"name": "email"}]},
                },
            )
        if not principal:
            principal = self.api("post", "/servicePrincipals", {"appId": application["appId"]})
        updates: dict[str, Any] = {"appRoleAssignmentRequired": True}
        if protocol == "saml":
            updates["preferredSingleSignOnMode"] = "saml"
        self.api("patch", f"/servicePrincipals/{principal['id']}", updates)
        if protocol == "saml":
            self.api(
                "patch",
                f"/applications/{application['id']}",
                {
                    "identifierUris": [base + "/accounts/saml/sso/metadata/"],
                    "web": {"redirectUris": [base + "/accounts/saml/sso/acs/"]},
                },
            )
            cert = self.api(
                "get",
                f"/servicePrincipals/{principal['id']}?"
                "$select=preferredTokenSigningKeyThumbprint,keyCredentials",
            )
            if not cert.get("preferredTokenSigningKeyThumbprint"):
                signed = self.api(
                    "post",
                    f"/servicePrincipals/{principal['id']}/addTokenSigningCertificate",
                    {
                        "displayName": f"CN={SAML}",
                        "endDateTime": (datetime.now(UTC) + timedelta(days=365)).isoformat(),
                    },
                )
                self.api(
                    "patch",
                    f"/servicePrincipals/{principal['id']}",
                    {"preferredTokenSigningKeyThumbprint": signed["thumbprint"]},
                )
        return application, principal

    def _assign(self, principal: str, user: str) -> None:
        path = f"/servicePrincipals/{principal}/appRoleAssignedTo"
        if any(row["principalId"] == user for row in self.rows(path)):
            return
        roles = self.api("get", f"/servicePrincipals/{principal}?$select=appRoles")["appRoles"]
        self.api(
            "post",
            path,
            {"principalId": user, "resourceId": principal, "appRoleId": fixture_user_role(roles)},
        )

    def _signing_policy(self, user: str) -> str:
        contexts = self.rows(CONTEXTS)
        found = next((row for row in contexts if row["displayName"] == SIGNING), None)
        context = {
            "displayName": SIGNING,
            "description": "Iki live signing fixture",
            "isAvailable": True,
        }
        if found:
            context_id = found["id"]
            self.api("patch", f"{CONTEXTS}/{context_id}", context)
        else:
            taken = {row["id"] for row in contexts}
            context_id = next((f"c{i}" for i in range(1, 26) if f"c{i}" not in taken), "")
            if not context_id:
                raise LiveIdpError("The test tenant has no free Conditional Access context.")
            self.api("post", CONTEXTS, {"id": context_id, **context})
        policy = {
            "displayName": SIGNING,
            "state": "enabled",
            "conditions": {
                "users": {"includeUsers": [user]},
                "applications": {"includeAuthenticationContextClassReferences": [context_id]},
                "clientAppTypes": ["all"],
            },
            "grantControls": {"operator": "OR", "builtInControls": ["mfa"]},
            "sessionControls": {
                "signInFrequency": {
                    "isEnabled": True,
                    "frequencyInterval": "everyTime",
                    "authenticationType": "primaryAndSecondaryAuthentication",
                }
            },
        }
        current = self.fixtures(POLICIES).get(SIGNING)
        if current:
            self.api("patch", f"{POLICIES}/{current['id']}", policy)
        else:
            self.api("post", POLICIES, policy)
        return str(context_id)

    def setup(self) -> None:
        # Existing tenant policies and security defaults remain under the tenant admin.
        users = self.fixtures("/users")
        people = {account: self._user(account, users) for account in ACCOUNTS}
        groups = self.fixtures("/groups")
        fixture_group = self._group(TEST_USERS, groups)
        if self._members(fixture_group) - set(people.values()):
            raise LiveIdpError("The Entra fixture group contains a non-fixture account.")
        for user in people.values():
            self._add_member(fixture_group, user)
        self._group(PUSH_GROUP, groups)
        _, oidc = self._app("oidc")
        _, saml = self._app("saml")
        for principal, accounts in ((oidc, ("oidc", "overage")), (saml, ("saml", "scim"))):
            for account in accounts:
                self._assign(principal["id"], people[account])
        if self.premium:
            try:
                self._signing_policy(people["oidc"])
            except LiveIdpUnavailableError as error:
                sys.stdout.write(f"Skipped Conditional Access setup. {error}\n")
        else:
            sys.stdout.write(f"Skipped Conditional Access setup. {CA_LICENCE}\n")
        member_groups = {row["id"] for row in self.rows(f"/users/{people['overage']}/memberOf")}
        for index in range(ENTRA_GROUP_LIMIT + 1):
            group = self._group(f"{OVERAGE_PREFIX}{index:03}", groups)
            if group not in member_groups:
                self._add_member(group, people["overage"])

    def set_redirect(self, callback: str) -> None:
        app = self.fixtures("/applications").get(OIDC)
        if not app:
            raise LiveIdpError("Run Entra setup before starting the browser checks.")
        self.api("patch", f"/applications/{app['id']}", {"web": {"redirectUris": [callback]}})

    def browser_fields(self, protocol: str, base: str, callback: str) -> dict[str, str]:
        app, _ = self._app(protocol, base)
        if protocol == "saml":
            return {
                "metadata_url": (
                    f"{LOGIN}/{self.tenant}/federationmetadata/2007-06/federationmetadata.xml"
                    f"?appid={app['appId']}"
                )
            }
        secret_account = PREFIX + "client-secret-" + app["appId"]
        secret = self.credentials.read(secret_account)
        if not secret:
            if self.credentials.command:
                raise self.credentials.missing(secret_account)
            created = self.api(
                "post",
                f"/applications/{app['id']}/addPassword",
                {"passwordCredential": {"displayName": PREFIX + "client-secret"}},
            )
            secret = created["secretText"]
            self.credentials.store_keychain(secret_account, secret)
        fields = {
            "issuer": f"{LOGIN}/{self.tenant}/v2.0",
            "client_id": app["appId"],
            "client_secret": secret,
        }
        if not self.premium:
            return fields
        try:
            context = next(
                (row["id"] for row in self.rows(CONTEXTS) if row["displayName"] == SIGNING), None
            )
            if not context:
                raise LiveIdpError("Run setup to establish the Entra authentication context.")
        except LiveIdpUnavailableError as error:
            sys.stdout.write(f"Skipped Conditional Access. {error}\n")
        else:
            self.conditional_access = True
            fields.update(signing_assurance="entra_acrs", signing_contexts=context)
        return fields

    def hosted_login(self, page: Page, account: str, *, fresh: bool = False) -> None:
        def at_login() -> bool:
            return page.url.startswith(LOGIN + "/")

        page.wait_for_url(lambda url: url.startswith(LOGIN + "/"), wait_until="commit")
        username = page.locator("#i0116:visible")
        password = page.locator("#i0118:visible")
        submit = page.locator("#idSIButton9")
        username.or_(password).first.wait_for()
        if username.count() and at_login():
            username.fill(self.address(account))
            submit.click()
        password.wait_for()
        if not at_login():
            raise LiveIdpError("Entra's password form moved off the configured origin.")
        password.fill(self.credentials.password(self.address(account)))
        submit.click()
        code = page.locator("#idTxtBx_SAOTCC_OTC:visible")
        enrollment = page.locator("#idSubmit_ProofUp_Redirect:visible")
        alternative = page.get_by_text("Sign in another way", exact=True)
        decline = page.locator("#idBtn_Back:visible")
        requires_context = fresh and self.conditional_access
        try:
            code.or_(enrollment).or_(alternative).or_(decline).first.wait_for(
                timeout=30_000 if requires_context else 5_000
            )
        except TimeoutError:
            if requires_context:
                raise LiveIdpError("Entra did not offer a verification code for signing.") from None
            return
        if not at_login():
            return
        if enrollment.is_visible():
            raise LiveIdpError(
                "Entra requires MFA registration. Enroll the fixture in Software OATH first."
            )
        if not code.is_visible() and alternative.is_visible():
            alternative.click()
            page.get_by_text("Use a verification code", exact=True).click()
            code.wait_for()
        if code.is_visible():
            if not at_login():
                raise LiveIdpError("Entra's verification form moved off the configured origin.")
            seed_account = self.address(account) + "-totp"
            seed = self.credentials.read(seed_account)
            if not seed:
                raise self.credentials.missing(seed_account)
            code.fill(code_for_seed(seed, time.time()))
            page.locator("#idSubmit_SAOTCC_Continue").click()
        elif requires_context:
            raise LiveIdpError("Entra did not offer a verification code for signing.")
        # This prompt is optional after either the password or the verification code.
        with suppress(TimeoutError):
            decline.click(timeout=2500)

    def check_overage_fixture(self) -> None:
        user = self.fixtures("/users")[PREFIX + "overage"]
        groups = self.rows(f"/users/{user['id']}/memberOf", {"$select": "displayName"})
        if (
            sum(row.get("displayName", "").startswith(OVERAGE_PREFIX) for row in groups)
            <= ENTRA_GROUP_LIMIT
        ):
            raise LiveIdpError("The Entra overage fixture needs more than 200 groups. Run setup.")

    @contextmanager
    def scim(
        self, base: str, token: str, *, connection_seen: Callable[[], bool]
    ) -> Iterator["EntraScim"]:
        _, login = self._app("saml")
        self.scim_login = f"scim-{secrets.token_hex(4)}"
        user = self._user(self.scim_login, self.fixtures("/users"), temporary=True)
        group = self.fixtures("/groups")[PUSH_GROUP]["id"] if self.premium else ""
        app = None
        try:
            self._assign(login["id"], user)
            app = self.api(
                "post",
                f"/applicationTemplates/{APPLICATION_TEMPLATE}/instantiate",
                {"displayName": PREFIX + self.scim_login},
            )
            principal = app["servicePrincipal"]["id"]
            sync = f"/servicePrincipals/{principal}/synchronization"
            self._assign(principal, user)
            if group:
                try:
                    self._assign(principal, group)
                except LiveIdpUnavailableError:
                    sys.stdout.write(f"Skipped group changes. {GROUP_LICENCE}\n")
                    group = ""
            job_id = self.api("post", sync + "/jobs", {"templateId": "scim"})["id"]
            job = f"{sync}/jobs/{job_id}"
            credentials = [
                {"key": "BaseAddress", "value": base + "/scim/v2"},
                {"key": "SecretToken", "value": token},
            ]
            self.api("post", job + "/validateCredentials", {"credentials": credentials})
            self.api("put", sync + "/secrets", {"value": credentials})
            yield EntraScim(self, job, user, group)
        finally:
            try:
                if app:
                    # Deleting the disposable app removes the job and its secret.
                    self.api("delete", f"/servicePrincipals/{app['servicePrincipal']['id']}")
                    self.api("delete", f"/applications/{app['application']['id']}")
            finally:
                self.api("delete", f"/users/{user}")
                self.credentials.remove(self.address("scim"))
                self.scim_login = "scim"

    def remove(self) -> None:
        if self.premium:
            with suppress(LiveIdpUnavailableError):
                self._remove_contexts()
        for row in self.fixtures("/servicePrincipals").values():
            self.api("delete", f"/servicePrincipals/{row['id']}")
        for row in self.fixtures("/applications").values():
            self.api("delete", f"/applications/{row['id']}")
            self.credentials.remove(PREFIX + "client-secret-" + row["appId"])
        for row in self.fixtures("/groups").values():
            self.api("delete", f"/groups/{row['id']}")
        for row in self.fixtures("/users").values():
            if row["userPrincipalName"].startswith(PREFIX):
                self.api("delete", f"/users/{row['id']}")
                self.credentials.remove(row["userPrincipalName"])
                self.credentials.remove(row["userPrincipalName"] + "-totp")

    def _remove_contexts(self) -> None:
        for row in self.fixtures(POLICIES).values():
            self.api("delete", f"{POLICIES}/{row['id']}")
        for row in self.rows(CONTEXTS):
            if row["displayName"].startswith(PREFIX):
                self.api("delete", f"{CONTEXTS}/{row['id']}")


class EntraScim:
    def __init__(self, provider: Entra, job: str, user: str, group: str) -> None:
        self.provider = provider
        self.job = job
        self.user = user
        self.group = group
        self.group_skip = "" if group else GROUP_LICENCE
        schema = provider.api("get", job + "/schema")
        self.user_rule = next(
            (
                rule
                for rule in schema["synchronizationRules"]
                if any(mapping["sourceObjectName"] == "User" for mapping in rule["objectMappings"])
            ),
            None,
        )
        self.group_rule = next(
            (
                rule
                for rule in schema["synchronizationRules"]
                if any(mapping["sourceObjectName"] == "Group" for mapping in rule["objectMappings"])
            ),
            None,
        )
        if self.user_rule is None:
            raise LiveIdpError("Entra's SCIM job must have a user synchronization rule.")
        if group and self.group_rule is None:
            raise LiveIdpError("Entra's licensed SCIM job has no group synchronization rule.")
        for mapping in self.user_rule["objectMappings"]:
            if mapping["sourceObjectName"] != "User":
                continue
            attributes = mapping["attributeMappings"]
            external_id = next(
                (m for m in attributes if m["targetAttributeName"] == "externalId"), None
            )
            if external_id is None:
                raise LiveIdpError("Entra's SCIM job has no externalId mapping.")
            if external_id["source"].get("name") != "objectId":
                external_id["source"] = {
                    "name": "objectId",
                    "type": "Attribute",
                    "expression": "[objectId]",
                    "parameters": [],
                }
                provider.api(
                    "put",
                    job + "/schema",
                    {
                        "directories": schema["directories"],
                        "synchronizationRules": schema["synchronizationRules"],
                    },
                )
        self.user_rule_id = self.user_rule["id"]
        self.group_rule_id = self.group_rule["id"] if self.group_rule else ""

    def _sync(self, rule: str, subject: dict[str, Any]) -> None:
        self.provider.api(
            "post",
            self.job + "/provisionOnDemand",
            {"parameters": [{"ruleId": rule, "subjects": [subject]}]},
        )

    def _sync_user(self) -> None:
        self._sync(self.user_rule_id, {"objectId": self.user, "objectTypeName": "User"})

    def assign(self, active: bool) -> None:
        self.provider.api("patch", f"/users/{self.user}", {"accountEnabled": active})
        self._sync_user()

    def surname(self, value: str) -> None:
        self.provider.api("patch", f"/users/{self.user}", {"surname": value})
        self._sync_user()

    def push_member(self, present: bool) -> None:
        member = {"objectId": self.user, "objectTypeName": "User"}
        self.provider._add_member(self.group, self.user) if present else self.provider.api(
            "delete", f"/groups/{self.group}/members/{self.user}/$ref"
        )
        self._sync(
            self.group_rule_id,
            {
                "objectId": self.group,
                "objectTypeName": "Group",
                "links": {"members": [member] if present else []},
            },
        )
