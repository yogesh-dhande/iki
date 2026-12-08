"""The live recovery test's settings and its second identity (test_gcp_recovery_live.py).

The recovery run (roadmap row 62ah, ADR 0375) works in two projects as two identities: the
source deployment in IKI_GCP_PROJECT as IKI_GCP_TOKEN_COMMAND's identity, as the standard
suite does; and the recovery copies, then the deployment restored from them, in
IKI_GCP_RECOVERY_PROJECT as IKI_GCP_RECOVERY_TOKEN_COMMAND's, the recovery
administrators'. Each identity's tools have a work directory, gcloud configuration and
token of their own: nothing one does runs with the other's credentials. Names and IDs come
from the environment only, never the repository.
"""

import datetime
import gzip
import hashlib
import io
import json
import os
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import iki_live
from PIL import Image
from test_gcp_live import VM_CA_SECRET, Deployment, Gcp, Settings

#: The recovery window, in days, the copies are kept for: the shortest the root takes,
#: since everything locked for it is left behind until it passes.
WINDOW_DAYS = 7
#: A recovery run's names start with this: the shared project's other teams see them as
#: Iki's, and the attach role is named for the run (ikic_..._recovery_attach).
PREFIX = "ikic-"


def run_name(given: str, *, new: bool) -> str:
    """The run's name: given (IKI_GCP_NAME), or ikic-<month><day><hour><minute> in UTC for a
    new run, remembered as the last recovery run for a later look (the cost report)."""
    last = iki_live.REPO / "build" / "gcp-live" / "last-recovery-run"
    if given:
        assert given.startswith(PREFIX), f"a recovery run's name starts with {PREFIX}: {given}"
        return given
    if new:
        name = PREFIX + datetime.datetime.now(datetime.UTC).strftime("%m%d%H%M")
        last.parent.mkdir(parents=True, exist_ok=True)
        last.write_text(name)
        return name
    return last.read_text().strip()


@dataclass(frozen=True)
class RecoverySettings:
    """The source's settings, and the recovery side's: its project, identity, and the name
    of the deployment restored there."""

    source: Settings
    project: str
    token_command: str
    window_days: int = WINDOW_DAYS
    #: The most the recovery side may take, from the declared incident to the plugin job
    #: passing: the recovery time objective it's measured against (A13).
    rto_hours: float = 4.0
    #: The most data a recovery may lose: the vault's PITR target (ADR 0366).
    rpo_minutes: float = 5.0

    @classmethod
    def from_env(cls, *, new: bool = False) -> "RecoverySettings":
        env = os.environ
        name = run_name(env.get("IKI_GCP_NAME", ""), new=new)
        source = replace(_source(name), cap_hours=float(env.get("IKI_GCP_CAP_HOURS", "6.5")))
        recovery = env["IKI_GCP_RECOVERY_PROJECT"]
        assert recovery != source.project, "the recovery project must be another project"
        return cls(
            source=source,
            project=recovery,
            token_command=env["IKI_GCP_RECOVERY_TOKEN_COMMAND"],
        )

    @property
    def restored(self) -> Settings:
        """The deployment restored in the recovery project: the same region (Backup and DR
        restores only to the source's), a name of its own, a work directory of its own."""
        return replace(
            self.source,
            project=self.project,
            name=f"{self.source.name}-r",
            token_command=self.token_command,
            workdir=self.source.workdir / "recovery",
        )

    @property
    def copies(self) -> Settings:
        """The recovery-copies root's: the recovery project, as the recovery identity, in
        the restored deployment's work directory, whose bootstrap keeps both roots' states
        (each under a prefix of its own)."""
        return replace(self.restored, name=self.source.name)


def _source(name: str) -> Settings:
    """The source's settings for a new run named `name`: the standard suite's, from the
    environment, without making a name of its own."""
    previous = os.environ.get("IKI_GCP_NAME")
    os.environ["IKI_GCP_NAME"] = name
    try:
        return Settings.from_env(new=False)
    finally:
        if previous is None:
            del os.environ["IKI_GCP_NAME"]
        else:
            os.environ["IKI_GCP_NAME"] = previous


def recovery_tools(settings: Settings) -> Gcp:
    """Tools for one side: its project, its identity's token, its work directory."""
    return Gcp(settings)


# --- What the run builds from what it finds (checked offline: test_gcp_recovery_helpers.py) ---


