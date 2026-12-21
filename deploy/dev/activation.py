"""Exercise the two zero-replica paths on a disposable dev-ci kind cluster."""

# ruff: noqa: S101 - end-to-end assertions

import base64
import json
import re
import secrets
import socket
import subprocess
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

import requests
import yaml
from deploy.dev import sso
from deploy.dev.virtual_passkey import VirtualPasskey

DEV = Path(__file__).resolve().parent
INTERCEPTOR = "keda-add-ons-http-interceptor-proxy"
PROXY_PORT = 18200
KEYCLOAK_PORT = 18280
TRIGGER = "fixtures/worker_execution.idle_probe"
CHARTS = {
    "keda-2.21.1": "76b45621e48e18c9872cdc0c46295e4cbac1236fd379d06bca38ef91d8fb883e",
    "keda-add-ons-http-0.16.0": "363f7250851f948661f7301c7e3bcb33c2cf19f4e26e2247f71ae61d339abe82",
}


def run(*args: str, stdin: str | None = None, timeout: int = 300) -> str:
    result = subprocess.run(  # noqa: S603 - structured arguments, restricted to the dev cluster
        args, input=stdin, capture_output=True, text=True, timeout=timeout, check=False
    )
    if result.returncode:
        raise RuntimeError(f"{' '.join(args[:4])}: {result.stderr or result.stdout}")
    return result.stdout


def kc(namespace: str, *args: str, stdin: str | None = None) -> str:
    return run("kubectl", "--context", sso.CONTEXT, "-n", namespace, *args, stdin=stdin)


def get(namespace: str, *args: str) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(kc(namespace, "get", *args, "-o", "json")))


def apply(namespace: str, *objects: dict[str, Any]) -> None:
    kc(namespace, "apply", "-f", "-", stdin=yaml.safe_dump_all(objects))


def helm(namespace: str, *args: str, stdin: str | None = None, timeout: int = 300) -> None:
    run("helm", "--kube-context", sso.CONTEXT, "-n", namespace, *args, stdin=stdin, timeout=timeout)


def install_keda() -> None:
    with TemporaryDirectory(prefix="iki-activation-") as directory:
        for archive, digest in CHARTS.items():
            name, _ = archive.rsplit("-", 1)
            response = requests.get(f"https://kedacore.github.io/charts/{archive}.tgz", timeout=30)
            response.raise_for_status()
            if sha256(response.content).hexdigest() != digest:
                raise ValueError(f"KEDA chart digest mismatch for {archive}")
            package = Path(directory) / f"{archive}.tgz"
            package.write_bytes(response.content)
            helm(
                "keda",
                "upgrade",
                "--install",
                name,
                str(package),
                "--create-namespace",
                "--wait",
                "--timeout",
                "4m",
            )


def wait_for(label: str, predicate: Callable[[], bool], timeout: int = 150) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(1)
    raise AssertionError(f"timed out waiting for {label}")


@contextmanager
def forward(namespace: str, service: str, local: int, port: int) -> Iterator[None]:
    with subprocess.Popen(  # noqa: S603 - fixed dev service and forwarded ports
        [  # noqa: S607 - kubectl is installed on the dev runner
            "kubectl",
            "--context",
            sso.CONTEXT,
            "-n",
            namespace,
            "port-forward",
            f"svc/{service}",
            f"{local}:{port}",
        ],
        stdout=subprocess.DEVNULL,
    ) as process:

        def listening() -> bool:
            if process.poll() is not None:
                raise RuntimeError(f"port-forward for {service} exited")
            try:
                with socket.create_connection(("127.0.0.1", local), timeout=1):
                    return True
            except OSError:
                return False

        try:
            wait_for(f"{service} port-forward", listening, timeout=30)
            yield
        finally:
            process.terminate()


def secret(namespace: str, name: str, values: dict[str, str], *, kind: str = "Opaque") -> None:
    kc(
        namespace,
        "create",
        "-f",
        "-",
        stdin=json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": name},
                "type": kind,
                "stringData": values,
            }
        ),
    )


