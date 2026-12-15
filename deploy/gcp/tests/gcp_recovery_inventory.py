"""What the live recovery run (test_gcp_recovery_live.py) makes in its two projects, and
what tearing it down must leave: an inventory of the recovery project, its leftovers
against what the copies' retention locks, the source project's grants to the recovery
administrators, the teardown steps of both projects, and the follow-up that removes what's
locked once its window has passed (ADR 0375).

Two identities, as the run has them: the source's (its project, the standard suite's
inventory and teardown) and the recovery administrators' (the recovery project, and the
plan association in the source project, which only they may delete). A listing that fails
is never read as empty, as in the standard suite (test_gcp_live.listed).

On day 0 everything goes but what the retention of the copies holds: the locked bucket and
its objects, the vault with its data sources and backups, the backup plan the vault's data
sources were made under, and the copies' key ring and keys (Google Cloud never deletes a key
ring or key; their versions are destroyed on day 8, since the vault's backups and the locked
objects are encrypted with them until then). followup() writes the day-8 script.
"""

import datetime
import json
import os
import shlex
from collections.abc import Callable
from functools import partial
from pathlib import Path

import test_gcp_live as live
from gcp_recovery import RecoverySettings, copies_name
from gcp_release_exercise import busy
from iki_live import until
from test_gcp_live import Gcp, Inventory

# The APIs of the listings only this inventory takes (test_gcp_live.listed reads an API
# that's off as nothing there, and any other failure as unknown).
live.SERVICES.setdefault("backup-dr", "backupdr.googleapis.com")
live.SERVICES.setdefault("scheduler", "cloudscheduler.googleapis.com")

#: Where this machine keeps its notes of live runs (local only, never the repository).
LEDGER = Path(
    os.environ.get("IKI_LIVE_LEDGER", Path.home() / ".local" / "share" / "iki-live-clouds")
)


def locked_bucket(rs: RecoverySettings) -> str:
    return f"{copies_name(rs)}-{rs.project}"


def attach_role(rs: RecoverySettings) -> str:
    """The production root's role for the recovery administrators in the source project."""
    return f"{rs.source.name.replace('-', '_')}_recovery_attach"


def recovery_roles(rs: RecoverySettings) -> tuple[str, str]:
    """The production root's roles for the recovery administrators in the source project:
    attaching the plan, and cloning the serving instance for a point-in-time restore."""
    return attach_role(rs), f"{rs.source.name.replace('-', '_')}_recovery_clone"


def association(rs: RecoverySettings) -> str:
    """The plan association's full name: it lives in the source project."""
    return (
        f"projects/{rs.source.project}/locations/{rs.source.region}/"
        f"backupPlanAssociations/{copies_name(rs)}"
    )


# --- The recovery project's inventory ---------------------------------------------------------


def backup_listings(region: str) -> dict[str, tuple[str, ...]]:
    """Backup and DR, Cloud Run and Cloud Scheduler: what the copies root makes beyond the
    standard listings. Data sources and backups are listed across every vault."""
    return {
        "backup vaults": (
            "backup-dr",
            "backup-vaults",
            "list",
            "--location=-",
            "--format=value(name)",
        ),
        "backup plans": (
            "backup-dr",
            "backup-plans",
            "list",
            "--location=-",
            "--format=value(name)",
        ),
        "backup plan associations": (
            "backup-dr",
            "backup-plan-associations",
            "list",
            "--location=-",
            "--format=value(name)",
        ),
        "backup data sources": (
            "backup-dr",
            "data-sources",
            "list",
            "--location=-",
            "--backup-vault=-",
            "--format=value(name)",
        ),
        "backups": (
            "backup-dr",
            "backups",
            "list",
            "--location=-",
            "--backup-vault=-",
            "--data-source=-",
            "--format=value(name)",
        ),
        "cloud run jobs": ("run", "jobs", "list", "--format=value(metadata.name)"),
        "scheduler jobs": (
            "scheduler",
            "jobs",
            "list",
            f"--location={region}",
            "--format=value(name)",
        ),
    }


