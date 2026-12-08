"""The release exercise on the live Google Cloud source (roadmap row 62ah, B; ADR 0344).

deploy/dev/release-exercise.sh on Cloud SQL, as the runbook (docs/disaster-recovery.md,
"Prepare a recovery point for an upgrade" and "Roll back to the recorded point") has an
operator do it, with Iki's own commands and the production root's restored_database (ADR
0375):

1. A scientist enters compound stocks under fixtures/compound_stocks 1.0.0.
2. A recovery point: prepare_recovery_point against the serving database, a point-in-time
   clone of the instance just after the marker, verify_recovery_point against the clone.
   The evidence and the manifest are archived in the run's work directory.
3. 1.1.0's server image builds meanwhile, in Cloud Build, from the deployment's base.
4. The upgrade to 1.1.0 runs as Helm runs it, with that evidence and no override. Under
   1.1.0 the scientist enters another stock, then a check finds 1.1.0's defect.
5. The deploy record is read back from the archived audit stream alone.
6. The deployment is fenced; the production root's restore_database command clones the
   instance at the recorded point; restore_file_versions, verify_rollback and
   check_restore check the clone with 1.0.0's image.
7. The deployment adopts the clone and serves it with 1.0.0's image, its outside effects
   reconciled. The failed instance and its replica are kept, outside OpenTofu's state.
8. 1.0.0 is active, its stocks and audit history are as they were, and the archived stream
   still holds the failed upgrade's events, which the restored database doesn't.

Each command against a clone runs in an operator pod made from the web Deployment's
template (its identity, environment and keys) with 1.0.0's image, reaching the clone at its
own address and verifying its certificate against its own name (verify-full): the clone's
name is in sql-psa.goog, which the VPC doesn't resolve, so libpq is given its address
(PGHOSTADDR) and checks the certificate against the name.
"""

import base64
import datetime
import json
import re
import shutil
import tarfile
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import iki_live
import requests
import test_gcp_live as live
import yaml
from iki_live import REPO, until

PLUGIN = "fixtures/compound_stocks"
V1_DIR = REPO / "deploy" / "dev" / "fixtures" / "plugins" / "compound_stocks"
V2_DIR = REPO / "deploy" / "dev" / "fixtures" / "upgrades" / "compound_stocks"
LAB = REPO / "deploy" / "dev" / "release_exercise.py"
OPERATOR = "gcp-live-release-exercise"
NAMESPACE = "iki"
#: The secrets whose versions a recovery point records (migrate.recovery.keyVersions):
#: Django's, the encryption keys and the bundle-signing key, as the runbook says.
KEYED_SECRETS = ("secret-key", "encryption-keys", "bundle-signing-key")
#: The deploy record's events and their finish, which the dev script checks too.
STARTED = "deployment.migration_started"
FINISHED = "deployment.migration_finished"
#: How the run's audit stream is told apart in a log: Iki's audit logger (ADR 0025).
AUDIT_LOGGER = "iki.audit"
#: Where files go in the operator pod (its writable /tmp), which only this run uses.
POD_TMP = "/tmp"  # noqa: S108


# --- What the exercise returns --------------------------------------------------------------


@dataclass
class ReleaseResult:
    """What the release exercise leaves, for the recovery test and its evidence."""

    #: The instance the deployment now serves from: the clone at the recorded point.
    clone: str
    #: Instances made outside OpenTofu and kept, as the runbook asks: the failed one and
    #: its replica. outside-state.json lists them, for tearing down.
    kept: list[str]
    evidence: Path
    manifest: Path
    restorable_at: str
    attempt: str
    v1_digest: str
    v2_digest: str
    #: The chart's Helm arguments from now on: the release's values file is among them.
    chart: tuple[str, ...]
    #: Seconds each phase took, by name.
    timings: dict[str, float] = field(default_factory=dict)


# --- Pure pieces, checked offline (test_gcp_release_helpers.py) -----------------------------


def json_report(output: str, key: str) -> dict[str, Any]:
    """The first line of a command's output that is a JSON object with `key`: its report,
    among its log lines."""
    for line in output.splitlines():
        text = line.strip()
        if not text.startswith("{"):
            continue
        try:
            found = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(found, dict) and key in found:
            return found
    raise AssertionError(f'no report with "{key}" in the output:\n{output[-3000:]}')


def rfc3339_z(value: str | datetime.datetime) -> str:
    """A time as Cloud SQL and the production root take it: RFC 3339 in UTC, with Z and
    milliseconds."""
    moment = datetime.datetime.fromisoformat(value) if isinstance(value, str) else value
    assert moment.tzinfo is not None, f"{value} has no offset"
    utc = moment.astimezone(datetime.UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def compound_stocks_plugin(work: Path, version: str = "1.0.0") -> Path:
    """The release exercise's fixture plugin, copied into the work directory for the
    server's image: 1.0.0 for the deployment (Deployment.extra_plugins), 1.1.0 for the
    upgrade's image."""
    source = {"1.0.0": V1_DIR, "1.1.0": V2_DIR}[version]
    plugin = work / "live-plugins" / "compound_stocks"
    shutil.rmtree(plugin, ignore_errors=True)
    shutil.copytree(source, plugin)
    manifest = yaml.safe_load((plugin / "plugin.yaml").read_text())
    assert manifest["name"] == PLUGIN and manifest["version"] == version, manifest
    return plugin


def ops_pod(deployment: Mapping[str, Any], name: str, image: str, hours: float) -> dict[str, Any]:
    """An operator pod from the web Deployment's template (ops-pod.sh): its identity,
    environment, volumes and keys, with `image`, idling until commands run in it. It has
    none of the Deployment's labels, so no Service sends it traffic and a fence that scales
    the Deployments down leaves it running."""
    spec = json.loads(json.dumps(deployment["spec"]["template"]["spec"]))
    spec.pop("initContainers", None)
    spec["restartPolicy"] = "Never"
    spec["terminationGracePeriodSeconds"] = 5
    containers = []
    for container in spec["containers"]:
        if container["name"] != "web":
            continue
        for key in ("ports", "startupProbe", "livenessProbe", "readinessProbe", "lifecycle"):
            container.pop(key, None)
        container["image"] = image
        container["command"] = ["sleep"]
        container["args"] = [str(round(hours * 3600))]
        containers.append(container)
    assert len(containers) == 1, "the web Deployment has no web container"
    spec["containers"] = containers
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": {"iki-live": "release"}},
        "spec": spec,
    }


