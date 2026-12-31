"""The server install's plan, generated configuration and resumable record, without root
or a cluster. The fresh-guest drill (scripts/ci/test-installer-vm.sh) installs for real."""

from __future__ import annotations

import argparse
import base64
import dataclasses
import io
import json
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import IO, Any

import pytest
import yaml
from deploy.installer import install, preflight
from fake_sigstore import sign_release
from this_thread import replace_sleep

INSTALLER = Path(install.__file__).resolve().parent
ROOT = INSTALLER.parents[1]
CHART = ROOT / "deploy" / "helm" / "iki"
DIGEST = "sha256:" + "b" * 64
OWNER_PLACEHOLDER = "example"
SERVER_IMAGE = f"ghcr.io/{OWNER_PLACEHOLDER}/iki-server-first-party@{DIGEST}"
WORKER_IMAGE = f"ghcr.io/{OWNER_PLACEHOLDER}/iki-worker-first-party@sha256:" + "e" * 64
RELEASE: preflight.Release = {
    "tag": "v0.1.0",
    "chart": "iki-0.1.0.tgz",
    "chart_sha256": "a" * 64,
    "server_image": SERVER_IMAGE,
    "worker_image": WORKER_IMAGE,
    "plugin_lockfile_sha256": "d" * 64,
    "plugins": ["iki/dna", "iki/plasmid", "iki/samples"],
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


@pytest.mark.usefixtures("ubuntu")
def test_the_enrolment_link_is_printed_only_to_a_terminal(tmp_path: Path) -> None:
    options = arguments(tmp_path)
    cut = options.index("--invitation-out")
    (tmp_path / "root" / "var/lib/iki").mkdir(parents=True, exist_ok=True)
    piped = install.Installer(
        install.parse_args(options[:cut] + options[cut + 2 :]),
        package=package(tmp_path),
        paths=install.Paths(tmp_path / "root"),
        runner=lambda *a, **k: pytest.fail(f"unexpected command {a}"),
        out=io.StringIO(),
    )
    with pytest.raises(install.InstallError, match="printed only to a terminal"):
        piped.install()
    assert install.State.load(piped.paths.state) is None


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
    values = install.iki_values(chosen, RELEASE, file_ca=True)
    assert "resources" not in values.get("tasks", {})  # Inherit the chart's runner sizing.
    docs = helm_template(values, tmp_path)
    web = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-web")
    container = web["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert container["image"] == SERVER_IMAGE
    assert env["IKI_FILES_ENDPOINT_URL"] == "https://files.lab.example.org"
    assert env["IKI_FILES_PUBLIC_ENDPOINT_URL"] == "https://files.lab.example.org"
    assert env["IKI_FILES_CA_BUNDLE"] == "/etc/iki/files-ca/ca.crt"
    assert env["IKI_FILES_SCAN_MAX_SIZE"] == "104857600B"
    assert env["IKI_FILES_SCAN_OVERSIZE_POLICY"] == "refuse"
    assert env["IKI_DB_SSLMODE"] == "verify-full"
    assert web["spec"]["replicas"] == 1
    tasks = next(
        d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-tasks"
    )
    resources = tasks["spec"]["template"]["spec"]["containers"][0]["resources"]
    assert resources["requests"]["memory"] == "512Mi"
    assert resources["limits"]["memory"] == "1Gi"
    # Its scratch volume holds what its four threads may write at once with this machine's
    # largest bundle, which the chart checks as it renders (ADR 0431).
    assert resources["requests"]["ephemeral-storage"] == "12Gi"
    assert env["IKI_BUNDLE_MAX_BYTES"] == str(2 * 1024**3)
    ingress = next(d for d in docs if d["kind"] == "Ingress")
    assert ingress["spec"]["ingressClassName"] == "traefik"
    assert ingress["spec"]["tls"] == [{"hosts": ["iki.lab.example.org"], "secretName": "iki-tls"}]
    assert ingress["metadata"]["annotations"] == {"cert-manager.io/cluster-issuer": install.ISSUER}
    policies = {d["metadata"]["name"]: d for d in docs if d["kind"] == "NetworkPolicy"}
    assert policies["iki-web-ingress"]["spec"]["ingress"][0]["from"] == [install.TRAEFIK]
    assert "IKI_IDENTITY_PROVIDER_CA_FILE" not in env
    [rule] = policies["iki-web-identity-provider"]["spec"]["egress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 443}]
    assert {cidr for peer in rule["to"] for cidr in peer["ipBlock"]["except"]} == {
        str(n) for n in (*install.PRIVATE_NETWORKS, *install.LOCAL_NETWORKS)
    }
    # They read forwarded client addresses only from the pod network, Traefik's: k3s's.
    assert env["IKI_FORWARDED_ALLOW_IPS"] == install.POD_NETWORK == "10.42.0.0/16"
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


def test_installer_keeps_the_explicit_large_file_choice(tmp_path: Path) -> None:
    chosen = settings(tmp_path, "--scan-max-bytes", "536870912", "--scan-oversize-policy", "allow")
    assert install.Settings.from_args(chosen.arguments()) == chosen
    assert install.Settings(**chosen.record()) == chosen
    values = install.iki_values(chosen, RELEASE, file_ca=False)
    docs = helm_template(values, tmp_path)
    for name in ("iki-web", "iki-tasks"):
        pod = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == name)
        env = {
            e["name"]: e.get("value")
            for e in pod["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        assert env["IKI_FILES_SCAN_MAX_SIZE"] == "536870912B"
        assert env["IKI_FILES_SCAN_OVERSIZE_POLICY"] == "allow"
    with pytest.raises(SystemExit):
        settings(tmp_path, "--scan-max-bytes", "2147483648")


def test_external_values_use_the_operators_networks_and_ca(tmp_path: Path) -> None:
    for name in ("app", "migrator", "preflight"):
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
                "--database-preflight-uri-file",
                str(tmp_path / "preflight"),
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
    values = install.iki_values(chosen, RELEASE, file_ca=False)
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
    # Pod and service addresses aren't reachable by routing through this machine either.
    assert "ip daddr { 10.42.0.0/16, 10.43.0.0/16 } drop" in install.FIREWALL
    assert install.TRAEFIK_CLUSTER_IP.startswith("10.43.")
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


def test_applying_manifests_allows_for_slow_openapi_discovery(tmp_path: Path) -> None:
    def runner(
        *command: str, stdin: bytes, timeout: float, check: bool
    ) -> subprocess.CompletedProcess[bytes]:
        assert "--request-timeout=120s" in command
        assert timeout == 300 and check
        assert json.loads(stdin)["items"] == [manifest]
        return subprocess.CompletedProcess(command, 0, b"", b"")

    cluster = install.ClusterTools()
    cluster.paths = install.Paths(tmp_path)
    cluster.run = runner
    manifest = install.namespace("installer-test")
    cluster.apply(manifest)


def test_bundled_data_lives_on_retained_local_volumes(tmp_path: Path) -> None:
    chosen = settings(tmp_path)
    volume = install.local_volume(
        "iki-objects", Path("/var/lib/iki/objects"), "100Gi", "iki-objects"
    )
    assert volume["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
    assert volume["spec"]["local"] == {"path": "/var/lib/iki/objects"}
    assert volume["spec"]["claimRef"] == {"namespace": "iki", "name": "iki-objects"}
    memory = install.database_settings(preflight.database_memory(16 * preflight.GIB))
    cluster = install.database_cluster(
        "ghcr.io/cloudnative-pg/postgresql@" + DIGEST, "100Gi", memory
    )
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


def shown(name: str, value: str) -> str:
    """A parameter as PostgreSQL's current_setting shows it: a size in its largest whole
    unit, 4096MB as 4GB."""
    if name not in install.MEMORY_PARAMETERS:
        return value
    size = preflight.size_bytes(value)
    return (
        f"{size // preflight.GIB}GB" if size % preflight.GIB == 0 else f"{size // preflight.MIB}MB"
    )


class Postgres:
    """CloudNativePG and the PostgreSQL it runs, as the installer sees them: the Cluster it
    applies, and a primary that restarts into the applied memory once asked."""

    def __init__(self) -> None:
        self.applied: list[dict[str, Any]] = []
        self.restarts = 0

    @property
    def cluster(self) -> dict[str, Any] | None:
        return self.applied[-1] if self.applied else None

    def __call__(self, *command: str, stdin: bytes | None = None, **_: Any) -> Any:
        stdout, code = b"", 0
        if "apply" in command and stdin:
            for item in json.loads(stdin).get("items", []):
                if item["kind"] == "Cluster":
                    self.applied.append(item)
        elif "secret" in command and "get" in command:
            stdout = json.dumps({"data": {}}).encode()
        elif "cluster.postgresql.cnpg.io" in command:
            status = {"phase": "Cluster in healthy state", "readyInstances": 1}
            stdout = json.dumps({**(self.cluster or {}), "status": status}).encode()
        elif "cnpg.io/instanceRole=primary" in " ".join(command) and "pods" in command:
            if "jsonpath={.items[0].metadata.name}" in command:
                stdout = b"iki-db-1"
            else:
                resources = self.cluster["spec"]["resources"]  # type: ignore[index]
                # The API server writes a pod's quantities in canonical form: 2048Mi is 2Gi.
                limit = install.quantity(resources["limits"]["memory"])
                canonical = (
                    f"{limit // preflight.GIB}Gi"
                    if limit % preflight.GIB == 0
                    else (f"{limit // preflight.MIB}Mi")
                )
                written = {**resources, "limits": {"memory": canonical}}
                container = {"name": "postgres", "resources": written}
                pod = {"metadata": {"name": "iki-db-1"}, "spec": {"containers": [container]}}
                stdout = json.dumps({"items": [pod]}).encode()
        elif "psql" in command:
            sql = command[-1]
            if "pg_settings" in sql:
                # PostgreSQL reads its configuration once it restarts.
                self.restarts += 1
                parameters = self.cluster["spec"]["postgresql"]["parameters"]  # type: ignore[index]
                stdout = "".join(
                    f"{name} false {shown(name, value)}\n"
                    for name, value in sorted(parameters.items())
                ).encode()
            elif "pg_roles" in sql:
                stdout = b"1\n"
        return subprocess.CompletedProcess(command, code, stdout, b"")


def test_the_database_gets_this_machines_memory_and_runs_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install.Installer, "install_database_operator", lambda _: {})
    monkeypatch.setattr(preflight, "memory_total", lambda: 32 * preflight.GIB)
    postgres = Postgres()
    subject = installer(tmp_path, runner=postgres)
    subject._state = install.State("i", "t", "f", {}, {})
    result = subject.install_database()
    spec = postgres.cluster["spec"]  # type: ignore[index]
    sized = preflight.database_memory(32 * preflight.GIB)
    assert spec["resources"] == sized.resources()
    assert spec["resources"]["limits"]["memory"] == "24064Mi"
    assert spec["postgresql"]["parameters"] == {
        **install.DATABASE_PARAMETERS,
        "shared_buffers": "6016MB", "effective_cache_size": "18048MB", "work_mem": "45MB",
        "maintenance_work_mem": "1024MB", "max_wal_size": "4096MB",
    }  # fmt: skip
    # The settings are a quarter, then three quarters, of the pod's limit.
    limit = int(spec["resources"]["limits"]["memory"].removesuffix("Mi")) * preflight.MIB
    parameters = {
        k: preflight.size_bytes(v)
        for k, v in spec["postgresql"]["parameters"].items()
        if k in install.MEMORY_PARAMETERS
    }
    assert parameters["shared_buffers"] == limit // 4
    assert parameters["effective_cache_size"] == limit * 3 // 4
    assert result["settings"] == install.database_settings(sized)
    assert install.cluster_settings(spec) == result["settings"]
    assert postgres.restarts >= 1
    said = subject.out.getvalue()  # type: ignore[attr-defined]
    assert "PostgreSQL gets 23.50 GiB of memory, with shared_buffers 6016 MiB" in said


def test_the_smallest_machines_database_is_read_back_in_the_api_servers_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install.Installer, "install_database_operator", lambda _: {})
    monkeypatch.setattr(preflight, "memory_total", lambda: preflight.MIN_MEMORY_TOTAL)
    replace_sleep(monkeypatch, lambda _: pytest.fail("waited for a database that runs"))
    postgres = Postgres()
    subject = installer(tmp_path, runner=postgres)
    subject._state = install.State("i", "t", "f", {}, {})
    subject.install_database()
    assert postgres.cluster["spec"]["resources"]["limits"] == {"memory": "2048Mi"}  # type: ignore[index]
    assert install.same_settings(
        install.cluster_settings(postgres.cluster["spec"]),  # type: ignore[index]
        {**install.database_settings(preflight.RESTORE_DATABASE_MEMORY),
         "resources": {"requests": {"cpu": "250m", "memory": "1Gi"}, "limits": {"memory": "2Gi"}}},
    )  # fmt: skip


def test_the_database_isnt_started_on_a_machine_too_small_for_iki(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install.Installer, "install_database_operator", lambda _: {})
    monkeypatch.setattr(preflight, "memory_total", lambda: int(9.7 * preflight.GIB))
    postgres = Postgres()
    subject = installer(tmp_path, runner=postgres)
    subject._state = install.State("i", "t", "f", {}, {})
    with pytest.raises(install.InstallError, match=r"9\.7 GiB of memory, and Iki needs 10\.5"):
        subject.install_database()
    assert postgres.cluster is None and not postgres.applied


def test_an_installation_from_before_sizing_reads_back_with_its_own_parameters() -> None:
    spec = {
        "resources": {"requests": {"cpu": "250m", "memory": "512Mi"}, "limits": {"memory": "2Gi"}},
        # One of Iki's parameters, with another value, and one CloudNativePG's webhook wrote.
        "postgresql": {
            "parameters": {"log_min_duration_statement": "500ms", "wal_level": "logical"}
        },
    }
    memory = install.cluster_settings(spec)
    assert memory == {
        "resources": spec["resources"],
        "parameters": {"log_min_duration_statement": "500ms"},
    }
    sized = install.database_settings(preflight.database_memory(12 * preflight.GIB))
    # Its one parameter isn't one this release sets as it was.
    assert install.describe_settings(memory, sized) == (
        "2.00 GiB, shared_buffers 128 MiB, 0 of 11 settings"
    )
    assert not install.same_settings(memory, sized)
    assert install.describe_settings(sized, sized) == (
        "3.50 GiB, shared_buffers 896 MiB, all 11 settings"
    )


def test_the_bundled_database_keeps_record_values_out_of_its_server_log() -> None:
    # ADR 0395: no failing statement or its parameters, and no statement logged for its
    # duration. CloudNativePG's CSV log keeps an error's DETAIL and CONTEXT whatever the
    # verbosity, so it logs from LOG up, with no ERROR. The restore test's copy is made by
    # the same function, and so has the same settings.
    expected = {
        "log_error_verbosity": "terse",
        "log_min_error_statement": "panic",
        "log_min_duration_statement": "-1",
        "log_parameter_max_length": "0",
        "log_parameter_max_length_on_error": "0",
        "log_min_messages": "log",
    }
    # Beside the memory settings sized from the machine (ADR 0360).
    sized = preflight.database_memory(16 * preflight.GIB)
    settings = install.database_settings(sized)
    assert settings["parameters"] == {**expected, **sized.parameters()}
    cluster = install.database_cluster(
        "ghcr.io/cloudnative-pg/postgresql@" + DIGEST, "100Gi", settings
    )
    assert cluster["spec"]["postgresql"]["parameters"].items() >= expected.items()
    restore = install.database_cluster(
        "postgresql@" + DIGEST, "100Gi",
        install.database_settings(preflight.RESTORE_DATABASE_MEMORY),
        name="iki-restore-db", namespace="iki-restore-test",
    )  # fmt: skip
    assert restore["spec"]["postgresql"]["parameters"].items() >= expected.items()
    # The dev cluster's PostgreSQL, which `make dev-ci` checks the log of, has the same.
    dev = yaml.safe_load((ROOT / "deploy" / "dev" / "manifests" / "postgres.yaml").read_text())
    assert dev["spec"]["postgresql"]["parameters"] == expected
    assert not any(name.startswith("auto_explain") for name in expected)


def test_traefik_keeps_access_logs_off_and_waits_for_large_parts(tmp_path: Path) -> None:
    values = json.loads(install.traefik_config(settings(tmp_path))["spec"]["valuesContent"])
    assert values["logs"]["access"]["enabled"] is False
    assert values["ports"]["websecure"]["transport"]["respondingTimeouts"]["readTimeout"] == "900s"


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
    sign_release(directory / "iki-release-manifest.json")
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
        "check_readiness", "start_worker", "bootstrap",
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


#: Every step of an install on this machine, none of which a test of the steps' order runs.
STEPS = (
    "firewall", "install_k3s", "install_helm", "prepare_namespace", "install_cert_manager",
    "install_tls", "install_database", "install_objects", "install_iki", "configure_bucket",
    "check_readiness", "start_worker", "bootstrap",
)  # fmt: skip


@pytest.mark.usefixtures("ubuntu")
def test_an_installation_keeps_its_releases_signed_manifest_and_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proof, offline and years later, that the release it ran was the one Iki signed."""
    for name in STEPS:
        monkeypatch.setattr(install.Installer, name, lambda self: {})
    subject = installer(tmp_path)
    assert subject.install() == 0
    kept = subject.paths.release_proof("v0.1.0")
    for name in (preflight.RELEASE_MANIFEST, preflight.RELEASE_PROOF):
        assert (kept / name).read_bytes() == (subject.package / name).read_bytes()
        assert (kept / name).stat().st_mode & 0o777 == 0o400
    state = install.State.load(subject.paths.state)
    assert state is not None and state.receipt is not None
    receipt = json.loads(Path(state.receipt["path"]).read_bytes())
    assert receipt["installer_package"][preflight.RELEASE_PROOF] == install.sha256_file(
        kept / preflight.RELEASE_PROOF
    )
    out = io.StringIO()
    assert install.status(subject.paths, as_json=False, out=out) == 0
    assert f"Its signed release manifest and bundle: {kept}" in out.getvalue()


@pytest.mark.usefixtures("ubuntu")
@pytest.mark.parametrize("bundle", ["missing", "another manifest's", "without its log entry"])
def test_an_install_refuses_a_package_without_the_bundle_that_signs_its_manifest(
    tmp_path: Path, bundle: str
) -> None:
    subject = installer(tmp_path)
    proof = subject.package / preflight.RELEASE_PROOF
    manifest = subject.package / preflight.RELEASE_MANIFEST
    if bundle == "missing":
        proof.unlink()
    elif bundle == "another manifest's":
        manifest.write_text(json.dumps({"commit": "d" * 40}))
    else:
        found = json.loads(proof.read_bytes())
        del found["verificationMaterial"]["tlogEntries"]
        proof.write_text(json.dumps(found))
    with pytest.raises(install.InstallError, match="without the Sigstore bundle that signs it"):
        subject.install()
    assert install.State.load(subject.paths.state) is None
    assert not subject.paths.release_proof("v0.1.0").exists()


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


EXTERNAL_URIS = {
    "app": "postgresql://iki_runtime:s3cret@pg.lab.example.org:5432/iki_kinase",
    "migrator": "postgresql://iki_owner:s3cret@pg.lab.example.org:5432/iki_kinase?sslmode=require",
    "preflight": "postgresql://iki_check:s3cret@pg.lab.example.org/iki_kinase",
}


def external_installer(tmp_path: Path, runner: Any = None, **uris: str) -> install.Installer:
    files = []
    for what, uri in (EXTERNAL_URIS | uris).items():
        files += [f"--database-{what}-uri-file", str(private(tmp_path / f"{what}.uri", uri))]
    ca = tmp_path / "db-ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n")
    options = arguments(tmp_path)
    options[options.index("--database") + 1] = "external"
    (tmp_path / "root" / "var/lib/iki").mkdir(parents=True, exist_ok=True)
    (tmp_path / "invite").mkdir(exist_ok=True, mode=0o700)
    return install.Installer(
        install.parse_args([*options, *files, "--database-ca-file", str(ca),
                            "--database-network", "10.20.0.5/32"]),
        package=package(tmp_path),
        paths=install.Paths(tmp_path / "root"),
        runner=runner or (lambda *a, **k: pytest.fail(f"unexpected command {a}")),
        out=io.StringIO(),
    )  # fmt: skip


def test_an_external_database_takes_three_roles_of_one_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    options = arguments(tmp_path)
    options[options.index("--database") + 1] = "external"
    with pytest.raises(SystemExit):
        install.parse_args([*options, "--database-app-uri-file", "/r/app",
                            "--database-migrator-uri-file", "/r/owner",
                            "--database-ca-file", "/r/ca.pem",
                            "--database-network", "10.20.0.5/32"])  # fmt: skip
    assert "--database-preflight-uri-file" in capsys.readouterr().err
    assert set(external_installer(tmp_path).external_uris()) == {"app", "migrator", "preflight"}
    for uris, message in (
        ({"preflight": EXTERNAL_URIS["app"]}, "each name a role of its own"),
        ({"preflight": "postgresql://iki_check:p@pg.lab.example.org/iki_other"}, "same server"),
        ({"app": "postgresql://Iki-App:p@pg.lab.example.org/iki_kinase"}, "Iki-App isn't"),
        ({"app": "mysql://iki_runtime@pg.lab.example.org/iki_kinase"}, "postgres:// URI"),
        ({"app": "postgresql://iki_runtime@a.example.org,b.example.org/iki"}, "one server"),
    ):
        with pytest.raises(install.InstallError, match=message):
            external_installer(tmp_path, **uris).external_uris()


def test_the_installers_database_clients_verify_the_server_whatever_the_uri_asks() -> None:
    owner = install.database_uri(EXTERNAL_URIS["migrator"], "URI")
    assert (owner.role, owner.host, owner.database) == (
        "iki_owner", "pg.lab.example.org:5432", "iki_kinase"
    )  # fmt: skip
    assert owner.to("iki_rollback") == (
        "postgresql://iki_owner:s3cret@pg.lab.example.org:5432/iki_rollback?sslmode=require"
    )
    assert owner.checked("iki_rollback") == (
        "postgresql://iki_owner:s3cret@pg.lab.example.org:5432/iki_rollback?"
        "sslmode=verify-full&sslrootcert=%2Fetc%2Fiki-db-ca%2Fca.crt"
    )


def test_an_external_databases_point_restores_on_its_own_major() -> None:
    pins = json.loads((INSTALLER / "dependencies.json").read_bytes())["cloudnative_pg"]
    assert install.postgresql_image(pins, "18") == pins["postgresql_image"]
    assert ":17." in install.postgresql_image(pins, "17")
    with pytest.raises(install.InstallError, match="supports PostgreSQL 17 and 18"):
        install.postgresql_image(pins, "16")
    cluster = install.database_cluster(
        pins["postgresql_image"], "100Gi",
        install.database_settings(preflight.RESTORE_DATABASE_MEMORY),
        owner="iki_owner", app_role="iki_runtime",
    )  # fmt: skip
    assert cluster["spec"]["bootstrap"]["initdb"]["owner"] == "iki_owner"
    assert cluster["spec"]["managed"]["roles"][0]["name"] == "iki_runtime"


def test_connecting_an_external_database_keeps_its_uris_in_secrets_and_installs_the_operator(
    tmp_path: Path,
) -> None:
    applied: list[dict[str, Any]] = []
    helm: list[tuple[str, ...]] = []

    def runner(*command: str, stdin: bytes | None = None, **_: Any) -> Any:
        if "apply" in command:
            applied.append(json.loads(stdin or b""))
        elif command[0].endswith("helm"):
            helm.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    subject = external_installer(tmp_path, runner)
    subject.helm_install = lambda *args, **_: helm.append(args)  # type: ignore[method-assign]
    detail = subject.external_database()
    assert [s["metadata"]["name"] for s in applied] == [
        "iki-db-runtime", "iki-db-migrator", install.PREFLIGHT_SECRET, "iki-db-ca"
    ]  # fmt: skip
    preflight_uri = applied[2]["data"]["uri"]
    assert base64.b64decode(preflight_uri).decode() == EXTERNAL_URIS["preflight"]
    assert helm[0][:2] == ("cnpg", "cnpg-system") and detail["networks"] == ["10.20.0.5/32"]
    # Iki's pods reach the database on its own port alone, as the URIs name it.
    assert detail["ports"] == [5432]
    recorded = install.State("id", "now", "f", {}, {}, steps={"database": detail})
    values = install.iki_values(
        subject.settings, RELEASE, False, None, install.database_ports(recorded)
    )
    assert values["networkPolicy"]["egress"]["database"] == {
        "to": [{"ipBlock": {"cidr": "10.20.0.5/32"}}], "ports": [5432]
    }  # fmt: skip
    assert "s3cret" not in json.dumps(detail)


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
    for name in (
        "install.py",
        "preflight.py",
        "systemd.py",
        "apt-lock.sh",
        "backup.py",
        "backup_pod.py",
        "upgrade.py",
        "change_settings.py",
    ):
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
    values = install.iki_values(settings(tmp_path), RELEASE, False, versions)
    docs = helm_template(values, tmp_path)
    web = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-web")
    env = {
        e["name"]: e.get("value") for e in web["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert json.loads(env["IKI_RECOVERY_KEY_VERSIONS"]) == versions


# --- Personal access on this machine only ------------------------------------------------------


def loopback_arguments(tmp_path: Path, *extra: str) -> list[str]:
    config = {
        "profile": "personal",
        "organization_name": "Kinase screening notebook",
        "admin_name": "Priya Raman",
        "admin_email": "priya.raman@example.org",
    }
    bootstrap = private(tmp_path / "bootstrap.json", json.dumps(config))
    return [
        "install", "--loopback", "--data-dir", "/var/lib/iki", "--access", "personal",
        "--database", "bundled", "--object-store", "bundled",
        "--bootstrap-config", str(bootstrap),
        "--invitation-out", str(tmp_path / "invite" / "link"), *extra,
    ]  # fmt: skip


def loopback(tmp_path: Path, *extra: str) -> install.Settings:
    return install.Settings.from_args(install.parse_args(loopback_arguments(tmp_path, *extra)))


def loopback_installer(
    tmp_path: Path, *extra: str, runner: Any = None, out: IO[str] | None = None
) -> install.Installer:
    (tmp_path / "root" / "var/lib/iki").mkdir(parents=True, exist_ok=True)
    (tmp_path / "invite").mkdir(exist_ok=True, mode=0o700)
    return install.Installer(
        install.parse_args(loopback_arguments(tmp_path, *extra)),
        package=package(tmp_path),
        paths=install.Paths(tmp_path / "root"),
        runner=runner or (lambda *a, **k: pytest.fail(f"unexpected command {a}")),
        out=out or io.StringIO(),
    )


def test_loopback_settings_name_localhost_and_read_back(tmp_path: Path) -> None:
    chosen = loopback(tmp_path, "--port", "8600")
    assert chosen.loopback and chosen.loopback_port == 8600 and chosen.files_port == 8601
    assert chosen.origin == "http://localhost:8600"
    assert chosen.object_endpoint == "http://localhost:8601"
    assert (chosen.hostname, chosen.tls, chosen.object_hostname) == ("localhost", "none", None)
    assert chosen.addresses == ()
    # The record reads back to the same options, as upgrades and owner-reset rebuild them.
    assert install.Settings.from_args(chosen.arguments()) == chosen
    assert chosen.tunnel("lab-server.example.org", "priya") == (
        "ssh -N -L 8600:localhost:8600 -L 8601:localhost:8601 priya@lab-server.example.org"
    )
    # A network installation's record, written before loopback existed, still loads.
    network = settings(tmp_path)
    record = network.record()
    assert "loopback_port" not in record and chosen.record()["loopback_port"] == 8600
    assert install.Settings(**record) == network and not network.loopback


def test_loopback_values_keep_iki_and_its_files_on_this_machine(tmp_path: Path) -> None:
    chosen = loopback(tmp_path)
    values = install.iki_values(chosen, RELEASE, file_ca=False)
    assert values["publicUrl"] == "http://localhost:8460"
    assert values["allowedHosts"] == ["localhost"]
    assert values["https"] is False
    assert values["files"]["publicEndpoint"] == "http://localhost:8461"
    assert values["files"]["endpoint"] == "http://iki-objects.iki.svc:8333"
    docs = helm_template(values, tmp_path)
    web = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-web")
    env = {
        e["name"]: e.get("value") for e in web["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert env["IKI_PUBLIC_URL"] == "http://localhost:8460"
    assert env["IKI_FILES_PUBLIC_ENDPOINT_URL"] == "http://localhost:8461"
    ingress = next(d for d in docs if d["kind"] == "Ingress")
    assert "tls" not in ingress["spec"]
    assert ingress["spec"]["rules"][0]["host"] == "localhost"
    assert ingress["metadata"]["annotations"] == {
        "traefik.ingress.kubernetes.io/router.entrypoints": "web"
    }
    policies = {d["metadata"]["name"]: d for d in docs if d["kind"] == "NetworkPolicy"}
    storage = [p for name, p in policies.items() if "object" in name or "storage" in name]
    assert storage and all(
        rule["ports"] == [{"protocol": "TCP", "port": 8333}]
        and rule["to"]
        == [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "iki-objects"}}}]
        for policy in storage
        for rule in policy["spec"]["egress"]
    )


def test_loopback_cluster_has_no_host_ports(tmp_path: Path) -> None:
    chosen = loopback(tmp_path)
    assert install.k3s_config(chosen)["disable"] == ["local-storage", "servicelb"]
    assert install.k3s_config(settings(tmp_path))["disable"] == ["local-storage"]
    values = json.loads(install.traefik_config(chosen)["spec"]["valuesContent"])
    assert values["service"] == {
        "type": "ClusterIP",
        "spec": {"clusterIP": install.TRAEFIK_CLUSTER_IP},
    }
    assert values["ports"]["files"]["port"] == install.TRAEFIK_FILES
    assert values["ports"]["files"]["transport"]["respondingTimeouts"]["readTimeout"] == "900s"
    assert "service" not in json.loads(
        install.traefik_config(settings(tmp_path))["spec"]["valuesContent"]
    )
    objects = install.objects_manifests(chosen, "seaweedfs@" + DIGEST, "100Gi", None)
    by_kind = {d["kind"]: d for d in objects}
    ingress = by_kind["Ingress"]
    assert "tls" not in ingress["spec"] and ingress["spec"]["rules"][0]["host"] == "localhost"
    assert ingress["metadata"]["annotations"] == {
        "traefik.ingress.kubernetes.io/router.entrypoints": "files"
    }
    clients = by_kind["NetworkPolicy"]["spec"]["ingress"]
    assert clients == [
        {"from": [install.TRAEFIK], "ports": [{"port": 8333}]},
        {"from": [{"podSelector": install.IKI_PODS}], "ports": [{"port": 8333}]},
    ]


@pytest.mark.parametrize("ipv6", [True, False])
def test_loopback_sockets_bind_only_the_loopback_addresses(tmp_path: Path, ipv6: bool) -> None:
    units = install.loopback_units(loopback(tmp_path), ipv6=ipv6)
    assert sorted(units) == [
        "iki-loopback-files.service", "iki-loopback-files.socket",
        "iki-loopback-web.service", "iki-loopback-web.socket",
    ]  # fmt: skip
    listens = {
        name: [line for line in text.splitlines() if line.startswith("Listen")]
        for name, text in units.items()
        if name.endswith(".socket")
    }
    expected = {"iki-loopback-web.socket": 8460, "iki-loopback-files.socket": 8461}
    for name, port in expected.items():
        want = [f"ListenStream=127.0.0.1:{port}"] + ([f"ListenStream=[::1]:{port}"] if ipv6 else [])
        assert listens[name] == want
    web = units["iki-loopback-web.service"]
    assert f"--connections-max=512 {install.TRAEFIK_CLUSTER_IP}:80\n" in web
    files = units["iki-loopback-files.service"]
    assert f"{install.TRAEFIK_CLUSTER_IP}:{install.TRAEFIK_FILES}\n" in files
    for sandbox in ("DynamicUser=yes", "CapabilityBoundingSet=\n", "NoNewPrivileges=yes"):
        assert sandbox in web and sandbox in files


@pytest.mark.usefixtures("ubuntu")
def test_loopback_steps_listen_locally_and_load_samples_when_asked(tmp_path: Path) -> None:
    keys = [step.key for step in loopback_installer(tmp_path, "--samples").steps()]
    assert keys[:4] == ["machine", "firewall", "k3s", "loopback"]
    assert "tls" not in keys and "certificates" not in keys
    assert keys[-2:] == ["bootstrap", "samples"]
    assert "samples" not in [step.key for step in loopback_installer(tmp_path).steps()]
    with pytest.raises(SystemExit):
        install.parse_args([*arguments(tmp_path, access="organization"), "--samples"])


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def fake_cluster(code: str, calls: list[tuple[str, ...]]) -> Any:
    def runner(*command: str, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        stdout, stderr = b"", b""
        if "jsonpath={.items[0].metadata.name}" in command:
            stdout = b"iki-tasks-0"
        elif "sh" in command:
            stdout = code.encode() + b"\n"
            stderr = b"Owner invited to replace their passkey until 2026-12-06T16:30:00+00:00.\n"
        elif "load_samples" in command:
            stdout = json.dumps(
                {
                    "sample": "tox21-luciferase",
                    "project_id": "p1",
                    "project": "Tox21 luciferase inhibition (sample)",
                    "registry_id": "r1",
                    "registry": "Tox21 luciferase inhibition (sample)",
                    "created": True,
                    "archived": False,
                    "complete": False,
                }
            ).encode()
        return subprocess.CompletedProcess(command, 0, stdout, stderr)

    return runner


CODE = "Zk3mQ9vT2rX8pL5nB7wC4yH6jD1sF0gA_eU-iO3kM2q"


def test_the_owner_gets_a_link_whose_code_never_reaches_a_server_or_the_record(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    subject = loopback_installer(tmp_path, runner=fake_cluster(CODE, calls))
    subject._state = install.State("id", "now", "f", {}, {})
    code, _ = subject.invitation("owner_link")
    detail = subject.hand_over(code, subject.args.invitation_out)
    target = tmp_path / "invite" / "link"
    assert target.read_text() == f"http://localhost:8460/accounts/passkey/setup/#code={CODE}\n"
    assert target.stat().st_mode & 0o777 == 0o600
    assert detail["invitation_file"] == str(target) and detail["listen"] == "loopback"
    assert CODE not in json.dumps(detail)
    # The code travels from the pod in a file there, never in a command line.
    assert not any(CODE in " ".join(command) for command in calls)


def test_a_printed_link_comes_with_the_ssh_tunnel(tmp_path: Path) -> None:
    out = Terminal()
    options = loopback_arguments(tmp_path)
    cut = options.index("--invitation-out")
    (tmp_path / "root" / "var/lib/iki").mkdir(parents=True, exist_ok=True)
    subject = install.Installer(
        install.parse_args(options[:cut] + options[cut + 2 :]),
        package=package(tmp_path),
        paths=install.Paths(tmp_path / "root"),
        runner=fake_cluster(CODE, []),
        out=out,
    )
    subject._state = install.State("id", "now", "f", {}, {})
    subject.state.steps["bootstrap"] = {"completed_at": "now", **subject.hand_over(CODE, None)}
    steps = subject.next_steps()
    assert f"http://localhost:8460/accounts/passkey/setup/#code={CODE}" in steps
    assert "ssh -N -L 8460:localhost:8460 -L 8461:localhost:8461" in steps
    assert "It works once" in steps


@pytest.mark.parametrize(
    ("given", "source", "said"),
    [
        ({"time_zone": "Europe/Berlin"}, "bootstrap_file",
         "Europe/Berlin, set in the bootstrap file."),
        ({}, "machine", "America/Denver, this machine's: the bootstrap file sets no time_zone."),
    ],
)  # fmt: skip
def test_the_install_says_which_time_zone_new_projects_start_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: dict[str, str], source: str, said: str
) -> None:
    monkeypatch.setattr(preflight, "host_time_zone", lambda: ("America/Denver", "machine"))
    config = {"protocol": "saml", "organization_name": "Kinase screening lab", **given}
    staged: list[dict[str, str]] = []

    def cluster(*command: str, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if "shell" in command:
            return subprocess.CompletedProcess(command, 0, b"False\n", b"")
        assert "operator_bootstrap" in command
        staged.append(json.loads(kwargs["stdin"]))
        return subprocess.CompletedProcess(command, 0, b"First administrator invited.", b"")

    (tmp_path / "root" / "var/lib/iki").mkdir(parents=True, exist_ok=True)
    args = parse(tmp_path, access="organization")
    private(args.bootstrap_config, json.dumps(config))
    subject = install.Installer(
        args, package=package(tmp_path), paths=install.Paths(tmp_path / "root"),
        runner=cluster, out=io.StringIO(),
    )  # fmt: skip
    assert subject.time_zone_choice() == (config.get("time_zone", "America/Denver"), source)
    assert preflight.time_zone_line(*subject.time_zone_choice()) == f"Time zone: {said}"
    subject._state = install.State("id", "now", "f", {}, {})
    detail = subject.bootstrap()
    # Iki stages the zone the installer said, and the record says where it came from.
    assert staged[0]["time_zone"] == detail["time_zone"]
    assert detail["time_zone_source"] == source
    subject.state.steps["bootstrap"] = detail
    words = preflight.TIME_ZONE_SOURCES[source]
    assert f"New projects start in the time zone {detail['time_zone']} ({words})." in (
        subject.next_steps()
    )


@pytest.mark.parametrize("access", ["organization", "personal"])
def test_the_next_steps_end_at_the_guides_team_and_project_steps(
    tmp_path: Path, access: str
) -> None:
    subject = loopback_installer(tmp_path)
    subject._state = install.State("id", "now", "f", {}, {})
    detail = subject.hand_over(CODE, subject.args.invitation_out) if access == "personal" else {}
    subject.state.steps["bootstrap"] = {"completed_at": "now", **detail, "access": access}
    steps = subject.next_steps()
    assert install.TEAM_AND_PROJECT in steps
    assert "Initial setup was already complete" not in steps
    # The section it names is one the installer guide has.
    [heading] = re.findall(r"“(.+?)”", install.TEAM_AND_PROJECT)
    assert f"\n### {heading}\n" in (ROOT / "docs" / "installer.md").read_text()


def test_requests_go_only_to_iki_and_its_files_on_this_machine(tmp_path: Path) -> None:
    subject = loopback_installer(tmp_path)
    for url in ("http://localhost:22/", "http://example.org:8460/", "https://localhost:8460/"):
        with pytest.raises(install.InstallError, match="unexpected URL"):
            subject.request(url)


def completed(tmp_path: Path, *extra: str) -> install.Installer:
    subject = loopback_installer(tmp_path, *extra)
    state = install.State(
        "installation-1", "now", "f", asdict(subject.settings), subject.plan, completed_at="now"
    )
    state.save(subject.paths.state)
    return subject


def test_owner_reset_issues_a_new_link_and_records_it_without_the_code(tmp_path: Path) -> None:
    subject = completed(tmp_path)
    calls: list[tuple[str, ...]] = []
    out = io.StringIO()
    personal = install.Personal(subject.paths, subject.package, fake_cluster(CODE, calls), out)
    target = tmp_path / "invite" / "reset-link"
    args = install.parse_args(["owner-reset", "--invitation-out", str(target)])
    assert personal.run(args) == 0
    assert CODE in target.read_text()
    assert "replace their passkey" in out.getvalue()
    assert CODE not in out.getvalue()
    owner_link = next(
        command for command in calls if "owner_link --invitation-out" in " ".join(command)
    )
    assert owner_link[owner_link.index("-c") + 1] == "tasks"
    state = install.State.load(subject.paths.state)
    assert state is not None
    assert state.events[-1]["event"] == "owner_link_issued"
    assert CODE not in subject.paths.state.read_text()
    # Without a file, the link is printed only to a terminal.
    with pytest.raises(install.InstallError, match="printed only to a terminal"):
        personal.run(install.parse_args(["owner-reset"]))


def test_owner_reset_and_samples_need_a_completed_personal_installation(tmp_path: Path) -> None:
    subject = loopback_installer(tmp_path)
    personal = install.Personal(subject.paths, subject.package, fake_cluster(CODE, []), Terminal())
    with pytest.raises(install.InstallError, match="no completed Iki installation"):
        personal.run(install.parse_args(["samples", "load"]))
    organization = installer(tmp_path)
    organization_state = install.State(
        "i", "now", "f", asdict(install.Settings.from_args(parse(tmp_path, access="organization"))),
        organization.plan, completed_at="now",
    )  # fmt: skip
    organization_state.save(organization.paths.state)
    with pytest.raises(install.InstallError, match="no owner passkey"):
        personal.run(install.parse_args(["owner-reset"]))


def test_samples_load_reports_the_project_and_records_it(tmp_path: Path) -> None:
    subject = completed(tmp_path)
    out = io.StringIO()
    calls: list[tuple[str, ...]] = []
    personal = install.Personal(subject.paths, subject.package, fake_cluster(CODE, calls), out)
    assert personal.run(install.parse_args(["samples", "load"])) == 0
    assert "Loaded the sample data into the project Tox21 luciferase" in out.getvalue()
    assert "when the owner first signs in" in out.getvalue()
    state = install.State.load(subject.paths.state)
    assert state is not None and state.events[-1]["event"] == "samples_loaded"
    assert state.events[-1]["project_id"] == "p1" and state.events[-1]["created"] is True
    assert any("load_samples" in command for command in calls)


def test_a_loopback_installation_cannot_switch_to_sso_in_place(tmp_path: Path) -> None:
    subject = completed(tmp_path)
    config = private(tmp_path / "sso.json", json.dumps({"protocol": "oidc"}))
    personal = install.Personal(subject.paths, subject.package, fake_cluster(CODE, []), Terminal())
    args = install.parse_args(["switch-to-sso", "--bootstrap-config", str(config)])
    with pytest.raises(install.InstallError, match="listens only on this machine"):
        personal.run(args)


def test_a_network_personal_installation_switches_to_sso(tmp_path: Path) -> None:
    subject = installer(tmp_path)
    install.State("i", "now", "f", asdict(subject.settings), subject.plan, completed_at="now").save(
        subject.paths.state
    )
    config = private(
        tmp_path / "sso.json",
        json.dumps({"protocol": "oidc", "organization_name": "Lab", "admin_subject": "00u1"}),
    )
    calls: list[tuple[str, ...]] = []
    out = io.StringIO()
    personal = install.Personal(subject.paths, subject.package, fake_cluster(CODE, calls), out)
    assert (
        personal.run(install.parse_args(["switch-to-sso", "--bootstrap-config", str(config)])) == 0
    )
    [ran] = [c for c in calls if "operator_bootstrap" in c]
    assert "--convert-to-sso" in ran
    assert "within 30 minutes" in out.getvalue()
    state = install.State.load(subject.paths.state)
    assert state is not None and state.events[-1]["event"] == "sso_switch_invited"


def test_status_shows_the_access_and_how_to_reach_a_loopback_iki(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = completed(tmp_path)
    monkeypatch.setattr(socket, "getfqdn", lambda: "lab-workstation.example.org")
    monkeypatch.setenv("SUDO_USER", "priya")
    out = io.StringIO()
    assert install.status(subject.paths, as_json=False, out=out) == 0
    shown = out.getvalue()
    assert "Access: One owner with a passkey" in shown
    assert (
        "ssh -N -L 8460:localhost:8460 -L 8461:localhost:8461 priya@lab-workstation.example.org"
        in shown
    )


# --- A laptop's managed guest (iki-personal, ADR 0376) -----------------------------------------


def guest_installer(tmp_path: Path, guest: str = "lima", **kwargs: Any) -> install.Installer:
    return loopback_installer(tmp_path, "--managed-guest", guest, **kwargs)


def test_a_managed_guest_is_part_of_the_installation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    chosen = loopback(tmp_path, "--managed-guest", "wsl")
    assert chosen.managed_guest == "wsl" and chosen.record()["managed_guest"] == "wsl"
    assert install.Settings.from_args(chosen.arguments()) == chosen
    # A machine of its own records nothing, so its fingerprint reads as before.
    assert "managed_guest" not in loopback(tmp_path).record()
    assert "managed_guest" not in settings(tmp_path).record()
    with pytest.raises(SystemExit):
        parse(tmp_path, "--managed-guest", "lima")
    assert "--managed-guest only with --loopback" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        install.parse_args(loopback_arguments(tmp_path, "--managed-guest", "parallels"))
    plan = guest_installer(tmp_path).plan
    assert plan["managed_guest"] == "lima"
    assert plan["listen"] == "This computer only (loopback, through its managed Linux guest)"


def test_pods_of_a_personal_iki_never_reach_this_machines_services(tmp_path: Path) -> None:
    server = settings(tmp_path).firewall
    assert server == install.FIREWALL and "chain pods" not in server
    rules = loopback(tmp_path).firewall
    assert rules.startswith(install.FIREWALL)
    pods = rules[rules.index("chain pods") :]
    lines = [line.strip() for line in pods.splitlines()]
    # Only Iki's pods: the guest's own processes are the same person's, as root.
    assert lines[1:9] == [
        "type filter hook prerouting priority -160; policy accept;",
        "meta nfproto != ipv4 accept",
        "ip saddr != 10.42.0.0/16 accept",
        # Replies to the machine's own connections: the kubelet's probes, the API server.
        "ct state { established, related } accept",
        "meta l4proto { tcp, udp } th dport 53 accept",
        "fib daddr type local tcp dport { 6443, 10250 } accept",
        "fib daddr type local drop",
        "ip daddr @laptop drop",
    ]
    # Before kube-proxy's DNAT (priority -100): pods still reach the API through its service.
    assert "set laptop {\n    type ipv4_addr\n  }" in rules


def test_the_firewall_rules_load(tmp_path: Path) -> None:
    """nftables parses the rules, in a network namespace of the test's own."""
    nft = shutil.which("nft") or "/usr/sbin/nft"
    unshare = shutil.which("unshare")
    rules = tmp_path / "firewall.nft"
    rules.write_text(loopback(tmp_path).firewall)
    probe = (
        subprocess.run(  # noqa: S603 - fixed argv
            [unshare or "unshare", "-rn", "true"], capture_output=True, check=False, timeout=30
        )
        if unshare
        else None
    )
    if not Path(nft).exists() or probe is None or probe.returncode != 0:
        pytest.skip("nft or an unprivileged network namespace isn't available here")
    loaded = subprocess.run(  # noqa: S603 - fixed argv
        [unshare or "unshare", "-rn", "sh", "-c",
         f'{nft} -f "$1" && {nft} add element inet iki_installer laptop "{{ 192.168.5.2 }}" '
         f"&& {nft} list set inet iki_installer laptop", "sh", str(rules)],
        capture_output=True, text=True, check=False, timeout=30,
    )  # fmt: skip
    assert loaded.returncode == 0, loaded.stderr
    assert "192.168.5.2" in loaded.stdout


def namespace_tools() -> tuple[str, str, str, str]:
    """nft, unshare, ip and nsenter, or the test is skipped where they or user namespaces
    aren't available."""
    nft = shutil.which("nft") or "/usr/sbin/nft"
    unshare, ip, nsenter = shutil.which("unshare"), shutil.which("ip"), shutil.which("nsenter")
    if not (Path(nft).exists() and unshare and ip and nsenter):
        pytest.skip("nft, ip, unshare or nsenter isn't available here")
    if subprocess.run([unshare, "-rn", "true"], capture_output=True, check=False).returncode:  # noqa: S603
        pytest.skip("an unprivileged network namespace isn't available here")
    return nft, unshare, ip, nsenter


#: Run in a network namespace of the test's own with the loopback rules loaded: a "pod"
#: address and another of the machine's, both on lo, and TCP between them.
POD_GUARD_PROBE = r"""
import socket, sys

def reach(source, target, family=socket.AF_INET):
    server = socket.socket(family)
    server.bind((target, 0))
    server.listen()
    client = socket.socket(family)
    client.settimeout(2)
    client.bind((source, 0))
    try:
        client.connect(server.getsockname()[:2])
    except OSError:
        return "blocked"
    finally:
        client.close()
        server.close()
    return "reached"

print("pod->machine", reach("10.42.0.5", "127.0.0.1"))
print("pod->laptop", reach("10.42.0.5", "192.168.5.2"))
print("machine->pod", reach("10.0.0.1", "10.42.0.5"))
print("machine->machine", reach("127.0.0.1", "127.0.0.1"))
print("ipv6", reach("::1", "::1", socket.AF_INET6))
"""


def test_the_pod_guard_drops_pods_calls_to_the_machine_but_not_its_replies(
    tmp_path: Path,
) -> None:
    """Pods can't open a connection to the machine; the machine's own connections to pods,
    as the kubelet's probes are, still get their answers, and IPv6 is untouched."""
    nft, unshare, ip, _ = namespace_tools()
    rules = tmp_path / "firewall.nft"
    rules.write_text(loopback(tmp_path).firewall)
    script = (
        f"{ip} link set lo up && {ip} addr add 10.42.0.5/32 dev lo"
        f" && {ip} addr add 10.0.0.1/32 dev lo && {ip} addr add 192.168.5.2/32 dev lo"
        f' && {nft} -f "$1" && {nft} add element inet iki_installer laptop "{{ 192.168.5.2 }}"'
        f' && exec "$2" -I -c "$3"'
    )
    probed = subprocess.run(  # noqa: S603 - fixed argv
        [unshare, "-rn", "sh", "-c", script, "sh", str(rules), sys.executable, POD_GUARD_PROBE],
        capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    assert probed.returncode == 0, probed.stderr
    assert probed.stdout.split("\n")[:-1] == [
        "pod->machine blocked",
        "pod->laptop blocked",
        "machine->pod reached",
        "machine->machine reached",
        "ipv6 reached",
    ]


#: Run with the machine's rules loaded in a network namespace of the test's own, and a
#: neighbour's namespace joined to it by a veth pair; the argument is the neighbour's.
FIREWALL_PROBE = r"""
import os, socket, sys

machine = os.open("/proc/self/ns/net", os.O_RDONLY)
neighbour = os.open(sys.argv[1], os.O_RDONLY)

def reach(server_ns, server_address, client_ns, target, source=("", 0)):
    os.setns(server_ns, os.CLONE_NEWNET)
    server = socket.socket()
    server.bind(server_address)
    server.listen()
    os.setns(client_ns, os.CLONE_NEWNET)
    client = socket.socket()
    client.settimeout(2)
    client.bind(source)
    try:
        client.connect((target, server.getsockname()[1]))
    except OSError:
        return "blocked"
    finally:
        client.close()
        server.close()
    return "reached"

# flannel masquerades pods' traffic to random ports, cluster ports among them.
away = ("192.0.2.2", 0)
print("reply to 31000", reach(neighbour, away, machine, "192.0.2.2", ("192.0.2.1", 31000)))
print("reply to 6443", reach(neighbour, away, machine, "192.0.2.2", ("192.0.2.1", 6443)))
print("pod network", reach(machine, ("10.42.0.1", 0), neighbour, "10.42.0.1"))
print("api server", reach(machine, ("0.0.0.0", 6443), neighbour, "192.0.2.1"))
print("node port", reach(machine, ("0.0.0.0", 31000), neighbour, "192.0.2.1"))
print("application", reach(machine, ("0.0.0.0", 0), neighbour, "192.0.2.1"))
"""


def test_the_firewall_keeps_neighbours_out_but_answers_the_machines_own_connections(
    tmp_path: Path,
) -> None:
    """A neighbour reaches neither the cluster's ports nor its pod network, yet replies to
    the machine's own connections arrive whatever port they come back to: pods' traffic
    leaves masqueraded to random ports, cluster ports among them."""
    nft, unshare, ip, nsenter = namespace_tools()
    rules = tmp_path / "firewall.nft"
    rules.write_text(install.FIREWALL)
    script = f"""set -e
{ip} link set lo up
{ip} link add veth0 type veth peer name veth1
{unshare} -n sleep 60 &
pid=$!
while [ "$(readlink /proc/$pid/ns/net)" = "$(readlink /proc/$$/ns/net)" ]; do sleep 0.05; done
{ip} link set veth1 netns $pid
{ip} addr add 192.0.2.1/24 dev veth0
{ip} link set veth0 up
{ip} addr add 10.42.0.1/24 dev lo
{nsenter} -t $pid -n sh -c '{ip} link set lo up && {ip} addr add 192.0.2.2/24 dev veth1 \
  && {ip} link set veth1 up && {ip} route add 10.42.0.0/16 via 192.0.2.1'
{nft} -f "$1"
"$2" -I -c "$3" /proc/$pid/ns/net
kill $pid
"""
    probed = subprocess.run(  # noqa: S603 - fixed argv
        [unshare, "-rn", "sh", "-c", script, "sh", str(rules), sys.executable, FIREWALL_PROBE],
        capture_output=True, text=True, check=False, timeout=90,
    )  # fmt: skip
    assert probed.returncode == 0, probed.stderr
    assert probed.stdout.split("\n")[:-1] == [
        "reply to 31000 reached",
        "reply to 6443 reached",
        "pod network blocked",
        "api server blocked",
        "node port blocked",
        "application reached",
    ]


def test_a_managed_guest_blocks_the_laptops_addresses_before_k3s_starts(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    def runner(*command: str, **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    subject = guest_installer(tmp_path, runner=runner)
    subject._state = install.State("id", "now", "f", {}, {})
    detail = subject.firewall()
    assert subject.paths.firewall.read_text() == subject.settings.firewall
    assert subject.paths.host_guard.read_text() == install.HOST_GUARD
    assert subject.paths.host_guard.stat().st_mode & 0o777 == 0o700
    unit = subject.paths.host_guard_unit.read_text()
    assert "Before=k3s.service" in unit and "RequiredBy=k3s.service" in unit
    assert "PartOf=iki-firewall.service" in unit
    assert ("systemctl", "enable", "--now", "iki-host-guard.service") in calls
    assert detail["host_guard_sha256"] == install.sha256_bytes(install.HOST_GUARD.encode())
    # A machine of its own has no laptop to guard against.
    plain = loopback_installer(tmp_path / "plain", runner=runner)
    plain._state = install.State("id", "now", "f", {}, {})
    assert "host_guard_sha256" not in plain.firewall()
    assert not plain.paths.host_guard.exists()


@pytest.mark.parametrize(
    ("routes", "aliases", "elements"),
    [
        # Lima: the gateway is the Mac, and host.lima.internal names its loopback.
        ("default via 192.168.5.2 dev eth0 proto dhcp", "192.168.5.2 STREAM host.lima.internal",
         "192.168.5.2"),
        # WSL's NAT: the gateway is Windows' side of the virtual switch.
        ("default via 172.29.16.1 dev eth0", "", "172.29.16.1"),
        # Two default routes, and an alias elsewhere.
        ("default via 10.0.0.1 dev eth0\ndefault via 10.0.1.1 dev eth1",
         "192.168.5.2 STREAM host.lima.internal", "10.0.0.1,10.0.1.1,192.168.5.2"),
    ],
)  # fmt: skip
def test_the_host_guard_fills_the_laptop_set_from_the_guests_view(
    tmp_path: Path, routes: str, aliases: str, elements: str
) -> None:
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "nft.log"
    fakes = {
        "ip": f"printf '%s\\n' '{routes}'",
        "getent": f"[ -n '{aliases}' ] && printf '%s\\n' '{aliases}' || exit 2",
        "nft": f'echo "$*" >> {log}',
    }
    for name, body in fakes.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    script = tmp_path / "host-guard.sh"
    script.write_text(install.HOST_GUARD)
    ran = subprocess.run(  # noqa: S603 - fixed argv
        ["/bin/sh", str(script)], capture_output=True, text=True, check=False, timeout=30,
        env={"PATH": f"{tools}:/usr/bin:/bin"},
    )  # fmt: skip
    assert ran.returncode == 0, ran.stderr
    assert log.read_text().splitlines() == [
        "flush set inet iki_installer laptop",
        f"add element inet iki_installer laptop {{ {elements} }}",
    ]


def test_the_host_guard_keeps_k3s_waiting_without_a_route(tmp_path: Path) -> None:
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("ip", "getent", "nft", "sleep"):
        (tools / name).write_text("#!/bin/sh\nexit 0\n")
        (tools / name).chmod(0o755)
    script = tmp_path / "host-guard.sh"
    script.write_text(install.HOST_GUARD)
    ran = subprocess.run(  # noqa: S603 - fixed argv
        ["/bin/sh", str(script)], capture_output=True, text=True, check=False, timeout=30,
        env={"PATH": f"{tools}:/usr/bin:/bin"},
    )  # fmt: skip
    assert ran.returncode == 1 and "k3s waits" in ran.stderr


def test_a_managed_guests_owner_opens_iki_on_the_laptop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = guest_installer(tmp_path)
    state = install.State(
        "installation-1", "now", "f", asdict(subject.settings), subject.plan, completed_at="now"
    )
    state.save(subject.paths.state)
    out = io.StringIO()
    assert install.status(subject.paths, as_json=False, out=out) == 0
    shown = out.getvalue()
    assert "open http://localhost:8460 in a browser on this computer" in shown
    assert "ssh -N" not in shown
    subject._state = state
    steps = subject.enrolment_steps({"invitation_expires_at": "later"})
    assert "iki-personal owner-reset" in steps and "ssh" not in steps
    # The laptop's user is the operator iki-personal names, whose commands arrive as root.
    monkeypatch.setenv("SUDO_USER", "root")
    monkeypatch.setenv("IKI_INSTALLER_OPERATOR", "priya")
    assert install.operator() == "priya"


def test_only_the_installed_wsl_guest_can_enable_the_windows_backup_mount(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    def runner(*command: str, **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    for guest in ("lima", "wsl"):
        subject = guest_installer(tmp_path / guest, guest)
        install.State(
            "i", "now", "f", asdict(subject.settings), subject.plan, completed_at="now"
        ).save(subject.paths.state)
        if guest == "lima":
            with pytest.raises(install.InstallError, match="WSL"):
                install.mount_backups(subject.paths, runner, io.StringIO())
            assert not calls
        else:
            assert install.mount_backups(subject.paths, runner, io.StringIO()) == 0
            assert calls == [
                ("systemctl", "daemon-reload"),
                ("systemctl", "enable", "--now", "mnt-backups.mount"),
            ]


def test_stop_powers_off_a_managed_guest_once_jobs_finish(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    def runner(*command: str, **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    plain = loopback_installer(tmp_path / "plain")
    install.State("i", "now", "f", asdict(plain.settings), plain.plan, completed_at="now").save(
        plain.paths.state
    )
    with pytest.raises(install.InstallError, match="powers off a laptop's managed guest"):
        install.stop(plain.paths, runner, io.StringIO())
    subject = guest_installer(tmp_path)
    with pytest.raises(install.InstallError, match="no completed Iki installation"):
        install.stop(subject.paths, runner, io.StringIO())
    install.State("i", "now", "f", asdict(subject.settings), subject.plan, completed_at="now").save(
        subject.paths.state
    )
    out = io.StringIO()
    assert install.stop(subject.paths, runner, out) == 0
    assert calls == [("systemctl", "poweroff", "--no-block")]
    state = install.State.load(subject.paths.state)
    assert state is not None and state.events[-1]["event"] == "stopped"


#: A personal Iki's ID and bundle key, as its move's manifest gives them (ADR 0380).
PERSONAL = "6f1c2b9e-4d0a-4e8b-9a77-2c5d1e3f4a10"
PERSONAL_KEY = "ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4"


def test_iki_reads_the_bundle_keys_it_trusts_from_the_config_map_the_installer_keeps(
    tmp_path: Path,
) -> None:
    values = install.iki_values(settings(tmp_path), RELEASE, file_ca=True)
    docs = helm_template(values, tmp_path)
    web = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-web")
    env = {e["name"]: e for e in web["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["IKI_BUNDLE_TRUSTED_KEYS"]["valueFrom"]["configMapKeyRef"] == {
        "name": install.BUNDLE_TRUST,
        "key": "trusted",
        "optional": True,
    }


def test_trusting_a_bundle_key_keeps_the_others_and_restarts_iki(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = install.Paths(tmp_path / "root")
    paths.state.parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "invite").mkdir(exist_ok=True, mode=0o700)
    install.State(
        "2f9e6c1a-iki", "2026-12-01T09:00:00Z", "f", asdict(settings(tmp_path)), {},
        completed_at="2026-12-01T09:30:00Z",
    ).save(paths.state)  # fmt: skip
    monkeypatch.setattr("os.geteuid", lambda: 0)
    stored = {"trusted": f"staging={PERSONAL_KEY}"}
    ran: list[tuple[str, ...]] = []

    def runner(
        *args: str, stdin: bytes | None = None, **_: Any
    ) -> subprocess.CompletedProcess[bytes]:
        ran.append(args)
        if "get" in args and "configmap" in args:
            return subprocess.CompletedProcess(args, 0, json.dumps({"data": stored}).encode())
        if "apply" in args and stdin:
            (item,) = json.loads(stdin)["items"]
            stored.update(item["data"])
        return subprocess.CompletedProcess(args, 0, b"")

    out = io.StringIO()
    trusting = install.TrustBundleKey(paths, runner, out)
    args = install.parse_args(["trust-bundle-key", f"{PERSONAL}={PERSONAL_KEY}"])
    assert trusting.run_command(args) == 0
    assert stored["trusted"] == f"staging={PERSONAL_KEY},{PERSONAL}={PERSONAL_KEY}"
    assert any("restart" in a and "app.kubernetes.io/instance=iki" in a for a in ran)
    assert out.getvalue().splitlines()[-1].startswith(f"Iki trusts {PERSONAL}'s bundles")
    assert (
        trusting.run_command(install.parse_args(["trust-bundle-key", "--remove", "staging"])) == 0
    )
    assert stored["trusted"] == f"{PERSONAL}={PERSONAL_KEY}"
    with pytest.raises(install.InstallError, match="no key of staging"):
        trusting.run_command(install.parse_args(["trust-bundle-key", "--remove", "staging"]))
    with pytest.raises(SystemExit):
        install.parse_args(["trust-bundle-key", f"{PERSONAL}=rsa:nope"])


@pytest.mark.parametrize("resumed", [False, True])
def test_check_connection_before_installing_the_chart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resumed: bool
) -> None:
    calls: list[tuple[str, ...]] = []

    def run(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        if "get" in args and "secret" in args:
            out = json.dumps(
                install.secret("iki-db-runtime", {"uri": EXTERNAL_URIS["app"].encode()})
            )
        elif "status" in args:
            return subprocess.CompletedProcess(args, 1, b"", b"")
        elif "template" in args:
            return subprocess.run(  # noqa: S603 - fixed args, local chart
                [shutil.which("helm") or "helm", "template", install.CHECK_RELEASE, str(CHART),
                 "--values", args[args.index("--values") + 1], "--show-only", args[-1]],
                check=True, capture_output=True,
            )  # fmt: skip
        elif "create" in args and "name" in args:
            out = "networkpolicy.networking.k8s.io/iki-db-check-egress"
        elif "--dry-run=client" in args:
            out = json.dumps(yaml.safe_load(kwargs["stdin"]))
        elif "label" in args:
            assert b"kind: NetworkPolicy" in kwargs["stdin"]
            assert b"10.20.0.5/32" in kwargs["stdin"]
            assert b"app.kubernetes.io/instance: iki-db-check" in kwargs["stdin"]
            out = "marked"
        elif "exec" in args:
            out = "refused"
        else:
            out = "{}"
        return subprocess.CompletedProcess(args, 0, out.encode(), b"")

    subject = external_installer(tmp_path, run)
    monkeypatch.setattr(subject, "dns_listener", lambda: "10.42.0.2")
    subject._state = install.State("id", "now", "f", {}, {})
    if resumed:
        subject.state.event("resumed")
    monkeypatch.setattr(install, "sha256_file", lambda _: RELEASE["chart_sha256"])
    monkeypatch.setattr(subject, "key_versions", dict)
    monkeypatch.setattr(subject, "trusted_ca", lambda: None)
    with pytest.raises(install.InstallError, match="connection was refused") as caught:
        subject.install_iki()
    assert ("Nothing was installed" in str(caught.value)) is not resumed
    assert str(caught.value).endswith("Fix this and run the install again.")
    assert all("install" not in command for command in calls)
    assert "pod" in calls[-2] and "networkpolicy" in calls[-1]


@pytest.mark.parametrize("wrong", ["password", "ca", "network", "other", "after_helm"])
@pytest.mark.usefixtures("ubuntu")
def test_external_database_retry_before_the_first_helm_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: str
) -> None:
    secrets: dict[str, dict[str, Any]] = {}

    def run(*args: str, stdin: bytes | None = None, **kw: Any) -> Any:
        if "apply" in args:
            obj = json.loads(stdin or b"")
            secrets[obj["metadata"]["name"]] = obj
            return subprocess.CompletedProcess(args, 0, b"", b"")
        if "get" in args:
            if args[-3] not in secrets:
                return subprocess.CompletedProcess(args, 1, b"", b"NotFound")
            return subprocess.CompletedProcess(args, 0, json.dumps(secrets[args[-3]]).encode(), b"")
        if "install" in args:
            raise install.InstallError("Helm attempt failed")
        pytest.fail(f"unexpected command {args}")

    monkeypatch.setattr(install.Installer, "install_database_operator", lambda _: {})
    monkeypatch.setattr(
        install.Installer,
        "steps",
        lambda self: [
            install.Step("database", "Database", self.external_database),
            install.Step("iki", "Iki", self.install_iki),
        ],
    )
    monkeypatch.setattr(install, "sha256_file", lambda _: RELEASE["chart_sha256"])
    monkeypatch.setattr(install.Installer, "release_status", lambda _: None)
    monkeypatch.setattr(install.Installer, "key_versions", lambda _: {})
    monkeypatch.setattr(install.Installer, "trusted_ca", lambda _: None)
    attempts = []

    def probe(
        subject: install.Installer, chart: Path, path: Path, app: install.DatabaseURI, **kw: Any
    ) -> None:
        network = json.loads(path.read_text())["networkPolicy"]["egress"]["database"]["to"]
        attempts.append((app.uri, secrets["iki-db-ca"]["data"]["ca.crt"], network))
        if wrong != "after_helm":
            raise install.InstallError("probe ran")

    monkeypatch.setattr(install.Installer, "check_database", probe)
    first = external_installer(
        tmp_path,
        run,
        app=EXTERNAL_URIS["app"].replace("s3cret", "wrong")
        if wrong in {"password", "after_helm"}
        else EXTERNAL_URIS["app"],
    )
    if wrong == "network":
        object.__setattr__(first.settings, "database_networks", ("192.0.2.1/32",))
    if wrong == "ca":
        first.args.database_ca_file.write_text("wrong CA")
    with pytest.raises(
        install.InstallError, match="Helm attempt failed" if wrong == "after_helm" else "probe ran"
    ):
        first.install()
    second = external_installer(tmp_path, run)
    if wrong == "other":
        object.__setattr__(second.settings, "hostname", "other.example.org")
    if wrong in {"after_helm", "other"}:
        with pytest.raises(install.InstallError, match="other settings"):
            second.install()
        assert len(attempts) == 1
        return
    with pytest.raises(install.InstallError, match="probe ran"):
        second.install()
    assert len(attempts) == 2 and attempts[0] != attempts[1]
    assert attempts[1] == (
        EXTERNAL_URIS["app"],
        base64.b64encode(second.args.database_ca_file.read_bytes()).decode(),
        [{"ipBlock": {"cidr": "10.20.0.5/32"}}],
    )
    state = install.State.load(second.paths.state)
    assert state is not None
    [event] = [e for e in state.events if e["event"] == "database_settings_replaced"]
    assert set(event) == {"at", "event"}
    assert "s3cret" not in second.paths.state.read_text()


# --- Email --------------------------------------------------------------------------------------

MAIL_TO = "priya@lab.example.org"


def email_options(tmp_path: Path, url: str, *extra: str) -> list[str]:
    path = private(tmp_path / "mail.url", url)
    return ["--email-url-file", str(path), "--email-test-to", MAIL_TO, *extra]


def test_email_through_the_institutes_mail_server_is_set_at_install(tmp_path: Path) -> None:
    ca = tmp_path / "mail-ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n")
    options = email_options(
        tmp_path, "smtp+tls://iki-mailer:do-not-show@smtp.lab.example.org:587",
        "--email-from", "Iki <iki@lab.example.org>", "--email-ca-file", str(ca),
        "--email-network", "192.0.2.96/29",
    )  # fmt: skip
    chosen = settings(tmp_path, *options)
    assert chosen.email_server == "smtp+tls://smtp.lab.example.org:587"
    assert "do-not-show" not in json.dumps(chosen.record())
    assert install.Settings.from_args(chosen.arguments()) == chosen
    assert install.Settings(**chosen.record()) == chosen
    # Installations without email keep the fingerprints they had.
    assert "email_server" not in settings(tmp_path).record()
    values = install.iki_values(chosen, RELEASE, file_ca=False, email_ca=True)
    assert values["email"] == {
        "existingSecret": install.EMAIL_SECRET, "urlKey": "url",
        "from": "Iki <iki@lab.example.org>", "allowPlaintext": False,
        "caSecret": {"name": install.EMAIL_CA, "key": "ca.crt"},
    }  # fmt: skip
    assert values["networkPolicy"]["egress"]["email"] == {
        "ports": [587], "to": [{"ipBlock": {"cidr": "192.0.2.96/29"}}]
    }  # fmt: skip
    docs = helm_template(values, tmp_path)
    (web,) = [d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-web"]
    env = {e["name"]: e for e in web["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["IKI_EMAIL_URL"]["valueFrom"]["secretKeyRef"]["name"] == install.EMAIL_SECRET
    assert env["IKI_EMAIL_CA_FILE"]["value"] == "/etc/iki/email-ca/ca.crt"
    assert "IKI_EMAIL_ALLOW_PLAINTEXT" not in env or env["IKI_EMAIL_ALLOW_PLAINTEXT"]["value"] in (
        "", "false"
    )  # fmt: skip
    policies = [
        d for d in docs if d["kind"] == "NetworkPolicy" and "email" in d["metadata"]["name"]
    ]
    assert [rule["ports"] for p in policies for rule in p["spec"]["egress"]] == [
        [{"port": 587, "protocol": "TCP"}]
    ]


def test_a_relay_inside_the_network_takes_mail_without_a_login(tmp_path: Path) -> None:
    chosen = settings(
        tmp_path,
        *email_options(tmp_path, "smtp://relay.lab.example.org", "--email-from",
                       "iki@lab.example.org", "--email-allow-plaintext",
                       "--email-network", "192.0.2.80/29"),
    )  # fmt: skip
    values = install.iki_values(chosen, RELEASE, file_ca=False, email_ca=True)
    assert values["email"]["allowPlaintext"] is True and "caSecret" not in values["email"]
    assert values["networkPolicy"]["egress"]["email"]["ports"] == [25]
    assert chosen.email_server == "smtp://relay.lab.example.org:25"
    helm_template(values, tmp_path)


@pytest.mark.parametrize(
    ("url", "extra", "message"),
    [
        ("smtp+tls://smtp.lab.example.org", [], "--email-from"),
        ("smtp://relay.lab.example.org", ["--email-from", "iki@lab.example.org",
                                          "--email-allow-plaintext"], "--email-network"),
        ("smtp://u:do-not-show@relay.lab.example.org", ["--email-from", "iki@lab.example.org",
         "--email-allow-plaintext", "--email-network", "192.0.2.80/29"], "unencrypted"),
        ("smtp+tls://smtp.lab.example.org", ["--email-from", "not an address"], "one address"),
    ],
)  # fmt: skip
def test_email_settings_that_dont_hold_are_refused_at_install(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], url: str, extra: list[str], message: str
) -> None:
    with pytest.raises(SystemExit):
        parse(tmp_path, *email_options(tmp_path, url, *extra))
    err = capsys.readouterr().err
    assert message in err and "do-not-show" not in err


@pytest.mark.parametrize("problem", ["", "The mail server refused Iki's login."])
def test_the_install_sends_a_test_message_before_iki_uses_the_mail_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    applied: list[dict[str, Any]] = []
    checked: list[dict[str, Any]] = []
    order: list[str] = []

    def runner(*command: str, stdin: bytes | None = None, **_: Any) -> Any:
        if "apply" in command:
            applied.append(json.loads(stdin or b""))
        elif "get" in command:
            return subprocess.CompletedProcess(command, 1, b"", b"")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    ca = tmp_path / "mail-ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n")
    subject = installer(
        tmp_path,
        *email_options(tmp_path, "smtp+tls://iki-mailer:do-not-show@smtp.lab.example.org",
                       "--email-from", "iki@lab.example.org", "--email-ca-file", str(ca)),
        runner=runner,
    )  # fmt: skip
    keys = [step.key for step in subject.steps()]
    assert keys.index("email") == keys.index("iki") - 1
    subject._state = install.State("id", "now", "f", {}, {})
    monkeypatch.setattr(subject, "key_versions", dict)
    monkeypatch.setattr(subject, "trusted_ca", lambda: None)

    def check_email(chart: Path, path: Path, chosen: install.Settings, to: str) -> str:
        order.append("check")
        checked.append(json.loads(path.read_text()))
        assert to == MAIL_TO
        return problem

    monkeypatch.setattr(subject, "check_email", check_email)
    if problem:
        with pytest.raises(install.InstallError, match="Fix this and run the install again"):
            subject.email()
    else:
        detail = subject.email()
        assert detail["server"] == "smtp+tls://smtp.lab.example.org:587"
        assert detail["ca_sha256"] == install.sha256_bytes(ca.read_bytes())
        assert "do-not-show" not in json.dumps(detail)
    assert [s["metadata"]["name"] for s in applied] == [install.EMAIL_SECRET, install.EMAIL_CA]
    assert checked[0]["email"]["existingSecret"] == install.EMAIL_SECRET
    assert order == ["check"]
    # The check's values were only for the check.
    assert not (subject.paths.state_dir / "email-check-values.json").exists()


def test_every_pod_built_from_ikis_has_the_mail_servers_settings_whole(tmp_path: Path) -> None:
    """With email on, through a CA of its own, after a change renamed its Secrets: each pod
    the installer builds from Iki's has both the CA's path and its mount, or neither."""
    import dataclasses

    chosen = dataclasses.replace(
        settings(tmp_path),
        email_server="smtp+tls://smtp.institute.example.org:587",
        email_from="Iki <iki@lab.example.org>",
        email_networks=("192.0.2.96/29",),
    )
    renamed = {install.EMAIL_SECRET: "iki-email-20261221t080000z-0a1b2c"}
    values = install.iki_values(
        chosen, RELEASE, file_ca=True,
        secret_name=lambda name: renamed.get(name, name), email_ca=True,
    )  # fmt: skip
    docs = {f"{d['kind']}/{d['metadata']['name']}": d for d in helm_template(values, tmp_path)}
    web = docs["Deployment/iki-web"]["spec"]["template"]
    migrate = docs["Job/iki-migrate"]["spec"]["template"]["spec"]
    metadata = {"name": "iki-ops", "namespace": "iki", "labels": {}}
    built = {
        "settings check": install.settings_check_pod(web)["spec"],
        "database check": install.database_check_pod(web)["spec"],
        "ops pod": install.idle_pod(web["spec"], metadata)["spec"],
        "upgrade preflight": migrate,
    }
    for name, spec in built.items():
        [container] = [c for c in spec["containers"] if c["name"] in {"web", "migrate"}]
        env = {e["name"]: e for e in container["env"]}
        mounts = {m["name"]: m["mountPath"] for m in container.get("volumeMounts", [])}
        volumes = {v["name"]: v for v in spec["volumes"]}
        assert set(mounts) <= set(volumes), name
        if "IKI_EMAIL_CA_FILE" in env:
            assert mounts["email-ca"] == "/etc/iki/email-ca", name
            assert env["IKI_EMAIL_CA_FILE"]["value"].startswith("/etc/iki/email-ca/"), name
            assert volumes["email-ca"]["secret"]["secretName"] == install.EMAIL_CA, name
        else:
            assert "email-ca" not in mounts, name
        if "IKI_EMAIL_URL" in env:
            url = env["IKI_EMAIL_URL"]["valueFrom"]["secretKeyRef"]
            assert url == {"name": renamed[install.EMAIL_SECRET], "key": "url"}, name
    # The checks and ops pods send as Iki does; the database check sends nothing.
    assert "IKI_EMAIL_CA_FILE" in json.dumps(built["settings check"])
    assert "IKI_EMAIL_CA_FILE" in json.dumps(built["ops pod"])
    assert "email" not in json.dumps(built["database check"]).lower()


def test_the_database_check_pod_mounts_only_the_databases_ca() -> None:
    # The install and an upgrade check the database before anything else of the release's
    # exists, so its pod mounts nothing else of the web pod's.
    mounts = [{"name": n, "mountPath": f"/{n}"} for n in ("db-ca", "files-ca", "email-ca")]
    template = {
        "metadata": {"labels": {"app.kubernetes.io/component": "web"}},
        "spec": {
            "securityContext": {},
            "volumes": [{"name": m["name"], "emptyDir": {}} for m in mounts],
            "containers": [
                {"name": "web", "image": "iki", "imagePullPolicy": "IfNotPresent",
                 "securityContext": {}, "env": [], "volumeMounts": mounts},
            ],
        },
    }  # fmt: skip
    pod = install.database_check_pod(template)
    assert [v["name"] for v in pod["spec"]["volumes"]] == ["db-ca"]
    assert [m["name"] for m in pod["spec"]["containers"][0]["volumeMounts"]] == ["db-ca"]


def test_a_check_that_doesnt_ask_the_database_says_it_checked_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = installer(tmp_path)

    def stuck() -> None:
        raise install.InstallError("the cluster is busy")

    monkeypatch.setattr(subject, "remove_database_check", stuck)
    problem = subject.probe(tmp_path / "chart.tgz", tmp_path / "values.json", {})
    assert problem == " ".join(
        (install.SETTINGS_CHECK_MESSAGES["start"], install.SETTINGS_CHECK_MESSAGES["also"])
    )
    assert "database" not in problem


# --- The backend worker (ADR 0402) ------------------------------------------------------------


def worker_of(docs: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, str | None]]:
    worker = next(
        d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-worker"
    )
    container = worker["spec"]["template"]["spec"]["containers"][0]
    return worker, {e["name"]: e.get("value") for e in container["env"]}


def test_the_worker_reaches_iki_at_its_name_through_traefik(tmp_path: Path) -> None:
    chosen = settings(tmp_path)
    # Until the installer has made its token, there is no worker.
    docs = helm_template(install.iki_values(chosen, RELEASE, file_ca=True), tmp_path)
    assert not [d for d in docs if d["metadata"]["name"] == "iki-worker"]
    values = install.iki_values(chosen, RELEASE, file_ca=True, worker=True)
    docs = helm_template(values, tmp_path)
    worker, env = worker_of(docs)
    assert worker["spec"]["replicas"] == 1
    container = worker["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == WORKER_IMAGE
    assert container["resources"] == {
        "requests": {"cpu": "1", "memory": "2Gi"},
        "limits": {"memory": "2Gi"},
    }
    assert env["IKI_URL"] == "https://iki.lab.example.org"
    assert env["IKI_WORKER_CPU"] == "1" and env["IKI_WORKER_SCRATCH_DISK"] == "10Gi"
    assert "IKI_ALLOW_HTTP" not in env and "SSL_CERT_FILE" not in env
    token = next(e for e in container["env"] if e["name"] == "IKI_REGISTRATION_TOKEN")
    assert token["valueFrom"]["secretKeyRef"] == {"name": install.WORKER_TOKEN, "key": "token"}
    policies = {d["metadata"]["name"]: d for d in docs if d["kind"] == "NetworkPolicy"}
    rules = policies["iki-worker-egress"]["spec"]["egress"]
    # DNS, then Iki through Traefik on the port its pods take HTTPS on.
    assert rules[1] == {
        "to": [install.TRAEFIK],
        "ports": [{"protocol": "TCP", "port": install.TRAEFIK_WEBSECURE}],
    }
    assert len(rules) == 2
    # Its name leads to Traefik inside the cluster, as the bundled store's does.
    data = install.coredns_override(chosen)["data"]
    assert data["iki-web.override"] == (
        "rewrite name exact iki.lab.example.org traefik.kube-system.svc.cluster.local answer auto\n"
    )
    # A CA of the institution's is the worker's alone to trust.
    values = install.iki_values(chosen, RELEASE, file_ca=True, worker=True, worker_ca=True)
    _, env = worker_of(helm_template(values, tmp_path))
    assert values["backendWorkers"]["caSecret"] == {"name": install.WORKER_CA, "key": "ca.crt"}
    assert env["SSL_CERT_FILE"] == "/etc/iki/server-ca/ca.crt"


def test_on_this_machine_alone_the_worker_reaches_iki_inside_the_cluster(tmp_path: Path) -> None:
    chosen = loopback(tmp_path)
    values = install.iki_values(chosen, RELEASE, file_ca=False, worker=True, worker_ca=True)
    assert "caSecret" not in values["backendWorkers"]
    assert values["allowedHosts"] == ["localhost", "iki-web.iki.svc"]
    docs = helm_template(values, tmp_path)
    _, env = worker_of(docs)
    assert env["IKI_URL"] == "http://iki-web.iki.svc:8000" and env["IKI_ALLOW_HTTP"] == "1"
    web = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-web")
    web_env = {
        e["name"]: e.get("value") for e in web["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    # Signed URLs for the worker name the store inside the cluster; browsers', localhost.
    assert web_env["IKI_FILES_WORKER_ENDPOINT_URL"] == "http://iki-objects.iki.svc:8333"
    assert web_env["IKI_FILES_PUBLIC_ENDPOINT_URL"] == "http://localhost:8461"
    policies = {d["metadata"]["name"]: d for d in docs if d["kind"] == "NetworkPolicy"}
    assert install.WORKER_PODS in policies["iki-web-ingress"]["spec"]["ingress"][0]["from"]
    web_pods = {"app.kubernetes.io/name": "iki", "app.kubernetes.io/component": "web"}
    server = policies["iki-worker-egress"]["spec"]["egress"][1]
    assert {"podSelector": {"matchLabels": web_pods}} in server["to"]
    assert server["ports"] == [{"protocol": "TCP", "port": 8000}]


def test_the_worker_trusts_the_cas_of_what_it_reaches(tmp_path: Path) -> None:
    web, store, public = b"WEB CA\n", b"STORE CA", b"PUBLIC CAS\n"
    roots = lambda: public  # noqa: E731
    acme = settings(tmp_path)
    provided = dataclasses.replace(acme, tls="provided")
    external = dataclasses.replace(acme, object_store="external", object_hostname=None)
    # Public certificates: the image's CAs.
    assert install.worker_ca(acme, web, None, roots) is None
    assert install.worker_ca(external, None, None, roots) is None
    # Iki's certificate from the institution's CA, which signs the bundled store's too.
    assert install.worker_ca(provided, web, None, roots) == web
    # An external store with a CA of its own, beside Iki's public certificate or its own CA.
    assert install.worker_ca(external, web, store, roots) == b"STORE CA\n" + public
    both = dataclasses.replace(external, tls="provided")
    assert install.worker_ca(both, web, store, roots) == web + b"STORE CA\n"
    assert install.worker_ca(both, web, None, roots) == web + public
    assert install.worker_ca(both, web, web, roots) == web
    # Nothing travels over a network on this machine alone.
    assert install.worker_ca(loopback(tmp_path), web, store, roots) is None


class Cluster:
    """The cluster the worker step runs against: Secrets, iki-server and Helm."""

    def __init__(self, secrets: dict[str, dict[str, Any]] | None = None) -> None:
        self.secrets = dict(secrets or {})
        self.commands: list[tuple[str, ...]] = []
        self.helm: list[dict[str, Any]] = []

    def __call__(self, *args: str, stdin: bytes | None = None, **kw: Any) -> Any:
        self.commands.append(args)
        if "apply" in args:
            made = json.loads(stdin or b"")
            self.secrets[made["metadata"]["name"]] = made
            return subprocess.CompletedProcess(args, 0, b"", b"")
        if "get" in args and "secret" in args:
            found = self.secrets.get(args[args.index("secret") + 3])
            code = 0 if found else 1
            return subprocess.CompletedProcess(args, code, json.dumps(found).encode(), b"")
        if "create_registration_token" in args:
            return subprocess.CompletedProcess(args, 0, b"iki_wreg_drill", b"")
        if "shell" in args:
            return subprocess.CompletedProcess(args, 0, b"True\n", b"")
        if "upgrade" in args:
            values = Path(args[args.index("--values") + 1]).read_text()
            self.helm.append(json.loads(values))
            return subprocess.CompletedProcess(args, 0, b"", b"")
        pytest.fail(f"unexpected command {args}")


def test_the_install_makes_the_workers_approved_token_then_starts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install.Installer, "key_versions", lambda _: {})
    monkeypatch.setattr(install.Installer, "trusted_ca", lambda _: None)
    cluster = Cluster()
    subject = installer(tmp_path, runner=cluster)
    subject._state = install.State("i", "t", "f", {}, {})
    detail = subject.start_worker()
    token = cluster.secrets[install.WORKER_TOKEN]
    assert base64.b64decode(token["data"]["token"]) == b"iki_wreg_drill"
    [made] = [c for c in cluster.commands if "create_registration_token" in c]
    at = made.index("iki-server")
    assert made[at:] == (
        "iki-server", "create_registration_token", "--operator", install.operator(), "--tier",
        "backend", "--auto-approve", "--label", install.WORKER_LABEL,
    )  # fmt: skip
    # Then Iki's release gains the worker, with nothing to migrate.
    [upgrade] = [c for c in cluster.commands if "upgrade" in c]
    assert "--no-hooks" in upgrade and "--wait" in upgrade
    [values] = cluster.helm
    assert values["backendWorkers"]["registrationToken"]["existingSecret"] == install.WORKER_TOKEN
    assert "caSecret" not in values["backendWorkers"]
    assert detail["image"] == WORKER_IMAGE and detail["ca_sha256"] is None
    # A resumed step keeps the token it made.
    cluster.commands.clear()
    subject.start_worker()
    assert not [c for c in cluster.commands if "create_registration_token" in c]


def test_the_worker_gets_the_ca_iki_was_installed_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install.Installer, "key_versions", lambda _: {})
    monkeypatch.setattr(install.Installer, "trusted_ca", lambda _: None)
    cluster = Cluster()
    subject = installer(tmp_path, runner=cluster)
    subject.settings = dataclasses.replace(subject.settings, tls="provided")
    subject._state = install.State("i", "t", "f", {}, {})
    install.write_private(subject.paths.iki_etc / "ca.pem", b"LAB CA\n")
    subject.start_worker()
    assert base64.b64decode(cluster.secrets[install.WORKER_CA]["data"]["ca.crt"]) == b"LAB CA\n"
    [values] = cluster.helm
    assert values["backendWorkers"]["caSecret"]["name"] == install.WORKER_CA


def test_the_preflight_keeps_memory_for_the_worker() -> None:
    # The worker's pod may use what its one job may (ADR 0402), beside everything else.
    assert preflight.BACKEND_WORKER_MEMORY == 2 * preflight.GIB
    assert preflight.MIN_MEMORY_TOTAL == preflight.HEADROOM + preflight.DATABASE_FLOOR
    assert preflight.HEADROOM == 8.5 * preflight.GIB