def recovery_inventory(gcp: Gcp, rs: RecoverySettings) -> Inventory:
    """Everything in the recovery project the run could leave behind or take away: the
    standard suite's inventory, for the run's name (so the copies' key ring and the restored
    deployment's are both read), and Backup and DR's vaults, plans, associations, data
    sources and backups, Cloud Run's jobs and Cloud Scheduler's."""
    assert gcp.settings.project == rs.project, "the recovery project's inventory, as its identity"
    found = live.inventory(gcp, rs.copies)
    apis = found.listings["apis"]
    for section, args in backup_listings(rs.source.region).items():
        found.listings[section] = set(live.listed(gcp, section, args, apis))
    return found


# --- What may be left ---------------------------------------------------------------------------


def expected_locked(section: str, line: str, rs: RecoverySettings) -> bool:
    """What the copies' retention holds after tearing down, until followup() removes it:
    the locked bucket, the vault with its data sources and backups, and the plan they were
    made under."""
    vault = f"/backupVaults/{copies_name(rs)}"
    match section:
        case "buckets":
            return line == locked_bucket(rs)
        case "backup vaults":
            # gcloud lists a vault by its name alone.
            return line.rsplit("/", 1)[-1] == copies_name(rs)
        case "backup data sources" | "backups":
            return f"{vault}/dataSources/" in line
        case "backup plans":
            return line.endswith(f"/backupPlans/{copies_name(rs)}")
    return False


def vault_name(rs: RecoverySettings, listed: str) -> str:
    """A vault's full resource name, from its listing (its name alone)."""
    name = listed.rsplit("/", 1)[-1]
    return f"projects/{rs.project}/locations/{rs.source.region}/backupVaults/{name}"


def copies_key(key: str, rs: RecoverySettings) -> bool:
    """A key of the copies' own key ring, whose versions wait for day 8."""
    return f"/keyRings/{copies_name(rs)}/cryptoKeys/" in key


def recovery_leftovers(before: Inventory, after: Inventory, rs: RecoverySettings) -> list[str]:
    """What the run left in the recovery project that it may not, and what it took away:
    the standard suite's rules (test_gcp_live.leftovers, for the run's name, so the restored
    deployment's leftovers are the run's too), less what the copies' retention holds
    (expected_locked) and the copies' key versions, which the follow-up destroys."""
    problems = []
    for problem in live.leftovers(before, after, rs.copies):
        section, _, line = problem.partition(": ")
        if expected_locked(section, line, rs):
            continue
        if copies_key(section, rs) and line.startswith("version "):
            continue
        problems.append(problem)
    return problems


def source_grants_left(
    gcp_source: Gcp,
    rs: RecoverySettings,
    before: set[tuple[str, str]] | None = None,
) -> list[str]:
    """What the source project still holds of the recovery administrators' access after
    tearing down: the attach and clone roles (only deleted, waiting out IAM's 7 days, may
    remain), a binding to either, a Cloud SQL operator binding for a Backup and DR agent
    that wasn't there before (the vault's service account), and the plan association.
    before is the source project's bindings at the start; without it, the vault's service
    account is taken from the source configuration the copies' teardown kept."""
    assert gcp_source.settings.project == rs.source.project, "the source project, as its identity"
    s = gcp_source.settings
    problems = []
    roles = live.listed(gcp_source, "custom roles", live.LISTINGS["custom roles"], None)
    ours = tuple(f"/roles/{role}" for role in recovery_roles(rs))
    for line in roles:
        name, state = live._name_and_state(line)
        if name.endswith(ours) and state != "True":
            problems.append(f"custom roles: {name} isn't deleted")
    policy = gcp_source.gcloud_json("projects", "get-iam-policy", s.project)
    bindings = {(b["role"], m) for b in policy.get("bindings", []) for m in b["members"]}
    vault = vault_service_account(rs)
    for granted, member in sorted(bindings):
        if granted.endswith(ours):
            problems.append(f"IAM: {member} still has {granted}")
        elif granted == "roles/backupdr.cloudSqlOperator":
            new = before is not None and (granted, member) not in before
            if new or (vault is not None and member == f"serviceAccount:{vault}"):
                problems.append(f"IAM: {member} still has {granted}")
    args = (
        "backup-dr",
        "backup-plan-associations",
        "list",
        "--location=-",
        "--format=value(name)",
    )
    problems += [
        f"backup plan associations: {line}"
        for line in live.listed(gcp_source, "backup plan associations", args, None)
        if line.endswith(f"/backupPlanAssociations/{copies_name(rs)}")
    ]
    return problems


