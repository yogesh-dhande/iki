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


class TestOrg(Okta):
    """An app with one existing credential. GET never reveals a usable secret."""

    __test__ = False
    path = "/api/v1/apps/app/credentials/secrets"

    def __init__(self) -> None:
        self.origin = "https://example.test"
        self._oidc_fields = None
        self.credentials_by_id = {"original": "ACTIVE"}
        self.calls: list[tuple[str, str]] = []
        self.created = 0
        self.fail_delete = False
        self.fingerprint = "original-hash"

    def rows(self, path: str, **params: str) -> list[dict[str, Any]]:
        if path == "/api/v1/apps":
            return [
                {
                    "label": "iki-live-oidc",
                    "id": "app",
                    "name": "oidc_client",
                    "credentials": {"oauthClient": {"client_id": "client"}},
                }
            ]
        assert path == self.path
        return [
            {"id": key, "status": status, "client_secret": "*****", "secret_hash": self.fingerprint}
            for key, status in self.credentials_by_id.items()
        ]

    def api(self, method: str, path: str, body: Any = None, **params: str) -> Any:
        assert path.startswith(self.path)
        suffix = path.removeprefix(self.path)
        self.calls.append((method, suffix))
        if method == "POST" and not suffix:
            assert len(self.credentials_by_id) == 1
            self.created += 1
            key = f"temporary{self.created}"
            self.credentials_by_id[key] = "ACTIVE"
            return {"id": key, "client_secret": PRIVATE_VALUE}
        key = suffix.split("/")[1]
        assert key.startswith("temporary")
        if method == "POST":
            assert suffix == f"/{key}/lifecycle/deactivate"
            assert self.credentials_by_id[key] == "ACTIVE"
            self.credentials_by_id[key] = "INACTIVE"
        else:
            assert method == "DELETE" and self.credentials_by_id[key] == "INACTIVE"
            if self.fail_delete:
                raise LiveIdpError("Deletion interrupted")
            del self.credentials_by_id[key]
        return None


@pytest.mark.parametrize("interruption", [None, KeyboardInterrupt, LiveIdpError])
def test_okta_uses_one_temporary_credential_and_cleans_it_on_exit(
    interruption: type[BaseException] | None, capsys: pytest.CaptureFixture[str]
) -> None:
    org = TestOrg()
    receipt = Path.home() / ".config/iki-live/okta-oidc.ids"

    def run() -> None:
        with org.temporary_oidc_secret():
            for _ in range(2):
                fields = org.browser_fields("oidc", config.DEV_URL, "")
                assert fields["client_secret"] == PRIVATE_VALUE
            assert receipt.read_text().split() == ["app", "original", "temporary1"]
            with (
                pytest.raises(LiveIdpError, match="Another Okta check"),
                org.temporary_oidc_secret(),
            ):
                pytest.fail("The second run must not sweep a live credential")
            if interruption:
                raise interruption()

    if interruption:
        with pytest.raises(interruption):
            run()
    else:
        run()
    assert org.created == 1 and org.credentials_by_id == {"original": "ACTIVE"}
    assert not receipt.read_text()
    assert PRIVATE_VALUE not in str(capsys.readouterr())
    with pytest.raises(LiveIdpError, match="temporary"):
        org.browser_fields("oidc", config.DEV_URL, "")


@pytest.mark.parametrize("active", [True, False])
def test_okta_sweeps_only_a_recorded_credential_before_next_run(active: bool) -> None:
    org = TestOrg()
    org.fail_delete = True
    with pytest.raises(LiveIdpError, match="Deletion interrupted"), org.temporary_oidc_secret():
        pass
    if active:
        org.credentials_by_id["temporary1"] = "ACTIVE"
    org.fail_delete = False
    with org.temporary_oidc_secret():
        assert org.credentials_by_id == {"original": "ACTIVE", "temporary2": "ACTIVE"}
    assert org.credentials_by_id == {"original": "ACTIVE"}


def test_okta_never_touches_an_unrecognized_second_credential() -> None:
    org = TestOrg()
    org.credentials_by_id["unknown"] = "ACTIVE"
    with pytest.raises(LiveIdpError, match="two credentials"), org.temporary_oidc_secret():
        pytest.fail("No slot is free")
    assert not org.calls


def test_okta_verifies_the_original_credential_is_unchanged() -> None:
    org = TestOrg()
    with (
        pytest.raises(LiveIdpError, match="original Okta credential changed"),
        org.temporary_oidc_secret(),
    ):
        org.fingerprint = "changed"
