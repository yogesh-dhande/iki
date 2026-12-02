"""Private contributor configuration and local Keychain access."""

import os
import re
import secrets
import shlex
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

PREFIX = "iki-live-"
PROVIDERS = ("okta", "entra")
DEV_URL = "http://localhost:8000"
# Suppress Playwright API logs, traces, failure screenshots and inspector even if the
# caller normally enables them. They can contain provider credentials and URLs.
BROWSER_DEBUG = ("DEBUG", "PWDEBUG", "PW_TEST_SCREENSHOT_NO_FONTS_READY")


class LiveIdpError(RuntimeError):
    """An error safe to show to the contributor."""


class LiveIdpUnavailableError(LiveIdpError):
    """A known provider account or licensing prerequisite for an optional check."""


def configure(provider: str) -> None:
    if os.environ.get("CI"):
        raise LiveIdpError("Live identity-provider checks are disabled on CI.")
    if provider not in PROVIDERS:
        raise LiveIdpError("Choose PROVIDER=okta or PROVIDER=entra.")
    for name in BROWSER_DEBUG:
        os.environ.pop(name, None)
    path = Path.home() / ".config" / "iki-live" / f"{provider}.env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            raise LiveIdpError(f"Invalid assignment in {provider}.env.") from None
        if words[:1] == ["export"]:
            words = words[1:]
        if not words:
            continue
        if len(words) != 1 or not re.fullmatch(r"[A-Z][A-Z0-9_]*=.*", words[0]):
            raise LiveIdpError(f"Invalid assignment in {provider}.env.")
        key, _, value = words[0].partition("=")
        if key.startswith(f"{provider.upper()}_"):
            key = "IKI_LIVE_" + key
        if not key.startswith("IKI_LIVE_"):
            raise LiveIdpError(f"Invalid setting in {provider}.env.")
        os.environ.setdefault(key, value)


def required(key: str) -> str:
    if not os.environ.get(key):
        raise LiveIdpError(f"Set {key} in the environment or private provider configuration.")
    return os.environ[key]


def https_origin(value: str, setting: str) -> str:
    value = value.rstrip("/")
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.path
        or parts.query
        or parts.fragment
    ):
        raise LiveIdpError(f"{setting} must be an HTTPS origin.")
    return value


class Keychain:
    def __init__(self, provider: str) -> None:
        self.service = PREFIX + provider

    def read(self, account: str) -> str:
        result = subprocess.run(  # noqa: S603 - fixed system Keychain command
            ["/usr/bin/security", "find-generic-password", "-s", self.service, "-a", account, "-w"],
            capture_output=True,
            check=False,
            text=True,
        )
        return result.stdout.rstrip("\n") if result.returncode == 0 else ""

    def _write(self, command: str) -> None:
        # The interactive shell accepts commands over stdin, so passwords never
        # appear in the process arguments or in shell history.
        result = subprocess.run(
            ["/usr/bin/security", "-i"],
            input=command + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode or "SecKeychain" in result.stderr:
            raise LiveIdpError("Could not change a live IdP Keychain entry.")

    def password(self, account: str, *, create: bool = False) -> str:
        found = self.read(account)
        if found:
            return found
        if not create:
            raise LiveIdpError("A test-user password is missing from Keychain. Run setup.")
        new = "aA2!" + secrets.token_urlsafe(32)
        self.store(account, new)
        if self.read(account) != new:
            raise LiveIdpError("Could not verify the live IdP Keychain entry.")
        return new

    def store(self, account: str, value: str) -> None:
        def escaped(part: str) -> str:
            if "\n" in part or "\r" in part:
                raise LiveIdpError("A live IdP Keychain entry contained a newline.")
            return part.replace("\\", "\\\\").replace('"', '\\"')

        self._write(
            f'add-generic-password -U -s "{self.service}" -a "{escaped(account)}" '
            f'-w "{escaped(value)}"'
        )

    def remove(self, account: str) -> None:
        if self.read(account):
            self._write(f'delete-generic-password -s "{self.service}" -a "{account}"')