def source_configuration_file(rs: RecoverySettings) -> Path:
    return rs.copies.workdir / "source-configuration.json"


def vault_service_account(rs: RecoverySettings) -> str | None:
    path = source_configuration_file(rs)
    if not path.exists():
        return None
    found: str | None = json.loads(path.read_text()).get("vault_service_account")
    return found


# --- Tearing down ---------------------------------------------------------------------------

#: The copies root's resources the retention holds, or that hold it: kept from OpenTofu's
#: destroy, removed by the follow-up (or never: key rings and keys). The keys' grants stay
#: with them, so the vault's agent and Cloud Storage can still read what they keep.
LOCKED_ADDRESSES = (
    "google_storage_bucket.files",
    "google_backup_dr_backup_vault.database",
    "google_backup_dr_backup_plan.database",
    "google_kms_key_ring.recovery",
    "google_kms_crypto_key.recovery",
    "google_kms_crypto_key_iam_member.files",
    "google_kms_crypto_key_iam_member.source_database",
    "google_kms_crypto_key_iam_member.vault",
    "google_kms_crypto_key_iam_member.vault_service_database",
    "google_kms_crypto_key_iam_member.escrow",
)
#: What deletion protection guards in the copies root: turned off before the destroy.
PROTECTED = ("google_secret_manager_secret.escrow", "google_cloud_run_v2_job.replicate")


def _in_state(gcp: Gcp, root: str) -> list[str]:
    listed = gcp.run("tofu", f"-chdir=deploy/gcp/{root}", "state", "list", check=False)
    # One address a line: a for_each key can hold a space ("<secret> <member>").
    return [a for a in listed.stdout.splitlines() if a.strip()] if listed.returncode == 0 else []


def _initialized(gcp: Gcp, root: str) -> bool:
    return (gcp.root / "deploy" / "gcp" / root / ".terraform").is_dir()


def teardown_restored(recovery_gcp: Gcp, rs: RecoverySettings) -> None:
    """The restored deployment, with teardown.sh --bootstrap in the recovery project, as the
    recovery identity. Nothing to do if it never got as far as its production root."""
    s = rs.restored
    assert recovery_gcp.settings.project == s.project
    if not _initialized(recovery_gcp, "production"):
        return
    live.run_teardown(recovery_gcp, s, bootstrap=False)


def teardown_recovery_state(recovery_gcp: Gcp, rs: RecoverySettings) -> None:
    """The recovery administrators' bootstrap, which keeps the states of the copies and of
    the restored deployment: last, once both are gone. teardown.sh finds nothing left in
    the production root, or, if the run never reached it, no state of it in the bucket."""
    if not _initialized(recovery_gcp, "bootstrap"):
        return
    # The copies' state is in the same bucket: while it holds anything, deleting the
    # bucket would lose what's left of them (live run ikic-12070343 did).
    left = (
        _in_state(recovery_gcp, "recovery-copies")
        if _initialized(recovery_gcp, "recovery-copies")
        else []
    )
    assert not left, f"the copies' state still holds {len(left)} resources: kept the state"
    live.run_teardown(recovery_gcp, rs.restored)