def copies_variables(
    rs: RecoverySettings,
    *,
    source_number: str,
    administrator: str,
    source: str,
    vault_lock_time: datetime.datetime,
) -> dict[str, Any]:
    """The recovery-copies root's first phase: unattached, no copy job yet. The recovery
    identity administers; the source's identity may only add escrowed secret versions and
    push released images."""
    return {
        "project_id": rs.project,
        "source_project_id": rs.source.project,
        "source_project_number": source_number,
        "deployment": rs.source.name,
        "region": rs.source.region,
        "window_days": rs.window_days,
        "vault_lock_time": vault_lock_time.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "association_enabled": False,
        "administrators": [administrator],
        "escrow_writers": [source],
        "image_pushers": [source],
    }


def copied_through(listing: str) -> datetime.datetime | None:
    """The newest time the copy job finished a pass from, by its watermarks in the locked
    bucket (recovery_files' complete-through/<started>), from a gcloud storage ls."""
    found = []
    for line in listing.split():
        name = line.rstrip("/").rsplit("/", 1)[-1]
        try:
            when = datetime.datetime.fromisoformat(name)
        except ValueError:
            continue
        if when.tzinfo is not None:
            found.append(when)
    return max(found, default=None)


def lag_points(series: Mapping[str, Any]) -> list[tuple[str, float]]:
    """Cloud Monitoring's points from a timeSeries.list answer: each one's end time and
    reading in seconds, oldest first."""
    found = []
    for one in series.get("timeSeries", []):
        for point in one.get("points", []):
            value = point.get("value", {})
            reading = value.get("doubleValue", value.get("int64Value"))
            if reading is not None:
                found.append((str(point.get("interval", {}).get("endTime", "")), float(reading)))
    return sorted(found)


def since_caught_up(
    points: Sequence[tuple[str, float]], target: float
) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """A new replica's points split where it first caught up (lag within `target`): before,
    its first copy of the database, which no promise covers, as there was no replica yet;
    from then on, what the regional target holds it to. A replica that never caught up
    is held to it throughout."""
    first = next((i for i, (_, lag) in enumerate(points) if lag <= target), 0)
    return list(points[:first]), list(points[first:])


def refused(stderr: str) -> bool:
    """Whether a registry's error is a refusal (no permission, or an immutable tag), not a
    failure of some other kind that would prove nothing. Artifact Registry says "The
    repository has enabled tag immutability" (live run ikic-12080204)."""
    text = stderr.lower()
    return any(word in text for word in ("403", "denied", "forbidden", "immutab"))


def image_name(ref: str) -> str:
    """An image's name, without its registry path, tag or digest."""
    return ref.split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0]


def released_images(
    images: Mapping[str, str], digests: Mapping[str, str], release: Any, plugins: list[str]
) -> dict[str, str]:
    """What a restored deployment runs, by digest, from the source's registries: the
    server the source serves (1.0.0, after the rollback), the 1.1.0 candidate it was
    released with, the workers, and the plugins' environment images."""
    found = {
        "iki-server": f"{images['server']}/iki-server@{digests['server']}",
        "iki-worker": f"{images['worker']}/iki-worker@{digests['worker']}",
        "iki-worker-base": f"{images['worker']}/iki-worker-base@{digests['worker-base']}",
    }
    if release is not None:
        found["iki-server-candidate"] = f"{images['server']}/iki-server@{release.v2_digest}"
    for ref in plugins:
        assert "@sha256:" in ref, f"{ref} isn't pinned by its digest"
        found[image_name(ref)] = ref
    return found


def aliased(ref: str, aliases: Mapping[str, str]) -> str:
    """Where an image pinned in a source registry is kept in the recovery registry: the same
    path under it, as the chart's images.registryAliases reads it."""
    for source, target in aliases.items():
        if ref.startswith(f"{source}/"):
            return target + ref[len(source) :]
    raise AssertionError(f"{ref} isn't in any of the source's registries: {sorted(aliases)}")


def succeeded_backup(backups: Sequence[Mapping[str, Any]]) -> str | None:
    """The newest backup in the vault that's complete, or None yet."""
    done = [b for b in backups if b.get("state") in ("ACTIVE", "SUCCEEDED")]
    if not done:
        return None
    return str(max(done, key=lambda b: str(b.get("createTime", "")))["name"])


