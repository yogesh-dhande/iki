"""Exercise the installer preflight without root, DNS or a running cluster."""

import json
import os
import platform
import re
import subprocess
from datetime import date
from pathlib import Path
from typing import Any, Never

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
                "server_image": (
                    f"ghcr.io/{OWNER_PLACEHOLDER}/iki-server-first-party@sha256:{'a' * 64}"
                ),
                "worker_image": (
                    f"ghcr.io/{OWNER_PLACEHOLDER}/iki-worker-first-party@sha256:{'e' * 64}"
                ),
                "plugin_lockfile_sha256": "d" * 64,
                "plugins": ["iki/dna", "iki/plasmid", "iki/samples"],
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
    monkeypatch.setattr(preflight, "memory_total", lambda: preflight.MIN_MEMORY_TOTAL)
    monkeypatch.setattr(
        preflight, "memory_available", lambda: preflight.MIN_MEMORY_GIB * preflight.GIB
    )
    monkeypatch.setattr(preflight, "disk_available", lambda _: 40 * preflight.GIB)
    monkeypatch.setattr(preflight, "conflicting_ports", lambda *_: [])
    monkeypatch.setattr(preflight, "resolves_to", lambda *_: True)
    monkeypatch.setattr(preflight, "clock_synchronized", lambda: True)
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
    # The plan names the plugins the server image carries: every first-party plugin.
    preflight.print_plan(result["plan"], "Proposed Iki installation")
    shown = capsys.readouterr().out
    assert "iki-server-first-party@sha256:" in shown
    assert "  Plugins: every first-party plugin, 3 in all\n" in shown
    # Preflight hasn't read the bootstrap file: the zone it shows is this machine's.
    zone = result["plan"]["time_zone"]
    assert (zone["zone"], zone["source"]) == preflight.host_time_zone()
    assert "unless the bootstrap file sets time_zone.\n" in shown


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


GIB, MIB = preflight.GIB, preflight.MIB


