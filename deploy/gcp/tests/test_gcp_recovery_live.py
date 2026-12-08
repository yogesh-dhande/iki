"""The live recovery test on Google Cloud (roadmap row 62ah, ADRs 0344, 0349, 0373 and 0375).

One run proves recovery end to end, in two projects as two identities
(gcp_recovery.RecoverySettings): the source deployment in IKI_GCP_PROJECT, and the recovery
copies, then a deployment restored from them, in IKI_GCP_RECOVERY_PROJECT as its
administrators. In order:

1. The recovery administrators make the copies' first phase (keys, locked bucket, vault and
   plan, escrow, the add-only recovery registry); the source stands up encrypted with the
   copies' database key, with its DR replica, and escrows its secrets. The standard
   suite's checks run on it (imported below), so a pass is also GCP's release-gate run.
2. The source's identity can't delete or shorten the copies, nor rewrite the images kept
   there; the recovery identity can't use the source's keys.
3. G1+: the DR replica's lag is measured against the 5-minute regional target, not
   promoted.
4. B, the release exercise: an upgrade from a verified point, a defect found, and a
   rollback to the recorded point through restored_database (gcp_release_exercise).
5. The recovery administrators push the released images, attach the backup plan to the
   instance the source now serves from, and a backup is taken into the vault.
6. A lab's work and markers (a record every 30 s, a file every minute) run until the
   incident is declared; then the source is fenced, in Kubernetes and by a firewall rule.
7. Using only the recovery identity: the network and keys, a vault point-in-time restore
   into the restored deployment's network under its own key, the locked file versions at
   the cutoff, the escrowed secrets, the chart in verification mode, check_restore over
   every file, reconciliation, a rebuild of the volume checked against its record
   (check_restore --volumes), a backend run and a VM-tier run that reads it.
8. Data lost and time taken, against the targets, recorded with record_restore_drill.
9. Both projects torn down; what the copies' retention locks is left, with a day-8
   follow-up written and noted in the local ledger.

It bills both projects: estimate first (make gcp-live-cost ESTIMATE=1 RECOVERY=1). Run with
make check-gcp-recovery-live, or with IKI_GCP_PREFLIGHT=1 for the $0 preflight, which goes
through the same controller and plans every root against the real projects without making
anything.
"""

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import gcp_cost
import gcp_recovery
import gcp_recovery_inventory as rinv
import gcp_recovery_locks
import gcp_release_exercise
import iki_live
import pytest
import requests
import test_gcp_live as live
import yaml
from gcp_recovery import RecoverySettings
from iki_live import REPO, Iki, until

# The standard suite's fixtures, with this module's deployment.
from test_gcp_live import admin, compute_admin, iki, project, setup_build  # noqa: F401

#: The standard suite's checks run on the source first, in its order, so a pass here is
#: also GCP's release-gate run: every one but its teardown, which comes last here, for both
#: projects. Taken as the suite defines them, so a check added there runs here too.
STANDARD = [
    name
    for name, check in vars(live).items()
    if name.startswith("test_")
    and callable(check)
    and name != "test_tearing_down_leaves_only_what_google_cloud_keeps"
]
globals().update({name: getattr(live, name) for name in STANDARD})

pytestmark = pytest.mark.gcp_live

#: Bumped when what this suite checks beyond the standard suite changes. A passing run is
#: recorded as the standard suite's version, which it runs whole, of the variant
#: recovery=<this>: it counts as GCP's release-gate run.
SUITE_VERSION = "1"
OPERATOR = "live-recovery-harness"
#: crane, to copy images between registries by digest (go-containerregistry's release,
#: checked against its published SHA-256).
CRANE = (
    "https://github.com/google/go-containerregistry/releases/download/v0.22.1/"
    "go-containerregistry_Linux_x86_64.tar.gz",
    "0ab7a1d6932a213aed964ce97666c3077fe691c8606413674a8b3e0b9ec4cda0",
)
#: Backup and DR takes a vault's lock time between 1 and 30 days ahead: the copies' vault
#: locks the day after the run. Until then Backup Health says so (A1, attached).
VAULT_LOCK_DELAY = datetime.timedelta(days=1, hours=1)
#: How long the markers run after the vault's backup before the incident is declared.
MARKER_MINUTES = 8
#: The regional promise on Google Cloud: a promoted DR replica loses at most 5 minutes.
REGIONAL_TARGET_SECONDS = 300
#: Where commands in a pod write what is read back.
POD_TMP = "/tmp"  # noqa: S108 - in the pod, which only the run uses


# --- The two sides ---------------------------------------------------------------------------


@dataclass
class Both:
    """The two projects' inventories, written side by side."""

    source: live.Inventory
    recovery: live.Inventory

    # The standard teardown reads the source project's listings and grants.
    @property
    def listings(self) -> dict[str, set[str]]:
        return self.source.listings

    @property
    def bindings(self) -> set[tuple[str, str]]:
        return self.source.bindings

    def write(self, path: Path) -> None:
        self.source.write(path)
        self.recovery.write(path.with_name(path.name.replace("gcp-", "gcp-recovery-", 1)))


@dataclass
class Markers:
    """The lab's markers until the incident: a new protein every MARKER_RECORD seconds and a
    small file every MARKER_FILE, each as the API returned it (IDs, names), written from a
    thread of their own. A write that fails is kept as an error: the run fails on it."""

    admin: Iki
    project: dict[str, Any]
    records: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    RECORD = 30
    FILE = 60

    def start(self) -> None:
        self.thread = threading.Thread(target=self._write, daemon=True)
        self.thread.start()

    def _write(self) -> None:
        tick = 0
        while not self.stop.is_set():
            try:
                # A protein is its sequence: the same one again is the project's record
                # of it already (200, reused), so each marker is a peptide of its own.
                made = self.admin.api(
                    "POST",
                    "/entities",
                    {
                        "type": "iki/protein.Protein",
                        "project": self.project["id"],
                        "values": {"sequence": gcp_recovery.marker_peptide()},
                    },
                )
                assert made.status_code == 201, made.text[:300]
                record = made.json()
                assert not record.get("reused") and record["id"] not in self.records, record
                self.records.append(record["id"])
                if tick % (self.FILE // self.RECORD) == 0:
                    body = f"marker {len(self.files)} at {time.time()}\n".encode()
                    self.files.append(upload(self.admin, self.project, f"marker-{tick}.txt", body))
            except Exception as error:  # kept, and failed on by the incident's check
                self.errors.append(repr(error))
            tick += 1
            self.stop.wait(self.RECORD)

    def end(self) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=120)