def clone_endpoint(described: Mapping[str, Any]) -> tuple[str, str]:
    """A Cloud SQL instance's name for Private Services Access, with its final dot as its
    certificate names it (libpq matches the host exactly, as the database module's address
    says), and its private address."""
    names = [
        d["name"].rstrip(".") + "."
        for d in described.get("dnsNames") or []
        if d.get("connectionType") == "PRIVATE_SERVICES_ACCESS" and d.get("dnsScope") == "INSTANCE"
    ]
    addresses = [
        a["ipAddress"] for a in described.get("ipAddresses") or [] if a.get("type") == "PRIVATE"
    ]
    assert len(names) == 1 and len(addresses) == 1, (
        f"{described.get('name')} has no single private name and address: {names} {addresses}"
    )
    return names[0], addresses[0]


#: Runs iki-server against another instance than the pod's: the app's URI with the host
#: replaced, libpq given the address, the certificate checked against the instance's CAs.
_AGAINST = (
    "host=$0 address=$1 ca=$2; shift 2; "
    'url=$(printf %s "$IKI_DATABASE_URL" | sed -E "s#^(postgres(ql)?://[^@]+@)[^:/]+#\\1$host#"); '
    "IKI_DATABASE_URL=$url PGHOSTADDR=$address IKI_DB_SSLMODE=verify-full "
    'IKI_DB_SSLROOTCERT=$ca IKI_DB_POOL=false exec {program} "$@"'
)


def against(host: str, address: str, ca: str, *args: str, program: str = "iki-server") -> list[str]:
    """The command, for `sh`, that runs `program` with args against the instance at host
    (its certificate's name) and address, trusting the CAs in the file ca."""
    for value in (host, address, ca):
        assert re.fullmatch(r"[A-Za-z0-9._/-]+", value), f"not a plain value: {value!r}"
    return ["sh", "-c", _AGAINST.replace("{program}", program), host, address, ca, *args]


def lab_command(step: str, arg: str = "") -> list[str]:
    """The lab's side (release_exercise.py, on stdin) as a step in a server pod, against
    the database the pod serves."""
    return [
        "sh",
        "-c",
        'IKI_DB_POOL=false IKI_RELEASE_STEP="$0" IKI_RELEASE_ARG="$1" exec iki-server shell',
        step,
        arg,
    ]


def newest_enabled(versions: Sequence[Mapping[str, Any]] | None) -> str:
    """A secret's newest enabled version, by its full resource name (gcloud's JSON): its
    value(name) is the version's number alone, which isn't one."""
    enabled = [v for v in versions or [] if v.get("state") == "ENABLED"]
    if not enabled:
        return ""
    # By the version's number, which only grows: createTime's fractional digits vary.
    return str(max(enabled, key=lambda v: int(str(v["name"]).rsplit("/", 1)[-1]))["name"])


def key_versions(names: Mapping[str, str]) -> dict[str, str]:
    """migrate.recovery.keyVersions: each keyed secret's latest enabled version's
    resource name, by the secret's name in Iki (secret-key, encryption-keys, ...)."""
    found = {}
    for secret in KEYED_SECRETS:
        version = names.get(secret, "")
        assert re.fullmatch(r"projects/[^/]+/secrets/[^/]+/versions/[0-9]+", version), (
            f"{secret} has no enabled version: {version!r}"
        )
        found[secret] = version
    return found


def release_values(versions: Mapping[str, str]) -> dict[str, Any]:
    """The values file the release exercise adds to the chart's from now on."""
    return {"migrate": {"recovery": {"keyVersions": dict(versions)}}}


def upgraded_plugins(standard: Mapping[str, Path], upgraded: Path) -> dict[str, Path]:
    """The plugins 1.1.0's image holds: the deployment's, with compound_stocks moved."""
    assert PLUGIN in standard, f"the deployment's image doesn't hold {PLUGIN}"
    return {**standard, PLUGIN: upgraded}


#: 1.1.0's server image: the deployment's base with the upgraded plugins, as the
#: deployment's own image is built (test_gcp_live.CLOUDBUILD's builder and server steps).
V2_CLOUDBUILD = """
steps:
  - id: builder
    name: docker:27.5.1-cli
    entrypoint: sh
    args:
      - -c
      - >-
        wget -qO- --header "Metadata-Flavor: Google"
        http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token
        | sed -E 's/.*"access_token":"([^"]+)".*/\\1/'
        | docker login -u oauth2accesstoken --password-stdin https://${_REGISTRY}
        && docker buildx create --name iki --driver docker-container --bootstrap
  - id: server
    name: docker:27.5.1-cli
    entrypoint: docker
    args: [buildx, build, --builder, iki, -f, deploy/plugins.Dockerfile,
           --build-arg, "IKI_SERVER_IMAGE=${_SERVER_BASE}", -t, "${_SERVER}", --push,
           build/gcp-live/server]
    waitFor: [builder]
options: {machineType: E2_HIGHCPU_8, diskSizeGb: 100, logging: CLOUD_LOGGING_ONLY}
timeout: 2700s
"""


def v2_cloudbuild(name: str) -> str:
    """The build's configuration, tagged with the run's name so the cost report finds it."""
    return f"{V2_CLOUDBUILD}tags: [{name}]\n"


def restored_variables(
    variables: Mapping[str, Any], instance: str, point: str, source: str
) -> dict[str, Any]:
    """The production root's variables with restored_database: a clone of source at point,
    named instance (ADR 0375)."""
    return {
        **variables,
        "restored_database": {
            "instance": instance,
            "point_in_time": rfc3339_z(point),
            "source_instance": source,
        },
    }


def without_replica(variables: Mapping[str, Any]) -> dict[str, Any]:
    """The variables with no DR replica. The run measures the replica's lag (G1+) before
    the rollback, on the failed instance's replica, which is kept; the clone needs none for
    the rest of the run, and making one would take half an hour."""
    return {**variables, "database_replica": False}


