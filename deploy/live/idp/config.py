"""Private contributor configuration and credential access."""

import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

PREFIX = "iki-live-"
PROVIDERS = ("okta", "entra")
DEV_URL = "http://localhost:8000"
SECRET_COMMAND = "IKI_LIVE_SECRET_COMMAND"
SECRET_READ_TIMEOUT = 30
# Suppress Playwright API logs, traces, failure screenshots and inspector even if the
# caller normally enables them. They can contain provider credentials and URLs.
BROWSER_DEBUG = ("DEBUG", "PWDEBUG", "PW_TEST_SCREENSHOT_NO_FONTS_READY")


class LiveIdpError(RuntimeError):
    """An error safe to show to the contributor."""


class LiveIdpUnavailableError(LiveIdpError):
    """A known provider account or licensing prerequisite for an optional check."""


@contextmanager
def signal_cleanup() -> Iterator[None]:
    def interrupted(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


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


class Credentials:
    def __init__(self, provider: str) -> None:
        self.service = PREFIX + provider
        self.command = os.environ.get(SECRET_COMMAND, "")
        if self.command.startswith("~/"):
            self.command = str(Path.home() / self.command[2:])
        self._temporary: dict[str, str] = {}
        if not self.command and sys.platform != "darwin":
            raise LiveIdpError(
                f"Set {SECRET_COMMAND} in the environment or ~/.config/iki-live/{provider}.env "
                "to an executable that accepts a service and account."
            )

    def read(self, account: str) -> str:
        if account in self._temporary:
            return self._temporary[account]
        source = SECRET_COMMAND if self.command else "Keychain"
        target = f"{self.service} account {account}"
        args = (
            [self.command, self.service, account]
            if self.command
            else [
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                self.service,
                "-a",
                account,
                "-w",
            ]
        )
        try:
            result = subprocess.run(  # noqa: S603 - configured executable and fixed argv structure
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=SECRET_READ_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            raise LiveIdpError(f"{source} timed out reading {target}.") from None
        except (OSError, ValueError):
            raise LiveIdpError(f"Could not run {source} to read {target}.") from None
        if result.returncode:
            if self.command:
                raise LiveIdpError(
                    f"{source} exited with status {result.returncode} while reading {target}."
                )
            return ""
        try:
            return result.stdout.decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError:
            raise LiveIdpError(f"{source} returned invalid UTF-8 for {target}.") from None

    def missing(self, account: str) -> LiveIdpError:
        source = SECRET_COMMAND if self.command else "Keychain"
        return LiveIdpError(
            f"Make a credential for {self.service} account {account} available through {source}."
        )

    def password(self, account: str) -> str:
        found = self.read(account)
        if found:
            return found
        if self.command:
            raise self.missing(account)
        raise LiveIdpError("A test-user password is missing from Keychain. Run setup.")

    def setup_password(self, account: str, *, temporary: bool = False) -> tuple[str, bool]:
        """Return the fixture password and whether setup generated it."""
        if not (self.command and temporary):
            found = self.read(account)
            if found:
                return found, False
            if self.command:
                raise self.missing(account)
        password = "aA2!" + secrets.token_urlsafe(32)
        if self.command:
            self._temporary[account] = password
        else:
            self.store_keychain(account, password)
            if self.read(account) != password:
                raise LiveIdpError("Could not verify the live IdP Keychain entry.")
        return password, True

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

    def store_keychain(self, account: str, value: str) -> None:
        def escaped(part: str) -> str:
            if "\n" in part or "\r" in part:
                raise LiveIdpError("A live IdP Keychain entry contained a newline.")
            return part.replace("\\", "\\\\").replace('"', '\\"')

        self._write(
            f'add-generic-password -U -s "{self.service}" -a "{escaped(account)}" '
            f'-w "{escaped(value)}"'
        )

    def remove(self, account: str) -> None:
        if self.command:
            self._temporary.pop(account, None)
        elif self.read(account):
            self._write(f'delete-generic-password -s "{self.service}" -a "{account}"')

    @contextmanager
    def scim_console_entries(self, base: str, token: str) -> Iterator[str]:
        entries = {
            PREFIX + "scim-base-url": base + "/scim/v2",
            PREFIX + "scim-bearer": "Bearer " + token,
        }
        if self.command:
            with TemporaryDirectory(prefix="iki-live-scim-") as directory:
                for account, value in entries.items():
                    path = Path(directory) / account
                    path.touch(mode=0o600, exist_ok=False)
                    path.write_text(value)
                yield f"See the temporary SCIM files in {directory}."
            return
        saved = []
        try:
            for account, value in entries.items():
                self.store_keychain(account, value)
                saved.append(account)
            yield "See the temporary SCIM Keychain entries."
        finally:
            for account in saved:
                self.remove(account)
