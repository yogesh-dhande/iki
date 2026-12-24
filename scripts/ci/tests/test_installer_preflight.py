"""Exercise the installer preflight without root, DNS or a running cluster."""

import json
import os
import platform
from datetime import date
from pathlib import Path
from typing import Never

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
    monkeypatch.setattr(preflight, "conflicting_ports", lambda *_: [])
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
    preflight.print_plan(result["plan"], "Plan")
    out = capsys.readouterr().out
    assert "480 minutes without activity" in out and "24 hours after sign-in" in out
    assert "Waiting for a file or bundle to upload counts as activity" in out
    assert "Background refreshes do not" in out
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
    monkeypatch.setattr(preflight, "conflicting_ports", lambda *_: ["TCP 443"])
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


def loopback(target: Path, *extra: str) -> list[str]:
    return [
        "preflight", "--loopback", "--data-dir", str(target), "--access", "personal",
        "--database", "bundled", "--object-store", "bundled", "--json", *extra,
    ]  # fmt: skip


@pytest.mark.usefixtures("ubuntu")
def test_a_loopback_plan_listens_on_this_machine_only_without_names_or_certificates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_package(tmp_path, monkeypatch)
    lock = json.loads((tmp_path / "dependencies.json").read_text())
    lock["k3s"]["support_ends_on"] = "2099-01-01"
    (tmp_path / "dependencies.json").write_text(json.dumps(lock))
    asked: list[tuple[int, ...]] = []

    def conflicting(ports: tuple[int, ...]) -> list[str]:
        asked.append(ports)
        return []

    monkeypatch.setattr(preflight, "conflicting_ports", conflicting)
    monkeypatch.setattr(preflight, "resolves_to", lambda *_: pytest.fail("no name to resolve"))
    assert preflight.main(loopback(tmp_path / "iki", "--port", "8600")) == 0
    result = json.loads(capsys.readouterr().out)
    plan = result["plan"]
    assert plan["origin"] == "http://localhost:8600"
    assert plan["object_origin"] == "http://localhost:8601"
    assert plan["listen"] == "This machine only (loopback)"
    assert plan["access"] == "One owner with a passkey"
    assert plan["tls"].startswith("None")
    assert "cert-manager" not in plan["component_versions"]
    # Its own two ports and the cluster's, never 80 or 443.
    assert asked == [(8600, 8601, 6443, 10250)] and plan["ports"]["tcp"] == [
        8600,
        8601,
        6443,
        10250,
    ]
    assert [check["id"] for check in result["checks"]] == [
        "k3s_support", "platform", "automatic_updates", "cpu", "memory", "disk", "ports",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--hostname", "iki.example.org"), "leave out --hostname"),
        (("--tls", "acme"), "leave out --tls"),
        (("--address", "192.0.2.1"), "leave out --address"),
        (("--port", "80"), "from 1024 to 65534"),
        (("--port", "65535"), "from 1024 to 65534"),
    ],
)
def test_loopback_refuses_network_options(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: tuple[str, ...], message: str
) -> None:
    with pytest.raises(SystemExit) as exc:
        preflight.parse_args(loopback(tmp_path, *extra))
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


class Recording(preflight.PreflightParser):
    def __init__(self) -> None:
        super().__init__()
        self.errors: list[str] = []
        preflight.add_plan_arguments(self)
        self.add_argument("command")

    def error(self, message: str) -> Never:
        self.errors.append(message)
        raise SystemExit(2)


def test_loopback_is_for_personal_access_and_bundled_files(tmp_path: Path) -> None:
    parser = Recording()
    errors = parser.errors
    organization = loopback(tmp_path)
    organization[organization.index("personal")] = "organization"
    external = loopback(tmp_path)
    external[external.index("--object-store") + 1] = "external"
    network = [*options(tmp_path), "--port", "8600"]
    bare = [a for a in loopback(tmp_path) if a != "--loopback"]
    for argv in (organization, external, network, bare):
        with pytest.raises(SystemExit):
            preflight.validate_plan(parser, parser.parse_args(argv))
    assert "personal access" in errors[0]
    assert "--object-store bundled" in errors[1]
    assert "only with --loopback" in errors[2]
    assert "Set --hostname, --address and --tls, or --loopback" in errors[3]


def test_loopback_checks_its_own_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    def ss(*command: str) -> bytes:
        if command[-1] == "-lt":
            return b"LISTEN 0 128 127.0.0.1:8460 0.0.0.0:*\nLISTEN 0 128 [::]:443 [::]:*\n"
        return b""

    monkeypatch.setattr(preflight, "run_readonly", ss)
    assert preflight.conflicting_ports((8460, 8461, 6443, 10250)) == ["TCP 8460"]


@pytest.mark.usefixtures("ubuntu")
def test_a_managed_guests_plan_says_iki_stays_on_the_laptop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_package(tmp_path, monkeypatch)
    lock = json.loads((tmp_path / "dependencies.json").read_text())
    lock["k3s"]["support_ends_on"] = "2099-01-01"
    (tmp_path / "dependencies.json").write_text(json.dumps(lock))
    assert preflight.main(loopback(tmp_path / "iki", "--managed-guest", "wsl")) == 0
    plan = json.loads(capsys.readouterr().out)["plan"]
    assert plan["managed_guest"] == "wsl"
    assert plan["listen"] == "This computer only (loopback, through its managed Linux guest)"
    assert plan["origin"] == "http://localhost:8460"
    # A server's plan names no guest.
    parser = Recording()
    with pytest.raises(SystemExit):
        preflight.validate_plan(
            parser, parser.parse_args([*options(tmp_path), "--managed-guest", "lima"])
        )
    assert parser.errors == ["Use --managed-guest only with --loopback."]