def audit_lines(texts: Iterable[str]) -> list[str]:
    """The audit events among logs, one JSON object per line, as a log archive ships them:
    other loggers' lines and a command's own output are left out."""
    found = []
    for text in texts:
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("{"):
                continue
            try:
                event = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("logger") == AUDIT_LOGGER:
                found.append(stripped)
    return found


def failed_upgrade_events(stream: Iterable[str], attempt: str, certificate: str) -> list[str]:
    """The IDs, in the archived stream, of the failed upgrade's deploy record, its finish,
    and the certificate uploaded under 1.1.0: what the restored history must not hold."""
    events = [json.loads(line) for line in stream]
    wanted: dict[str, Callable[[dict[str, Any]], bool]] = {
        "the deploy record": lambda e: e.get("event") == STARTED and e.get("audit_id") == attempt,
        "its finish": lambda e: (
            e.get("event") == FINISHED and (e.get("data") or {}).get("started") == attempt
        ),
        "the later stock's certificate": lambda e: (
            e.get("event") == "file.added" and e.get("target_id") == certificate
        ),
    }
    found = []
    for what, matches in wanted.items():
        ids = [str(e["audit_id"]) for e in events if matches(e)]
        assert ids, f"the archived stream lacks {what}"
        found.append(ids[0])
    return found


def check_defect(seeded: Iterable[str], wrong: Mapping[str, Mapping[str, float]]) -> None:
    """1.1.0's defect, as the dev script checks it: each stock entered under 1.0.0 has its
    molar concentration a thousand times too low."""
    for hrid in seeded:
        found = wrong.get(hrid)
        assert found, f"{hrid}'s molar concentration was not found wrong"
        ratio = found["expected_mmol_per_l"] / found["recorded_mmol_per_l"]
        assert abs(ratio - 1000) < 1e-6, f"{hrid} is off by {ratio}, not the defect's 1000"