def data_source_for(sources: Sequence[Mapping[str, Any]], instance: str) -> str:
    """The vault's data source for the source's instance."""
    found = [
        str(s["name"])
        for s in sources
        if str(s.get("dataSourceGcpResource", {}).get("gcpResourcename", "")).endswith(
            f"/instances/{instance}"
        )
    ]
    assert len(found) == 1, f"no single data source in the vault for {instance}: {sources}"
    return found[0]


def fence_accounts(
    node_pools: Sequence[Mapping[str, Any]], vm_tier: Mapping[str, Any] | None
) -> list[str]:
    """The service accounts whose machines the fence cuts off: every node pool's and the
    VM tier's."""
    found = {str(p["config"]["serviceAccount"]) for p in node_pools}
    if vm_tier:
        found.add(str(vm_tier["service_account"]))
    assert found and all("@" in a for a in found), found
    return sorted(found)


def fence_rule_args(rule: str, network: str, accounts: list[str]) -> list[str]:
    """gcloud's arguments for the fence: deny every egress from those machines, ahead of
    every other rule. It only takes away."""
    return [
        "compute",
        "firewall-rules",
        "create",
        rule,
        f"--network={network}",
        "--direction=EGRESS",
        "--action=DENY",
        "--rules=all",
        "--destination-ranges=0.0.0.0/0",
        "--priority=0",
        f"--target-service-accounts={','.join(accounts)}",
        "--description=Live recovery test: the source fenced at the declared incident",
    ]


def restored_deployment(
    rs: RecoverySettings, tools: Gcp, suite_version: str, since: datetime.datetime
) -> Deployment:
    """The restored deployment, as the standard suite sees a deployment. It has no stand-up
    of its own, so its work directory gets the window the standard checks read its cloud
    activity from (gcp-window.json), from when the restore began. Without it, the VM-tier
    check failed after its run had passed (live run ikic-12081544)."""
    r = rs.restored
    r.workdir.mkdir(parents=True, exist_ok=True)
    (r.workdir / "gcp-window.json").write_text(json.dumps({"start": since.isoformat()}))
    return Deployment(
        cloud="gcp",
        name=r.name,
        workdir=r.workdir,
        tools=tools,
        suite_version=suite_version,
        settings=r,
    )


def restored_variables(
    base: Mapping[str, Any],
    *,
    instance: str,
    point_in_time: str,
    data_source: str,
    source_bucket: str,
    source_registries: list[str],
    registry: Mapping[str, str],
) -> dict[str, Any]:
    """The restored deployment's production root: the standard variables, restoring from
    the vault, reading the source's records from its own bucket and the source's images
    from the recovery registry, with no DR replica (the run measures the source's)."""
    found = dict(base)
    found.update(
        restored_database={
            "instance": instance,
            "point_in_time": point_in_time,
            "data_source": data_source,
        },
        restored_files=source_bucket,
        restored_images={
            "repository": registry["repository"],
            "aliases": dict.fromkeys(source_registries, registry["url"]),
        },
        database_replica=False,
        image_writers=[],
    )
    return found


def restored_chart_values(registry: str, digests: Mapping[str, str]) -> dict[str, Any]:
    """The restored deployment's live values: the standard suite's, on the source's images
    from the recovery registry, by the digests the source ran."""
    return {
        "environment": "gcp-live",
        "image": {"repository": f"{registry}/iki-server", "digest": digests["server"]},
        "plugins": {"allowLocal": True},
        "web": {
            "replicas": 2,
            "autoscaling": {"minReplicas": 2},
            "podDisruptionBudget": {"minAvailable": 1},
        },
        "tasks": {"replicas": 1},
        "egressProxy": {"replicas": 1},
        "containerTier": {
            "workerImage": {
                "repository": f"{registry}/iki-worker-base",
                "digest": digests["worker-base"],
            }
        },
        "vmTier": {"caSecret": {"name": VM_CA_SECRET, "key": "ca.crt"}},
        "backendWorkers": {
            "enabled": True,
            "image": {"repository": f"{registry}/iki-worker", "digest": digests["worker"]},
            "registrationToken": {"existingSecret": "iki-backend-worker-token", "key": "token"},
            "caSecret": {"name": "iki-test-ca", "key": "ca.crt"},
            "replicas": 1,
        },
    }


#: The Kubernetes service account the restore of files runs as: one Workload Identity lets
#: act as the server's Google identity (the maintenance pods'), made for the Job and deleted
#: after it, before the chart makes its own.
FILES_ACCOUNT = "iki-maintenance"