# The database's share of each machine (ADR 0360): its pod's limit and request in MiB, then
# shared_buffers, effective_cache_size, work_mem, maintenance_work_mem and max_wal_size.
@pytest.mark.parametrize(
    ("total", "limit", "kept", "settings"),
    [
        # The smallest machine: 8.5 GiB for everything else, and the floor.
        (10.5 * GIB, 2048, 1024, ("512MB", "1536MB", "4MB", "128MB", "1024MB")),
        # The drill's smallest guest, and the managed laptop guests' 12 GiB.
        (11 * GIB, 2560, 1152, ("640MB", "1920MB", "4MB", "160MB", "1280MB")),
        (12 * GIB, 3584, 1408, ("896MB", "2688MB", "6MB", "224MB", "1792MB")),
        (16 * GIB, 7680, 2432, ("1920MB", "5760MB", "14MB", "480MB", "3840MB")),
        (32 * GIB, 24064, 6528, ("6016MB", "18048MB", "45MB", "1024MB", "4096MB")),
        # shared_buffers reaches its cap at a 32 GiB database.
        (40.5 * GIB, 32768, 8704, ("8192MB", "24576MB", "61MB", "1024MB", "4096MB")),
        (64 * GIB, 56832, 8704, ("8192MB", "42624MB", "64MB", "1024MB", "4096MB")),
        (256 * GIB, 253440, 8704, ("8192MB", "190080MB", "64MB", "1024MB", "4096MB")),
    ],
)
def test_the_database_is_sized_from_the_machine(
    total: float, limit: int, kept: int, settings: tuple[str, ...]
) -> None:
    memory = preflight.database_memory(int(total))
    assert memory.resources() == {
        "requests": {"cpu": "250m", "memory": f"{kept}Mi"},
        "limits": {"memory": f"{limit}Mi"},
    }
    names = ("shared_buffers", "effective_cache_size", "work_mem", "maintenance_work_mem")
    assert memory.parameters() == dict(zip((*names, "max_wal_size"), settings, strict=True))
    # The four-share estimate applies above the work_mem floor.
    buffers = memory.shared_buffers
    assert buffers == min(memory.limit // 4, preflight.SHARED_BUFFERS_CAP)
    assert buffers < memory.effective_cache_size < memory.limit
    assert buffers + 4 * preflight.MAX_CONNECTIONS * memory.work_mem <= memory.limit or (
        memory.work_mem == preflight.WORK_MEM_FLOOR
    )
    assert buffers + 4 * memory.maintenance_work_mem <= memory.limit
    # Whatever else runs keeps its headroom, even with the database at its limit.
    assert memory.limit + preflight.HEADROOM <= total


def test_machines_differing_by_a_kernels_few_mib_get_the_same_database() -> None:
    sized = preflight.database_memory(16 * GIB)
    assert preflight.database_memory(16 * GIB - 40 * MIB).limit == sized.limit - 256 * MIB
    assert preflight.database_memory(16 * GIB + 40 * MIB) == sized
    assert preflight.database_memory(16 * GIB + 255 * MIB) == sized


def test_the_restore_tests_database_is_the_floor_on_every_machine() -> None:
    smallest = preflight.database_memory(preflight.MIN_MEMORY_TOTAL)
    assert smallest == preflight.RESTORE_DATABASE_MEMORY
    assert preflight.RESTORE_DATABASE_MEMORY.limit == preflight.DATABASE_FLOOR == 2 * GIB


@pytest.mark.parametrize(
    ("total", "available", "passed", "detail"),
    [
        (10.5 * GIB, 10.1 * GIB, True, "10.5 GiB of RAM, 10.1 GiB available. PostgreSQL "
         "gets 2.00 GiB of memory, with shared_buffers 512 MiB."),
        (64 * GIB, 62 * GIB, True, "PostgreSQL gets 55.50 GiB of memory, with shared_buffers "
         "8192 MiB."),
        # A 10 GiB machine: its kernel leaves less than Iki needs.
        (9.7 * GIB, 9.4 * GIB, False, "This machine has 9.7 GiB of memory, and Iki needs 10.5 "
         "GiB: 8.5 GiB for Ubuntu, k3s, Iki's own pods, its restore test and the worker that "
         "runs actions, and 2 GiB for its PostgreSQL. Add memory, or use a larger machine."),
        # Enough memory, but something else uses it.
        (16 * GIB, 8 * GIB, False, "16.0 GiB of RAM, 8.0 GiB available. Need 10 GiB "
         "available: stop what else is running, or add memory."),
    ],
)  # fmt: skip
def test_preflight_says_what_the_database_gets_or_why_the_machine_is_too_small(
    total: float, available: float, passed: bool, detail: str
) -> None:
    check = preflight.memory_check(int(total), int(available))
    assert check.id == "memory" and check.passed is passed
    assert detail in check.detail


def test_busy_server_warns_for_the_local_request_and_headroom() -> None:
    total = 64 * GIB
    planned = preflight.database_memory(total).request + preflight.HEADROOM
    assert planned == 17 * GIB
    for available in (10 * GIB, planned - 1):
        check = preflight.memory_check(total, available)
        assert check.passed and "Warning" in check.detail
        assert "8.50 GiB" in check.detail and "17.00 GiB" in check.detail
    assert "Warning" not in preflight.memory_check(total, planned).detail
    external = preflight.memory_check(total, 10 * GIB, bundled=False)
    assert external.passed and "PostgreSQL" not in external.detail
    assert not preflight.memory_check(total, 9 * GIB, bundled=False).passed


def test_postgresql_sizes_read_back() -> None:
    assert preflight.size_bytes("640MB") == 640 * MIB
    assert preflight.size_bytes("1GB") == GIB and preflight.size_bytes("8kB") == 8192
    with pytest.raises(ValueError, match="isn't a PostgreSQL size"):
        preflight.size_bytes("2Gi")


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
        "k3s_support", "platform", "automatic_updates", "clock", "cpu", "memory", "disk", "ports",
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


def test_the_laptop_guest_holds_the_servers_minimum_and_fits_a_16_gb_laptop() -> None:
    """iki-personal gives its guest the server's minimum, in whole GiB, beside what macOS or
    Windows keeps; a 16 GB laptop reports 15.5 GiB or more (ADR 0402)."""
    root = Path(__file__).resolve().parents[3]
    plan = (root / "worker/crates/iki-personal/src/plan.rs").read_text()
    guest = int(re.search(r"pub const MIN_MEMORY_GIB: u64 = (\d+);", plan)[1])  # type: ignore[index]
    host = int(re.search(r"const HOST_MEMORY_GIB: u64 = (\d+);", plan)[1])  # type: ignore[index]
    # A guest's kernel keeps some of what it's given: 328 MiB of a 12 GiB drill guest.
    kernel = 384 * preflight.MIB
    assert guest * preflight.GIB - kernel >= preflight.MIN_MEMORY_TOTAL
    assert (guest + host) * preflight.GIB <= 15.5 * preflight.GIB
    # The Windows laptop drill and the guide give WSL that much.
    drill = (root / "scripts/ci/laptop-drill-windows.ps1").read_text()
    assert f"\nmemory={guest}GB\n" in drill
    assert f"\nmemory={guest}GB\n" in (root / "docs/installer.md").read_text()


@pytest.mark.usefixtures("ubuntu")
@pytest.mark.parametrize("synchronized", [False, None])
def test_a_clock_without_a_time_source_is_a_warning_never_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, synchronized: bool | None
) -> None:
    monkeypatch.setattr(preflight, "clock_synchronized", lambda: synchronized)
    lock = json.loads((PACKAGE / "dependencies.json").read_text())["k3s"]
    checks = preflight.inspect_host(
        preflight.parse_args(options(tmp_path)), "arm64", lock, date(2026, 12, 31)
    )
    (clock,) = [check for check in checks if check.id == "clock"]
    assert clock.passed
    assert clock.detail.startswith("Warning: ")
    assert "sudo timedatectl set-ntp true" in clock.detail
    assert preflight.clock_check(True) == preflight.Check(
        "clock", True, "The clock is synchronized to a time source."
    )


