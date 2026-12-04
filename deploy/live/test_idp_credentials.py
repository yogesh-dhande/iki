"""Offline tests for selecting and calling the live IdP credential source."""

import stat
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

import pytest
from idp import config
from idp.config import Credentials, LiveIdpError, configure
from idp.okta import Okta

SETTING = "IKI_LIVE_SECRET_COMMAND"
PRIVATE_VALUE = "example-secret-never-in-diagnostics"


@pytest.fixture(autouse=True)
def clean_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(SETTING, raising=False)
    monkeypatch.delenv("CI", raising=False)
    for name in config.BROWSER_DEBUG:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "linux")


def executable(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "credential helper"
    path.write_text(f"#!{sys.executable}\nimport sys\n{body}\n")
    path.chmod(0o700)
    return path


def test_command_from_provider_config_reads_secret(tmp_path: Path) -> None:
    helper = executable(
        tmp_path,
        "assert sys.argv[1:] == ['iki-live-entra', 'fixture$account-totp']\n"
        "print('  example value  \\r\\n')",
    )
    directory = tmp_path / ".config" / "iki-live"
    directory.mkdir(parents=True)
    (directory / "entra.env").write_text(f'{SETTING}="{helper}"\n')
    configure("entra")

    assert Credentials("entra").read("fixture$account-totp") == "  example value  "


def test_environment_overrides_provider_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = executable(tmp_path, "print('example value')")
    directory = tmp_path / ".config" / "iki-live"
    directory.mkdir(parents=True)
    (directory / "okta.env").write_text(f"{SETTING}=/unused\n")
    monkeypatch.setenv(SETTING, str(helper))
    monkeypatch.setattr(sys, "platform", "darwin")
    configure("okta")

    assert Credentials("okta").read("api-token") == "example value"


@pytest.mark.parametrize(
    ("ending", "error"),
    [("sys.exit(7)", "exited with status 7"), ("import time; time.sleep(60)", "timed out")],
)
def test_command_error_omits_child_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    ending: str,
    error: str,
) -> None:
    helper = executable(
        tmp_path,
        f"print({PRIVATE_VALUE!r}, flush=True)\n"
        f"print({PRIVATE_VALUE!r}, file=sys.stderr, flush=True)\n{ending}",
    )
    monkeypatch.setenv(SETTING, str(helper))
    monkeypatch.setattr(config, "SECRET_READ_TIMEOUT", 1)

    with pytest.raises(LiveIdpError, match=error) as raised:
        Credentials("okta").read("api-token")

    assert "iki-live-okta" in str(raised.value)
    assert "api-token" in str(raised.value)
    assert PRIVATE_VALUE not in "".join(traceback.format_exception(raised.value))
    assert PRIVATE_VALUE not in caplog.text
    assert capfd.readouterr() == ("", "")


def test_darwin_defaults_to_keychain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list[list[str]] = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        assert kwargs.get("timeout", 0) > 0
        return subprocess.CompletedProcess(args, 0, b"example value\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert Credentials("okta").read("api-token") == "example value"
    assert calls == [
        [
            "/usr/bin/security",
            "find-generic-password",
            "-s",
            "iki-live-okta",
            "-a",
            "api-token",
            "-w",
        ]
    ]


def test_linux_requires_command() -> None:
    with pytest.raises(LiveIdpError, match=r"IKI_LIVE_SECRET_COMMAND.*\.config/iki-live"):
        Credentials("entra")


def test_okta_token_override_skips_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SETTING, "/unused")
    monkeypatch.setenv("IKI_LIVE_OKTA_API_TOKEN", "override-value")
    monkeypatch.setenv("IKI_LIVE_OKTA_ORG_URL", "https://example.test")

    with Okta().http as session:
        assert session.headers["Authorization"] == "SSWS override-value"


def test_fixture_passwords_use_the_command_and_scim_uses_a_fresh_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = executable(
        tmp_path,
        "assert sys.argv[1:] == ['iki-live-okta', 'fixture']\nprint('example password')",
    )
    monkeypatch.setenv(SETTING, str(helper))
    credentials = Credentials("okta")

    assert credentials.setup_password("fixture") == ("example password", False)
    assert credentials.password("fixture") == "example password"
    password, generated = credentials.setup_password("temporary", temporary=True)
    assert generated
    assert credentials.password("temporary") == password
    credentials.remove("temporary")
    with pytest.raises(LiveIdpError, match="exited with status 1"):
        credentials.password("temporary")


def test_scim_console_files_are_private_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SETTING, "/unused")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    with Credentials("okta").scim_console_entries("https://example.test", PRIVATE_VALUE) as notice:
        (directory,) = tmp_path.iterdir()
        bearer = directory / "iki-live-scim-bearer"
        assert str(directory) in notice
        assert PRIVATE_VALUE not in notice
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert stat.S_IMODE(bearer.stat().st_mode) == 0o600
        assert bearer.read_text() == f"Bearer {PRIVATE_VALUE}"
        assert (directory / "iki-live-scim-base-url").read_text() == "https://example.test/scim/v2"
    assert not directory.exists()