def files_job(image: str, args: list[str]) -> dict[str, Any]:
    """recovery_files in a Job of the restored cluster, as its server's Google identity
    (the maintenance pods' Kubernetes service account), with nothing else mounted."""
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": "iki-recover-files", "namespace": "iki"},
        "spec": {
            "backoffLimit": 0,
            "template": {
                "spec": {
                    "serviceAccountName": FILES_ACCOUNT,
                    "restartPolicy": "Never",
                    "securityContext": {
                        "runAsNonRoot": True,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "volumes": [{"name": "tmp", "emptyDir": {}}],
                    "containers": [
                        {
                            "name": "restore",
                            "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],  # noqa: S108 - its own emptyDir
                            "image": image,
                            "command": ["python", "-m", "iki_server.core.recovery_files", *args],
                            "securityContext": {
                                "allowPrivilegeEscalation": False,
                                "readOnlyRootFilesystem": True,
                                "capabilities": {"drop": ["ALL"]},
                            },
                        }
                    ],
                }
            },
        },
    }


def one_off_job(
    deployment: Mapping[str, Any], name: str, container: str, args: list[str]
) -> dict[str, Any]:
    """The runbook's one-off Job: the Deployment's template (identity, environment, network
    policy), its one container running only `args`, no probes."""
    template = json.loads(json.dumps(deployment["spec"]["template"]))
    spec = template["spec"]
    spec["restartPolicy"] = "Never"
    spec.pop("initContainers", None)
    kept = []
    for one in spec["containers"]:
        if one["name"] != container:
            continue
        for key in ("startupProbe", "livenessProbe", "readinessProbe", "lifecycle", "ports"):
            one.pop(key, None)
        one["args"] = list(args)
        kept.append(one)
    assert len(kept) == 1, f"the Deployment has no {container} container"
    spec["containers"] = kept
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": "iki"},
        "spec": {"backoffLimit": 0, "template": template},
    }


def newest_markers_code(records: list[str], files: list[str]) -> str:
    """Python for iki-server shell on the restored deployment: the newest of the markers
    it holds, records and files, by the database's own clock, and those written more than
    a minute before the newest held that it lacks (a gap the point in time can't explain)."""
    return f"""
import json
from datetime import timedelta
from iki_server.entities.models import Entity
from iki_server.files.models import File
records = {records!r}
files = {files!r}
held = dict(Entity.objects.filter(id__in=records).values_list("id", "created_at"))
held_files = dict(File.objects.filter(id__in=files).values_list("id", "created_at"))
newest = max(held.values())
newest_file = max(held_files.values()) if held_files else None
held_ids = {{str(k): v for k, v in held.items()}}
last = max((i for i, r in enumerate(records) if r in held_ids), default=-1)
missing = [r for r in records[:last] if r not in held_ids]
print(json.dumps({{"record": newest.isoformat(), "file": newest_file and newest_file.isoformat(),
                  "held": len(held), "missing_before": missing}}))
"""


def measured(
    *,
    incident: str,
    newest_record_at: str,
    newest_file_at: str | None,
    recovered_at: str,
    rpo_seconds: int,
    rto_seconds: int,
) -> dict[str, Any]:
    """What record_restore_drill --measured takes (recovery.Measured): data lost from the
    incident back to the older of the newest record and file held, time taken from the
    incident to the first plugin job passing."""
    at = datetime.datetime.fromisoformat
    incident_at = at(incident)
    held = [at(newest_record_at)] + ([at(newest_file_at)] if newest_file_at else [])
    return {
        "incident_at": incident_at.isoformat(),
        "restored_to": incident_at.isoformat(),
        "newest_record_at": newest_record_at,
        "newest_file_at": newest_file_at,
        "recovered_at": recovered_at,
        "data_lost_seconds": round((incident_at - min(held)).total_seconds(), 3),
        "time_taken_seconds": round((at(recovered_at) - incident_at).total_seconds(), 3),
        "rpo_seconds": rpo_seconds,
        "rto_seconds": rto_seconds,
    }