@dataclass
class RecoveryDeployment(live.Deployment):
    recovery: RecoverySettings = None  # type: ignore[assignment]
    #: The recovery administrators' tools: the copies root and the restored deployment.
    side: live.Gcp = None  # type: ignore[assignment]
    #: The restored deployment, seen as the standard suite sees a deployment.
    restored: live.Deployment | None = None
    #: What the run measured and decided, for its evidence (evidence.json).
    facts: dict[str, Any] = field(default_factory=dict)
    copies: dict[str, Any] = field(default_factory=dict)
    markers: Markers | None = None
    release: Any = None

    @property
    def rs(self) -> RecoverySettings:
        return self.recovery

    def inventory(self) -> Both:  # type: ignore[override]
        # The recovery side's tools run in their own work directory, inside the run's.
        self.side.root.mkdir(parents=True, exist_ok=True)
        if self.side.token.refresher is None:
            self.side.token.start()
        return Both(
            live.inventory(self.gcp, self.settings),
            rinv.recovery_inventory(self.side, self.rs),
        )

    def preconditions(self) -> None:
        assert isinstance(self.before, Both)
        live.check_preconditions(self.gcp, self.settings, self.before.source)
        check_recovery_preconditions(self)

    def leftovers(self, before: Both, after: Both) -> list[str]:  # type: ignore[override]
        return [
            *live.leftovers(before.source, after.source, self.settings),
            *rinv.recovery_leftovers(before.recovery, after.recovery, self.rs),
            *rinv.source_grants_left(self.gcp, self.rs, before.source.bindings),
        ]

    def teardown_steps(self) -> list[tuple[str, Callable[[], object]]]:
        r = self.rs.restored
        return [
            ("the markers", lambda: self.markers.end() if self.markers else None),
            ("the source's fence, lifted", lambda: rinv.delete_fence(self.gcp, self.rs)),
            *rinv.recovery_teardown_steps(self.gcp, self.side, self.side, self.rs),
            (
                "the restored deployment's internal certificate",
                lambda: self.side.run(
                    "gcloud",
                    "compute",
                    "ssl-certificates",
                    "delete",
                    r.certificate,
                    "--region",
                    r.region,
                    "--project",
                    r.project,
                    "--quiet",
                    check=False,
                ),
            ),
            *super().teardown_steps(),
        ]

    def tear_down(self) -> list[str]:
        problems = super().tear_down()
        if isinstance(self.after, Both) and not getattr(self, "_followed_up", False):
            self._followed_up = True
            script, due = rinv.followup(self.rs, self.after.recovery)
            ledger = rinv.record_followup(self.rs, due, script)
            self.facts["followup"] = {"script": str(script), "due": due.isoformat()}
            sys.stdout.write(
                f"\nDay-8 follow-up: {script}, due {due.isoformat()} (noted in {ledger})\n"
            )
            # The vault's lock takes effect after the run: its own check is due then.
            locked = rinv.locked_left(self.after.recovery, "backup vaults", self.rs)
            if locked and (lock_due := gcp_recovery_locks.due(self.rs)):
                gcp_recovery_locks.record_due(self.rs, lock_due)
                self.facts["lock_check_due"] = lock_due.isoformat()
                sys.stdout.write(f"Day-2 locks check due {lock_due.isoformat()} (in {ledger})\n")
        return problems

    def cost_report(self, start: datetime.datetime) -> str:
        text = live.cost_report(self, start)
        source = self.cost_usd
        try:
            text += "\n" + recovery_cost_report(self, start)
        except Exception as error:
            text += f"\nThe recovery project's cost report failed: {error!r}\n"
        finally:
            self.side.stop()
        if source is not None and self.facts.get("recovery_cost_usd") is not None:
            self.cost_usd = source + self.facts["recovery_cost_usd"]
        write_evidence(self)
        return text

    def production_variables(self, state_key: str, writers: list[str]) -> dict[str, Any]:
        found = super().production_variables(state_key, writers)
        found["recovery_copies"] = make_copies(self)
        # Point-in-time recovery as long as the copies keep it, as the root requires.
        found["database_backup_retention_days"] = self.rs.window_days
        # G1+: the DR replica, measured, not promoted.
        found["database_replica"] = True
        return found

    def extra_plugins(self, work: Path) -> dict[str, Path]:
        return {gcp_release_exercise.PLUGIN: gcp_release_exercise.compound_stocks_plugin(work)}

    def stand_up(self) -> None:
        super().stand_up()
        escrow_secrets(self)


def recovery_cost_report(d: RecoveryDeployment, start: datetime.datetime) -> str:
    """The recovery project's side of the run, at list prices, as the source's is."""
    r = d.rs.restored
    end = datetime.datetime.now(datetime.UTC)
    tfvars = r.workdir / "deploy/gcp/production/terraform.tfvars.json"
    variables = json.loads(tfvars.read_text()) if tfvars.exists() else {}
    window = gcp_cost.Window(r.project, r.name, r.region, start, end)
    result = gcp_cost.report(d.side, window, variables, {}, r.workdir / "skus")
    d.facts["recovery_cost_usd"] = result.total
    return gcp_cost.write(result, r.workdir)


def write_evidence(d: RecoveryDeployment) -> None:
    (d.workdir / "evidence.json").write_text(json.dumps(d.facts, indent=1, default=str))


# --- Before anything is made -------------------------------------------------------------------


def check_recovery_preconditions(d: RecoveryDeployment) -> None:
    """The recovery side is a project of its own, reached as another identity, with nothing
    of this run in it yet; and crane is to hand."""
    rs, side = d.rs, d.side
    assert isinstance(d.before, Both)
    side.gcloud("projects", "describe", rs.project, "--format=value(projectId)")
    me, them = side.identity(), d.gcp.identity()
    assert me and them and me != them, "the recovery side must be another identity"
    d.facts["identities"] = "two"
    taken = [
        line
        for found in d.before.recovery.listings.values()
        for line in found
        if line.startswith(f"{rs.source.name}-")
    ]
    assert not taken, f"{rs.source.name}'s resources already exist there: {taken[:10]}"
    crane(d)


def crane(d: RecoveryDeployment) -> Path:
    """crane, from go-containerregistry's release, its archive checked by SHA-256."""
    found = d.workdir / "bin" / "crane"
    if found.exists():
        return found
    found.parent.mkdir(parents=True, exist_ok=True)
    url, sha = CRANE
    archive = requests.get(url, timeout=300)
    archive.raise_for_status()
    assert hashlib.sha256(archive.content).hexdigest() == sha, "crane's archive isn't the release's"
    tgz = found.parent / "crane.tar.gz"
    tgz.write_bytes(archive.content)
    with tarfile.open(tgz) as tar:
        member = tar.getmember("crane")
        out = tar.extractfile(member)
        assert out is not None
        found.write_bytes(out.read())
    found.chmod(0o755)
    tgz.unlink()
    return found


def member(email: str) -> str:
    return f"serviceAccount:{email}" if email.endswith(".gserviceaccount.com") else f"user:{email}"


# --- The copies' first phase, before the source stands up -----------------------------------


def make_copies(d: RecoveryDeployment) -> dict[str, Any]:
    """As the recovery administrators: their state's bucket (the bootstrap, shared later by
    the restored deployment's root), then the copies root unattached. Returns what the
    source root is given as recovery_copies."""
    rs, side = d.rs, d.side
    r = rs.restored
    work = r.workdir
    shutil.copytree(
        REPO / "deploy" / "gcp",
        work / "deploy" / "gcp",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(".terraform", "*.tfstate*", "terraform.tfvars*"),
    )
    boot = (
        "-var",
        f"project_id={r.project}",
        "-var",
        f"name={r.name}",
        "-var",
        f"location={r.multi_region}",
        "-var",
        f"labels={json.dumps(r.labels)}",
    )
    side.tofu("bootstrap", "init", "-input=false", "-lockfile=readonly", log="bootstrap.log")
    side.tofu("bootstrap", "apply", "-input=false", "-auto-approve", *boot, log="bootstrap.log")
    backend = side.run(
        "tofu", "-chdir=deploy/gcp/bootstrap", "output", "-raw", "backend_hcl"
    ).stdout
    for root in ("recovery-copies", "production"):
        (work / "deploy/gcp" / root / "backend.hcl").write_text(backend)
    d.facts["recovery_state_key"] = side.run(
        "tofu", "-chdir=deploy/gcp/bootstrap", "output", "-raw", "state_kms_key"
    ).stdout
    number = d.gcp.gcloud(
        "projects", "describe", rs.source.project, "--format=value(projectNumber)"
    ).strip()
    lock = datetime.datetime.now(datetime.UTC) + VAULT_LOCK_DELAY
    d.copies = gcp_recovery.copies_variables(
        rs,
        source_number=number,
        administrator=member(side.identity()),
        source=member(d.gcp.identity()),
        vault_lock_time=lock,
    )
    apply_copies(d)
    configuration = json.loads(
        side.run(
            "tofu", "-chdir=deploy/gcp/recovery-copies", "output", "-json", "source_configuration"
        ).stdout
    )
    return dict(configuration)