def initialize_database(namespace: str) -> None:
    password = secrets.token_urlsafe(30)
    secret(
        namespace,
        "iki-db-runtime-role",
        {"username": "iki_app", "password": password},
        kind="kubernetes.io/basic-auth",
    )
    secret(
        namespace,
        "iki-db-runtime",
        {"uri": f"postgresql://iki_app:{password}@iki-db-rw.{namespace}:5432/iki"},
    )
    secret(namespace, "iki-secret-key", {"secret-key": secrets.token_urlsafe(50)})
    secret(
        namespace,
        "iki-encryption-keys",
        {"keys": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()},
    )
    db = yaml.safe_load((DEV / "manifests/postgres.yaml").read_text())
    db["metadata"]["namespace"] = namespace
    apply(namespace, db)


def image(reference: str) -> dict[str, str]:
    repository, tag = reference.rsplit(":", 1)
    return {"repository": repository, "tag": tag, "pullPolicy": "IfNotPresent"}


def peer(namespace: str, labels: dict[str, str]) -> dict[str, Any]:
    return {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}},
        "podSelector": {"matchLabels": labels},
    }


def public_url(namespace: str) -> str:
    return f"http://{namespace}.localhost:{PROXY_PORT}"


def deploy(namespace: str, server: str, worker: str, inventory: list[dict[str, Any]]) -> None:
    proxy = peer(
        "keda",
        {
            "app.kubernetes.io/instance": "keda-add-ons-http",
            "app.kubernetes.io/component": "interceptor",
        },
    )
    worker_host = f"activate.{namespace}.svc"
    values = {
        "image": image(server),
        "environment": "dev",
        "publicUrl": public_url(namespace),
        "allowedHosts": [f"{namespace}.localhost", worker_host],
        "https": False,
        "plugins": {"allowLocal": True},
        "secretKey": {"existingSecret": "iki-secret-key"},
        "encryptionKeys": {"existingSecret": "iki-encryption-keys"},
        "database": {
            "existingSecret": "iki-db-runtime",
            "uriKey": "uri",
            "sslmode": "verify-full",
            "migrator": {"existingSecret": "iki-db-app", "uriKey": "uri"},
            "caSecret": {"name": "iki-db-ca", "key": "ca.crt"},
        },
        "backupHealth": {"provider": "disabled"},
        # The test runs management commands in the task pod while its runner is active.
        "tasks": {"resources": {"limits": {"memory": "1Gi"}}},
        "web": {"activation": {"enabled": True}, "podDisruptionBudget": {"enabled": False}},
        "backendWorkers": {
            "enabled": True,
            "image": image(worker),
            "registrationToken": {"existingSecret": "iki-worker-registration"},
            "allowHttp": True,
            "serverUrl": f"http://{worker_host}:8080",
            "scratch": {"sizeLimit": "2Gi"},
            "activation": {
                "enabled": True,
                "plugins": inventory,
                "from": [peer("keda", {"app": "keda-operator"})],
            },
        },
        "networkPolicy": {
            "ingressFrom": [proxy],
            "egress": {
                "server": {"to": [proxy], "ports": [8080]},
                "database": {
                    "to": [{"podSelector": {"matchLabels": {"cnpg.io/cluster": "iki-db"}}}]
                },
                "identityProvider": {
                    "to": [peer("iki", {"app.kubernetes.io/name": "keycloak"})],
                    "ports": [8080],
                },
            },
        },
    }
    kc(namespace, "wait", "--for=condition=Ready", "cluster/iki-db", "--timeout=180s")
    helm(
        namespace,
        "install",
        "iki",
        str(DEV.parent / "helm/iki"),
        "-f",
        "-",
        "--wait",
        "--timeout",
        "10m",
        stdin=yaml.safe_dump(values),
        # Each empty database installs all of the fixture image's plugins.
        timeout=660,
    )
    token = command(
        namespace,
        "create_registration_token",
        "--operator",
        "iki-dev",
        "--tier",
        "backend",
        "--label",
        "Activation",
        "--auto-approve",
    )
    secret(namespace, "iki-worker-registration", {"token": token.strip()})
    apply(
        namespace,
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "activate"},
            "spec": {
                "type": "ExternalName",
                "externalName": f"{INTERCEPTOR}.keda.svc.cluster.local",
                "ports": [{"port": 8080}],
            },
        },
        {
            "apiVersion": "http.keda.sh/v1beta1",
            "kind": "InterceptorRoute",
            "metadata": {"name": "iki-web"},
            "spec": {
                "target": {"service": "iki-web", "port": 8000},
                "rules": [{"hosts": [f"{namespace}.localhost", worker_host]}],
                "scalingMetric": {"concurrency": {"targetValue": 25}},
                "timeouts": {"readiness": "45s"},
                "coldStart": {"maxPendingRequests": 10},
            },
        },
        scaled(
            "iki-web",
            "external-push",
            {
                "scalerAddress": "keda-add-ons-http-external-scaler.keda:9090",
                "interceptorRoute": "iki-web",
            },
            cooldown=15,
        ),
        scaled(
            "iki-worker",
            "metrics-api",
            {
                "url": f"http://iki-worker-demand.{namespace}.svc:8001/worker-demand/v1/backend",
                "targetValue": "1",
                "valueLocation": "queued",
            },
            cooldown=5,
        ),
    )
    kc(namespace, "wait", "--for=condition=Ready", "interceptorroute/iki-web", "--timeout=60s")
    kc(namespace, "wait", "--for=condition=Ready", "scaledobject", "--all", "--timeout=60s")