def delete_association(copies_gcp: Gcp, rs: RecoverySettings) -> None:
    """The plan's association with the source's instance, in the source project, as the
    recovery identity (the attach role's delete permission), waiting for the operation; then
    forgotten by the copies root, whose deletion_policy would refuse to destroy it. Before
    the source's teardown removes the attach role."""
    name = association(rs)
    found = copies_gcp.run(
        "gcloud",
        "backup-dr",
        "backup-plan-associations",
        "describe",
        name,
        "--project",
        rs.source.project,
        "--format=value(name)",
        check=False,
    )
    if found.returncode == 0 and found.stdout.strip():
        copies_gcp.run(
            "gcloud",
            "backup-dr",
            "backup-plan-associations",
            "delete",
            name,
            "--project",
            rs.source.project,
            "--quiet",
            timeout=1800,
        )
    elif (
        found.returncode != 0
        and "NOT_FOUND" not in found.stderr
        and "not found" not in found.stderr
    ):
        raise AssertionError(f"the plan association {name} can't be read: {found.stderr[-2000:]}")
    if _initialized(copies_gcp, "recovery-copies"):
        for address in _in_state(copies_gcp, "recovery-copies"):
            if address.startswith("google_backup_dr_backup_plan_association.source"):
                copies_gcp.run("tofu", "-chdir=deploy/gcp/recovery-copies", "state", "rm", address)