def apply_copies(d: RecoveryDeployment) -> None:
    side = d.side
    tfvars = d.rs.restored.workdir / "deploy/gcp/recovery-copies/terraform.tfvars.json"
    tfvars.write_text(json.dumps(d.copies, indent=1))
    side.tofu(
        "recovery-copies",
        "init",
        "-input=false",
        "-lockfile=readonly",
        "-backend-config=backend.hcl",
        log="copies.log",
    )
    side.tofu("recovery-copies", "apply", "-input=false", "-auto-approve", log="copies.log")


def copies_output(d: RecoveryDeployment, name: str) -> Any:
    return json.loads(
        d.side.run("tofu", "-chdir=deploy/gcp/recovery-copies", "output", "-json", name).stdout
    )


def escrow_secrets(d: RecoveryDeployment) -> None:
    """As the source's administrators: the source's secrets into the escrow, add-only."""
    escrow = copies_output(d, "escrow")
    d.gcp.run(
        "deploy/gcp/scripts/escrow-secrets.sh",
        d.settings.project,
        d.settings.name,
        escrow["project"],
        escrow["prefix"],
        timeout=600,
    )


# --- The checks --------------------------------------------------------------------------------


def granted(token: str, url: str, permissions: list[str]) -> set[str]:
    """Which of permissions the token's identity holds on a resource: its
    testIamPermissions, by POST (KMS, Backup and DR, Resource Manager) or GET (Storage)."""
    headers = {"Authorization": f"Bearer {token}"}
    if url.startswith("https://storage.googleapis.com/"):
        answer = requests.get(
            url, headers=headers, params=[("permissions", p) for p in permissions], timeout=60
        )
    else:
        answer = requests.post(url, headers=headers, json={"permissions": permissions}, timeout=60)
    # Asking needs no permission: a refusal to answer proves nothing, so it fails the check.
    assert answer.status_code == 200, f"{url}: HTTP {answer.status_code} {answer.text[:300]}"
    return set(answer.json().get("permissions", []))


#: What would let anyone delete or shorten the vault's plan, the vault or its backups,
#: asked of the recovery project.
BACKUP_PROJECT_PERMISSIONS = [
    "backupdr.backupPlans.delete",
    "backupdr.backupPlans.update",
    "backupdr.backupVaults.delete",
    "backupdr.backupVaults.update",
    "backupdr.bvbackups.delete",
    "backupdr.bvbackups.update",
]


def test_the_sources_identity_cannot_delete_or_shorten_the_recovery_copies(
    deployment: RecoveryDeployment,
) -> None:
    """A1: what the source's credentials can do to the copies, asked of IAM itself."""
    d = deployment
    token = d.gcp.access_token()
    configuration = copies_output(d, "source_configuration")
    bucket = configuration["files_bucket"]
    held = granted(
        token,
        f"https://storage.googleapis.com/storage/v1/b/{bucket}/iam/testPermissions",
        [
            "storage.buckets.delete",
            "storage.buckets.update",
            "storage.objects.delete",
            "storage.objects.update",
            "storage.buckets.setIamPolicy",
        ],
    )
    assert not held, f"the source's identity can change the locked bucket: {held}"
    # The vault answers for its own permissions only (asked others, it refuses the
    # question); plans have no testIamPermissions, so theirs, and the backups', are asked
    # of the recovery project, where a role holding them would be granted.
    vault = configuration["vault"]
    held = granted(
        token,
        f"https://backupdr.googleapis.com/v1/{vault}:testIamPermissions",
        ["backupdr.backupVaults.delete", "backupdr.backupVaults.update"],
    )
    assert not held, f"the source's identity can change the vault: {held}"
    held = granted(
        token,
        f"https://cloudresourcemanager.googleapis.com/v1/projects/{d.rs.project}:testIamPermissions",
        BACKUP_PROJECT_PERMISSIONS,
    )
    assert not held, f"the source's identity can change the copies in their project: {held}"
    key_ring = configuration["database_key"].rsplit("/cryptoKeys/", 1)[0]
    for key in ("files", "database", "vault", "escrow", "images"):
        held = granted(
            token,
            f"https://cloudkms.googleapis.com/v1/{key_ring}/cryptoKeys/{key}:testIamPermissions",
            [
                "cloudkms.cryptoKeyVersions.destroy",
                "cloudkms.cryptoKeys.update",
                "cloudkms.cryptoKeys.setIamPolicy",
            ],
        )
        assert not held, f"the source's identity can change the {key} key: {held}"


def test_the_recovery_identity_cannot_use_the_sources_keys(deployment: RecoveryDeployment) -> None:
    """A5: the restore is made with the recovery side's keys alone."""
    d = deployment
    s = d.settings
    token = d.side.access_token()
    rings = d.gcp.gcloud_json("kms", "keyrings", "list", "--location", s.region)
    rings += d.gcp.gcloud_json("kms", "keyrings", "list", "--location", s.dr_region)
    rings += d.gcp.gcloud_json("kms", "keyrings", "list", "--location", s.multi_region)
    ours = [
        r["name"]
        for r in rings
        if (short := r["name"].rsplit("/", 1)[-1]) == s.name or short.startswith(f"{s.name}-")
    ]
    assert ours, "the source has no key rings of its own"
    keys = [
        k["name"]
        for ring in ours
        for k in d.gcp.gcloud_json(
            "kms",
            "keys",
            "list",
            "--keyring",
            ring.rsplit("/", 1)[-1],
            "--location",
            ring.split("/")[3],
        )
    ]
    for key in keys:
        held = granted(
            token,
            f"https://cloudkms.googleapis.com/v1/{key}:testIamPermissions",
            [
                "cloudkms.cryptoKeyVersions.useToDecrypt",
                "cloudkms.cryptoKeyVersions.useToEncrypt",
                "cloudkms.cryptoKeys.get",
            ],
        )
        assert not held, f"the recovery identity can use the source's {key}: {held}"
    d.facts["source_keys_checked"] = len(keys)