def local_state(root: Path) -> None:
    """A copy of a root that plans with local state and no state encryption, for the
    preflight: its backend overridden, its encryption block taken out."""
    (root / "preflight_override.tf").write_text('terraform {\n  backend "local" {}\n}\n')
    for path in root.glob("*.tf"):
        text = path.read_text()
        start = text.find("  encryption {")
        if start < 0:
            continue
        depth, end = 0, start
        while True:
            if text[end] == "{":
                depth += 1
            elif text[end] == "}":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        path.write_text(text[:start] + text[end + 1 :])


def copies_name(rs: RecoverySettings) -> str:
    """The recovery-copies root's name for its key ring, vault, plan and association."""
    return f"{rs.source.name}-recovery"


def predicted_copies(rs: RecoverySettings, administrator: str) -> dict[str, Any]:
    """The copies root's source_configuration before it's applied, by its names, for the
    preflight's plan of the source root."""
    s, name = rs.source, copies_name(rs)
    ring = f"projects/{rs.project}/locations/{s.region}/keyRings/{name}"
    replicator = f"{s.name[:15]}-copy-{hashlib.sha256(s.name.encode()).hexdigest()[:8]}"
    return {
        "project_id": rs.project,
        "window_days": rs.window_days,
        "files_bucket": f"{name}-{rs.project}",
        "file_reader": f"serviceAccount:{replicator}@{rs.project}.iam.gserviceaccount.com",
        "database_key": f"{ring}/cryptoKeys/database",
        "vault": f"projects/{rs.project}/locations/{s.region}/backupVaults/{name}",
        "plan": f"projects/{rs.project}/locations/{s.region}/backupPlans/{name}",
        "vault_service_account": f"vault-preflight@{rs.project}.iam.gserviceaccount.com",
        "administrators": [administrator],
    }


def predicted_registry(rs: RecoverySettings) -> dict[str, str]:
    s, name = rs.source, f"{copies_name(rs)}-images"
    return {
        "repository": f"projects/{rs.project}/locations/{s.region}/repositories/{name}",
        "url": f"{s.region}-docker.pkg.dev/{rs.project}/{name}",
    }


# --- The lab's files --------------------------------------------------------------------------

_BASES = bytes(b"ACGT"[i % 4] for i in range(256))
_QUALITIES = bytes(ord("#") + i % 40 for i in range(256))  # Phred+33, Q2 to Q41


def lab_files() -> dict[str, bytes]:
    """What a lab adds before the incident, each a real file of its kind, since Iki checks
    a file's bytes against its type: a plate map, a gel image (a 16-bit TIFF, about 1 MiB)
    and a run's reads (gzipped FASTQ, over 7 MiB, so it goes up in several parts)."""
    rows = ["well,sample,dilution"]
    rows += [
        f"{row}{column},S-{(ord(row) - ord('A')) * 12 + column:03d},1:{10 ** (column % 4)}"
        for row in "ABCDEFGH"
        for column in range(1, 13)
    ]
    side = 725
    gel = io.BytesIO()
    Image.frombytes("I;16", (side, side), os.urandom(side * side * 2)).save(gel, format="TIFF")
    reads = b"".join(
        b"@RUN01.%d %d length=150\n%s\n+\n%s\n"
        % (n, n, os.urandom(150).translate(_BASES), os.urandom(150).translate(_QUALITIES))
        for n in range(1, 45_001)
    )
    return {
        "plate-map.csv": ("\n".join(rows) + "\n").encode(),
        "gel.tif": gel.getvalue(),
        "run.fastq.gz": gzip.compress(reads, mtime=0),
    }


_AMINO_ACIDS = "ACDEFGHIKLMNPQRSTVWY"


def marker_peptide() -> str:
    """A 40-residue peptide, as from a synthetic library: new each time, since a protein is
    its sequence and the same one again is the record the project has of it already."""
    return "M" + "".join(secrets.choice(_AMINO_ACIDS) for _ in range(39))


def duration_seconds(text: str) -> int:
    """A duration as Google's APIs give it ("604800s") or as gcloud prints it ("P7D")."""
    if text.endswith("s") and not text.startswith("P"):
        return round(float(text[:-1]))
    found = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?", text)
    assert found and text not in ("P", "PT"), f"not a duration: {text!r}"
    days, hours, minutes, seconds = (float(g or 0) for g in found.groups())
    return round(((days * 24 + hours) * 60 + minutes) * 60 + seconds)


def backup_busy(stderr: str) -> bool:
    """Backup and DR's refusal to queue another backup while one runs: retried, not failed."""
    return "code=409" in stderr and "unable to queue the operation" in stderr