def teardown_copies(copies_gcp: Gcp, rs: RecoverySettings) -> None:
    """The recovery-copies root, but what its retention holds: the copy job's schedule
    paused, its source configuration kept (source_grants_left reads it), the released
    images' registry emptied, deletion protection off, what retention holds forgotten
    (LOCKED_ADDRESSES), then the rest destroyed, the registry and the push role with it."""
    s = rs.copies
    if not _initialized(copies_gcp, "recovery-copies"):
        return
    copies_gcp.run(
        "gcloud",
        "scheduler",
        "jobs",
        "pause",
        copies_name(rs),
        f"--location={s.region}",
        "--project",
        s.project,
        check=False,
    )
    path = source_configuration_file(rs)
    if not path.exists():
        out = copies_gcp.run(
            "tofu",
            "-chdir=deploy/gcp/recovery-copies",
            "output",
            "-json",
            "source_configuration",
            check=False,
        )
        if out.returncode == 0 and out.stdout.strip().startswith("{"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(out.stdout)
    # The released images' registry goes with the destroy, images and all: its immutable
    # tags keep a tagged image's package from being deleted on its own (live run
    # ikic-12080204), but not the registry.
    state = _in_state(copies_gcp, "recovery-copies")
    # Protection off while the state still has what's locked: a target's dependencies
    # forgotten first would be planned anew (the key ring, which exists, then refused).
    overrides = ("-var", "deletion_protection=false", "-var", "association_enabled=false")
    targets = [f"-target={a}" for a in state if a.split("[")[0] in PROTECTED]
    if targets:
        copies_gcp.tofu(
            "recovery-copies",
            "apply",
            "-input=false",
            "-auto-approve",
            *overrides,
            *targets,
            log="copies.log",
        )
    # In one call: each call rewrites the state object, and Cloud Storage refuses more than
    # about one write a second to an object (429).
    locked = [a for a in state if a.split("[")[0] in LOCKED_ADDRESSES]
    if locked:
        copies_gcp.run("tofu", "-chdir=deploy/gcp/recovery-copies", "state", "rm", *locked)
    copies_gcp.tofu(
        "recovery-copies", "destroy", "-input=false", "-auto-approve", *overrides, log="copies.log"
    )


def fence_rule(rs: RecoverySettings) -> str:
    """The firewall rule that fences the source, made outside OpenTofu by the run."""
    return f"{rs.source.name}-fence"


def delete_fence(source_gcp: Gcp, rs: RecoverySettings) -> None:
    """The source's fence, before its teardown.sh: the network can't go while it's there."""
    found = source_gcp.run(
        "gcloud",
        "compute",
        "firewall-rules",
        "describe",
        fence_rule(rs),
        "--format=value(name)",
        "--project",
        rs.source.project,
        check=False,
    )
    if found.returncode == 0 and found.stdout.strip():
        source_gcp.run(
            "gcloud",
            "compute",
            "firewall-rules",
            "delete",
            fence_rule(rs),
            "--project",
            rs.source.project,
            "--quiet",
        )
    elif (
        found.returncode != 0
        and "was not found" not in found.stderr
        and "notFound" not in found.stderr
    ):
        raise AssertionError(f"the fence {fence_rule(rs)} can't be read: {found.stderr[-2000:]}")


def outside_state_file(rs: RecoverySettings) -> Path:
    """The release exercise's kept instances, which no OpenTofu state holds."""
    return rs.source.workdir / "outside-state.json"


#: How long teardown waits between asks while Cloud SQL is busy with an instance.
BUSY_WAIT = 30


def when_idle(source_gcp: Gcp, project: str, name: str, change: tuple[str, ...]) -> bool:
    """Makes `change` to the instance once it runs no operation; False to ask again. Cloud
    SQL refuses a change while another runs (409): in live run ikic-12081544, lifting the
    kept source's deletion protection met its backups' deletion, and teardown stopped."""
    running = source_gcp.run(
        "gcloud",
        "sql",
        "operations",
        "list",
        "--instance",
        name,
        "--filter=status!=DONE",
        "--format=value(name)",
        "--project",
        project,
        check=False,
    )
    if running.returncode == 0 and running.stdout.strip():
        return False
    done = source_gcp.run(
        "gcloud",
        "sql",
        "instances",
        *change,
        "--project",
        project,
        "--quiet",
        check=False,
        timeout=1800,
    )
    if done.returncode == 0:
        return True
    assert busy(done.stderr), f"gcloud sql instances {change[0]} {name}: {done.stderr[-2000:]}"
    return False


def delete_kept_instances(source_gcp: Gcp, rs: RecoverySettings) -> None:
    """The release exercise's failed instance and its replica, kept outside OpenTofu's state
    as a rollback keeps them: deletion protection lifted, each deleted (replicas first, as
    Cloud SQL asks), then their retained backups."""
    path = outside_state_file(rs)
    if not path.exists():
        return
    names = json.loads(path.read_text()).get("sql instances", [])
    found = {}
    for name in names:
        assert name.startswith(rs.source.name), f"{name} isn't this run's"
        described = source_gcp.run(
            "gcloud",
            "sql",
            "instances",
            "describe",
            name,
            "--project",
            rs.source.project,
            "--format=json",
            check=False,
        )
        if described.returncode == 0:
            found[name] = json.loads(described.stdout)
    project = rs.source.project
    for name in sorted(found, key=lambda n: not found[n].get("masterInstanceName")):
        for change in (("patch", name, "--no-deletion-protection"), ("delete", name)):
            until(
                f"{name}: {change[0]}",
                partial(when_idle, source_gcp, project, name, change),
                3600,
                BUSY_WAIT,
            )
    for name in names:
        backups = source_gcp.run(
            "gcloud",
            "sql",
            "backups",
            "list",
            f"--filter=instance={name}",
            "--format=value(name)",
            "--project",
            rs.source.project,
            check=False,
        )
        for backup in backups.stdout.split() if backups.returncode == 0 else []:
            source_gcp.run(
                "gcloud",
                "sql",
                "backups",
                "delete",
                backup,
                "--project",
                rs.source.project,
                "--quiet",
            )


def recovery_teardown_steps(
    source_gcp: Gcp, recovery_gcp: Gcp, copies_gcp: Gcp, rs: RecoverySettings
) -> list[tuple[str, Callable[[], object]]]:
    """What goes before the source's standard teardown, in order: the restored deployment;
    the plan association, while the recovery administrators still hold the attach role the
    source's teardown removes; the copies, but what their retention holds; the release
    exercise's kept instances; the source's fence, which would keep its network from being
    deleted; and last the recovery side's state, which the restored deployment and the copies
    shared. Each step skips what's already gone."""
    return [
        ("the restored deployment", lambda: teardown_restored(recovery_gcp, rs)),
        ("the plan association", lambda: delete_association(copies_gcp, rs)),
        ("the recovery copies, but what's locked", lambda: teardown_copies(copies_gcp, rs)),
        ("the release exercise's kept instances", lambda: delete_kept_instances(source_gcp, rs)),
        ("the source's fence", lambda: delete_fence(source_gcp, rs)),
        ("the recovery administrators' state", lambda: teardown_recovery_state(recovery_gcp, rs)),
    ]


# --- Day 8 ----------------------------------------------------------------------------------


def due(rs: RecoverySettings, torn_down: datetime.datetime) -> datetime.datetime:
    """When everything locked has passed its retention: the vault keeps a backup for the
    window plus a day, and no backup is taken after the association goes, at teardown."""
    return torn_down + datetime.timedelta(days=rs.window_days + 1)


def locked_left(after: Inventory, section: str, rs: RecoverySettings) -> list[str]:
    return sorted(x for x in after.listings.get(section, set()) if expected_locked(section, x, rs))


#: The day-8 script's start: it refuses before it's due, and runs gcloud (g) as the
#: recovery administrators, with a configuration and token of its own.
FOLLOWUP_HEAD = """#!/usr/bin/env bash
# Day 8 of the live recovery run {name}: removes what its copies' retention held, now
# that it has passed. Written by deploy/gcp/tests/gcp_recovery_inventory.py. Run it as
# the recovery administrators: IKI_GCP_RECOVERY_TOKEN_COMMAND prints their token.
set -euo pipefail
due={due}
if [[ $(date -u +%Y-%m-%dT%H:%M:%SZ) < $due ]]; then
  echo "Not yet: the retention holds until $due." >&2
  exit 1
fi
: "${{IKI_GCP_RECOVERY_TOKEN_COMMAND:?the recovery administrators token command}}"
# The token command runs with the caller's gcloud settings, before this script's own.
token=$(eval "$IKI_GCP_RECOVERY_TOKEN_COMMAND")
[[ -n $token ]] || {{ echo "The token command printed no token." >&2; exit 1; }}
export CLOUDSDK_CONFIG CLOUDSDK_AUTH_ACCESS_TOKEN_FILE
CLOUDSDK_CONFIG=$(mktemp -d)
trap 'rm -rf "$CLOUDSDK_CONFIG"' EXIT
CLOUDSDK_AUTH_ACCESS_TOKEN_FILE="$CLOUDSDK_CONFIG/token"
(umask 077; printf '%s\n' "$token" >"$CLOUDSDK_AUTH_ACCESS_TOKEN_FILE")
g() {{ gcloud "$@" --project {project} --quiet; }}
left=()
"""


def followup(
    rs: RecoverySettings, after: Inventory, now: datetime.datetime | None = None
) -> tuple[Path, datetime.datetime]:
    """The day-8 script, followup-day8.sh in the work directory, and when it's due. Run as
    the recovery identity (IKI_GCP_RECOVERY_TOKEN_COMMAND), it removes what after (the
    recovery project's inventory after tearing down) holds of this run's locked copies:
    the bucket's objects then the bucket, the vault's backups, the vault, the plan, and
    every version of the copies' keys scheduled for destruction. Then it checks nothing of
    the run is left but its key rings and keys, which Google Cloud never deletes."""
    when = due(rs, now or datetime.datetime.now(datetime.UTC))
    q = shlex.quote
    stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [FOLLOWUP_HEAD.format(name=rs.source.name, due=q(stamp), project=q(rs.project))]
    lines.append("# The locked bucket: every version of every object, then the bucket.")
    for bucket in locked_left(after, "buckets", rs):
        url = q(f"gs://{bucket}")
        lines += [
            f"if g storage buckets describe {url} >/dev/null 2>&1; then",
            f"  g storage buckets update {url} --clear-soft-delete >/dev/null || true",
            f"  g storage rm --all-versions --recursive {url}/'**' || true",
            f"  g storage buckets delete {url}",
            "fi",
            f"g storage buckets describe {url} >/dev/null 2>&1 && left+=({url})",
        ]
    lines.append("# The vault's backups, then the vault and its data sources, then the plan.")
    lines += [
        f"g backup-dr backups delete {q(b)} || true" for b in locked_left(after, "backups", rs)
    ]
    for listed in locked_left(after, "backup vaults", rs):
        vault = vault_name(rs, listed)
        # Each deletion is skipped once done, so a rerun picks up where the last one stopped:
        # a plan's deletion finishes after the script has looked.
        lines += [
            f"if g backup-dr backup-vaults describe {q(vault)} >/dev/null 2>&1; then",
            f"  g backup-dr backup-vaults delete {q(vault)} --ignore-inactive-datasources \\",
            "    --ignore-backup-plan-references --no-async",
            "fi",
            f"g backup-dr backup-vaults describe {q(vault)} >/dev/null 2>&1 && left+=({q(vault)})",
        ]
    for plan in locked_left(after, "backup plans", rs):
        lines += [
            f"if g backup-dr backup-plans describe {q(plan)} >/dev/null 2>&1; then",
            f"  g backup-dr backup-plans delete {q(plan)}",
            "fi",
            f"g backup-dr backup-plans describe {q(plan)} >/dev/null 2>&1 && left+=({q(plan)})",
        ]
    lines.append("# The copies' keys: rotation off, every version scheduled for destruction.")
    live_versions = "--filter='state=ENABLED OR state=DISABLED' --format='value(name)'"
    for key in sorted(k for k in after.key_versions if copies_key(k, rs)):
        lines += [
            f"g kms keys update {q(key)} --remove-rotation-schedule >/dev/null",
            f"for v in $(g kms keys versions list --key {q(key)} {live_versions}); do",
            '  g kms keys versions destroy "$v" >/dev/null',
            "done",
            f"[[ -z $(g kms keys versions list --key {q(key)} {live_versions}) ]] ||",
            f"  left+=({q('versions of ' + key)})",
        ]
    done = (
        f"Nothing of {rs.source.name} is left in {rs.project} but its key rings and keys, "
        "every version scheduled for destruction."
    )
    lines += [
        "if (( ${#left[@]} )); then printf 'Left: %s\\n' \"${left[@]}\" >&2; exit 1; fi",
        f"echo {q(done)}",
    ]
    path = rs.source.workdir / "followup-day8.sh"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o700)
    return path, when


def record_followup(rs: RecoverySettings, when: datetime.datetime, script: Path) -> Path:
    """A pending follow-up in the local ledger (IKI_LIVE_LEDGER), never the repository:
    followups.md, one entry per run, with what's left and the script that removes it."""
    LEDGER.mkdir(parents=True, exist_ok=True)
    path = LEDGER / "followups.md"
    pacific = when.astimezone(_pacific()).strftime("%Y-%m-%d %H:%M %Z")
    entry = (
        f"\n- [ ] {rs.source.name}: due {pacific}. Left in the recovery project by design: the "
        f"locked bucket {locked_bucket(rs)}, the vault and plan {copies_name(rs)} with its "
        f"backups, and the key ring {copies_name(rs)}'s key versions. Run `{script}` as the "
        "recovery administrators (IKI_GCP_RECOVERY_TOKEN_COMMAND); it refuses before it's due.\n"
    )
    if not path.exists():
        path.write_text("# Live run follow-ups\n")
    with path.open("a") as out:
        out.write(entry)
    return path


def _pacific() -> datetime.tzinfo:
    from zoneinfo import ZoneInfo

    return ZoneInfo("America/Los_Angeles")
