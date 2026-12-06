"""The server install's plan, generated configuration and resumable record, without root
or a cluster. The fresh-guest drill (scripts/ci/test-installer-vm.sh) installs for real."""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from deploy.installer import install, preflight

INSTALLER = Path(install.__file__).resolve().parent
ROOT = INSTALLER.parents[1]
CHART = ROOT / "deploy" / "helm" / "iki"
DIGEST = "sha256:" + "b" * 64
OWNER_PLACEHOLDER = "example"
SERVER_IMAGE = f"ghcr.io/{OWNER_PLACEHOLDER}/iki-server@{DIGEST}"
RELEASE: preflight.Release = {
    "tag": "v0.1.0",
    "chart": "iki-0.1.0.tgz",
    "chart_sha256": "a" * 64,
    "server_image": SERVER_IMAGE,
}


def private(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(0o600)
    return path


def arguments(tmp_path: Path, *extra: str, access: str = "personal") -> list[str]:
    config = (
        {
            "profile": "personal",
            "organization_name": "Lab",
            "admin_name": "Ada",
            "admin_email": "a@x.org",
        }
        if access == "personal"
        else {"protocol": "oidc", "organization_name": "Lab"}
    )
    bootstrap = private(tmp_path / "bootstrap.json", json.dumps(config))
    options = [
        "install",
        "--hostname",
        "iki.lab.example.org",
        "--address",
        "192.0.2.10",
        "--data-dir",
        "/var/lib/iki",
        "--access",
        access,
        "--database",
        "bundled",
        "--object-store",
        "bundled",
        "--object-hostname",
        "files.lab.example.org",
        "--tls",
        "acme",
        "--bootstrap-config",
        str(bootstrap),
    ]
    if access == "personal":
        options += ["--invitation-out", str(tmp_path / "invite" / "code")]
    return [*options, *extra]


def parse(tmp_path: Path, *extra: str, access: str = "personal") -> argparse.Namespace:
    return install.parse_args(arguments(tmp_path, *extra, access=access))


@pytest.mark.parametrize(
    ("extra", "access", "message"),
    [
        ((), "organization", None),
        (("--invitation-out", "/root/code"), "organization", "only with personal access"),
        (("--database-network", "10.0.0.0/24"), "personal", "only with --database external"),
        (("--bucket", "lab-files"), "personal", "only with --object-store external"),
        (("--registry-ca", "/etc/ca.pem"), "personal", "only with --registry-mirror"),
        (("--registry-mirror", "ghcr.io=http://mirror"), "personal", "Invalid installer options"),
        (("--acme-server", "http://acme.example.org"), "personal", "https:// URL"),
    ],
)
def test_install_options_are_explicit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra: tuple[str, ...],
    access: str,
    message: str | None,
) -> None:
    if message is None:
        assert parse(tmp_path, *extra, access=access).access == access
        return
    with pytest.raises(SystemExit) as exc:
        parse(tmp_path, *extra, access=access)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_personal_access_needs_a_private_invitation_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    options = arguments(tmp_path)
    cut = options.index("--invitation-out")
    with pytest.raises(SystemExit):
        install.parse_args(options[:cut] + options[cut + 2 :])
    assert "needs --invitation-out" in capsys.readouterr().err


def test_external_services_need_their_connections_and_networks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    options = arguments(tmp_path)
    options[options.index("--database") + 1] = "external"
    with pytest.raises(SystemExit):
        install.parse_args(options)
    assert "--database-network" in capsys.readouterr().err
    options = arguments(tmp_path)
    at = options.index("--object-store")
    options[at + 1] = "external"
    del options[at + 2 : at + 4]
    with pytest.raises(SystemExit):
        install.parse_args([*options, "--bucket", "lab-files"])
    assert "--object-credentials-file" in capsys.readouterr().err


def test_a_mistakenly_pasted_secret_is_not_echoed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        install.parse_args([*arguments(tmp_path), "--client-secret", "example-secret-value"])
    assert "example-secret-value" not in capsys.readouterr().err


