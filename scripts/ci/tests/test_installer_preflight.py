"""Exercise the installer preflight without root, DNS or a running cluster."""

import json
import os
import platform
from datetime import date
from pathlib import Path

import pytest
from deploy.installer import preflight

OWNER_PLACEHOLDER = "fixture"
PACKAGE = Path(preflight.__file__).parent


def options(target: Path) -> list[str]:
    return [
        "preflight",
        "--hostname",
        "iki.example.org",
        "--address",
        "8.8.8.8",
        "--data-dir",
        str(target),
        "--access",
        "organization",
        "--database",
        "bundled",
        "--object-store",
        "bundled",
        "--object-hostname",
        "files.example.org",
        "--tls",
        "acme",
        "--json",
    ]


def write_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight, "__file__", str(tmp_path / "preflight.py"))
    (tmp_path / "release.json").write_text(
        json.dumps(
            {
                "tag": "v0.1.0",
                "chart": "iki-0.1.0.tgz",
                "chart_sha256": "a" * 64,
                "server_image": f"ghcr.io/{OWNER_PLACEHOLDER}/iki-server@sha256:{'a' * 64}",
            }
        )
    )
    (tmp_path / "dependencies.json").write_bytes((PACKAGE / "dependencies.json").read_bytes())


@pytest.fixture
def ubuntu(monkeypatch: pytest.MonkeyPatch) -> None:
    def read_proc(path: Path, *args: object, **kwargs: object) -> str:
        assert path == Path("/proc/1/comm")
        return "systemd\n"

    monkeypatch.setattr(platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(
        platform,
        "freedesktop_os_release",
        lambda: {
            "ID": "ubuntu",
            "VERSION_ID": "24.04",
        },
    )
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: set(range(4)), raising=False)
    monkeypatch.setattr(preflight, "memory_available", lambda: 8 * preflight.GIB)
    monkeypatch.setattr(preflight, "disk_available", lambda _: 40 * preflight.GIB)
    monkeypatch.setattr(preflight, "conflicting_ports", list)
    monkeypatch.setattr(preflight, "resolves_to", lambda *_: True)
    read_text = Path.read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda path: read_proc(path) if str(path) == "/proc/1/comm" else read_text(path),
    )


@pytest.mark.usefixtures("ubuntu")
def test_plan_identifies_artifacts_and_choices_and_creates_no_data_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_package(tmp_path, monkeypatch)
    target = tmp_path / "data" / "iki"
    before = set(tmp_path.iterdir())
    # This test qualifies the host checks independently of the release's real support deadline.
    lock = json.loads((tmp_path / "dependencies.json").read_text())
    lock["k3s"]["support_ends_on"] = "2099-01-01"
    (tmp_path / "dependencies.json").write_text(json.dumps(lock))
    assert preflight.main(options(target)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["schema_version"] == 1
    assert result["operation"] == "preflight"
    assert result["passed"] is True
    assert result["plan"]["k3s"]["architecture"] == "arm64"
    assert result["plan"]["k3s"]["version"] == lock["k3s"]["version"]
    assert result["plan"]["component_versions"] == {
        "Helm": lock["helm"]["version"],
        "CloudNativePG": lock["cloudnative_pg"]["version"],
        "PostgreSQL": lock["cloudnative_pg"]["postgresql_version"],
        "SeaweedFS": lock["seaweedfs"]["version"],
        "cert-manager": lock["cert_manager"]["version"],
    }
    assert result["plan"]["release"]["chart"] == "iki-0.1.0.tgz"
    assert result["plan"]["access"] == "Organization sign-in through OIDC or SAML"
    assert result["plan"]["database"] == "CloudNativePG PostgreSQL"
    assert result["plan"]["object_store"] == "SeaweedFS S3 gateway"
    assert result["plan"]["origin"] == "https://iki.example.org"
    assert result["plan"]["object_origin"] == "https://files.example.org"
    assert set(tmp_path.iterdir()) == before


@pytest.mark.usefixtures("ubuntu")
def test_reports_tight_resources_occupied_ports_dns_and_expired_minor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: {0})
    monkeypatch.setattr(preflight, "memory_available", lambda: 2 * preflight.GIB)
    monkeypatch.setattr(preflight, "disk_available", lambda _: 15 * preflight.GIB)
    monkeypatch.setattr(preflight, "conflicting_ports", lambda: ["TCP 443"])
    monkeypatch.setattr(preflight, "resolves_to", lambda *_: False)
    lock = json.loads((PACKAGE / "dependencies.json").read_text())["k3s"]
    checks = preflight.inspect_host(
        preflight.parse_args(options(tmp_path)),
        "amd64",
        lock,
        date.fromisoformat(lock["support_ends_on"]),
    )
    assert [check.id for check in checks if not check.passed] == [
        "k3s_support",
        "cpu",
        "memory",
        "disk",
        "ports",
        "dns",
        "dns",
    ]
    assert "TCP 443" in next(check.detail for check in checks if check.id == "ports")


def test_invalid_cli_input_does_not_print_mistakenly_pasted_secret(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        preflight.parse_args([*options(tmp_path), "--token", "example-secret-value"])
    assert exc.value.code == 2
    assert "example-secret-value" not in capsys.readouterr().err


def test_find_disk_space_without_creating_path(tmp_path: Path) -> None:
    target = tmp_path / "missing" / "nested"
    assert preflight.disk_available(target) > 0
    assert not target.parent.exists()


def test_check_ports_reports_only_listeners_the_installation_needs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def ss(*command: str) -> bytes:
        if command[-1] == "-lt":
            return b"LISTEN 0 128 [::]:443 [::]:*\nLISTEN 0 128 0.0.0.0:22 0.0.0.0:*\n"
        return b"UNCONN 0 0 192.0.2.4%eth0:8472 0.0.0.0:*\n"

    monkeypatch.setattr(preflight, "run_readonly", ss)
    assert preflight.conflicting_ports() == ["TCP 443", "UDP 8472"]