def scaled(name: str, trigger: str, metadata: dict[str, str], *, cooldown: int) -> dict[str, Any]:
    return {
        "apiVersion": "keda.sh/v1alpha1",
        "kind": "ScaledObject",
        "metadata": {"name": name},
        "spec": {
            "scaleTargetRef": {"name": name},
            "minReplicaCount": 0,
            "maxReplicaCount": 1,
            "pollingInterval": 1,
            "cooldownPeriod": cooldown,
            "triggers": [{"type": trigger, "metadata": metadata}],
        },
    }


def command(namespace: str, *args: str) -> str:
    return kc(namespace, "exec", "deploy/iki-tasks", "-c", "tasks", "--", "iki-server", *args)


def shell(namespace: str, code: str) -> str:
    return command(namespace, "shell", "-c", code).strip().splitlines()[-1]


def replicas(namespace: str, component: str) -> int:
    return int(get(namespace, f"deploy/iki-{component}")["spec"]["replicas"])


def stopped(namespace: str, component: str) -> bool:
    return (
        replicas(namespace, component) == 0
        and not get(
            namespace,
            "pods",
            "-l",
            f"app.kubernetes.io/instance=iki,app.kubernetes.io/component={component}",
        )["items"]
    )


def idle(namespace: str) -> bool:
    return stopped(namespace, "web") and stopped(namespace, "worker")


@contextmanager
def using(namespace: str) -> Iterator[None]:
    def idp_secret(name: str, key: str) -> str:
        return base64.b64decode(get("iki", "secret", name)["data"][key]).decode()

    with (
        patch.object(sso, "IKI", public_url(namespace)),
        patch.object(sso, "NAMESPACE", namespace),
        patch.object(sso, "secret", idp_secret),
    ):
        yield


def check_web(namespace: str, other: str, admin: str, *, read_only: bool) -> None:
    wait_for(f"{other} idle web", lambda: stopped(other, "web"))
    assert stopped(namespace, "web")
    with using(namespace):
        started = time.monotonic()
        ready = requests.get(f"{sso.IKI}/healthz/ready", timeout=60)
        assert ready.ok and ready.headers["X-KEDA-HTTP-Cold-Start"] == "true"
        assert replicas(other, "web") == 0
        sso.ok(f"{namespace} woke alone in {time.monotonic() - started:.2f}s")
        session = sso.set_up(admin)
        wait_for(f"{namespace} web idle with an open session", lambda: stopped(namespace, "web"))
        read = sso.api_call(session, "GET", "/projects")
        assert read.status_code == 200 and read.headers["X-KEDA-HTTP-Cold-Start"] == "true"
        sso.ok(f"{namespace} signed in through activation and kept its session after idle")
        timed_write(namespace, session, read_only=read_only)