@pytest.mark.parametrize(("said", "expected"), [(b"yes\n", True), (b"no\n", False), (b"", None)])
def test_the_clock_is_read_from_systemd(
    monkeypatch: pytest.MonkeyPatch, said: bytes, expected: bool | None
) -> None:
    def timedatectl(*command: str) -> bytes:
        assert command == ("timedatectl", "show", "--property", "NTPSynchronized", "--value")
        return said

    monkeypatch.setattr(preflight, "run_readonly", timedatectl)
    assert preflight.clock_synchronized() is expected


def test_a_key_this_user_cant_read_says_to_run_with_sudo_before_openssl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    certificate = tmp_path / "fullchain.pem"
    certificate.write_text("-----BEGIN CERTIFICATE-----\n")
    key = tmp_path / "key.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----\n")
    key.chmod(0o600)
    real_open = Path.open

    def root_only(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == key:
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", root_only)
    unread = "OpenSSL ran on a file it can't read"
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: pytest.fail(unread))
    problem = preflight.certificate_problem(certificate, key, None, ["iki.lab.example.org"])
    assert problem == f"This user can't read {key}. Run preflight with sudo."


def test_the_time_zone_is_the_machines_unless_the_bootstrap_file_sets_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zoneinfo = tmp_path / "usr/share/zoneinfo/America/Denver"
    zoneinfo.parent.mkdir(parents=True)
    zoneinfo.write_bytes(b"TZif")
    localtime = tmp_path / "localtime"
    localtime.symlink_to(zoneinfo)
    monkeypatch.delenv("TZ", raising=False)
    assert preflight.host_time_zone(localtime) == ("America/Denver", "machine")
    assert preflight.host_time_zone(tmp_path / "missing") == ("UTC", "default")
    monkeypatch.setenv("TZ", ":Europe/Berlin")
    assert preflight.host_time_zone(localtime) == ("Europe/Berlin", "tz_variable")
    assert preflight.time_zone_line("America/Denver", "machine", read_file=False) == (
        "Time zone: America/Denver, this machine's, unless the bootstrap file sets time_zone."
    )