def settings(tmp_path: Path, *extra: str, access: str = "personal") -> install.Settings:
    return install.Settings.from_args(parse(tmp_path, *extra, access=access))


def helm_template(values: dict[str, Any], tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "values.json"
    path.write_text(json.dumps(values))
    helm = shutil.which("helm")
    assert helm, "helm is required for chart tests"
    rendered = subprocess.run(  # noqa: S603 - fixed argv
        [helm, "template", "iki", str(CHART), "-n", "iki", "-f", str(path)],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return [doc for doc in yaml.safe_load_all(rendered.stdout) if doc]


def test_bundled_values_render_the_production_chart_with_tight_policies(tmp_path: Path) -> None:
    chosen = settings(tmp_path)
    values = install.iki_values(chosen, RELEASE, "iki-stock-lock-bbbbbbbbbbbb", file_ca=True)
    docs = helm_template(values, tmp_path)
    web = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-web")
    container = web["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert container["image"] == SERVER_IMAGE
    assert env["IKI_FILES_ENDPOINT_URL"] == "https://files.lab.example.org"
    assert env["IKI_FILES_PUBLIC_ENDPOINT_URL"] == "https://files.lab.example.org"
    assert env["IKI_FILES_CA_BUNDLE"] == "/etc/iki/files-ca/ca.crt"
    assert env["IKI_DB_SSLMODE"] == "verify-full"
    assert web["spec"]["replicas"] == 1
    ingress = next(d for d in docs if d["kind"] == "Ingress")
    assert ingress["spec"]["ingressClassName"] == "traefik"
    assert ingress["spec"]["tls"] == [{"hosts": ["iki.lab.example.org"], "secretName": "iki-tls"}]
    assert ingress["metadata"]["annotations"] == {"cert-manager.io/cluster-issuer": install.ISSUER}
    policies = {d["metadata"]["name"]: d for d in docs if d["kind"] == "NetworkPolicy"}
    assert policies["iki-web-ingress"]["spec"]["ingress"][0]["from"] == [install.TRAEFIK]
    egress = json.dumps(policies["iki-egress"]["spec"]["egress"])
    assert '"cnpg.io/cluster": "iki-db"' in egress
    storage = [p for name, p in policies.items() if "object" in name or "storage" in name]
    assert storage and all(
        rule["ports"] == [{"protocol": "TCP", "port": install.TRAEFIK_WEBSECURE}]
        for policy in storage
        for rule in policy["spec"]["egress"]
    )
    assert not [
        d for d in docs if d["kind"] == "PodDisruptionBudget" and "web" in d["metadata"]["name"]
    ]


def test_external_values_use_the_operators_networks_and_ca(tmp_path: Path) -> None:
    for name in ("app", "migrator"):
        private(tmp_path / name, "postgresql://iki@db.lab.example.org/iki")
    chosen = install.Settings.from_args(
        install.parse_args(
            [
                "install",
                "--hostname",
                "iki.lab.example.org",
                "--address",
                "192.0.2.10",
                "--data-dir",
                "/srv/iki",
                "--access",
                "organization",
                "--database",
                "external",
                "--object-store",
                "external",
                "--tls",
                "provided",
                "--certificate",
                "/etc/ssl/iki.pem",
                "--private-key",
                "/etc/ssl/iki.key",
                "--bootstrap-config",
                str(private(tmp_path / "b.json", "{}")),
                "--database-app-uri-file",
                str(tmp_path / "app"),
                "--database-migrator-uri-file",
                str(tmp_path / "migrator"),
                "--database-ca-file",
                "/etc/ssl/db-ca.pem",
                "--database-network",
                "10.20.0.0/24",
                "--bucket",
                "lab-iki-files",
                "--object-endpoint",
                "https://s3.lab.example.org",
                "--object-region",
                "eu-central-1",
                "--object-credentials-file",
                str(tmp_path / "s3.json"),
                "--object-network",
                "10.30.0.5/32",
            ]
        )
    )
    values = install.iki_values(chosen, RELEASE, "lock", file_ca=False)
    assert values["database"]["migrator"]["existingSecret"] == "iki-db-migrator"
    assert values["files"]["bucket"] == "lab-iki-files"
    assert values["files"]["endpoint"] == "https://s3.lab.example.org"
    assert values["files"]["region"] == "eu-central-1"
    assert "caSecret" not in values["files"]
    assert "annotations" not in values["ingress"]
    egress = values["networkPolicy"]["egress"]
    assert egress["database"]["to"] == [{"ipBlock": {"cidr": "10.20.0.0/24"}}]
    assert egress["objectStorage"] == {
        "ports": [443],
        "to": [{"ipBlock": {"cidr": "10.30.0.5/32"}}],
    }
    docs = helm_template(values, tmp_path)
    assert any(d["kind"] == "Deployment" for d in docs)


def test_k3s_runs_from_the_data_directory_with_encrypted_secrets_and_a_firewall(
    tmp_path: Path,
) -> None:
    config = install.k3s_config(settings(tmp_path))
    assert config["data-dir"] == "/var/lib/iki/k3s"
    assert config["secrets-encryption"] is True
    assert config["write-kubeconfig-mode"] == "0600"
    assert config["node-name"] == install.NODE
    assert "Requires=iki-firewall.service" in install.K3S_UNIT
    assert "EnvironmentFile" not in install.K3S_UNIT
    assert "ExecStart=/usr/local/bin/k3s server\n" in install.K3S_UNIT
    # The API server, kubelet, VXLAN and NodePorts stay off the network; 80 and 443 don't.
    assert "tcp dport { 6443, 10250, 10256, 30000-32767 } drop" in install.FIREWALL
    assert "udp dport { 8472, 30000-32767 } drop" in install.FIREWALL
    assert not re.search(r"\b(80|443)\b", install.FIREWALL)


def test_registry_mirrors_name_their_ca(tmp_path: Path) -> None:
    chosen = settings(
        tmp_path, "--registry-mirror", "ghcr.io=https://mirror.lab.example.org:5443/ghcr"
    )
    config = install.registries(chosen, Path("/etc/iki/registry-ca.pem"))
    assert config == {
        "mirrors": {"ghcr.io": {"endpoint": ["https://mirror.lab.example.org:5443/ghcr"]}},
        "configs": {
            "mirror.lab.example.org:5443": {"tls": {"ca_file": "/etc/iki/registry-ca.pem"}}
        },
    }


def test_bundled_data_lives_on_retained_local_volumes(tmp_path: Path) -> None:
    chosen = settings(tmp_path)
    volume = install.local_volume(
        "iki-objects", Path("/var/lib/iki/objects"), "100Gi", "iki-objects"
    )
    assert volume["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
    assert volume["spec"]["local"] == {"path": "/var/lib/iki/objects"}
    assert volume["spec"]["claimRef"] == {"namespace": "iki", "name": "iki-objects"}
    cluster = install.database_cluster("ghcr.io/cloudnative-pg/postgresql@" + DIGEST, "100Gi")
    assert cluster["spec"]["instances"] == 1
    assert cluster["spec"]["storage"]["storageClass"] == install.STORAGE_CLASS
    assert cluster["spec"]["bootstrap"]["initdb"]["dataChecksums"] is True
    objects = install.objects_manifests(chosen, "seaweedfs@" + DIGEST, "100Gi", install.ISSUER)
    by_kind = {d["kind"]: d for d in objects}
    args = by_kind["Deployment"]["spec"]["template"]["spec"]["containers"][0]["args"]
    assert "-s3.externalUrl=https://files.lab.example.org" in args
    assert "-s3.autoCreateBucket=false" in args and "-master.telemetry=false" in args
    policy = by_kind["NetworkPolicy"]["spec"]
    assert policy["ingress"] == [{"from": [install.TRAEFIK], "ports": [{"port": 8333}]}]
    assert policy["egress"] == []
    ingress = by_kind["Ingress"]
    assert ingress["spec"]["rules"][0]["host"] == "files.lab.example.org"
    assert ingress["spec"]["tls"][0]["secretName"] == install.OBJECTS_TLS_SECRET
    assert ingress["metadata"]["annotations"]["cert-manager.io/cluster-issuer"] == install.ISSUER
    rule = install.coredns_override(chosen)["data"]["iki-objects.override"]
    assert rule.startswith("rewrite name exact files.lab.example.org traefik.kube-system.svc")


def test_traefik_keeps_access_logs_off_and_waits_for_large_parts() -> None:
    values = json.loads(install.traefik_config()["spec"]["valuesContent"])
    assert values["logs"]["access"]["enabled"] is False
    assert values["ports"]["websecure"]["transport"]["respondingTimeouts"]["readTimeout"] == "900s"


def test_the_stock_lock_matches_the_published_manifest_tool(tmp_path: Path) -> None:
    image = SERVER_IMAGE
    revision = "c" * 40
    package = tmp_path / "package"
    (package / "stock-plugins").mkdir(parents=True)
    for name in ("stock_package.py", "reconcile.py"):
        (package / "stock-plugins" / name).write_bytes(
            (ROOT / "deploy/stock-plugins" / name).read_bytes()
        )
    ours = install.stock_lock(package, image, revision)
    published = json.loads(
        subprocess.run(  # noqa: S603 - fixed argv
            [
                sys.executable,
                str(ROOT / "deploy/stock-plugins/manifest.py"),
                "lock",
                image,
                revision,
            ],
            capture_output=True,
            check=True,
        ).stdout
    )
    assert ours["data"] == published["data"]
    assert ours["immutable"] is True


@pytest.fixture
def ubuntu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        preflight, "inspect_host", lambda *_: [preflight.Check("platform", True, "")]
    )


def package(tmp_path: Path) -> Path:
    directory = tmp_path / "package"
    directory.mkdir(exist_ok=True)
    (directory / "release.json").write_text(json.dumps(RELEASE))
    (directory / "dependencies.json").write_bytes((INSTALLER / "dependencies.json").read_bytes())
    (directory / "iki-release-manifest.json").write_text(json.dumps({"commit": "c" * 40}))
    return directory


def installer(tmp_path: Path, *extra: str, runner: Any = None) -> install.Installer:
    (tmp_path / "root" / "var/lib/iki").mkdir(parents=True, exist_ok=True)
    (tmp_path / "invite").mkdir(exist_ok=True, mode=0o700)
    return install.Installer(
        parse(tmp_path, *extra),
        package=package(tmp_path),
        paths=install.Paths(tmp_path / "root"),
        runner=runner or (lambda *a, **k: pytest.fail(f"unexpected command {a}")),
        out=io.StringIO(),
    )


@pytest.mark.usefixtures("ubuntu")
def test_a_resumed_install_skips_completed_steps_and_a_finished_one_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    first = installer(tmp_path)

    def failing(self: install.Installer) -> dict[str, Any]:
        calls.append("firewall")
        raise install.InstallError("nft is busy")

    monkeypatch.setattr(install.Installer, "firewall", failing)
    with pytest.raises(install.InstallError, match="nft is busy"):
        first.install()
    state = install.State.load(first.paths.state)
    assert state is not None and list(state.steps) == ["machine"]
    assert (first.paths.at("/var/lib/iki") / ".iki-installation").read_text().strip() == (
        state.installation_id
    )

    def done(key: str) -> Any:
        def step(self: install.Installer) -> dict[str, Any]:
            calls.append(key)
            return {"ok": True}

        return step

    for name in (
        "firewall", "install_k3s", "install_helm", "prepare_namespace", "install_cert_manager",
        "install_tls", "install_database", "install_objects", "install_iki", "configure_bucket",
        "check_readiness", "bootstrap",
    ):  # fmt: skip
        monkeypatch.setattr(install.Installer, name, done(name))
    second = installer(tmp_path)
    assert second.install() == 0
    out = second.out.getvalue()  # type: ignore[attr-defined]
    assert "Resuming Iki v0.1.0" in out
    assert "Reserve the machine and data directory: already done" in out
    assert calls[:2] == ["firewall", "firewall"]
    resumed = install.State.load(second.paths.state)
    assert resumed is not None and resumed.completed_at
    assert [event["event"] for event in resumed.events] == ["started", "resumed"]
    receipt = Path(resumed.receipt["path"])  # type: ignore[index]
    assert receipt.stat().st_mode & 0o777 == 0o400
    assert install.sha256_file(receipt) == resumed.receipt["sha256"]  # type: ignore[index]
    data = json.loads(receipt.read_text())
    assert data["release"] == RELEASE and data["installation_id"] == resumed.installation_id
    # The record and the receipt list the steps in the order they ran.
    assert list(data["steps"])[:3] == ["machine", "firewall", "k3s"]
    assert list(data["steps"])[-1] == "bootstrap"

    # The owner's invitation is still there: a finished install doesn't stage another.
    (tmp_path / "invite" / "code").write_text("code")
    calls.clear()
    third = installer(tmp_path)
    assert third.install() == 0
    assert calls == []
    assert "is complete" in third.out.getvalue()  # type: ignore[attr-defined]


@pytest.mark.usefixtures("ubuntu")
def test_a_different_plan_cannot_adopt_the_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        install.Installer, "firewall", lambda self: (_ for _ in ()).throw(install.InstallError("x"))
    )
    with pytest.raises(install.InstallError):
        installer(tmp_path).install()
    other = installer(tmp_path, "--registry-mirror", "ghcr.io=https://mirror.example.org")
    with pytest.raises(install.InstallError, match="started with other settings"):
        other.install()


@pytest.mark.usefixtures("ubuntu")
def test_refuses_a_machine_with_someone_elses_k3s_or_data(tmp_path: Path) -> None:
    first = installer(tmp_path)
    k3s = first.paths.k3s
    k3s.parent.mkdir(parents=True)
    k3s.write_text("someone else's k3s")
    with pytest.raises(install.InstallError, match="did not install"):
        first.install()
    k3s.unlink()
    (first.paths.at("/var/lib/iki") / "pgdata").mkdir()
    with pytest.raises(install.InstallError, match="already holds data"):
        installer(tmp_path).install()


def test_files_the_installer_wrote_are_not_silently_replaced(tmp_path: Path) -> None:
    subject = installer(tmp_path)
    subject._state = install.State("id", "now", "f", {}, {})
    target = subject.paths.at("/etc/iki/firewall.nft")
    subject.owned_file(target, b"rules\n")
    subject.owned_file(target, b"rules\n")
    target.write_text("edited by hand\n")
    with pytest.raises(install.InstallError, match="changed outside the installer"):
        subject.owned_file(target, b"rules\n")


def test_private_inputs_must_be_private(tmp_path: Path) -> None:
    path = tmp_path / "key.pem"
    path.write_text("secret")
    path.chmod(0o644)
    with pytest.raises(install.InstallError, match="chmod 600"):
        install.read_secret_file(path, "private key")
    path.chmod(0o600)
    assert install.read_secret_file(path, "private key") == b"secret"
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(install.InstallError, match="Could not open"):
        install.read_secret_file(link, "private key")


def test_downloads_are_kept_only_when_their_digest_matches(tmp_path: Path) -> None:
    subject = installer(tmp_path)
    source = tmp_path / "k3s"
    source.write_bytes(b"k3s binary")
    good = install.sha256_bytes(b"k3s binary")
    assert subject.fetch(source.as_uri(), good).read_bytes() == b"k3s binary"
    with pytest.raises(install.InstallError, match="does not match its pinned SHA-256"):
        subject.fetch(source.as_uri(), "0" * 64)
    assert sorted(p.name for p in subject.paths.downloads.iterdir()) == [good]


def test_only_one_installer_runs_at_a_time(tmp_path: Path) -> None:
    lock = tmp_path / "lock"
    with (
        install.exclusive(lock),
        pytest.raises(install.InstallError, match="Another installer"),
        install.exclusive(lock),
    ):
        pass


def test_an_interrupted_release_resumes_without_rerunning_a_finished_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = installer(tmp_path)
    subject._state = install.State("id", "now", "f", {}, {})
    jobs = {
        "status": {"succeeded": 1},
        "spec": {"template": {"spec": {"containers": [{"image": RELEASE["server_image"]}]}}},
    }
    helm: list[tuple[str, ...]] = []
    monkeypatch.setattr(install.Installer, "get", lambda self, *args: jobs)
    monkeypatch.setattr(install.Installer, "helm", lambda self, *args, **kw: helm.append(args))
    assert subject.recover_release("pending-install") is False
    assert helm == [("uninstall", "iki", "-n", "iki", "--no-hooks", "--wait")]
    # A migration for another build, or none, runs again with the chart's hooks.
    jobs["spec"]["template"]["spec"]["containers"][0]["image"] = "other@" + DIGEST  # type: ignore[index]
    assert subject.recover_release("failed") is True


def test_a_failed_first_migration_on_an_external_database_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = installer(tmp_path)
    subject._state = install.State("id", "now", "f", {}, {})
    object.__setattr__(subject.settings, "database", "external")
    failed = {
        "status": {"failed": 1},
        "spec": {"template": {"spec": {"containers": [{"image": RELEASE["server_image"]}]}}},
    }
    monkeypatch.setattr(install.Installer, "get", lambda self, *args: failed)
    with pytest.raises(install.InstallError, match="restore the external database to empty"):
        subject.recover_release("failed")


def test_runs_as_a_script_from_the_extracted_package(tmp_path: Path) -> None:
    for name in ("install.py", "preflight.py", "backup.py", "backup_pod.py", "upgrade.py"):
        (tmp_path / name).write_bytes((INSTALLER / name).read_bytes())
    for command, expected in (
        (["install", "--help"], "--bootstrap-config"),
        (["install", "--help"], "--backup-target"),
        (["backup", "configure", "--help"], "--recovery-kit-out"),
        (["restore-test", "--help"], "restore-test"),
        (["upgrade", "--help"], "--ca-file"),
    ):
        shown = subprocess.run(  # noqa: S603 - fixed argv
            [sys.executable, "-IB", str(tmp_path / "install.py"), *command],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        assert expected in shown.stdout
    # Backup commands need root and an installation; they say so plainly.
    refused = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-IB", str(tmp_path / "install.py"), "backup", "status"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert refused.returncode == 1 and "Backup stopped:" in refused.stderr
    # The upgrade loads beside the installer, and says plainly that it can't start here.
    upgrade = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-IB", str(tmp_path / "install.py"), "upgrade"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert upgrade.returncode != 0 and "Upgrade stopped:" in upgrade.stderr
    assert "Traceback" not in upgrade.stderr
    assert not list(tmp_path.glob("__pycache__"))


def test_the_chart_gets_key_fingerprints_for_recovery_points(tmp_path: Path) -> None:
    versions = install.secret_fingerprints({"iki-secret-key": {"secret-key": "c2VjcmV0"}})
    values = install.iki_values(settings(tmp_path), RELEASE, "iki-stock-lock-b", False, versions)
    docs = helm_template(values, tmp_path)
    web = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-web")
    env = {
        e["name"]: e.get("value") for e in web["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert json.loads(env["IKI_RECOVERY_KEY_VERSIONS"]) == versions