def check_passkey(namespace: str) -> None:
    origin = public_url(namespace)
    config = {
        "profile": "personal",
        "organization_name": "Idle notebook",
        "time_zone": "UTC",
        "admin_name": "Notebook owner",
        "admin_email": "owner@iki.test",
    }
    invitation = kc(
        namespace,
        "exec",
        "-i",
        "deploy/iki-tasks",
        "-c",
        "tasks",
        "--",
        "sh",
        "-eu",
        "-c",
        """
d=$(mktemp -d)
trap 'if [ -f "$d/code" ]; then unlink "$d/code"; fi; rmdir "$d"' EXIT
iki-server operator_bootstrap --operator iki-dev --config - --invitation-out "$d/code" >&2
cat "$d/code"
""",
        stdin=json.dumps(config),
    ).strip()
    assert len(invitation) == 43
    key = VirtualPasskey(origin)
    wait_for("personal web at zero before enrollment", lambda: stopped(namespace, "web"))
    with requests.Session() as session:
        page = session.get(f"{origin}/login/", timeout=60)
        assert page.ok and page.headers["X-KEDA-HTTP-Cold-Start"] == "true"
        assert "Set up your passkey" in page.text
        headers = {"Origin": origin, "X-CSRFToken": sso.csrf_token(page)}

        def post(step: str, body: dict[str, Any]) -> requests.Response:
            response = session.post(
                f"{origin}/accounts/passkey/{step}/", json=body, headers=headers, timeout=60
            )
            assert response.ok, (step, response.status_code)
            return response

        registration = post("register", {"code": invitation}).json()
        assert registration["publicKey"]["rp"]["id"] == f"{namespace}.localhost"
        credential = key.register(registration["publicKey"])
        wait_for("personal web at zero with a pending challenge", lambda: stopped(namespace, "web"))
        confirmed = post(
            "confirm", {"ceremony": registration["ceremony"], "credential": credential}
        )
        assert confirmed.headers["X-KEDA-HTTP-Cold-Start"] == "true"
        options = confirmed.json()
        post(
            "enroll",
            {
                "ceremony": options["ceremony"],
                "credential": key.assert_key(options["publicKey"]),
            },
        )
        with using(namespace):
            assert sso.api_call(session, "GET", "/projects").status_code == 200
    sso.ok("personal enrollment survived two cold starts and signed in the first administrator")


def timed_write(namespace: str, session: requests.Session, *, read_only: bool) -> None:
    if read_only:
        command(namespace, "read_only_mode", "enable", "--operator", "CI", "--reason", "Idle reads")
        wait_for(f"{namespace} read-only web idle", lambda: stopped(namespace, "web"))
        response = sso.api_call(session, "POST", "/teams", {"name": "Forbidden after wake"})
        assert response.status_code == 409 and response.json()["code"] == "deployment_read_only"
        sso.ok(f"{namespace} retained read-only admission after waking")
        return

    page = session.get(f"{sso.IKI}/projects/", timeout=60)
    csrf = re.search(r'<meta name="csrf-token" content="([^"]+)"', page.text)
    assert csrf is not None
    headers = {"Origin": sso.IKI, "X-CSRFToken": csrf.group(1)}
    kc(
        namespace,
        "patch",
        "interceptorroute/iki-web",
        "--type=merge",
        "-p",
        '{"spec":{"timeouts":{"readiness":"4s"}}}',
    )
    probe_path(namespace, "/unready-for-activation-test")
    wait_for(f"{namespace} web zero before timeout", lambda: stopped(namespace, "web"))
    now = time.monotonic()
    response = session.post(
        f"{sso.IKI}/api/v1/teams", json={"name": "Must not be applied"}, headers=headers, timeout=10
    )
    assert response.status_code == 504, response.text
    assert time.monotonic() - now < 8
    kc(
        namespace,
        "patch",
        "interceptorroute/iki-web",
        "--type=merge",
        "-p",
        '{"spec":{"timeouts":{"readiness":"45s"}}}',
    )
    probe_path(namespace, "/healthz/ready")
    ready = session.get(f"{sso.IKI}/healthz/ready", timeout=60)
    assert ready.ok
    assert all(team["name"] != "Must not be applied" for team in sso.every(session, "/teams"))
    response = sso.api_call(session, "POST", "/teams", {"name": "Activation check"})
    assert response.status_code == 201, response.text
    sso.ok(
        f"{namespace} timed out before forwarding a write and accepted a fresh write after recovery"
    )


def probe_path(namespace: str, path: str) -> None:
    kc(
        namespace,
        "patch",
        "deploy/iki-web",
        "--type=strategic",
        "-p",
        json.dumps(
            {
                "spec": {
                    "template": {
                        "spec": {
                            "containers": [
                                {"name": "web", "readinessProbe": {"httpGet": {"path": path}}}
                            ]
                        }
                    }
                }
            }
        ),
    )