def test_the_dr_replica_keeps_within_the_regional_target(deployment: RecoveryDeployment) -> None:
    """G1+: Cloud SQL's own reading of the DR replica's lag over the run so far, against the
    5-minute regional target. Measured only: promoting is irreversible, and not needed."""
    d = deployment
    s = d.settings
    replica = d.gcp.output("database_replica").strip()
    assert replica, "the source has no DR replica"
    points = until(
        "Cloud Monitoring's replica lag points",
        lambda: replica_lag(d.gcp, s.project, replica, minutes=60) or None,
        900,
        every=60,
    )
    # The replica was made with the source: its first point is its first copy. Recorded,
    # and held to the target from the point it first caught up.
    seeding, held = gcp_recovery.since_caught_up(points, REGIONAL_TARGET_SECONDS)
    lags = [lag for _, lag in held]
    worst = max(lags)
    d.facts["replica_lag_seconds"] = {
        "points": len(lags),
        "max": worst,
        "median": sorted(lags)[len(lags) // 2],
        "from": held[0][0],
        "first_copy": [{"at": at, "seconds": lag} for at, lag in seeding],
    }
    assert worst <= REGIONAL_TARGET_SECONDS, (
        f"the DR replica lagged {worst} s, beyond the 5-minute target: {held}"
    )


def replica_lag(
    gcp: live.Gcp, where: str, replica: str, *, minutes: int
) -> list[tuple[str, float]]:
    end = datetime.datetime.now(datetime.UTC)
    start = end - datetime.timedelta(minutes=minutes)
    answer = requests.get(
        f"https://monitoring.googleapis.com/v3/projects/{where}/timeSeries",
        headers={"Authorization": f"Bearer {gcp.access_token()}"},
        params={
            "filter": (
                'metric.type = "cloudsql.googleapis.com/database/replication/replica_lag" '
                f'AND resource.labels.database_id = "{where}:{replica}"'
            ),
            "interval.startTime": start.isoformat().replace("+00:00", "Z"),
            "interval.endTime": end.isoformat().replace("+00:00", "Z"),
        },
        timeout=60,
    )
    assert answer.status_code == 200, f"replica lag: HTTP {answer.status_code} {answer.text[:300]}"
    return gcp_recovery.lag_points(answer.json())


def test_a_failed_upgrade_rolls_back_to_its_verified_point(deployment: RecoveryDeployment) -> None:
    """B: the release exercise on the live source (gcp_release_exercise)."""
    d = deployment
    d.release = gcp_release_exercise.release_exercise(d)
    d.facts["release_exercise"] = d.release.timings


def test_the_recovery_administrators_keep_the_released_images_add_only(
    deployment: RecoveryDeployment,
) -> None:
    """The source's release identity pushes the released images into the recovery registry
    by digest; it can't move a tag there, nor delete an image."""
    d = deployment
    images = copies_output(d, "images")
    pushed = push_images(d, images["url"])
    d.facts["images_pushed"] = sorted(pushed)
    tool = str(crane(d))
    server = pushed["iki-server"]
    other = pushed["iki-server-candidate"]
    tagged = crane_as(d, d.gcp, tool, "tag", server, "released", check=False)
    assert tagged.returncode == 0, f"tagging once is allowed: {tagged.stderr[-500:]}"
    moved = crane_as(d, d.gcp, tool, "tag", other, "released", check=False)
    assert moved.returncode != 0, "the source's identity moved a tag in the recovery registry"
    assert gcp_recovery.refused(moved.stderr), (
        f"moving the tag failed, but not as refused: {moved.stderr}"
    )
    deleted = crane_as(d, d.gcp, tool, "delete", server, check=False)
    assert deleted.returncode != 0, (
        "the source's identity deleted an image in the recovery registry"
    )
    assert gcp_recovery.refused(deleted.stderr), (
        f"deleting failed, but not as refused: {deleted.stderr}"
    )
    d.facts["registry_refusals"] = {"retag": moved.stderr[-500:], "delete": deleted.stderr[-500:]}
    assert crane_as(d, d.gcp, tool, "digest", server).stdout.strip() == server.split("@")[1]


def push_images(d: RecoveryDeployment, url: str) -> dict[str, str]:
    """Every image a restored deployment runs, from the source's registries into the
    recovery registry, by digest: crane copy keeps it. Returns each one's new reference."""
    tool = str(crane(d))
    sources = gcp_recovery.released_images(d.images, d.digests, d.release, plugin_images(d))
    pushed = {}
    aliases = dict.fromkeys(d.images.values(), url)
    for name, ref in sources.items():
        target = gcp_recovery.aliased(ref.split("@", 1)[0], aliases)
        # By digest, untagged: a tag in the source registry isn't a release's name here.
        pushed[name] = f"{target}@{ref.split('@', 1)[1]}"
        crane_as(d, d.gcp, tool, "copy", ref, pushed[name], timeout=1800)
    d.facts["registry"] = url
    return pushed


def plugin_images(d: RecoveryDeployment) -> list[str]:
    """The plugins' environment images the source's server image pins, by digest."""
    found = []
    for path in (d.workdir / "live-plugins").rglob("*.yaml"):
        found += re.findall(r"^image: (\S+@sha256:[0-9a-f]{64})$", path.read_text(), re.MULTILINE)
    return sorted(set(found))


def crane_as(
    d: RecoveryDeployment,
    gcp: live.Gcp,
    tool: str,
    *args: str,
    check: bool = True,
    timeout: float = 600,
) -> subprocess.CompletedProcess[str]:
    """crane as gcp's identity: a Docker configuration of its own, signed in with its
    current token, read from stdin, never the command line."""
    config = gcp.root / "crane"
    config.mkdir(mode=0o700, exist_ok=True)
    env = {**gcp._env(), "DOCKER_CONFIG": str(config)}
    host = f"{d.settings.region}-docker.pkg.dev"
    login = subprocess.run(  # noqa: S603 - argv built here
        [tool, "auth", "login", host, "-u", "oauth2accesstoken", "--password-stdin"],
        input=gcp.access_token(),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert login.returncode == 0, f"crane's sign-in failed: {login.stderr[-300:]}"
    result = subprocess.run(  # noqa: S603 - argv built here
        [tool, *args], capture_output=True, text=True, env=env, timeout=timeout, check=False
    )
    if check and result.returncode != 0:
        raise AssertionError(f"crane {args[0]} exited {result.returncode}: {result.stderr[-1000:]}")
    return result


def test_the_backup_plan_protects_the_instance_the_source_serves_from(
    deployment: RecoveryDeployment,
) -> None:
    """A1, attached: the copies' second phase on the instance the rollback left serving,
    the copy job on the mirrored server image, the source's backups vaulted, and a backup
    in the vault that Backup Health reads."""
    d = deployment
    s = d.settings
    instance = d.gcp.output("database_instance").strip()
    registry = d.facts["registry"]
    d.copies.update(
        association_enabled=True,
        instance=instance,
        replicator_image=f"{registry}/iki-server@{d.digests['server']}",
    )
    started = time.monotonic()
    apply_copies(d)
    tfvars = s.workdir / "deploy/gcp/production/terraform.tfvars.json"
    variables = json.loads(tfvars.read_text())
    variables["vaulted_backups"] = True
    tfvars.write_text(json.dumps(variables, indent=1))
    d.gcp.tofu("production", "apply", "-input=false", "-auto-approve")
    # Backup Health reads the copies once the chart has the root's new values (its
    # backupHealth.recoveryCopy), as the production README has an operator do.
    (s.workdir / "deploy/gcp/production/values-gcp.yaml").write_text(d.gcp.output("helm_values"))
    d.gcp.helm(*serving_chart(d), "--wait", "--timeout", "20m")
    association = rinv.association(d.rs)
    until(
        "Backup and DR to queue a backup",
        partial(trigger_backup, d, association),
        1800,
        every=60,
    )
    vault = copies_output(d, "source_configuration")["vault"]
    backup = until(
        "a backup in the vault",
        lambda: gcp_recovery.succeeded_backup(vault_backups(d, vault, instance)),
        3600,
        every=60,
    )
    d.facts["attach"] = {"seconds": round(time.monotonic() - started), "backup": backup}
    check_copies_before_their_lock(d, vault, backup)


def serving_chart(d: RecoveryDeployment) -> tuple[str, ...]:
    """The Helm command the source serves under now: the release exercise's, once it has
    run (with its recorded key versions), else the stand-up's with the key versions' values
    file if the exercise got as far as writing it, so a later upgrade never drops them."""
    if d.release is not None:
        return tuple(d.release.chart)
    values = d.settings.workdir / "deploy/gcp/production/values-release.yaml"
    return (*d.chart, "-f", str(values)) if values.exists() else tuple(d.chart)


def trigger_backup(d: RecoveryDeployment, association: str) -> bool:
    """An on-demand backup into the vault, once Backup and DR will queue it: just after
    attaching, the association's own first backup can still hold it (HTTP 409, "unable to
    queue the operation", in live run ikic-12071550)."""
    done = d.side.run(
        "gcloud", "backup-dr", "backup-plan-associations", "trigger-backup", association,
        "--backup-rule-id=six-hourly", "--location", d.settings.region,
        "--project", d.side.settings.project, check=False, timeout=600,
    )  # fmt: skip
    if done.returncode == 0:
        return True
    assert gcp_recovery.backup_busy(done.stderr), f"trigger-backup: {done.stderr[-600:]}"
    return False


def check_copies_before_their_lock(d: RecoveryDeployment, vault: str, backup: str) -> None:
    """What holds of the copies from the start, read as the recovery administrators: the
    bucket's retention locked for the window, the vault's minimum retention the window, and
    the backup in it kept that long whatever anyone asks. The vault's own lock takes effect
    on the day Backup and DR allows at the earliest, after the run: until then the source's
    Backup Health reads the copies but flags the window and the backup as unverified
    rather than claiming them."""
    window = d.rs.window_days * 86400
    held = d.side.gcloud_json(
        "backup-dr",
        "backup-vaults",
        "describe",
        vault.rsplit("/", 1)[-1],
        f"--location={d.settings.region}",
    )
    minimum = gcp_recovery.duration_seconds(held["backupMinimumEnforcedRetentionDuration"])
    assert minimum == window, held
    effective = datetime.datetime.fromisoformat(held["effectiveTime"])
    assert effective > datetime.datetime.now(datetime.UTC), held
    (kept,) = [
        b
        for b in vault_backups(d, vault, d.gcp.output("database_instance").strip())
        if b["name"] == backup
    ]
    made = datetime.datetime.fromisoformat(kept["createTime"])
    until_ = datetime.datetime.fromisoformat(kept["enforcedRetentionEndTime"])
    assert (until_ - made).total_seconds() >= window - 60, kept
    bucket = copies_output(d, "source_configuration")["files_bucket"]
    retention = d.side.gcloud_json("storage", "buckets", "describe", f"gs://{bucket}")[
        "retention_policy"
    ]
    assert retention["isLocked"] is True, retention
    assert int(retention["retentionPeriod"]) == window, retention

    def flagged() -> dict[str, Any] | None:
        report: dict[str, Any] = json.loads(
            d.gcp.shell(
                "import json; from iki_server.core.backup_health import as_dict; "
                "print(json.dumps(as_dict(), default=str))"
            )
            .strip()
            .splitlines()[-1]
        )
        # Read the copies (their file watermarks) before judging what it makes of the vault.
        return report if report["locked_files_lag_seconds"] is not None else None

    report = until("Backup Health to read the recovery copies", flagged, 900)
    alerts = {check["alert"] for check in report["checks"]}
    assert report["expected_recovery_window_days"] == d.rs.window_days, report
    assert report["recovery_window_days"] is None, "Backup Health claims a lock not yet in effect"
    assert report["locked_backup_at"] is None, "Backup Health counts an unlocked vault's backup"
    assert {"recovery_window_unknown", "locked_backup_unknown"} <= alerts, report
    d.facts["copies_before_lock"] = {
        "vault_locks_at": held["effectiveTime"],
        "backup_kept_until": kept["enforcedRetentionEndTime"],
        "bucket_retention_locked": True,
    }


def vault_backups(d: RecoveryDeployment, vault: str, instance: str) -> list[dict[str, Any]]:
    """The vault's backups of the instance: its data source's, once the vault has one."""
    where = (f"--backup-vault={vault.rsplit('/', 1)[-1]}", f"--location={d.settings.region}")
    sources = d.side.gcloud_json("backup-dr", "data-sources", "list", *where) or []
    held = [str(s.get("dataSourceGcpResource", {}).get("gcpResourcename", "")) for s in sources]
    if not any(name.endswith(f"/instances/{instance}") for name in held):
        return []
    source = gcp_recovery.data_source_for(sources, instance).rsplit("/", 1)[-1]
    found: list[dict[str, Any]] = d.side.gcloud_json(
        "backup-dr", "backups", "list", *where, f"--data-source={source}"
    )
    return found or []


def upload(user: Iki, into: dict[str, Any], name: str, body: bytes) -> str:
    """A file through the URLs Iki signs; its ID once checked."""
    started = user.api(
        "POST",
        "/uploads",
        {
            "project": into["id"],
            "name": name,
            "media_type": "application/octet-stream",
            "size": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
        },
    )
    assert started.status_code == 201, started.text[:500]
    made = started.json()
    offset = 0
    for part in made["parts"]:
        sent = requests.put(
            part["url"],
            data=body[offset : offset + part["size"]],
            allow_redirects=False,
            timeout=120,
        )
        assert sent.status_code == 200, sent.text[:300]
        offset += part["size"]
    done = user.api("POST", f"/uploads/{made['id']}/complete")
    assert done.status_code in (200, 202), done.text[:300]
    ready = until(
        "the upload's check",
        lambda: (
            u
            if (u := user.api("GET", f"/uploads/{made['id']}").json())["state"]
            in ("ready", "failed")
            else None
        ),
        300,
        every=3,
    )
    assert ready["state"] == "ready", ready
    return str(ready["file"]["id"])


def test_a_lab_works_until_the_incident(
    deployment: RecoveryDeployment,
    admin: Iki,  # noqa: F811 - the standard suite's fixture
    project: dict[str, Any],  # noqa: F811
) -> None:
    """A2 and A3: files of several sizes, a recovery marker, then markers until the
    incident; the incident declared, and the source fenced (A4)."""
    d = deployment
    s = d.settings
    d.facts["files"] = {
        name: upload(admin, project, name, body) for name, body in gcp_recovery.lab_files().items()
    }
    # The recovery marker verify_recovery_point finds in the restored database.
    image = f"{d.images['server']}/iki-server@{d.digests['server']}"
    out = d.gcp.server("prepare_recovery_point", "--image", image, "--operator", OPERATOR)
    d.facts["marker"], _ = gcp_release_exercise.point_after(
        out, datetime.datetime.now(datetime.UTC)
    )
    d.markers = Markers(admin, project)
    d.markers.start()
    time.sleep(MARKER_MINUTES * 60)
    # The incident: declared now, then the source is fenced.
    incident = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    d.markers.end()
    assert not d.markers.errors, d.markers.errors[:5]
    assert len(d.markers.records) >= MARKER_MINUTES * 60 // Markers.RECORD - 2, d.markers.records
    d.facts["incident_at"] = incident.isoformat()
    d.facts["markers"] = {"records": d.markers.records, "files": d.markers.files}
    fence(d)
    d.facts["fenced_at"] = datetime.datetime.now(datetime.UTC).isoformat()
    # The fence holds: nothing of Iki runs, and the nodes can reach nothing.
    pods = d.gcp.kubectl(
        "-n", "iki", "get", "pods", "-l", "app.kubernetes.io/instance=iki", "-o", "name"
    )
    assert not [p for p in pods.split() if "maintenance" not in p], pods
    rule = d.gcp.gcloud_json("compute", "firewall-rules", "describe", rinv.fence_rule(d.rs))
    assert rule["direction"] == "EGRESS" and rule["denied"], rule
    # The copy job runs in the recovery project, which the fence doesn't touch: a pass that
    # started after the incident has copied every file written before it.
    bucket = copies_output(d, "source_configuration")["files_bucket"]

    def through() -> datetime.datetime | None:
        listing = d.side.run(
            "gcloud", "storage", "ls", f"gs://{bucket}/complete-through/", check=False
        ).stdout
        done = gcp_recovery.copied_through(listing)
        return done if done and done >= incident else None

    d.facts["copied_through"] = until("a copy pass after the incident", through, 1800, every=30)
    d.facts["copy_lag_seconds"] = (d.facts["copied_through"] - incident).total_seconds()
    del s


def fence(d: RecoveryDeployment) -> None:
    """The runbook's fence (Fence the deployment), then the cloud's: a rule denying the
    nodes' and the VM tier's machines' every egress, at the highest priority, so nothing
    the source runs can write anywhere. It narrows; it opens nothing."""
    s, gcp = d.settings, d.gcp
    gcp_release_exercise.fence_deployment(gcp)
    accounts = gcp_recovery.fence_accounts(
        gcp.gcloud_json(
            "container", "node-pools", "list", "--cluster", s.name, "--location", s.region
        ),
        json.loads(
            gcp.run("tofu", "-chdir=deploy/gcp/production", "output", "-json", "vm_tier").stdout
        ),
    )
    gcp.gcloud(*gcp_recovery.fence_rule_args(rinv.fence_rule(d.rs), s.name, accounts))


def test_the_deployment_is_restored_from_the_copies_alone(deployment: RecoveryDeployment) -> None:
    """A5 to A11, as the recovery administrators only, from the declared incident: their
    network and keys, the database from the vault at the incident under their own key, the
    files at the cutoff, the escrowed secrets, the chart in verification mode, every file's
    hash, reconciliation, then the restored deployment serving."""
    d = deployment
    restore_deployment(d)


def restore_deployment(d: RecoveryDeployment) -> None:
    rs, side = d.rs, d.side
    r = rs.restored
    work = r.workdir
    incident = d.facts["incident_at"]
    clock: dict[str, float] = {}
    started = time.monotonic()

    def lap(name: str) -> None:
        clock[name] = round(time.monotonic() - started)

    configuration = copies_output(d, "source_configuration")
    images = copies_output(d, "images")
    escrow = copies_output(d, "escrow")
    vault = configuration["vault"]
    sources = side.gcloud_json(
        "backup-dr",
        "data-sources",
        "list",
        f"--backup-vault={vault.rsplit('/', 1)[-1]}",
        f"--location={r.region}",
    )
    data_source = gcp_recovery.data_source_for(
        sources or [], d.gcp.output("database_instance").strip()
    )
    source_values = yaml.safe_load(
        (d.settings.workdir / "deploy/gcp/production/values-gcp.yaml").read_text()
    )
    # The internal load balancer's certificate, as the standard stand-up makes one.
    ca, chain, key = iki_live.make_certificate(work, r.host)
    side.gcloud(
        "compute",
        "ssl-certificates",
        "create",
        r.certificate,
        "--region",
        r.region,
        f"--certificate={chain}",
        f"--private-key={key}",
    )
    base = live.variables(r, side, d.facts["recovery_state_key"], [])
    variables = gcp_recovery.restored_variables(
        base,
        instance=r.name,
        point_in_time=incident.replace("+00:00", "Z"),
        data_source=data_source,
        source_bucket=source_values["files"]["bucket"],
        source_registries=list(d.images.values()),
        registry=images,
    )
    (work / "deploy/gcp/production/terraform.tfvars.json").write_text(
        json.dumps(variables, indent=1)
    )
    side.tofu(
        "production", "init", "-input=false", "-lockfile=readonly", "-backend-config=backend.hcl"
    )
    side.tofu(
        "production",
        "apply",
        "-input=false",
        "-auto-approve",
        "-target=module.network",
        "-target=module.kms",
        timeout=1800,
    )
    lap("network_and_keys")
    command = side.output("restore_database")
    side.stream("sh", "-c", command, log="restore-database.log", timeout=7200)
    lap("database_restored")
    side.tofu("production", "apply", "-input=false", "-auto-approve", "-exclude=module.cluster")
    side.tofu("production", "apply", "-input=false", "-auto-approve")
    lap("infrastructure")

    live.write_kubeconfig(side, r)
    side.helm("repo", "add", "external-secrets", iki_live.EXTERNAL_SECRETS[0])
    side.helm(
        "upgrade",
        "--install",
        "external-secrets",
        "external-secrets/external-secrets",
        "--version",
        iki_live.EXTERNAL_SECRETS[1],
        "--namespace",
        "external-secrets",
        "--create-namespace",
        "--wait",
        "--timeout",
        "10m",
    )
    host = side.output("database_address").strip()
    side.run(
        "deploy/gcp/scripts/recover-secrets.sh",
        r.project,
        rs.source.name,
        r.name,
        host,
        "--from",
        escrow["project"],
        escrow["prefix"],
        timeout=600,
    )
    side.run("sh", "-c", side.output("put_secrets"), timeout=300)
    side.run("sh", "-c", side.output("create_database_roles"), timeout=600)
    side.kubectl("apply", "-f", "-", input=side.output("external_secrets"))
    iki_live.wait_for_secrets(
        side,
        (
            "iki-secret-key",
            "iki-encryption-keys",
            "iki-bundle-signing-key",
            "iki-database",
            "iki-database-migrator",
            "iki-backend-worker-token",
        ),
    )
    side.kubectl(
        "-n", "iki", "create", "secret", "generic", live.VM_CA_SECRET, f"--from-file=ca.crt={ca}"
    )
    lap("secrets")

    restore_files(d, configuration["files_bucket"], source_values["files"].get("prefix", ""))
    lap("files_restored")

    chart = install_restored(d, images["url"], ca)
    lap("chart_verification_only")
    report = restore_job(
        d,
        "iki-check-restore",
        [
            "check_restore",
            "--external",
            "--hashes",
            "--restored-at",
            incident,
            "--operator",
            OPERATOR,
            "--json",
        ],
    )
    assert report["ok"], report
    d.facts["check_restore"] = report
    lap("checked")
    # Out of verification only: the web app up, still in recovery mode, to reconcile.
    side.helm(
        *chart,
        "--set",
        "recoveryMode=true",
        "--set",
        "recoveryVerificationOnly=false",
        "--set-string",
        f"recoveryOperator={OPERATOR}",
        "--set-string",
        "recoveryReason=Live recovery test: restored from the recovery copies",
        "--wait",
        "--timeout",
        "20m",
    )
    evidence = verify_point(d, data_source)
    reconciled = gcp_release_exercise.json_report(
        side.server(
            "recovery_mode",
            "reconcile",
            "--operator",
            OPERATOR,
            "--reason",
            "Compare outside receipts after restoring from the recovery copies",
            "--json",
        ),
        "active",
    )
    accept = [
        arg for item in gcp_release_exercise.unresolved(reconciled) for arg in ("--accept", item)
    ]
    d.facts["reconciled"] = reconciled
    side.server(
        "recovery_mode",
        "disable",
        "--operator",
        OPERATOR,
        *accept,
        "--reason",
        "Restored from the recovery copies and verified",
    )
    side.helm(*chart, "--wait", "--timeout", "20m")
    side.kubectl("apply", "-f", "-", input=side.output("gateway"))
    side.kubectl(
        "-n",
        "iki",
        "wait",
        "--for=condition=Programmed",
        "gateway/iki",
        "--timeout=20m",
        timeout=1300,
    )
    lap("serving")
    d.facts["restore"] = {"clock_seconds": clock, "data_source": data_source}
    d.facts["evidence"] = evidence
    d.restored = live.Deployment(
        cloud="gcp",
        name=r.name,
        workdir=r.workdir,
        tools=side,
        suite_version=SUITE_VERSION,
        settings=r,
    )


def restore_files(d: RecoveryDeployment, locked: str, prefix: str) -> None:
    """A7: the newest locked version of each file at or before the incident, into the
    restored deployment's empty bucket, by recovery_files gcs-restore in a Job of the
    restored cluster as its server's identity, which may read the locked bucket only while
    it runs."""
    side, r = d.side, d.rs.restored
    values = yaml.safe_load(side.output("helm_values"))
    bucket = values["files"]["bucket"]
    account = values["serviceAccount"]["annotations"]["iam.gke.io/gcp-service-account"]
    binding = ("--member", f"serviceAccount:{account}", "--role", "roles/storage.objectViewer")
    side.gcloud("storage", "buckets", "add-iam-policy-binding", f"gs://{locked}", *binding)
    try:
        image = f"{d.facts['registry']}/iki-server@{d.digests['server']}"
        args = ["gcs-restore", locked, bucket, "--cutoff", d.facts["incident_at"]]
        if prefix:
            args += ["--prefix", prefix]
        job = gcp_recovery.files_job(image, args)
        side.kubectl("create", "namespace", "iki", check=False)
        side.kubectl(
            "-n", "iki", "create", "serviceaccount", gcp_recovery.FILES_ACCOUNT, check=False
        )
        side.kubectl(
            "-n",
            "iki",
            "annotate",
            "serviceaccount",
            gcp_recovery.FILES_ACCOUNT,
            f"iam.gke.io/gcp-service-account={account}",
            "--overwrite",
        )
        side.kubectl("apply", "-f", "-", input=json.dumps(job))
        ended = wait_job(side, "iki-recover-files", 3600)
        assert ended == "Complete", side.kubectl("-n", "iki", "logs", "job/iki-recover-files")[
            -3000:
        ]
        d.facts["files_restored"] = side.kubectl("-n", "iki", "logs", "job/iki-recover-files")[
            -2000:
        ]
    finally:
        side.gcloud(
            "storage",
            "buckets",
            "remove-iam-policy-binding",
            f"gs://{locked}",
            *binding,
            check=False,
        )
        side.kubectl(
            "-n", "iki", "delete", "job", "iki-recover-files", "--ignore-not-found", check=False
        )
        side.kubectl(
            "-n",
            "iki",
            "delete",
            "serviceaccount",
            gcp_recovery.FILES_ACCOUNT,
            "--ignore-not-found",
            check=False,
        )
    del r


def install_restored(d: RecoveryDeployment, registry: str, ca: Path) -> tuple[str, ...]:
    """A8: the chart in recovery mode, verification only, on the source's images from the
    recovery registry, by the digests the source ran."""
    side, r = d.side, d.rs.restored
    values = r.workdir / "deploy/gcp/production"
    (values / "values-gcp.yaml").write_text(side.output("helm_values"))
    import certifi

    bundle = r.workdir / "tls" / "workers-ca.crt"
    bundle.parent.mkdir(parents=True, exist_ok=True)
    bundle.write_text(ca.read_text() + Path(certifi.where()).read_text())
    side.kubectl(
        "-n", "iki", "create", "secret", "generic", "iki-test-ca", f"--from-file=ca.crt={bundle}"
    )
    live_values = gcp_recovery.restored_chart_values(registry, d.digests)
    (values / "values-live.yaml").write_text(yaml.safe_dump(live_values))
    chart = (
        "upgrade",
        "--install",
        "iki",
        str(REPO / "deploy/helm/iki"),
        "--namespace",
        "iki",
        "-f",
        str(values / "values-production.yaml"),
        "-f",
        str(values / "values-gcp.yaml"),
        "-f",
        str(values / "values-live.yaml"),
        *release_values(d, values),
    )
    side.helm(
        *chart,
        "--set",
        "recoveryMode=true",
        "--set",
        "recoveryVerificationOnly=true",
        "--set-string",
        f"recoveryOperator={OPERATOR}",
        "--set-string",
        "recoveryReason=Live recovery test: restored from the recovery copies",
        "--wait",
        "--timeout",
        "20m",
    )
    return chart


def release_values(d: RecoveryDeployment, values: Path) -> tuple[str, ...]:
    """The source's release values (its secrets' key versions, which a recovery point
    names): the restored deployment's secrets are the escrowed copies of those versions."""
    source = d.settings.workdir / "deploy/gcp/production/values-release.yaml"
    if not source.exists():
        return ()
    copy = values / "values-release.yaml"
    shutil.copyfile(source, copy)
    return ("-f", str(copy))


def restore_job(
    d: RecoveryDeployment,
    name: str,
    args: list[str],
    *,
    template: str = "iki-web",
    container: str = "web",
) -> dict[str, Any]:
    """The runbook's one-off Job: a Deployment's template, its identity and network
    policy, with only this command; its JSON report."""
    side = d.side
    spec = json.loads(side.kubectl("-n", "iki", "get", "deploy", template, "-o", "json"))
    job = gcp_recovery.one_off_job(spec, name, container, args)
    side.kubectl("-n", "iki", "delete", "job", name, "--ignore-not-found")
    side.kubectl("apply", "-f", "-", input=json.dumps(job))
    ended = wait_job(side, name, 4 * 3600)
    out = side.kubectl("-n", "iki", "logs", f"job/{name}")
    # Kept whole, since the Job is deleted next: a failed check's own logs (a volume
    # reader's console, say) are its evidence.
    logs = d.workdir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"{name}.log").write_text(out)
    side.kubectl("-n", "iki", "delete", "job", name, "--ignore-not-found", check=False)
    assert ended == "Complete", f"the {name} Job: {ended}\n{out[-3000:]}"
    return gcp_release_exercise.json_report(out, "ok")


def wait_job(side: live.Gcp, name: str, seconds: float) -> str:
    """How a Job in the iki namespace ended: Complete or Failed."""
    found: str = until(
        f"the {name} Job",
        lambda: next(
            (
                c
                for c in side.kubectl(
                    "-n", "iki", "get", "job", name, "-o", "jsonpath={.status.conditions[*].type}"
                ).split()
                if c in ("Complete", "Failed")
            ),
            None,
        ),
        seconds,
        every=15,
    )
    return found


def verify_point(d: RecoveryDeployment, data_source: str) -> dict[str, Any]:
    """The evidence a drill records: verify_recovery_point on the restored database, for
    the marker the source prepared before the incident, with the source's build and key
    versions; its manifest and evidence read back from the same pod."""
    side = d.side
    pod = side.kubectl(
        "-n",
        "iki",
        "get",
        "pods",
        "-l",
        "app.kubernetes.io/component=web",
        "--field-selector=status.phase=Running",
        "-o",
        "jsonpath={.items[0].metadata.name}",
    ).strip()
    assert pod, "no web pod runs in the restored deployment"

    def in_pod(*args: str) -> str:
        return side.kubectl("-n", "iki", "exec", f"pod/{pod}", "-c", "web", "--", *args)

    manifest = d.workdir / "drill-versions.jsonl"
    in_pod(
        "iki-server",
        "verify_recovery_point",
        "--marker",
        d.facts["marker"],
        "--image",
        f"{d.images['server']}/iki-server@{d.digests['server']}",
        "--restorable-at",
        d.facts["incident_at"],
        "--backup",
        f"{data_source}@{d.facts['incident_at']}",
        "--manifest",
        manifest.as_uri(),
        "--manifest-output",
        f"{POD_TMP}/versions.jsonl",
        "--evidence-output",
        f"{POD_TMP}/evidence.json",
    )
    manifest.write_text(in_pod("cat", f"{POD_TMP}/versions.jsonl"))
    evidence = in_pod("cat", f"{POD_TMP}/evidence.json")
    (d.workdir / "drill-evidence.json").write_text(evidence)
    found: dict[str, Any] = json.loads(evidence)
    assert found["files_checked"] > 0, "the restored point pinned no files"
    return found


def test_the_restored_deployment_runs_its_plugins(deployment: RecoveryDeployment) -> None:
    """A10 and A12: a backend run; the reference volume rebuilt from its pinned setup and
    proved the same by its record (check_restore --volumes); a VM-tier run reading it."""
    d = deployment
    assert d.restored is not None, "nothing was restored"
    r = d.restored
    web = iki_live.forward_to_web(r.gcp, r.forwards, r.settings.host)
    lab_admin, team = iki_live.sign_in_admin(r.gcp, web, "GCP recovery test")
    me = lab_admin.api("GET", "/me").json()
    lab_admin.api(
        "PUT",
        f"/users/{me['id']}/org-roles",
        {"roles": sorted({*me["org_roles"], "compute_admin"})},
    )
    lab_project = iki_live.make_project(lab_admin, team)
    iki_live.check_backend_run(lab_admin, lab_project)
    d.facts["recovered_at"] = datetime.datetime.now(datetime.UTC).isoformat()
    until("a backend worker", lambda: live.backend_online(lab_admin), 1200)
    made = lab_admin.api(
        "POST",
        "/compute/setups",
        {"environment": live.VM_ENVIRONMENT, "reason": "Rebuild after recovery"},
    )
    assert made.status_code == 201, made.text[:500]
    (build,) = made.json()
    built = live.followed(
        r,
        f"setup build {build['hrid']}",
        lambda: lab_admin.api("GET", f"/compute/setups/{build['hrid']}").json(),
        {"succeeded", "failed", "timed_out", "cancelled"},
        2700,
    )
    assert built["state"] == "succeeded", built
    volumes = restore_job(
        d,
        "iki-check-volumes",
        [
            "check_restore",
            "--volumes",
            "--only",
            "volumes",
            "--json",
        ],
        template="iki-provisioner",
        container="provisioner",
    )
    assert volumes["ok"], volumes
    d.facts["volumes"] = volumes
    # The standard check, on the restored deployment: the run reads the rebuilt version.
    live.test_a_vm_tier_run_reads_the_volume_from_its_image_on_a_machine_of_its_own(
        r, lab_admin, lab_project, built
    )


def test_data_lost_and_time_taken_are_within_the_targets(deployment: RecoveryDeployment) -> None:
    """A13: from the restored database, the newest marker record and file, against the
    incident; from the incident to the first plugin job passing; recorded on the source
    with record_restore_drill once its fence is lifted."""
    d = deployment
    assert d.restored is not None
    newest = json.loads(
        d.side.shell(
            gcp_recovery.newest_markers_code(
                d.facts["markers"]["records"],
                d.facts["markers"]["files"],
            )
        )
        .strip()
        .splitlines()[-1]
    )
    measured = gcp_recovery.measured(
        incident=d.facts["incident_at"],
        newest_record_at=newest["record"],
        newest_file_at=newest["file"],
        recovered_at=d.facts["recovered_at"],
        rpo_seconds=round(d.rs.rpo_minutes * 60),
        rto_seconds=round(d.rs.rto_hours * 3600),
    )
    d.facts["measured"] = measured
    missing = newest["missing_before"]
    assert not missing, f"markers written well before the incident weren't restored: {missing}"
    assert measured["data_lost_seconds"] <= measured["rpo_seconds"], measured
    assert measured["time_taken_seconds"] <= measured["rto_seconds"], measured
    # Recorded where the drill's marker came from: the source, unfenced for it.
    rinv.delete_fence(d.gcp, d.rs)
    d.gcp.kubectl("-n", "iki", "scale", "deploy", "iki-web", "--replicas=1")
    d.gcp.kubectl("-n", "iki", "rollout", "status", "deploy/iki-web", "--timeout=10m", timeout=700)
    for name, text in (("evidence", d.workdir / "drill-evidence.json"), ("measured", None)):
        body = text.read_text() if text else json.dumps(measured)
        d.gcp.kubectl(
            "-n",
            "iki",
            "exec",
            "-i",
            "deploy/iki-web",
            "-c",
            "web",
            "--",
            "sh",
            "-c",
            f"cat > {POD_TMP}/{name}.json",
            input=body,
        )
    d.gcp.server(
        "record_restore_drill",
        "--evidence",
        f"{POD_TMP}/evidence.json",
        "--measured",
        f"{POD_TMP}/measured.json",
        "--operator",
        OPERATOR,
    )


def test_tearing_down_both_projects_leaves_only_what_is_locked(
    deployment: RecoveryDeployment,
) -> None:
    """Last: both projects as they were, but what the copies' retention keeps until day 8,
    whose follow-up is written and noted."""
    problems = deployment.tear_down()
    deployment.torn_down_checked = True
    assert not problems, "\n".join(problems)


# --- The run -----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def deployment(request: pytest.FixtureRequest) -> Iterator[RecoveryDeployment]:
    rs = RecoverySettings.from_env(new=True)
    s = rs.source
    d = RecoveryDeployment(
        cloud="gcp",
        name=s.name,
        workdir=s.workdir,
        tools=live.Gcp(s),
        suite_version=live.SUITE_VERSION,
        variant=f"recovery={SUITE_VERSION}",
        settings=s,
        cap_seconds=s.cap_hours * 3600,
        recovery=rs,
        side=live.Gcp(rs.restored),
    )
    if os.environ.get("IKI_GCP_PREFLIGHT"):
        preflight(d)
        pytest.skip("preflight only: every root planned, nothing made")
    yield from iki_live.lifecycle(d, request)


def preflight(d: RecoveryDeployment) -> None:
    """$0: both tokens, both inventories and the preconditions, through the run's own
    controller; then every root the run applies, planned against the real projects with
    local state and no state encryption, making nothing. Every check is then skipped."""
    d.workdir.mkdir(parents=True, exist_ok=True)
    d.tools.token.start()
    try:
        d.before = d.inventory()
        d.before.write(d.workdir / "gcp-before.txt")
        d.preconditions()
        plan_roots(d)
    finally:
        d.tools.stop()
        d.side.stop()


def plan_roots(d: RecoveryDeployment) -> None:
    """Every root the run applies, planned as the identity that applies it, against the
    real projects, from a copy with local state and no state encryption: nothing is made,
    and nothing waits on what the run would make first (its names are predicted)."""
    rs, s, r = d.rs, d.settings, d.rs.restored
    work = d.workdir / "preflight"
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(
        REPO / "deploy" / "gcp",
        work,
        ignore=shutil.ignore_patterns(".terraform", "*.tfstate*", "terraform.tfvars*"),
    )
    for root in ("bootstrap", "production", "recovery-copies"):
        gcp_recovery.local_state(work / root)
    administrator, source = member(d.side.identity()), member(d.gcp.identity())
    number = d.gcp.gcloud(
        "projects", "describe", s.project, "--format=value(projectNumber)"
    ).strip()
    lock = datetime.datetime.now(datetime.UTC) + VAULT_LOCK_DELAY
    copies = gcp_recovery.copies_variables(
        rs, source_number=number, administrator=administrator, source=source, vault_lock_time=lock
    )
    ring = f"projects/{s.project}/locations/{s.multi_region}/keyRings/{s.name}-tofu-state"
    state_key = f"{ring}/cryptoKeys/state"
    source_vars = live.variables(s, d.gcp, state_key, [])
    source_vars["recovery_copies"] = gcp_recovery.predicted_copies(rs, administrator)
    source_vars["database_backup_retention_days"] = rs.window_days
    source_vars["database_replica"] = True
    restored_vars = gcp_recovery.restored_variables(
        live.variables(
            r, d.side, state_key.replace(s.project, r.project).replace(s.name, r.name), []
        ),
        instance=r.name,
        point_in_time=datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        data_source=f"projects/{r.project}/locations/{r.region}/backupVaults/{s.name}-recovery/dataSources/preflight",
        source_bucket=f"{s.name}-files-{s.project}",
        source_registries=[
            f"{s.region}-docker.pkg.dev/{s.project}/{s.name}-{k}"
            for k in ("server", "worker", "plugins")
        ],
        registry=gcp_recovery.predicted_registry(rs),
    )
    plans = [
        (
            d.gcp,
            "bootstrap",
            {
                "project_id": s.project,
                "name": s.name,
                "location": s.multi_region,
                "labels": s.labels,
            },
        ),
        (
            d.side,
            "bootstrap",
            {
                "project_id": r.project,
                "name": r.name,
                "location": r.multi_region,
                "labels": r.labels,
            },
        ),
        (d.side, "recovery-copies", copies),
        (d.gcp, "production", source_vars),
        (d.side, "production", restored_vars),
    ]
    # The restored root's first step only: its import block adopts an instance that the
    # restore command makes after it, and a plan of a missing object fails.
    first = {("production", r.project): ("-target=module.network", "-target=module.kms")}
    for tools, root, variables in plans:
        where = work / root
        (where / "terraform.tfvars.json").write_text(json.dumps(variables, indent=1))
        tools.mint()
        tools.stream(
            "tofu",
            f"-chdir={where}",
            "init",
            "-input=false",
            "-lockfile=readonly",
            log="preflight.log",
        )
        tools.stream(
            "tofu",
            f"-chdir={where}",
            "plan",
            "-input=false",
            "-lock=false",
            *first.get((root, tools.settings.project), ()),
            log="preflight.log",
            timeout=1800,
        )
        shutil.rmtree(where / ".terraform", ignore_errors=True)
        (where / "terraform.tfstate").unlink(missing_ok=True)
    d.facts["preflight"] = "planned: " + ", ".join(f"{root}" for _, root, _ in plans)
    write_evidence(d)