def same_point(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Whether two rollback points are the same deploy record's, but for when the stream
    and the database each say it was attempted."""
    return {k: v for k, v in a.items() if k != "attempted_at"} == {
        k: v for k, v in b.items() if k != "attempted_at"
    }


def unresolved(status: Mapping[str, Any]) -> list[str]:
    """The recovery session's items whose outcome no one knows: accepted, held from
    replay, when recovery mode is turned off (ADR 0347)."""
    return [str(i["id"]) for i in status.get("items") or [] if i.get("outcome") == "unresolved"]


def host_of(uri: str) -> str:
    """The host a postgres:// URI names."""
    found = re.match(r"^postgres(?:ql)?://[^@]+@([^:/]+)", uri)
    assert found, "not a postgres:// URI with a host"
    return found.group(1)


def kept_outside_state(path: Path, *instances: str, adopted: Iterable[str] = ()) -> list[str]:
    """Adds instances to the run's list of what's outside OpenTofu's state, which tearing
    down deletes (a listed one may already be gone), and takes out those OpenTofu has
    adopted since; returns the list."""
    state = json.loads(path.read_text()) if path.exists() else {}
    listed: list[str] = state.setdefault("sql instances", [])
    for instance in instances:
        if instance not in listed:
            listed.append(instance)
    state["sql instances"] = listed = [i for i in listed if i not in set(adopted)]
    path.write_text(json.dumps(state, indent=1) + "\n")
    return listed


def recoverable(latest: str, point: str) -> bool:
    """Whether Cloud SQL's latest recovery time has reached the point."""
    return datetime.datetime.fromisoformat(latest) >= datetime.datetime.fromisoformat(point)


def point_after(marker_output: str, now: datetime.datetime) -> tuple[str, str]:
    """The marker prepare_recovery_point wrote (its last line: ID and time) and a point to
    restore: now, or a second after the marker if the database's clock is ahead of ours."""
    marker, _, at = marker_output.strip().splitlines()[-1].partition(" ")
    assert re.fullmatch(r"[0-9a-f-]{36}", marker), marker_output[-2000:]
    written = datetime.datetime.fromisoformat(at.strip())
    return marker, rfc3339_z(max(now, written + datetime.timedelta(seconds=1)))


# --- The exercise ---------------------------------------------------------------------------


#: Python for iki-server shell: the running build's identity, as a preflight request names
#: a build (docs/upgrade-preflight.md).
BUILD_IDENTITY = (
    "import json; from django.conf import settings; from iki_server.entities import registry; "
    "print(json.dumps({'version': settings.IKI_VERSION, "
    "'build_revision': settings.IKI_BUILD_REVISION, "
    "'plugin_lockfile_sha256': registry.installed()['lockfile_sha256']}))"
)


def disk_available(described: Mapping[str, Any], used_bytes: int) -> int:
    """What the instance's disk has free: its size, as Cloud SQL gives it in GB (GiB), less
    what Cloud Monitoring last measured in use."""
    size = int(described["settings"]["dataDiskSizeGb"]) * 1024**3
    assert 0 <= used_bytes <= size, f"{used_bytes} bytes used of {size}"
    return size - used_bytes


def preflight_request(
    source: Mapping[str, str],
    source_digest: str,
    candidate_lock: str,
    candidate_digest: str,
    available: int,
    used: int,
    evidence: str,
) -> dict[str, Any]:
    """deployment_preflight's request for the hop from the serving build to the candidate.
    With no rehearsal on production-scale data, the migration's own growth is allowed what
    the disk holds now, as the installer allows one database's worth."""
    return {
        "source": {
            "version": source["version"],
            "image_digest": source_digest,
            "build_revision": source["build_revision"],
            "plugin_lockfile_sha256": source["plugin_lockfile_sha256"],
        },
        "candidate_image_digest": candidate_digest,
        "candidate_plugin_lockfile_sha256": candidate_lock,
        "capacity": {
            "available_bytes": available,
            "extra_required_bytes": used,
            "evidence": evidence,
        },
    }


def approved_report(output: str) -> str:
    """deployment_preflight's report, as the one line it prints, once it approves the hop."""
    report = json_report(output, "verdict")
    assert report["verdict"] == "approved" and report.get("approval"), (
        f"deployment preflight didn't approve the hop: {json.dumps(report)[:3000]}"
    )
    return json.dumps(report)


def busy(stderr: str) -> bool:
    """Whether Cloud SQL refused a change because another operation is running (409)."""
    return "HTTPError 409" in stderr and "another operation" in stderr.lower()


#: The CronJobs a fence suspends, whose Jobs it deletes.
FENCED_CRONJOBS = ("iki-maintenance", "iki-backup-health")
#: The field manager the fence holds them suspended under: Helm upgrades neither conflict with
#: its hold nor lift it (docs/disaster-recovery.md#lift-the-fence).
FENCE_MANAGER = "iki-fence"


def fence_hold(cronjob: str, *, held: bool) -> str:
    """What the fence applies to a CronJob: suspend held, or the hold released."""
    return json.dumps(
        {
            "apiVersion": "batch/v1",
            "kind": "CronJob",
            "metadata": {"name": cronjob},
            "spec": {"suspend": True} if held else {},
        }
    )


def hold_cronjobs(gcp: live.Gcp, *, held: bool) -> None:
    """The runbook's hold on the CronJobs, or its lift: a server-side apply under the fence's
    own field manager, of each CronJob the release has. The hold takes the field from whoever
    set it before, so it always lands; the lift only lets go of it."""
    force = ["--force-conflicts"] if held else []
    for cronjob in FENCED_CRONJOBS:
        if gcp.exists("-n", NAMESPACE, "cronjob", cronjob):
            gcp.kubectl(
                "-n",
                NAMESPACE,
                "apply",
                "--server-side",
                f"--field-manager={FENCE_MANAGER}",
                *force,
                "-f",
                "-",
                input=fence_hold(cronjob, held=held),
            )


def cronjob_jobs(jobs: Mapping[str, Any]) -> list[str]:
    """The Jobs, in `kubectl get jobs -o json`, that the fenced CronJobs made."""
    return [
        str(job["metadata"]["name"])
        for job in jobs.get("items") or []
        if any(
            o.get("kind") == "CronJob" and o.get("name") in FENCED_CRONJOBS
            for o in job["metadata"].get("ownerReferences") or []
        )
    ]


def fence_deployment(gcp: live.Gcp) -> None:
    """The runbook's fence: maintenance suspended and its Jobs deleted, the Deployments at
    zero and their pods gone, the migration Job deleted, runs' Jobs too.

    The CronJobs' Jobs go before the wait: a finished Job keeps its pod (backup health runs
    every two minutes and keeps its last), and that pod, with the release's instance label,
    would hold the wait for pods to be deleted until it timed out."""

    def k(*args: str, **kwargs: Any) -> str:
        return gcp.kubectl("-n", NAMESPACE, *args, **kwargs)

    hold_cronjobs(gcp, held=True)
    for job in cronjob_jobs(json.loads(k("get", "jobs", "-o", "json"))):
        k("delete", "job", job, "--ignore-not-found", "--cascade=foreground")
    k("scale", "deploy", "--all", "--replicas=0")
    k(
        "wait",
        "--for=delete",
        "pod",
        "-l",
        "app.kubernetes.io/instance=iki,app.kubernetes.io/component notin (maintenance,migrate)",
        "--timeout=10m",
        timeout=660,
    )
    k("delete", "job", "iki-migrate", "--ignore-not-found", "--cascade=foreground")
    gcp.run(
        "kubectl",
        "-n",
        "iki-runs",
        "delete",
        "jobs",
        "-l",
        "app.kubernetes.io/managed-by=iki-provisioner",
        "--cascade=foreground",
        "--ignore-not-found",
        check=False,
    )


class _Exercise:
    """One run of the exercise on a stood-up deployment (test_gcp_live.Deployment)."""

    def __init__(self, d: live.Deployment) -> None:
        assert d.chart and d.images and d.digests, "stand the deployment up first"
        self.d, self.gcp, self.s = d, d.gcp, d.settings
        self.work = d.workdir / "release"
        self.work.mkdir(parents=True, exist_ok=True)
        self.timings: dict[str, float] = {}
        self.repository = f"{d.images['server']}/iki-server"
        self.v1_digest = d.digests["server"]
        self.v1 = f"{self.repository}@{self.v1_digest}"
        self.instance = self.gcp.output("database_instance").strip()
        self.ops = f"iki-release-ops-{self.s.name[-8:]}"
        self.outside = d.workdir / "outside-state.json"
        self.chart = d.chart

    # Helpers.

    def phase(self, name: str, started: float) -> None:
        self.timings[name] = round(time.monotonic() - started, 1)

    def k(self, *args: str, **kwargs: Any) -> str:
        return self.gcp.kubectl("-n", NAMESPACE, *args, **kwargs)

    def lab(self, step: str, arg: str = "") -> str:
        """A lab step in a serving web pod, which runs the deployment's current image."""
        done = self.gcp.run(
            "kubectl",
            "-n",
            NAMESPACE,
            "exec",
            "-i",
            "deploy/iki-web",
            "-c",
            "web",
            "--",
            *lab_command(step, arg),
            input=LAB.read_text(),
            timeout=900,
        )
        return done.stdout + "\n" + done.stderr

    def ops_run(self, *argv: str, input: str | None = None, timeout: float = 3600) -> str:
        done = self.gcp.run(
            "kubectl",
            "-n",
            NAMESPACE,
            "exec",
            *(("-i",) if input is not None else ()),
            f"pod/{self.ops}",
            "-c",
            "web",
            "--",
            *argv,
            input=input,
            timeout=timeout,
        )
        return done.stdout + "\n" + done.stderr

    def put(self, path: str, text: str) -> None:
        self.ops_run("sh", "-c", 'cat >"$0"', path, input=text)

    def get(self, path: str) -> str:
        return self.gcp.run(
            "kubectl", "-n", NAMESPACE, "exec", f"pod/{self.ops}", "-c", "web", "--", "cat", path
        ).stdout

    def helm(self, *extra: str) -> None:
        self.gcp.helm(*self.chart, *extra, "--wait", "--timeout", "20m")

    def unchanged(self) -> None:
        """The upgrade just made kept the build the database last finished deploying, so its
        migrate Job proved nothing changes and let it through with neither a recovery point
        nor an override (ADR 0344, amended 2026-12-07)."""
        found = self.gcp.shell(
            "from iki_server.audit.models import AuditEvent; from iki_server.core import recovery; "
            "finished = AuditEvent.objects.filter(action=recovery.FINISHED).first(); "
            "print(AuditEvent.objects.get(pk=finished.data['started']).action)"
        )
        assert found.strip().splitlines()[-1] == "deployment.unchanged", found

    def tofu(self, *args: str, timeout: float = 3000) -> None:
        self.gcp.tofu("production", *args, log="release-tofu.log", timeout=timeout)

    def tfvars(self) -> Path:
        return self.s.workdir / "deploy/gcp/production/terraform.tfvars.json"

    def describe(self, instance: str) -> dict[str, Any]:
        found: dict[str, Any] = self.gcp.gcloud_json("sql", "instances", "describe", instance)
        return found

    def state(self, instance: str) -> str:
        done = self.gcp.run(
            "gcloud",
            "sql",
            "instances",
            "describe",
            instance,
            "--format=value(state)",
            "--project",
            self.s.project,
            check=False,
        )
        return done.stdout.strip() if done.returncode == 0 else ""

    def runnable(self, instance: str, within: float = 5400) -> None:
        until(f"{instance} to be ready", lambda: self.state(instance) == "RUNNABLE", within, 30)

    def connect(self, instance: str) -> list[str]:
        """What `against` needs for instance: its name, address and CAs, the CAs put in the
        operator pod."""
        host, address = clone_endpoint(self.describe(instance))
        cas = self.gcp.gcloud(
            "sql", "ssl", "server-ca-certs", "list", "--instance", instance, "--format=value(cert)"
        )
        assert "BEGIN CERTIFICATE" in cas, f"{instance} has no server CA"
        ca = f"{POD_TMP}/{instance}-ca.pem"
        self.put(ca, cas)
        return [host, address, ca]

    def on(self, target: list[str], *args: str, input: str | None = None) -> str:
        return self.ops_run(*against(*target, *args), input=input)

    # The steps.

    def record_key_versions(self) -> None:
        """migrate.recovery.keyVersions, which a point needs outside dev and test: the
        keyed secrets' versions, in a values file the chart takes from now on. The upgrade
        that sets it keeps the build and changes no schema: it needs no recovery point."""
        latest = {
            secret: newest_enabled(
                self.gcp.gcloud_json("secrets", "versions", "list", f"{self.s.name}-{secret}")
            )
            for secret in KEYED_SECRETS
        }
        values = self.s.workdir / "deploy/gcp/production/values-release.yaml"
        values.write_text(yaml.safe_dump(release_values(key_versions(latest))))
        self.chart = (*self.chart, "-f", str(values))
        self.helm()
        self.unchanged()

    def start_v2_build(self) -> tuple[str, str]:
        """1.1.0's server image, building in Cloud Build while the point is verified: the
        deployment's plugins with compound_stocks at 1.1.0, on the deployment's base by
        digest. Returns the build and the image's tag."""
        work = self.work / "v2"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        standard = {
            live.LIVE_CHECK: self.s.workdir / "live-plugins" / "live_check",
            PLUGIN: compound_stocks_plugin(self.s.workdir, "1.0.0"),
        }
        upgraded = upgraded_plugins(standard, compound_stocks_plugin(work, "1.1.0"))
        built = iki_live.build_plugins(work, upgraded, live.vm_compute(self.s))
        archive = work / "source.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(REPO / "deploy" / "plugins.Dockerfile", arcname="deploy/plugins.Dockerfile")
            tar.add(built / "server", arcname="build/gcp-live/server")
        config = work / "cloudbuild.yaml"
        config.write_text(v2_cloudbuild(self.s.name))
        base = f"{self.d.images['server']}/iki-server-base:live"
        base_pinned = f"{self.d.images['server']}/iki-server-base@{live.digest(self.gcp, base)}"
        tag = f"{self.repository}:release-v2"
        build = (
            self.gcp.gcloud(
                "builds",
                "submit",
                str(archive),
                "--async",
                "--format=value(id)",
                "--config",
                str(config),
                f"--gcs-source-staging-dir=gs://{self.s.project}_cloudbuild/{self.s.name}-live",
                f"--substitutions=_SERVER={tag},_SERVER_BASE={base_pinned},"
                f"_REGISTRY={self.repository.split('/', 1)[0]}",
                timeout=900,
            )
            .strip()
            .splitlines()[-1]
        )
        return build, tag

    def v2_built(self, build: str, tag: str) -> str:
        status = until(
            "1.1.0's image",
            lambda: (
                st
                if (
                    st := self.gcp.gcloud(
                        "builds", "describe", build, "--format=value(status)"
                    ).strip()
                )
                not in ("QUEUED", "PENDING", "WORKING")
                else None
            ),
            2700,
            every=30,
        )
        assert status == "SUCCESS", f"build {build}: {status} (gcloud builds log {build})"
        v2 = live.digest(self.gcp, tag)
        assert v2.startswith("sha256:") and v2 != self.v1_digest, f"1.1.0's image is {v2}"
        return v2

    def preflight(self, v2_digest: str) -> str:
        """The hop's deployment preflight (docs/upgrade-preflight.md), as production needs
        for an upgrade: 1.1.0's image in a pod of its own, from the web Deployment's template,
        checking the serving database in read-only sessions, with the serving build's
        identity and the disk's free space as Cloud SQL and Cloud Monitoring measure it."""
        source = json_report(self.ops_run("iki-server", "shell", "-c", BUILD_IDENTITY), "version")
        described = self.describe(self.instance)
        used, at = self.disk_used(self.instance)
        available = disk_available(described, used)
        candidate = f"iki-release-preflight-{self.s.name[-8:]}"
        image = f"{self.repository}@{v2_digest}"
        web = json.loads(self.k("get", "deployment", "iki-web", "-o", "json"))
        self.k("delete", "pod", candidate, "--ignore-not-found", "--wait=true")
        self.k("create", "-f", "-", input=json.dumps(ops_pod(web, candidate, image, hours=1)))
        try:
            self.k(
                "wait", "--for=condition=Ready", f"pod/{candidate}", "--timeout=300s", timeout=330
            )
            lock = json_report(
                self.k("exec", f"pod/{candidate}", "-c", "web", "--", "iki-server", "shell", "-c",
                       BUILD_IDENTITY),
                "version",
            )["plugin_lockfile_sha256"]  # fmt: skip
            request = preflight_request(
                source,
                self.v1_digest,
                lock,
                v2_digest,
                available,
                used,
                f"{self.instance}: Cloud SQL's disk size less Cloud Monitoring's disk/bytes_used "
                f"at {at}; the bytes in use allowed again for the migration, without a rehearsal",
            )
            (self.work / "preflight-request.json").write_text(json.dumps(request, indent=1))
            done = self.gcp.run(
                "kubectl", "-n", NAMESPACE, "exec", "-i", f"pod/{candidate}", "-c", "web", "--",
                "sh", "-c",
                'export IKI_DEPLOYMENT_IMAGE="$1" IKI_DB_POOL=false '
                'PGOPTIONS="-c default_transaction_read_only=on"; '
                "exec iki-server deployment_preflight --request /dev/stdin",
                "sh", image,
                input=json.dumps(request), timeout=900, check=False,
            )  # fmt: skip
        finally:
            self.k("delete", "pod", candidate, "--ignore-not-found", "--wait=false")
        report = approved_report(done.stdout + "\n" + done.stderr)
        (self.work / "preflight-report.json").write_text(report)
        return report

    def disk_used(self, instance: str) -> tuple[int, str]:
        """Cloud Monitoring's newest reading of the instance's disk in use, and its time."""
        end = datetime.datetime.now(datetime.UTC)
        answer = requests.get(
            f"https://monitoring.googleapis.com/v3/projects/{self.s.project}/timeSeries",
            headers={"Authorization": f"Bearer {self.gcp.access_token()}"},
            params={
                "filter": 'metric.type = "cloudsql.googleapis.com/database/disk/bytes_used" '
                f'AND resource.labels.database_id = "{self.s.project}:{instance}"',
                "interval.startTime": (end - datetime.timedelta(minutes=30))
                .isoformat()
                .replace("+00:00", "Z"),
                "interval.endTime": end.isoformat().replace("+00:00", "Z"),
            },
            timeout=60,
        )
        assert answer.status_code == 200, f"disk use: HTTP {answer.status_code} {answer.text[:300]}"
        points = [
            (p["interval"]["endTime"], int(p["value"]["int64Value"]))
            for series in answer.json().get("timeSeries", [])
            for p in series.get("points", [])
        ]
        assert points, f"Cloud Monitoring has no disk use for {instance} in the last 30 minutes"
        at, used = max(points)
        return used, at

    def start_ops_pod(self) -> None:
        web = json.loads(self.k("get", "deployment", "iki-web", "-o", "json"))
        pod = ops_pod(web, self.ops, self.v1, hours=5)
        self.k("delete", "pod", self.ops, "--ignore-not-found", "--wait=true")
        self.k("create", "-f", "-", input=json.dumps(pod))
        self.k("wait", "--for=condition=Ready", f"pod/{self.ops}", "--timeout=300s", timeout=330)

    def clone_at(self, source: str, clone: str, point: str) -> None:
        """Cloud SQL's point-in-time clone, once the point can be restored: the operation
        is followed by looking at the instance, each look with a fresh token."""
        until(
            f"{source}'s logs to reach {point}",
            lambda: recoverable(
                self.gcp.gcloud(
                    "sql",
                    "instances",
                    "get-latest-recovery-time",
                    source,
                    "--format=value(latestRecoveryTime)",
                ).strip(),
                point,
            ),
            900,
            every=20,
        )
        kept_outside_state(self.outside, clone)
        self.gcp.gcloud(
            "sql", "instances", "clone", source, clone, "--point-in-time", point, "--async"
        )
        self.runnable(clone)

    def delete_instance(self, instance: str) -> None:
        """Deletes an instance made for the exercise and no longer needed (its deletion
        protection came with it from the source), without waiting. A new instance is busy
        for a while after it's ready (its first backup): Cloud SQL refuses a change while
        another runs (409), so each waits for its operations to end."""
        for change in (
            ("patch", instance, "--no-deletion-protection"),
            ("delete", instance, "--async", "--quiet"),
        ):
            until(f"{instance}: {change[0]}", partial(self.when_idle, instance, change), 1800, 30)

    def when_idle(self, instance: str, change: tuple[str, ...]) -> bool:
        """Makes `change` once the instance runs no operation; False to try again."""
        running = self.gcp.gcloud(
            "sql",
            "operations",
            "list",
            "--instance",
            instance,
            "--filter=status!=DONE",
            "--format=value(name)",
        )
        if running.strip():
            return False
        done = self.gcp.run(
            "gcloud", "sql", "instances", *change, "--project", self.s.project, check=False
        )
        if done.returncode == 0:
            return True
        assert busy(done.stderr), f"gcloud sql instances {change[0]} {instance}: {done.stderr}"
        return False

    def restore_through_the_root(self, clone: str, point: str) -> None:
        """The production root's restore_database (ADR 0375): its network and keys applied
        with restored_database set, the command it writes run, again if gcloud's wait ends
        before Cloud SQL's clone does (the script leaves a ready instance as it is)."""
        tfvars = self.tfvars()
        variables = json.loads(tfvars.read_text())
        tfvars.write_text(
            json.dumps(restored_variables(variables, clone, point, self.instance), indent=1)
        )
        self.tofu(
            "apply", "-input=false", "-auto-approve", "-target=module.network", "-target=module.kms"
        )
        command = self.gcp.output("restore_database").strip()
        assert command.startswith("deploy/gcp/scripts/restore-database.sh "), command
        assert f" --source-instance {self.instance}" in command, command
        kept_outside_state(self.outside, clone)
        for attempt in (1, 2, 3):
            self.gcp.mint()
            done = self.gcp.run("sh", "-c", command, timeout=3600, check=False)
            if done.returncode == 0:
                return
            if attempt == 3:
                raise AssertionError(f"restore_database failed:\n{done.stdout}\n{done.stderr}")
            if self.state(clone):
                self.runnable(clone)

    def adopt(self, clone: str) -> list[str]:
        """The deployment serves the clone: the failed instance and its replica out of the
        state and kept, the clone imported, the database secrets pointed at it, the CA
        Secret refreshed, and External Secrets made to copy the new versions in."""
        listed = self.gcp.run("tofu", "-chdir=deploy/gcp/production", "state", "list").stdout
        failed = ["module.database.google_sql_database_instance.this"]
        replica = "module.database.google_sql_database_instance.dr[0]"
        kept = [self.instance, *(self.describe(self.instance).get("replicaNames") or [])]
        if replica in listed.split():
            failed.append(replica)
        kept_outside_state(self.outside, *kept)
        self.gcp.run("tofu", "-chdir=deploy/gcp/production", "state", "rm", *failed)
        tfvars = self.tfvars()
        tfvars.write_text(json.dumps(without_replica(json.loads(tfvars.read_text())), indent=1))
        self.tofu("apply", "-input=false", "-auto-approve")
        assert self.gcp.output("database_instance").strip() == clone
        kept_outside_state(self.outside, adopted=[clone])
        host = self.gcp.output("database_address").strip()
        self.gcp.run(
            "deploy/gcp/scripts/rehost-database-secrets.sh",
            self.s.project,
            self.s.name,
            host,
            timeout=300,
        )
        self.gcp.run("sh", "-c", self.gcp.output("create_database_roles"), timeout=600)
        for secret in ("iki-database", "iki-database-migrator"):
            self.k(
                "annotate",
                "externalsecret",
                secret,
                f"force-sync={int(time.time())}",
                "--overwrite",
            )
            until(
                f"{secret} to name {clone}'s host",
                lambda name=secret: self.secret_host(name) == host,  # type: ignore[misc]
                300,
            )
        return kept

    def secret_host(self, name: str) -> str:
        data = self.k("get", "secret", name, "-o", "jsonpath={.data.uri}")
        return host_of(base64.b64decode(data).decode()) if data else ""

    def fence(self) -> None:
        fence_deployment(self.gcp)

    def suspended(self) -> dict[str, bool]:
        """Whether each fenced CronJob the release has is suspended."""
        return {
            cronjob: bool(
                json.loads(self.k("get", "cronjob", cronjob, "-o", "json"))["spec"].get("suspend")
            )
            for cronjob in FENCED_CRONJOBS
            if self.gcp.exists("-n", NAMESPACE, "cronjob", cronjob)
        }

    def web_images(self) -> set[str]:
        pods = json.loads(
            self.k(
                "get",
                "pods",
                "-l",
                "app.kubernetes.io/component=web",
                "--field-selector=status.phase=Running",
                "-o",
                "json",
            )
        )
        return {
            str(status["imageID"]).rsplit("@", 1)[-1]
            for pod in pods["items"]
            if not pod["metadata"].get("deletionTimestamp")
            for status in pod["status"].get("containerStatuses") or []
            if status["name"] == "web"
        }

    def web_image(self) -> str:
        """The one image the web pods run, once the old ones have gone."""
        found: str = until(
            "the web pods to run one image",
            lambda: next(iter(ids)) if len(ids := self.web_images()) == 1 else None,
            600,
        )
        return found

    def run(self) -> ReleaseResult:
        started = time.monotonic()
        self.record_key_versions()
        build, tag = self.start_v2_build()
        self.phase("key versions and 1.1.0's build started", started)

        # 1. A scientist's stocks under 1.0.0.
        started = time.monotonic()
        seeded = json_report(self.lab("seed"), "seeded")["seeded"]
        before_at = datetime.datetime.now(datetime.UTC).isoformat()
        before = json_report(self.lab("snapshot", before_at), "history")
        assert before["plugin_version"] == "1.0.0" and len(before["stocks"]) >= 3, before
        assert all(
            not s["has_molar_field"] and s["certificate_sha256"] for s in before["stocks"].values()
        ), before
        self.phase("seed", started)

        # 2. A verified recovery point: marker, a clone just after it, verified there.
        started = time.monotonic()
        self.start_ops_pod()
        prepared = self.gcp.run(
            "kubectl",
            "-n",
            NAMESPACE,
            "exec",
            f"pod/{self.ops}",
            "-c",
            "web",
            "--",
            *lab_free("prepare_recovery_point", "--image", self.v1, "--operator", OPERATOR),
        ).stdout
        marker, point = point_after(prepared, datetime.datetime.now(datetime.UTC))
        clone = f"{self.s.name}-point"
        self.clone_at(self.instance, clone, point)
        target = self.connect(clone)
        backup = f"cloudsql-pitr:{self.instance}@{point}"
        manifest_uri = f"file://{self.work}/versions.jsonl"
        self.on(
            target,
            "verify_recovery_point",
            "--marker",
            marker,
            "--image",
            self.v1,
            "--restorable-at",
            point,
            "--backup",
            backup,
            "--manifest",
            manifest_uri,
            "--manifest-output",
            f"{POD_TMP}/versions.jsonl",
            "--evidence-output",
            f"{POD_TMP}/evidence.json",
        )
        manifest_path, evidence_path = self.work / "versions.jsonl", self.work / "evidence.json"
        manifest_path.write_text(self.get(f"{POD_TMP}/versions.jsonl"))
        evidence_path.write_text(self.get(f"{POD_TMP}/evidence.json"))
        evidence = evidence_path.read_text()
        assert json.loads(evidence)["files_checked"] > 0, "the point pinned no files"
        # The verified copy isn't needed after: the rollback clones the instance again.
        self.delete_instance(clone)
        self.phase("recovery point verified", started)

        # 3–4. The upgrade, with that evidence and no override, then the defect.
        started = time.monotonic()
        v2_digest = self.v2_built(build, tag)
        upgrade_at = datetime.datetime.now(datetime.UTC).isoformat()
        v2_chart = (*self.chart, "--set-string", f"image.digest={v2_digest}")
        report = self.preflight(v2_digest)
        attempt = iki_live.upgrade_from_verified_point(self.gcp, v2_chart, evidence, report)
        self.k("rollout", "status", "deploy/iki-web", "--timeout=600s", timeout=660)
        recorded = json_report(self.gcp.server("rollback_point", "--output", "-"), "schema_version")
        assert recorded["source"]["image_digest"] == self.v1_digest, recorded
        assert recorded["candidate"]["image_digest"] == v2_digest, recorded
        assert (
            recorded["source"]["plugin_lockfile_sha256"]
            != recorded["candidate"]["plugin_lockfile_sha256"]
        ), recorded
        assert self.web_image() == v2_digest, "the web pods don't run 1.1.0's image"
        use = self.lab("use")
        entered = json_report(use, "entered")
        defect = self.lab("defect")
        check_defect(seeded, json_report(defect, "wrong")["wrong"])
        self.phase("upgrade and defect", started)

        # 5. The deploy record, from the archived audit stream alone.
        started = time.monotonic()
        migrate = self.k("logs", "job/iki-migrate", "--all-containers")
        logs = self.k(
            "logs",
            "-l",
            "app.kubernetes.io/instance=iki",
            "--all-containers",
            f"--since-time={upgrade_at}",
            "--tail=-1",
            "--max-log-requests=50",
            "--ignore-errors",
            timeout=600,
        )
        stream = audit_lines([migrate, use, defect, logs])
        stream_path = self.work / "audit-stream.jsonl"
        stream_path.write_text("\n".join(stream) + "\n")
        point_json = json_report(
            self.ops_run(
                *lab_free("rollback_point", "--audit-stream", "-", "--output", "-"),
                input=stream_path.read_text(),
            ),
            "schema_version",
        )
        assert same_point(point_json, recorded), (point_json, recorded)
        assert point_json["recovery"]["backup"] == backup, point_json
        restorable_at = str(point_json["recovery"]["restorable_at"])
        (self.work / "point.json").write_text(json.dumps(point_json) + "\n")
        self.phase("rollback point from the stream", started)

        # 6. Fence; the clone at the recorded point, made by the root's command; checked.
        started = time.monotonic()
        self.fence()
        rollback = f"{self.s.name}-r1"
        self.restore_through_the_root(rollback, restorable_at)
        target = self.connect(rollback)
        self.put(f"{POD_TMP}/point.json", json.dumps(point_json) + "\n")
        self.put(f"{POD_TMP}/archived.jsonl", manifest_path.read_text())
        files = (
            "--rollback-point",
            f"{POD_TMP}/point.json",
            "--manifest",
            f"{POD_TMP}/archived.jsonl",
        )
        self.on(
            target,
            "restore_file_versions",
            *files,
            "--operator",
            OPERATOR,
            "--reason",
            "Roll compound stocks back to 1.0.0 after the molar concentration defect",
        )
        verified = json_report(
            self.on(
                target,
                "verify_rollback",
                *files,
                "--image",
                self.v1,
                "--operator",
                OPERATOR,
                "--json",
            ),
            "ok",
        )
        assert verified["ok"], verified
        checked = json_report(
            self.on(
                target,
                "check_restore",
                "--external",
                "--hashes",
                "--restored-at",
                restorable_at,
                "--operator",
                OPERATOR,
                "--json",
            ),
            "ok",
        )
        assert checked["ok"], checked
        self.phase("rollback clone made and checked", started)

        # 7. Serve the clone with 1.0.0's image, reconcile, resume.
        started = time.monotonic()
        kept = self.adopt(rollback)
        self.helm(
            "--set-string",
            f"image.digest={self.v1_digest}",
            "--set",
            "recoveryMode=true",
            "--set-string",
            "recoveryReason=Rolled back to 1.0.0 after the molar concentration defect",
            "--set-string",
            f"recoveryOperator={OPERATOR}",
        )
        reason = "Compare outside receipts after rolling compound stocks back"
        status = json_report(
            self.gcp.server(
                "recovery_mode", "reconcile", "--operator", OPERATOR, "--reason", reason, "--json"
            ),
            "active",
        )
        accept = [arg for item in unresolved(status) for arg in ("--accept", item)]
        self.gcp.server(
            "recovery_mode",
            "disable",
            "--operator",
            OPERATOR,
            *accept,
            "--reason",
            "Rolled back to 1.0.0; 1.1.0's work stays held from replay",
        )
        # Out of recovery mode, the migration Job runs again. The restored database last
        # finished deploying 1.0.0 and nothing migrates, so it needs no point or override.
        self.helm("--set-string", f"image.digest={self.v1_digest}")
        self.unchanged()
        # Leaving recovery mode kept the fence's hold; lifting it runs maintenance again.
        fenced = self.suspended()
        assert fenced and all(fenced.values()), f"leaving recovery mode lifted the fence: {fenced}"
        hold_cronjobs(self.gcp, held=False)
        fenced = self.suspended()
        assert not any(fenced.values()), f"the lifted fence still holds: {fenced}"
        self.phase("serving the clone", started)

        # 8. What was recovered.
        started = time.monotonic()
        assert self.web_image() == point_json["source"]["image_digest"] == self.v1_digest
        after = json_report(self.lab("snapshot", before_at), "history")
        assert after["plugin_version"] == "1.0.0", after
        assert after["lockfile_sha256"] == point_json["source"]["plugin_lockfile_sha256"], after
        assert after["stocks"] == before["stocks"], (before["stocks"], after["stocks"])
        assert after["history"] == before["history"], (before["history"], after["history"])
        ids = failed_upgrade_events(stream, attempt, str(entered["certificate_id"]))
        held = self.gcp.shell(
            "from iki_server.audit.models import AuditEvent; "
            f"print(AuditEvent.objects.filter(pk__in={ids!r}).count())"
        )
        assert held.strip().splitlines()[-1] == "0", f"the restored database holds {ids}: {held}"
        self.k("delete", "pod", self.ops, "--ignore-not-found", "--wait=false")
        self.phase("recovered as it was", started)

        return ReleaseResult(
            clone=rollback,
            kept=kept,
            evidence=evidence_path,
            manifest=manifest_path,
            restorable_at=restorable_at,
            attempt=attempt,
            v1_digest=self.v1_digest,
            v2_digest=v2_digest,
            chart=self.chart,
            timings=self.timings,
        )


def lab_free(*args: str) -> list[str]:
    """iki-server in the operator pod against the database the pod's own environment names
    (the serving one), with no pool of connections kept for one command."""
    return ["sh", "-c", 'IKI_DB_POOL=false exec iki-server "$@"', "iki-server", *args]


def release_exercise(d: live.Deployment) -> ReleaseResult:
    """B on a stood-up deployment whose image holds compound_stocks 1.0.0
    (compound_stocks_plugin, through Deployment.extra_plugins)."""
    return _Exercise(d).run()