def check_scheduler(namespace: str, other: str) -> None:
    wait_for("both deployments to reach zero", lambda: idle(namespace) and idle(other))
    kc(namespace, "create", "job", "idle-maintenance", "--from=cronjob/iki-maintenance")
    kc(namespace, "wait", "--for=condition=Complete", "job/idle-maintenance", "--timeout=60s")
    assert idle(namespace)
    assert (
        shell(namespace, "from iki_server.core.backup_health import status; print(status().pitr)")
        == "disabled"
    )
    sso.ok(
        "maintenance and backup-health status remained available at zero web and worker replicas"
    )

    shell(
        namespace,
        f"""
from django.utils import timezone
from iki_server.accounts import service_accounts
from iki_server.accounts.models import User
from iki_server.org.models import Team, ProjectMembership, ProjectRole
from iki_server.org.services import create_project
from iki_server.runs import triggers
team = Team.objects.get(name="Activation check")
admin = User.objects.get(email="alice@iki.test")
project = create_project(team, "Idle schedule", "", by=admin)
robot = service_accounts.create("Idle scheduler", "", by=admin)
ProjectMembership.objects.create(project=project, user=robot, role=ProjectRole.EDITOR)
row = triggers.enable(admin, project, {TRIGGER!r}, run_as=robot)
row.next_run_at = timezone.now()
row.save(update_fields=["next_run_at"])
print(row.pk)
""",
    )
    wait_for(f"{namespace} worker wake", lambda: replicas(namespace, "worker") == 1)
    assert replicas(other, "worker") == 0 and replicas(other, "web") == 0
    wait_for(
        f"{namespace} worker lease",
        lambda: (
            shell(
                namespace,
                (
                    "from iki_server.runs.models import ActionRun; "
                    "print(ActionRun.objects.filter(status='running', via='trigger').exists())"
                ),
            )
            == "True"
        ),
    )
    status = (
        "from iki_server.runs.models import ActionRun; "
        "print(ActionRun.objects.get(via='trigger').status)"
    )
    wait_for(f"{namespace} worker drain", lambda: replicas(namespace, "worker") == 0)
    assert shell(namespace, status) == "running"
    wait_for(
        f"{namespace} draining attempt finishes", lambda: shell(namespace, status) == "succeeded"
    )
    wait_for(f"{namespace} returns to zero", lambda: idle(namespace))
    assert idle(other)
    sso.ok("a schedule started with both workloads idle, woke only its pool and finished its lease")


def main() -> None:
    a, b, personal = "iki-idle-a", "iki-idle-b", "iki-idle-personal"
    namespaces = (a, b, personal)
    server = get("iki", "deploy/iki-web")["spec"]["template"]["spec"]["containers"][0]["image"]
    worker = get("iki", "deploy/iki-worker")["spec"]["template"]["spec"]["containers"][0]["image"]
    built = json.loads(
        kc(
            "iki",
            "exec",
            "deploy/iki-worker",
            "-c",
            "worker",
            "--",
            "cat",
            "/opt/iki/plugins/plugins.json",
        )
    )
    inventory = [
        {"name": p["name"], "sha": p["sha"] or "", "environments": sorted(p["environments"])}
        for p in built["plugins"]
    ]
    with ExitStack() as stack:
        for namespace in namespaces:
            kc("default", "create", "namespace", namespace)
            stack.callback(kc, "default", "delete", "namespace", namespace, "--wait=false")
            initialize_database(namespace)
        install_keda()
        with ThreadPoolExecutor(max_workers=2) as deployments:
            list(
                deployments.map(
                    lambda namespace: deploy(namespace, server, worker, inventory), namespaces
                )
            )
        stack.enter_context(forward("keda", INTERCEPTOR, PROXY_PORT, 8080))
        stack.enter_context(forward("iki", "keycloak", KEYCLOAK_PORT, 8080))
        sso.route(
            PROXY_PORT,
            KEYCLOAK_PORT,
            extra={(f"{namespace}.localhost", PROXY_PORT): PROXY_PORT for namespace in namespaces},
        )
        check_web(a, b, "alice", read_only=False)
        check_web(b, a, "carol", read_only=True)
        check_scheduler(a, b)
        check_passkey(personal)


if __name__ == "__main__":
    main()
