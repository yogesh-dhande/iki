"""The live recovery test's inventory of its second project, what it may leave there, the
source project's grants to the recovery administrators, the teardown's order and the day-8
follow-up (gcp_recovery_inventory.py), and what the run builds from what it finds
(gcp_recovery.py), checked offline: no project, no credentials."""

import datetime
import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import gcp_recovery
import gcp_recovery_inventory as rec
import gcp_recovery_locks as locks
import gcp_recovery_probe as probe
import pytest
import test_gcp_live as live
from gcp_recovery import RecoverySettings
from test_gcp_live import Inventory, Settings

RUN = "ikic-12071530"
SOURCE = Settings(
    project="shared-lab",
    name=RUN,
    region="us-central1",
    dr_region="us-east1",
    multi_region="us",
    zones=("us-central1-b", "us-central1-c"),
    data_access=(),
    token_command="true",
    workdir=Path("/nonexistent"),
)
RECOVERY = "lab-recovery"
APIS = "compute.googleapis.com\nstorage.googleapis.com\nbackupdr.googleapis.com\n"
VAULT = f"projects/{RECOVERY}/locations/us-central1/backupVaults/{RUN}-recovery"
PLAN = f"projects/{RECOVERY}/locations/us-central1/backupPlans/{RUN}-recovery"
SOURCE_KEY = f"projects/{RECOVERY}/locations/us-central1/keyRings/{RUN}-recovery/cryptoKeys/files"
RESTORED_KEY = f"projects/{RECOVERY}/locations/us-central1/keyRings/{RUN}-r/cryptoKeys/database"


def settings(tmp_path: Path) -> RecoverySettings:
    return RecoverySettings(
        source=replace(SOURCE, workdir=tmp_path), project=RECOVERY, token_command="true"
    )


@pytest.fixture(autouse=True)
def no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "LISTING_WAIT", 0)


class Fake:
    """One identity's tools in one project: gcloud answering as `answers` says, by the start
    of its arguments (each answer in turn, the last for good), else with nothing; OpenTofu
    with the state `state`. Every call goes into `log`, with the project it ran in."""

    def __init__(
        self,
        project: str,
        root: Path,
        answers: dict[tuple[str, ...], list[tuple[int, str, str]]] | None = None,
        log: list[tuple[str, ...]] | None = None,
        state: list[str] | None = None,
        policy: dict[str, Any] | None = None,
    ) -> None:
        self.settings = replace(SOURCE, project=project, workdir=root)
        self.root = root
        self.answers = {("services", "list"): [(0, APIS, "")], **(answers or {})}
        self.log = log if log is not None else []
        self.state = state or []
        self.policy = policy or {"bindings": []}

    def run(self, *argv: str, check: bool = True, **kwargs: Any) -> Any:
        if argv[0] == "tofu":
            self.log.append((self.settings.project, *argv))
            if "state" in argv and "list" in argv:
                return SimpleNamespace(returncode=0, stdout="\n".join(self.state), stderr="")
            if "state" in argv and "rm" in argv:
                for address in argv[argv.index("rm") + 1 :]:
                    self.state.remove(address)
            if "output" in argv:
                body = json.dumps({"vault_service_account": "vault-agent@x.test"})
                return SimpleNamespace(returncode=0, stdout=body, stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        assert argv[0] == "gcloud"
        project = argv[argv.index("--project") + 1]
        args = tuple(
            a for i, a in enumerate(argv[1:], 1) if a != "--project" and argv[i - 1] != "--project"
        )
        self.log.append((project, *args))
        for start, replies in self.answers.items():
            if args[: len(start)] == start:
                code, out, err = replies.pop(0) if len(replies) > 1 else replies[0]
                if check and code:
                    raise AssertionError(err)
                return SimpleNamespace(returncode=code, stdout=out, stderr=err)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def gcloud_json(self, *args: str) -> Any:
        assert args[:2] == ("projects", "get-iam-policy")
        return self.policy

    def tofu(self, root: str, *args: str, log: str = "tofu.log", timeout: float = 0) -> None:
        self.log.append((self.settings.project, "tofu", root, *args))

    def mint(self) -> None:
        pass

    def stream(self, *argv: str, log: str = "", timeout: float = 0) -> None:
        self.log.append((self.settings.project, *argv))


def inventory(**sections: set[str]) -> Inventory:
    listings: dict[str, set[str]] = {section: set() for section in live.LISTINGS}
    listings["apis"] = set(APIS.split())
    for section in rec.backup_listings("us-central1"):
        listings[section] = set()
    for section, lines in sections.items():
        listings[section.replace("_", " ")] = lines
    return Inventory(
        listings=listings,
        key_versions={},
        bindings=set(),
        audit_configs=[],
        binauthz=None,
    )


# --- The inventory ------------------------------------------------------------------------------


def test_the_recovery_inventory_lists_backup_and_dr_cloud_run_and_scheduler(
    tmp_path: Path,
) -> None:
    rs = settings(tmp_path)
    gcp = Fake(
        RECOVERY,
        tmp_path,
        {
            ("backup-dr", "backup-vaults"): [(0, f"{VAULT}\n", "")],
            ("backup-dr", "backups"): [(0, f"{VAULT}/dataSources/d1/backups/b1\n", "")],
            ("scheduler", "jobs"): [(0, f"{RUN}-recovery\n", "")],
        },
    )
    found = rec.recovery_inventory(gcp, rs)  # type: ignore[arg-type]
    assert found.listings["backup vaults"] == {VAULT}
    assert found.listings["backups"] == {f"{VAULT}/dataSources/d1/backups/b1"}
    assert found.listings["scheduler jobs"] == {f"{RUN}-recovery"}
    assert gcp.log[next(i for i, c in enumerate(gcp.log) if c[1:3] == ("scheduler", "jobs"))][
        :5
    ] == ("lab-recovery", "scheduler", "jobs", "list", "--location=us-central1")


def test_a_backup_listing_that_fails_isnt_empty(tmp_path: Path) -> None:
    gcp = Fake(
        RECOVERY,
        tmp_path,
        {("backup-dr", "data-sources"): [(1, "", "ERROR: backupdr.bvdataSources.list denied")]},
    )
    with pytest.raises(live.IncompleteInventoryError, match="backup data sources"):
        rec.recovery_inventory(gcp, settings(tmp_path))  # type: ignore[arg-type]


def test_backup_and_dr_off_lists_nothing(tmp_path: Path) -> None:
    off = (1, "", "ERROR: API [backupdr.googleapis.com] not enabled on project")
    gcp = Fake(
        RECOVERY,
        tmp_path,
        {("services", "list"): [(0, "storage.googleapis.com\n", "")], ("backup-dr",): [off]},
    )
    found = rec.recovery_inventory(gcp, settings(tmp_path))  # type: ignore[arg-type]
    assert found.listings["backup vaults"] == set()


def test_the_inventory_is_taken_as_the_recovery_identity(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="recovery project"):
        rec.recovery_inventory(Fake("shared-lab", tmp_path), settings(tmp_path))  # type: ignore[arg-type]


# --- What may be left ---------------------------------------------------------------------------


def test_what_the_copies_retention_holds_is_left_and_nothing_else(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    before = inventory()
    after = inventory(
        buckets={f"{RUN}-recovery-{RECOVERY}"},
        backup_vaults={VAULT},
        backup_data_sources={f"{VAULT}/dataSources/d1"},
        backups={f"{VAULT}/dataSources/d1/backups/b1"},
        backup_plans={PLAN},
        custom_roles={f"projects/{RECOVERY}/roles/ikic_12071530_observe_recovery\tTrue"},
    )
    after.key_versions = {
        SOURCE_KEY: {"1\tENABLED"},
        RESTORED_KEY: {"1\tDESTROY_SCHEDULED"},
    }
    assert rec.recovery_leftovers(before, after, rs) == []


@pytest.mark.parametrize(
    ("section", "line"),
    [
        ("secrets", f"projects/1/secrets/{RUN}-recovery-escrow-secret-key"),
        ("service accounts", f"{RUN}-copy-1a2b3c4d@{RECOVERY}.iam.gserviceaccount.com"),
        ("cloud run jobs", f"{RUN}-recovery"),
        ("scheduler jobs", f"projects/{RECOVERY}/locations/us-central1/jobs/{RUN}-recovery"),
        ("sql instances", f"{RUN}-r\tRUNNABLE"),
        ("buckets", f"{RUN}-r-files-{RECOVERY}"),
        ("artifact registry", f"projects/{RECOVERY}/locations/us-central1/repositories/{RUN}-r"),
        ("backup vaults", f"projects/{RECOVERY}/locations/us-central1/backupVaults/{RUN}-other"),
        ("custom roles", f"projects/{RECOVERY}/roles/ikic_12071530_observe_recovery\t"),
        ("custom roles", f"projects/{RECOVERY}/roles/ikic_12071530_release_push\t"),
        (
            "artifact registry",
            f"projects/{RECOVERY}/locations/us-central1/repositories/{RUN}-recovery-images",
        ),
    ],
)
def test_anything_else_of_the_run_left_in_the_recovery_project_is_reported(
    tmp_path: Path, section: str, line: str
) -> None:
    after = inventory()
    after.listings[section] = {line}
    problems = rec.recovery_leftovers(inventory(), after, settings(tmp_path))
    assert problems == [f"{section}: {line}"]


def test_the_restored_deployments_keys_must_be_scheduled_for_destruction(tmp_path: Path) -> None:
    after = inventory()
    after.key_versions = {RESTORED_KEY: {"1\tENABLED"}, SOURCE_KEY: {"1\tENABLED"}}
    problems = rec.recovery_leftovers(inventory(), after, settings(tmp_path))
    assert problems == [f"{RESTORED_KEY}: version 1\tENABLED, not scheduled for destruction"]


def test_what_was_in_the_recovery_project_before_must_still_be_there(tmp_path: Path) -> None:
    before = inventory(buckets={"lab-archive"})
    problems = rec.recovery_leftovers(before, inventory(), settings(tmp_path))
    assert problems == ["buckets: lab-archive is gone, which was there before"]


# --- The source project's grants ------------------------------------------------------------

ROLE = "projects/shared-lab/roles/ikic_12071530_recovery_attach"
ADMIN = f"serviceAccount:admin@{RECOVERY}.iam.gserviceaccount.com"
AGENT = "serviceAccount:service-2@gcp-sa-backupdr-pr.iam.gserviceaccount.com"


def source(tmp_path: Path, roles: str = "", bindings: list[Any] | None = None) -> Fake:
    answers: dict[tuple[str, ...], list[tuple[int, str, str]]] = {
        ("iam", "roles", "list"): [(0, roles, "")]
    }
    return Fake("shared-lab", tmp_path, answers, policy={"bindings": bindings or []})


def test_a_deleted_attach_role_and_no_grants_is_clean(tmp_path: Path) -> None:
    gcp = source(tmp_path, f"{ROLE}\tTrue\n")
    assert rec.source_grants_left(gcp, settings(tmp_path), before=set()) == []  # type: ignore[arg-type]


def test_an_attach_role_left_undeleted_is_reported(tmp_path: Path) -> None:
    gcp = source(tmp_path, f"{ROLE}\t\n")
    problems = rec.source_grants_left(gcp, settings(tmp_path), before=set())  # type: ignore[arg-type]
    assert problems == [f"custom roles: {ROLE} isn't deleted"]


def test_a_binding_left_to_the_attach_role_or_for_the_vault_agent_is_reported(
    tmp_path: Path,
) -> None:
    other = "serviceAccount:service-3@gcp-sa-backupdr-pr.iam.gserviceaccount.com"
    bindings = [
        {"role": ROLE, "members": [ADMIN]},
        {"role": "roles/backupdr.cloudSqlOperator", "members": [AGENT, other]},
    ]
    gcp = source(tmp_path, f"{ROLE}\tTrue\n", bindings)
    before = {("roles/backupdr.cloudSqlOperator", other)}
    problems = rec.source_grants_left(gcp, settings(tmp_path), before=before)  # type: ignore[arg-type]
    assert problems == [
        f"IAM: {ADMIN} still has {ROLE}",
        f"IAM: {AGENT} still has roles/backupdr.cloudSqlOperator",
    ]


def test_a_clone_role_left_undeleted_or_still_granted_is_reported(tmp_path: Path) -> None:
    clone = ROLE.replace("_recovery_attach", "_recovery_clone")
    bindings = [{"role": clone, "members": [ADMIN]}]
    gcp = source(tmp_path, f"{ROLE}\tTrue\n{clone}\t\n", bindings)
    problems = rec.source_grants_left(gcp, settings(tmp_path), before=set())  # type: ignore[arg-type]
    assert problems == [f"custom roles: {clone} isn't deleted", f"IAM: {ADMIN} still has {clone}"]


def test_without_before_the_vault_agent_comes_from_the_kept_configuration(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    rs.copies.workdir.mkdir(parents=True)
    rec.source_configuration_file(rs).write_text(
        json.dumps({"vault_service_account": AGENT.removeprefix("serviceAccount:")})
    )
    other = "serviceAccount:service-3@gcp-sa-backupdr-pr.iam.gserviceaccount.com"
    bindings = [{"role": "roles/backupdr.cloudSqlOperator", "members": [AGENT, other]}]
    problems = rec.source_grants_left(source(tmp_path, "", bindings), rs)  # type: ignore[arg-type]
    assert problems == [f"IAM: {AGENT} still has roles/backupdr.cloudSqlOperator"]


def test_a_plan_association_left_in_the_source_is_reported(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    left = (
        0,
        f"{rec.association(rs)}\nprojects/shared-lab/locations/x/backupPlanAssociations/lab\n",
        "",
    )
    gcp = source(tmp_path)
    gcp.answers[("backup-dr", "backup-plan-associations")] = [left]
    problems = rec.source_grants_left(gcp, rs, before=set())  # type: ignore[arg-type]
    assert problems == [f"backup plan associations: {rec.association(rs)}"]


def test_a_source_listing_that_fails_isnt_clean(tmp_path: Path) -> None:
    gcp = source(tmp_path)
    gcp.answers[("iam", "roles", "list")] = [(1, "", "ERROR: denied")]
    with pytest.raises(live.IncompleteInventoryError, match="custom roles"):
        rec.source_grants_left(gcp, settings(tmp_path), before=set())  # type: ignore[arg-type]


# --- Tearing down ---------------------------------------------------------------------------

LOCKED_STATE = [
    "google_storage_bucket.files",
    "google_backup_dr_backup_vault.database",
    "google_backup_dr_backup_plan.database",
    "google_kms_key_ring.recovery",
    'google_kms_crypto_key.recovery["files"]',
    'google_kms_crypto_key_iam_member.vault["vault"]',
]
DESTROYED_STATE = [
    "google_backup_dr_backup_plan_association.source[0]",
    'google_secret_manager_secret.escrow["secret-key"]',
    "google_cloud_run_v2_job.replicate[0]",
    "google_service_account.replicator",
    "google_project_iam_custom_role.observe",
]


def test_teardown_deletes_the_association_before_the_source_loses_the_grants(
    tmp_path: Path,
) -> None:
    rs = settings(tmp_path)
    log: list[tuple[str, ...]] = []
    (tmp_path / "copies" / "deploy/gcp/recovery-copies/.terraform").mkdir(parents=True)
    exists = (0, f"{rec.association(rs)}\n", "")
    copies = Fake(
        RECOVERY,
        tmp_path / "copies",
        {
            ("backup-dr", "backup-plan-associations", "describe"): [exists],
        },
        log,
        [*LOCKED_STATE, *DESTROYED_STATE],
    )
    restored = Fake(RECOVERY, tmp_path / "recovery", log=log)
    fence = (0, f"{RUN}-fence\n", "")
    src = Fake("shared-lab", tmp_path, {("compute", "firewall-rules", "describe"): [fence]}, log)
    steps = rec.recovery_teardown_steps(src, restored, copies, rs)  # type: ignore[arg-type]
    assert [name for name, _ in steps] == [
        "the restored deployment",
        "the plan association",
        "the recovery copies, but what's locked",
        "the release exercise's kept instances",
        "the source's fence",
        "the recovery administrators' state",
    ]
    for _, step in steps:
        step()
    deleted = log.index(
        (
            "shared-lab",
            "backup-dr",
            "backup-plan-associations",
            "delete",
            rec.association(rs),
            "--quiet",
        )
    )
    forgot = log.index(
        (RECOVERY, "tofu", "-chdir=deploy/gcp/recovery-copies", "state", "rm", DESTROYED_STATE[0])
    )
    destroy = next(i for i, c in enumerate(log) if c[1:4] == ("tofu", "recovery-copies", "destroy"))
    fenced = log.index(
        ("shared-lab", "compute", "firewall-rules", "delete", f"{RUN}-fence", "--quiet")
    )
    assert fenced > destroy

    assert deleted < forgot < destroy
    # What retention holds is forgotten, never destroyed; what it doesn't is destroyed.
    assert copies.state == DESTROYED_STATE[1:]
    protected_off = next(
        i for i, c in enumerate(log) if c[1:4] == ("tofu", "recovery-copies", "apply")
    )
    assert protected_off < destroy
    # Before anything locked is forgotten: a target's forgotten dependency would be made anew.
    first_forgotten = min(
        i
        for i, c in enumerate(log)
        if c[1:5] == ("tofu", "-chdir=deploy/gcp/recovery-copies", "state", "rm")
        and set(c[5:]) & set(LOCKED_STATE)
    )
    assert protected_off < first_forgotten
    # All in one write of the state: Cloud Storage refuses rapid rewrites of one object.
    (forgotten,) = [c for c in log if set(c[5:]) & set(LOCKED_STATE)]
    assert set(forgotten[5:]) == set(LOCKED_STATE)
    assert (
        "deletion_protection=false" in log[destroy]
        and "deletion_protection=false" in log[protected_off]
    )
    assert {f"-target={a}" for a in DESTROYED_STATE[1:3]} <= set(log[protected_off])
    assert json.loads(rec.source_configuration_file(rs).read_text())["vault_service_account"]


def test_an_association_already_gone_is_skipped(tmp_path: Path) -> None:
    gone = (1, "", "ERROR: (gcloud.backup-dr...) NOT_FOUND: Resource not found")
    copies = Fake(
        RECOVERY, tmp_path, {("backup-dr", "backup-plan-associations", "describe"): [gone]}
    )
    rec.delete_association(copies, settings(tmp_path))  # type: ignore[arg-type]
    assert not [c for c in copies.log if "delete" in c]


def test_an_association_that_cant_be_read_fails_the_step(tmp_path: Path) -> None:
    denied = (1, "", "ERROR: PERMISSION_DENIED: backupdr.backupPlanAssociations.get")
    copies = Fake(
        RECOVERY, tmp_path, {("backup-dr", "backup-plan-associations", "describe"): [denied]}
    )
    with pytest.raises(AssertionError, match="can't be read"):
        rec.delete_association(copies, settings(tmp_path))  # type: ignore[arg-type]


def test_nothing_of_the_restored_deployment_made_means_nothing_to_tear_down(tmp_path: Path) -> None:
    restored = Fake(RECOVERY, tmp_path)
    rec.teardown_restored(restored, settings(tmp_path))  # type: ignore[arg-type]
    rec.teardown_recovery_state(restored, settings(tmp_path))  # type: ignore[arg-type]
    assert restored.log == []


def test_the_shared_recovery_state_goes_only_after_both_roots(tmp_path: Path) -> None:
    """The restored deployment's teardown leaves the bootstrap: the copies' state is in it.
    The last step takes it, even if the run never reached the production root."""
    rs = settings(tmp_path)
    recovery = Fake(RECOVERY, tmp_path / "recovery")
    for root in ("production", "bootstrap"):
        (tmp_path / "recovery" / "deploy" / "gcp" / root / ".terraform").mkdir(parents=True)
    rec.teardown_restored(recovery, rs)  # type: ignore[arg-type]
    assert recovery.log == [
        (RECOVERY, "deploy/gcp/scripts/teardown.sh", RECOVERY, f"{RUN}-r"),
    ]
    recovery.log.clear()
    (tmp_path / "recovery" / "deploy" / "gcp" / "production" / ".terraform").rmdir()
    rec.teardown_recovery_state(recovery, rs)  # type: ignore[arg-type]
    assert recovery.log == [
        (RECOVERY, "deploy/gcp/scripts/teardown.sh", RECOVERY, f"{RUN}-r", "--bootstrap"),
    ]


def test_the_release_exercises_kept_instances_go_replica_first(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    rec.outside_state_file(rs).write_text(json.dumps({"sql instances": [RUN, f"{RUN}-dr"]}))
    src = Fake(
        "shared-lab",
        tmp_path,
        {
            ("sql", "instances", "describe", RUN): [(0, "{}", "")],
            ("sql", "instances", "describe", f"{RUN}-dr"): [(0, '{"masterInstanceName": "x"}', "")],
            ("sql", "backups", "list"): [(0, "b1\n", "")],
        },
    )
    rec.delete_kept_instances(src, rs)  # type: ignore[arg-type]
    deletes = [c[4] for c in src.log if c[1:4] == ("sql", "instances", "delete")]
    assert deletes == [f"{RUN}-dr", RUN]
    patched = [c[4] for c in src.log if c[1:4] == ("sql", "instances", "patch")]
    assert patched == deletes


def test_a_kept_instance_busy_with_another_operation_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Live run ikic-12081544: lifting the kept source's deletion protection met its backups'
    # deletion, Cloud SQL refused it (409), and teardown stopped with the instance left.
    monkeypatch.setattr(rec, "BUSY_WAIT", 0)
    rs = settings(tmp_path)
    rec.outside_state_file(rs).write_text(json.dumps({"sql instances": [RUN]}))
    refused = (
        "ERROR: (gcloud.sql.instances.patch) HTTPError 409: Operation failed because another "
        "operation was already in progress. Try your request after the current operation is "
        "complete."
    )
    src = Fake(
        "shared-lab",
        tmp_path,
        {
            ("sql", "instances", "describe", RUN): [(0, "{}", "")],
            ("sql", "operations", "list"): [(0, "op-backup-delete\n", ""), (0, "", "")],
            ("sql", "instances", "patch", RUN): [(1, "", refused), (0, "", "")],
        },
    )
    rec.delete_kept_instances(src, rs)  # type: ignore[arg-type]
    changes = [c[3] for c in src.log if c[1:3] == ("sql", "instances") and c[3] != "describe"]
    assert changes == ["patch", "patch", "delete"]


def test_a_kept_instance_change_refused_otherwise_stops_teardown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rec, "BUSY_WAIT", 0)
    rs = settings(tmp_path)
    rec.outside_state_file(rs).write_text(json.dumps({"sql instances": [RUN]}))
    denied = "ERROR: (gcloud.sql.instances.patch) HTTPError 403: Forbidden"
    src = Fake(
        "shared-lab",
        tmp_path,
        {
            ("sql", "instances", "describe", RUN): [(0, "{}", "")],
            ("sql", "instances", "patch", RUN): [(1, "", denied)],
        },
    )
    with pytest.raises(AssertionError, match="403"):
        rec.delete_kept_instances(src, rs)  # type: ignore[arg-type]


def test_a_kept_instance_not_of_this_run_is_refused(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    rec.outside_state_file(rs).write_text(json.dumps({"sql instances": ["lab-production"]}))
    with pytest.raises(AssertionError, match="isn't this run's"):
        rec.delete_kept_instances(Fake("shared-lab", tmp_path), rs)  # type: ignore[arg-type]


# --- Day 8 ----------------------------------------------------------------------------------


def test_the_follow_up_names_only_this_runs_locked_copies(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    other_vault = f"projects/{RECOVERY}/locations/us-central1/backupVaults/ikic-12010101-recovery"
    after = inventory(
        buckets={f"{RUN}-recovery-{RECOVERY}", f"ikic-12010101-recovery-{RECOVERY}", "lab-archive"},
        backup_vaults={VAULT, other_vault},
        backups={f"{VAULT}/dataSources/d1/backups/b1", f"{other_vault}/dataSources/d/backups/b"},
        backup_plans={PLAN},
    )
    other_key = SOURCE_KEY.replace(RUN, "ikic-12010101")
    after.key_versions = {
        SOURCE_KEY: {"1\tENABLED"},
        RESTORED_KEY: {"1\tDESTROYED"},
        other_key: set(),
    }
    torn_down = datetime.datetime(2026, 12, 7, 22, 0, tzinfo=datetime.UTC)
    path, when = rec.followup(rs, after, torn_down)
    script = path.read_text()
    assert path == tmp_path / "followup-day8.sh" and path.stat().st_mode & 0o100
    assert when == datetime.datetime(2026, 12, 15, 22, 0, tzinfo=datetime.UTC)
    assert "due=2026-12-15T22:00:00Z" in script
    for name in (
        f"gs://{RUN}-recovery-{RECOVERY}",
        VAULT,
        PLAN,
        f"{VAULT}/dataSources/d1/backups/b1",
        SOURCE_KEY,
    ):
        assert name in script
    for name in ("ikic-12010101", "lab-archive", RESTORED_KEY):
        assert name not in script
    assert (
        script.index("backups delete")
        < script.index("backup-vaults delete")
        < script.index("backup-plans delete")
    )
    subprocess.run(["bash", "-n", str(path)], check=True)  # noqa: S603, S607


def test_the_follow_up_refuses_before_its_due(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    path, _ = rec.followup(rs, inventory(), datetime.datetime.now(datetime.UTC))
    ran = subprocess.run(  # noqa: S603
        ["bash", str(path)],  # noqa: S607 - bash from PATH, as the follow-up runs
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert ran.returncode == 1 and "Not yet" in ran.stderr


def test_a_due_follow_up_gets_its_token_with_the_callers_gcloud_settings(tmp_path: Path) -> None:
    # Live on 2026-12-15: the token command inherited the script's empty configuration
    # and its not-yet-written token file, so impersonation failed and nothing ran.
    rs = settings(tmp_path)
    after = inventory(buckets={f"{RUN}-recovery-{RECOVERY}"})
    path, _ = rec.followup(rs, after, datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
    bin_dir, seen, caller = tmp_path / "bin", tmp_path / "seen", tmp_path / "caller-gcloud"
    bin_dir.mkdir()
    gcloud = bin_dir / "gcloud"
    gcloud.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1 $2" == "auth print-access-token" ]]; then\n'
        '  echo "token config=$CLOUDSDK_CONFIG file=${CLOUDSDK_AUTH_ACCESS_TOKEN_FILE-}"'
        f" >>{seen}\n"
        "  echo the-token\n"
        "  exit 0\n"
        "fi\n"
        f'echo "call $1 $2 with $(cat "$CLOUDSDK_AUTH_ACCESS_TOKEN_FILE")" >>{seen}\n'
        # Nothing is left to describe, so every describe finds nothing.
        "exit 1\n"
    )
    gcloud.chmod(0o755)
    ran = subprocess.run(  # noqa: S603
        ["bash", str(path)],  # noqa: S607 - bash from PATH, as the follow-up runs
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "CLOUDSDK_CONFIG": str(caller),
            "IKI_GCP_RECOVERY_TOKEN_COMMAND": "gcloud auth print-access-token",
        },
    )
    assert ran.returncode == 0, ran.stderr
    lines = seen.read_text().splitlines()
    assert lines[0] == f"token config={caller} file="
    assert lines[1:] and all(line.endswith("with the-token") for line in lines[1:])


def test_a_follow_up_run_again_finishes_once_everything_is_gone(tmp_path: Path) -> None:
    # Live on 2026-12-15: a plan's deletion finished after the first run had looked, and
    # the rerun stopped at the vault, already deleted.
    rs = settings(tmp_path)
    after = inventory(
        buckets={f"{RUN}-recovery-{RECOVERY}"},
        backup_vaults={VAULT},
        backups={f"{VAULT}/dataSources/d1/backups/b1"},
        backup_plans={PLAN},
    )
    path, _ = rec.followup(rs, after, datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gcloud = bin_dir / "gcloud"
    # Every resource is gone: each describe, and each deletion, is a 404.
    gcloud.write_text(
        "#!/usr/bin/env bash\n"
        '[[ "$1 $2" == "auth print-access-token" ]] && { echo the-token; exit 0; }\n'
        "exit 1\n"
    )
    gcloud.chmod(0o755)
    ran = subprocess.run(  # noqa: S603
        ["bash", str(path)],  # noqa: S607 - bash from PATH, as the follow-up runs
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "IKI_GCP_RECOVERY_TOKEN_COMMAND": "gcloud auth print-access-token",
        },
    )
    assert ran.returncode == 0, ran.stderr
    assert "Nothing of" in ran.stdout


def test_a_follow_up_refuses_a_token_command_that_prints_nothing(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    path, _ = rec.followup(rs, inventory(), datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
    ran = subprocess.run(  # noqa: S603
        ["bash", str(path)],  # noqa: S607 - bash from PATH, as the follow-up runs
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "IKI_GCP_RECOVERY_TOKEN_COMMAND": "true"},
    )
    assert ran.returncode == 1 and "printed no token" in ran.stderr


def test_a_follow_up_is_kept_in_the_local_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rec, "LEDGER", tmp_path / "ledger")
    rs = settings(tmp_path)
    when = datetime.datetime(2026, 12, 15, 22, 0, tzinfo=datetime.UTC)
    path = rec.record_followup(rs, when, tmp_path / "followup-day8.sh")
    rec.record_followup(rs, when, tmp_path / "followup-day8.sh")
    text = path.read_text()
    assert (
        text.startswith("# Live run follow-ups\n")
        and text.count(f"- [ ] {RUN}: due 2026-12-15 14:00 PST") == 2
    )
    assert str(tmp_path / "followup-day8.sh") in text


@pytest.mark.parametrize(
    "stderr",
    [
        "Error: PUT https://us-central1-docker.pkg.dev/v2/p/r/iki-server/manifests/released: "
        "MANIFEST_INVALID: cannot update tag released. The repository has enabled tag immutability",
        "DENIED: Permission 'artifactregistry.tags.update' denied on resource",
        'ERROR: (gcloud.artifacts.docker.images.delete) {"code": 403}',
    ],
)
def test_the_registrys_refusals_count_as_refusals(stderr: str) -> None:
    """Artifact Registry's tag immutability is the refusal the add-only check wants (live run
    ikic-12080204 failed it for want of the word)."""
    assert gcp_recovery.refused(stderr)


def test_an_error_of_another_kind_isnt_a_refusal() -> None:
    assert not gcp_recovery.refused("Error: GET https://us-central1-docker.pkg.dev/v2/: 503")


def test_the_copies_teardown_leaves_the_registrys_images_to_its_destroy(tmp_path: Path) -> None:
    """A tagged image's package can't be deleted from an immutable-tag registry, so
    teardown deletes no package: OpenTofu's destroy deletes the registry, images and all."""
    (tmp_path / "deploy/gcp/recovery-copies/.terraform").mkdir(parents=True)
    copies = Fake(RECOVERY, tmp_path, state=[*LOCKED_STATE, *DESTROYED_STATE])
    rec.teardown_copies(copies, settings(tmp_path))  # type: ignore[arg-type]
    assert not [c for c in copies.log if "packages" in c]
    assert any("destroy" in c for c in copies.log)


def test_a_fence_already_gone_is_skipped_and_one_left_is_a_leftover(tmp_path: Path) -> None:
    gone = (1, "", "ERROR: The resource 'projects/shared-lab/global/firewalls/x' was not found")
    src = Fake("shared-lab", tmp_path, {("compute", "firewall-rules", "describe"): [gone]})
    rec.delete_fence(src, settings(tmp_path))  # type: ignore[arg-type]
    assert not [c for c in src.log if "delete" in c]
    after = inventory(firewalls={f"{RUN}-fence\t{RUN}"})
    assert live.leftovers(inventory(), after, SOURCE) == [f"firewalls: {RUN}-fence\t{RUN}"]


# --- What the run builds from what it finds (gcp_recovery.py) --------------------------------

GCP = Path(__file__).resolve().parents[1]


def declared(root: str) -> dict[str, bool]:
    """A root's variables, and whether each has a default."""
    found = {}
    for path in (GCP / root).glob("*.tf"):
        for match in re.finditer(r'^variable "(\w+)" \{(.*?)^\}', path.read_text(), re.M | re.S):
            found[match.group(1)] = "default" in match.group(2)
    return found


def output_keys(root: str, output: str) -> set[str]:
    for path in (GCP / root).glob("*.tf"):
        match = re.search(
            rf'^output "{output}" \{{.*?value = \{{(.*?)^  \}}', path.read_text(), re.M | re.S
        )
        if match:
            return set(re.findall(r"^\s+(\w+)\s+=", match.group(1), re.M))
    raise AssertionError(f"no output {output} in {root}")


def test_the_copies_first_phase_is_what_the_copies_root_takes(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    found = gcp_recovery.copies_variables(
        rs,
        source_number="123",
        administrator="serviceAccount:admin@lab-recovery.iam.gserviceaccount.com",
        source="serviceAccount:deployer@shared-lab.iam.gserviceaccount.com",
        vault_lock_time=datetime.datetime(2026, 12, 7, 18, 0, tzinfo=datetime.UTC),
    )
    variables = declared("recovery-copies")
    assert set(found) <= set(variables), set(found) - set(variables)
    assert {v for v, default in variables.items() if not default} <= set(found)
    assert found["association_enabled"] is False and "replicator_image" not in found
    assert found["vault_lock_time"] == "2026-12-07T18:00:00Z"
    # The source's identity only adds; the recovery identity administers.
    assert (
        found["escrow_writers"]
        == found["image_pushers"]
        == ["serviceAccount:deployer@shared-lab.iam.gserviceaccount.com"]
    )
    assert found["administrators"] == ["serviceAccount:admin@lab-recovery.iam.gserviceaccount.com"]


def test_the_preflight_predicts_the_copies_configuration_by_its_names(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    found = gcp_recovery.predicted_copies(rs, "serviceAccount:admin@x.iam.gserviceaccount.com")
    assert set(found) == output_keys("recovery-copies", "source_configuration")
    assert found["vault"] == VAULT and found["plan"] == PLAN
    assert found["files_bucket"] == f"{RUN}-recovery-{RECOVERY}"
    # The replicator's account ID, as replication.tf derives it.
    digest = hashlib.sha256(RUN.encode()).hexdigest()[:8]
    assert found["file_reader"].startswith(f"serviceAccount:{RUN[:15]}-copy-{digest}@")
    registry = gcp_recovery.predicted_registry(rs)
    assert registry["url"] == f"us-central1-docker.pkg.dev/{RECOVERY}/{RUN}-recovery-images"


def test_the_copy_is_complete_through_its_newest_watermark() -> None:
    listing = (
        "gs://b/complete-through/2026-12-07T17:55:00.000001+00:00\n"
        "gs://b/complete-through/2026-12-07T18:05:00.123456+00:00\n"
        "gs://b/complete-through/not-a-time\n"
    )
    assert gcp_recovery.copied_through(listing) == datetime.datetime(
        2026, 12, 7, 18, 5, 0, 123456, tzinfo=datetime.UTC
    )
    assert gcp_recovery.copied_through("") is None


def point(at: str, value: dict[str, Any]) -> dict[str, Any]:
    return {"interval": {"startTime": at, "endTime": at}, "value": value}


def test_replica_lag_is_read_from_monitorings_points_oldest_first() -> None:
    series = {  # newest first, as Monitoring answers
        "timeSeries": [
            {
                "points": [
                    point("2026-12-07T08:44:00Z", {"int64Value": "3"}),
                    point("2026-12-07T08:43:00Z", {"doubleValue": 1.5}),
                ]
            },
            {"points": [point("2026-12-07T08:45:00Z", {})]},
        ]
    }
    assert gcp_recovery.lag_points(series) == [
        ("2026-12-07T08:43:00Z", 1.5),
        ("2026-12-07T08:44:00Z", 3.0),
    ]
    assert gcp_recovery.lag_points({}) == []


def test_a_new_replica_is_held_to_the_target_from_when_it_first_caught_up() -> None:
    """Attempt 4's replica: its first point (383 s) was its first copy of the database, made
    with the source; every point after it was within 3 s."""
    points = [
        ("2026-12-07T08:42:00Z", 383.147402),
        ("2026-12-07T08:43:00Z", 0.0),
        ("2026-12-07T08:54:00Z", 1.107411),
        ("2026-12-07T08:58:00Z", 2.750547),
    ]
    seeding, held = gcp_recovery.since_caught_up(points, 300)
    assert seeding == points[:1] and held == points[1:]
    # Falling behind after catching up counts.
    late = [*points, ("2026-12-07T09:10:00Z", 301.0)]
    assert max(lag for _, lag in gcp_recovery.since_caught_up(late, 300)[1]) == 301.0
    # A replica that never caught up is held to the target throughout.
    never = [("2026-12-07T08:42:00Z", 900.0), ("2026-12-07T08:43:00Z", 600.0)]
    assert gcp_recovery.since_caught_up(never, 300) == ([], never)


SERVER = "us-central1-docker.pkg.dev/shared-lab/ikic-12071530-server"
WORKER = "us-central1-docker.pkg.dev/shared-lab/ikic-12071530-worker"
PLUGINS = "us-central1-docker.pkg.dev/shared-lab/ikic-12071530-plugins"
KEPT = "us-central1-docker.pkg.dev/lab-recovery/ikic-12071530-recovery-images"
SHA = "sha256:" + "a" * 64


def test_images_keep_their_path_under_the_recovery_registry() -> None:
    aliases = dict.fromkeys((SERVER, WORKER, PLUGINS), KEPT)
    assert gcp_recovery.aliased(f"{SERVER}/iki-server", aliases) == f"{KEPT}/iki-server"
    assert (
        gcp_recovery.aliased(f"{PLUGINS}/acme/live/machine", aliases) == f"{KEPT}/acme/live/machine"
    )
    # A registry whose name only starts the same isn't the source's.
    with pytest.raises(AssertionError):
        gcp_recovery.aliased(f"{SERVER}-other/iki-server", aliases)


def test_the_released_images_are_every_one_a_restore_runs_by_digest() -> None:
    images = {"server": SERVER, "worker": WORKER, "plugins": PLUGINS}
    digests = {"server": SHA, "worker": SHA, "worker-base": SHA}
    release = SimpleNamespace(v2_digest="sha256:" + "b" * 64)
    found = gcp_recovery.released_images(images, digests, release, [f"{PLUGINS}/machine@{SHA}"])
    assert found == {
        "iki-server": f"{SERVER}/iki-server@{SHA}",
        "iki-worker": f"{WORKER}/iki-worker@{SHA}",
        "iki-worker-base": f"{WORKER}/iki-worker-base@{SHA}",
        "iki-server-candidate": f"{SERVER}/iki-server@sha256:{'b' * 64}",
        "machine": f"{PLUGINS}/machine@{SHA}",
    }
    with pytest.raises(AssertionError, match="digest"):
        gcp_recovery.released_images(images, digests, None, [f"{PLUGINS}/machine:live"])


def test_the_newest_complete_backup_is_the_one_waited_for() -> None:
    assert gcp_recovery.succeeded_backup([{"name": "a", "state": "CREATING"}]) is None
    found = gcp_recovery.succeeded_backup(
        [
            {"name": "old", "state": "ACTIVE", "createTime": "2026-12-07T10:00:00Z"},
            {"name": "new", "state": "SUCCEEDED", "createTime": "2026-12-07T11:00:00Z"},
            {"name": "newest", "state": "CREATING", "createTime": "2026-12-07T12:00:00Z"},
        ]
    )
    assert found == "new"


def test_the_vaults_data_source_is_the_source_instances_alone() -> None:
    def source(name: str, instance: str) -> dict[str, Any]:
        return {
            "name": name,
            "dataSourceGcpResource": {
                "gcpResourcename": f"projects/shared-lab/instances/{instance}"
            },
        }

    sources = [source("ds-1", f"{RUN}-r1"), source("ds-2", RUN)]
    assert gcp_recovery.data_source_for(sources, RUN) == "ds-2"
    assert gcp_recovery.data_source_for(sources, f"{RUN}-r1") == "ds-1"
    with pytest.raises(AssertionError):
        gcp_recovery.data_source_for(sources, f"{RUN}-r2")


def test_the_fence_only_denies_and_covers_every_machine_of_the_source() -> None:
    pools = [
        {"config": {"serviceAccount": "nodes@shared-lab.iam.gserviceaccount.com"}},
        {"config": {"serviceAccount": "nodes@shared-lab.iam.gserviceaccount.com"}},
    ]
    accounts = gcp_recovery.fence_accounts(
        pools, {"service_account": "vm@shared-lab.iam.gserviceaccount.com"}
    )
    assert accounts == [
        "nodes@shared-lab.iam.gserviceaccount.com",
        "vm@shared-lab.iam.gserviceaccount.com",
    ]
    assert gcp_recovery.fence_accounts(pools, None) == accounts[:1]
    args = gcp_recovery.fence_rule_args(rec.fence_rule(settings(Path("/x"))), RUN, accounts)
    assert args[:4] == ["compute", "firewall-rules", "create", f"{RUN}-fence"]
    assert {"--direction=EGRESS", "--action=DENY", "--rules=all", "--priority=0"} <= set(args)
    assert not any(a.startswith(("--allow", "--source-ranges")) for a in args)
    assert f"--target-service-accounts={','.join(accounts)}" in args


def test_the_restored_root_restores_from_the_vault_and_reads_the_kept_copies() -> None:
    base = {"name": f"{RUN}-r", "database_replica": True, "image_writers": ["x"]}
    found = gcp_recovery.restored_variables(
        base,
        instance=f"{RUN}-r",
        point_in_time="2026-12-07T18:00:00Z",
        data_source="projects/lab-recovery/locations/us-central1/backupVaults/v/dataSources/d",
        source_bucket=f"{RUN}-files",
        source_registries=[SERVER, WORKER],
        registry={
            "repository": "projects/lab-recovery/locations/us-central1/repositories/r",
            "url": KEPT,
        },
    )
    assert set(found) <= set(declared("production"))
    assert found["restored_database"]["instance"] == f"{RUN}-r"
    assert found["restored_images"]["aliases"] == {SERVER: KEPT, WORKER: KEPT}
    assert found["database_replica"] is False and found["image_writers"] == []
    assert base["database_replica"] is True, "the standard variables are left as they were"


def test_the_restored_chart_runs_the_sources_digests_from_the_recovery_registry() -> None:
    found = gcp_recovery.restored_chart_values(
        KEPT, {"server": SHA, "worker": SHA, "worker-base": SHA}
    )
    assert found["image"] == {"repository": f"{KEPT}/iki-server", "digest": SHA}
    assert found["backendWorkers"]["image"]["repository"] == f"{KEPT}/iki-worker"
    assert found["containerTier"]["workerImage"]["repository"] == f"{KEPT}/iki-worker-base"


def test_one_off_jobs_take_the_deployments_template_with_only_their_command() -> None:
    deployment: dict[str, Any] = {
        "spec": {
            "template": {
                "metadata": {"labels": {"app.kubernetes.io/component": "web"}},
                "spec": {
                    "serviceAccountName": "iki",
                    "initContainers": [{"name": "wait"}],
                    "containers": [
                        {"name": "web", "image": "i", "readinessProbe": {}, "ports": [{}]},
                        {"name": "clamd", "image": "c"},
                    ],
                },
            }
        }
    }
    job = gcp_recovery.one_off_job(
        deployment, "iki-check-restore", "web", ["check_restore", "--json"]
    )
    spec = job["spec"]["template"]["spec"]
    assert spec["serviceAccountName"] == "iki" and spec["restartPolicy"] == "Never"
    assert [c["name"] for c in spec["containers"]] == ["web"] and "initContainers" not in spec
    assert spec["containers"][0]["args"] == ["check_restore", "--json"]
    assert "readinessProbe" not in spec["containers"][0]
    assert "readinessProbe" in deployment["spec"]["template"]["spec"]["containers"][0]
    with pytest.raises(AssertionError):
        gcp_recovery.one_off_job(deployment, "x", "provisioner", [])


def test_the_files_job_runs_only_the_restore_hardened() -> None:
    job = gcp_recovery.files_job("img@" + SHA, ["gcs-restore", "a", "b"])
    (container,) = job["spec"]["template"]["spec"]["containers"]
    assert container["command"][-3:] == ["gcs-restore", "a", "b"]
    assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert job["spec"]["backoffLimit"] == 0


def test_the_markers_query_is_python() -> None:
    compile(gcp_recovery.newest_markers_code(["r1", "r2"], ["f1"]), "markers", "exec")


def test_data_lost_runs_back_to_the_older_of_the_newest_record_and_file() -> None:
    found = gcp_recovery.measured(
        incident="2026-12-07T18:00:00+00:00",
        newest_record_at="2026-12-07T17:59:40+00:00",
        newest_file_at="2026-12-07T17:59:10+00:00",
        recovered_at="2026-12-07T20:30:00+00:00",
        rpo_seconds=300,
        rto_seconds=14400,
    )
    assert found["data_lost_seconds"] == 50.0
    assert found["time_taken_seconds"] == 9000.0
    no_file = gcp_recovery.measured(
        incident="2026-12-07T18:00:00+00:00",
        newest_record_at="2026-12-07T17:59:40+00:00",
        newest_file_at=None,
        recovered_at="2026-12-07T18:30:00+00:00",
        rpo_seconds=300,
        rto_seconds=14400,
    )
    assert no_file["data_lost_seconds"] == 20.0


def test_the_preflight_plans_with_local_state_and_no_encryption(tmp_path: Path) -> None:
    root = tmp_path / "production"
    shutil.copytree(GCP / "production", root, ignore=shutil.ignore_patterns(".terraform"))
    gcp_recovery.local_state(root)
    text = "".join(p.read_text() for p in root.glob("*.tf"))
    assert "encryption {" not in text and 'backend "local"' in text
    assert text.count("{") == text.count("}")
    original = "".join(p.read_text() for p in (GCP / "production").glob("*.tf"))
    assert "encryption {" in original, "the real root still encrypts its state"


# --- The day-2 check of the locks -----------------------------------------------------------

VAULT = f"projects/{RECOVERY}/locations/us-central1/backupVaults/{RUN}-recovery"
SOURCE_DS = f"{VAULT}/dataSources/ds1"
NOW = datetime.datetime(2026, 12, 8, 12, 0, tzinfo=datetime.UTC)
WEEK = 7 * 86400


def held(**changes: Any) -> locks.Held:
    found = locks.Held(
        vault=VAULT,
        minimum_seconds=WEEK,
        effective=NOW - datetime.timedelta(hours=1),
        backups={f"{SOURCE_DS}/backups/b1": "2026-12-14T00:00:00Z"},
        bucket=f"{RUN}-recovery-{RECOVERY}",
        retention_seconds=WEEK,
        retention_locked=True,
        objects={"files/a b": "17"},
    )
    return replace(found, **changes)


def test_every_way_to_delete_or_shorten_the_copies_is_attempted() -> None:
    found = {a.what: a for a in locks.attempts(held(), NOW)}
    assert set(found) == {
        "shorten the vault's minimum retention",
        "move the vault's lock later",
        "delete the vault and its backups",
        "delete backup b1",
        "end backup b1's retention early",
        "shorten the bucket's retention",
        "remove the bucket's retention",
        "delete object files/a b#17",
    }
    # Forced where Backup and DR has the flag: only the lock may refuse it.
    shorten = found["shorten the vault's minimum retention"]
    assert shorten.params["force"] == "true"
    assert shorten.body == {"backupMinimumEnforcedRetentionDuration": f"{WEEK - 86400}s"}
    assert found["delete the vault and its backups"].params["force"] == "true"
    assert found["end backup b1's retention early"].body == {
        "enforcedRetentionEndTime": "2026-12-08T13:00:00Z"
    }
    deleted = found["delete object files/a b#17"]
    assert deleted.url.endswith("/o/files%2Fa%20b") and deleted.params == {"generation": "17"}
    assert found["remove the bucket's retention"].body == {"retentionPolicy": None}


@pytest.mark.parametrize(
    ("status", "operation", "expected"),
    [
        (403, None, "refused"),
        (400, None, "refused"),
        (412, None, "refused"),
        (200, {"done": True, "error": {"code": 9}}, "refused"),
        (200, None, "ACCEPTED"),
        (200, {"done": True, "response": {}}, "ACCEPTED"),
        (200, {"done": False}, "no answer: its operation never finished"),
        (401, None, "no answer: HTTP 401 {}"),
        (429, None, "no answer: HTTP 429 {}"),
        (503, None, "no answer: HTTP 503 {}"),
    ],
)
def test_only_a_refusal_counts_as_one(
    status: int, operation: dict[str, Any] | None, expected: str
) -> None:
    """A bad token, a throttle or an outage proves nothing; an operation that succeeded
    later is a change that went through."""
    assert locks.verdict(status, {}, operation) == expected


def test_the_check_waits_for_the_lock_and_needs_something_kept() -> None:
    assert locks.problems_before(held(), 7, NOW) == []
    early = held(effective=NOW + datetime.timedelta(minutes=5), backups={}, objects={})
    assert locks.problems_before(early, 7, NOW) == [
        "the vault's lock takes effect at 2026-12-08T12:05:00+00:00",
        "the vault keeps no backup",
        "the bucket keeps no object",
    ]
    assert locks.problems_before(held(retention_locked=False), 7, NOW)


def test_anything_changed_by_the_attempts_is_reported() -> None:
    before = held()
    assert locks.unchanged(before, held()) == []
    after = held(minimum_seconds=86400, backups={}, objects={}, retention_locked=False)
    assert locks.unchanged(before, after) == [
        f"minimum_seconds: {WEEK} -> 86400",
        "the bucket's retention is no longer locked",
        "backup b1: 2026-12-14T00:00:00Z -> None",
        "object files/a b#17 is gone",
    ]


def test_what_the_locks_keep_is_read_through_every_page() -> None:
    pages: dict[tuple[str, str], dict[str, Any]] = {
        (locks.BACKUPDR + VAULT, ""): {
            "backupMinimumEnforcedRetentionDuration": f"{WEEK}s",
            "effectiveTime": "2026-12-08T11:00:00Z",
        },
        (f"{locks.BACKUPDR}{VAULT}/dataSources", ""): {
            "dataSources": [{"name": SOURCE_DS}],
            "nextPageToken": "p2",
        },
        (f"{locks.BACKUPDR}{VAULT}/dataSources", "p2"): {"dataSources": []},
        (f"{locks.BACKUPDR}{SOURCE_DS}/backups", ""): {
            "backups": [
                {
                    "name": f"{SOURCE_DS}/backups/b1",
                    "state": "ACTIVE",
                    "enforcedRetentionEndTime": "2026-12-14T00:00:00Z",
                },
                {"name": f"{SOURCE_DS}/backups/b0", "state": "CREATING"},
            ]
        },
        (f"{locks.STORAGE}b/{RUN}-recovery-{RECOVERY}", ""): {
            "retentionPolicy": {"retentionPeriod": str(WEEK), "isLocked": True}
        },
        (f"{locks.STORAGE}b/{RUN}-recovery-{RECOVERY}/o", ""): {
            "items": [{"name": "files/a b", "generation": "17"}]
        },
    }

    def get(url: str, params: Any) -> dict[str, Any]:
        return pages[(url, params.get("pageToken", ""))]

    assert locks.read_held(get, VAULT, f"{RUN}-recovery-{RECOVERY}") == held()


def test_the_check_is_due_when_the_lock_is_and_ticked_when_it_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rec, "LEDGER", tmp_path / "ledger")
    rs = settings(tmp_path)
    assert locks.due(rs) is None
    tfvars = rs.copies.workdir / "deploy/gcp/recovery-copies/terraform.tfvars.json"
    tfvars.parent.mkdir(parents=True)
    tfvars.write_text(json.dumps({"vault_lock_time": "2026-12-08T04:00:00Z"}))
    due = locks.due(rs)
    assert due == datetime.datetime(2026, 12, 8, 4, 15, tzinfo=datetime.UTC)
    ledger = locks.record_due(rs, due)
    # In Pacific time, as every time shown to a person.
    assert f"- [ ] {RUN} day 2: due 2026-12-07 20:15 PST." in ledger.read_text()
    locks.record_result(rs, {"passed": False})
    assert f"- [ ] {RUN} day 2:" in ledger.read_text()
    path = locks.record_result(rs, {"passed": True})
    assert f"- [x] {RUN} day 2:" in ledger.read_text()
    assert json.loads(path.read_text()) == {"passed": True}


def test_the_kept_vault_is_recognized_by_the_name_gcloud_lists_it_by(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    assert rec.expected_locked("backup vaults", f"{RUN}-recovery", rs)
    assert rec.expected_locked("backup vaults", VAULT, rs)
    assert not rec.expected_locked("backup vaults", f"{RUN}-other", rs)
    assert rec.vault_name(rs, f"{RUN}-recovery") == VAULT


def test_the_shared_state_stays_while_the_copies_state_holds_anything(tmp_path: Path) -> None:
    rs = settings(tmp_path)
    recovery = Fake(RECOVERY, tmp_path / "recovery", state=["google_service_account.replicator"])
    for root in ("bootstrap", "recovery-copies"):
        (tmp_path / "recovery" / "deploy" / "gcp" / root / ".terraform").mkdir(parents=True)
    with pytest.raises(AssertionError, match="kept the state"):
        rec.teardown_recovery_state(recovery, rs)  # type: ignore[arg-type]
    assert not [c for c in recovery.log if "deploy/gcp/scripts/teardown.sh" in c]


def test_the_labs_files_are_what_their_names_say_so_iki_keeps_them() -> None:
    """Iki checks a file's bytes against its type: random bytes named gel.tif fail."""
    from iki_spec.builtin import core_plugin
    from iki_spec.formats import FormatRegistry

    formats = FormatRegistry([core_plugin()])
    files = gcp_recovery.lab_files()
    found = {
        name: formats.recognize(name, body[: formats.signature_bytes])
        for name, body in files.items()
    }
    assert {name: f.canonical if f else None for name, f in found.items()} == {
        "plate-map.csv": "text/csv",
        "gel.tif": "image/tiff",
        "run.fastq.gz": "application/gzip",
    }
    assert 1 << 20 <= len(files["gel.tif"]) < 2 << 20
    assert len(files["run.fastq.gz"]) > 7 << 20
    assert files["plate-map.csv"].startswith(b"well,sample,dilution\nA1,S-001,")


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("604800s", 604800), ("P7D", 604800), ("PT1H30M", 5400), ("P1DT0.5S", 86400), ("90s", 90)],
)
def test_a_duration_reads_the_same_from_the_api_and_from_gcloud(text: str, seconds: int) -> None:
    assert gcp_recovery.duration_seconds(text) == seconds


@pytest.mark.parametrize("text", ["P", "PT", "7D", "P7"])
def test_what_is_not_a_duration_is_refused(text: str) -> None:
    with pytest.raises(AssertionError, match="not a duration"):
        gcp_recovery.duration_seconds(text)


def test_each_marker_is_a_protein_of_its_own() -> None:
    """A protein's identity is its sequence (plugins/protein): the same one again would be
    the project's existing record, so the markers would all be the first one."""
    import re as regex

    import yaml

    protein = yaml.safe_load(
        (Path(__file__).parents[3] / "plugins/protein/types/protein.yaml").read_text()
    )
    assert protein["identity"] == ["sequence"]
    made = [gcp_recovery.marker_peptide() for _ in range(200)]
    assert len(set(made)) == len(made)
    assert all(regex.fullmatch(r"M[ACDEFGHIKLMNPQRSTVWY]{39}", m) for m in made)


# --- The deleted-source probe -----------------------------------------------------------------


def test_the_probe_restores_from_the_data_source_with_the_newest_active_backup() -> None:
    failed = {"name": "ds/failed"}
    clone = {"name": "ds/clone"}
    sources = [
        (failed, [{"state": "ACTIVE", "consistencyTime": "2026-12-07T12:00:00Z"}]),
        (
            clone,
            [
                {"state": "ACTIVE", "consistencyTime": "2026-12-07T13:00:00.5Z"},
                {"state": "CREATING", "consistencyTime": "2026-12-07T14:00:00Z"},
                {"state": "ACTIVE"},
            ],
        ),
    ]
    name, at = probe.newest_backup(sources)
    assert name == "ds/clone"
    assert probe.point(at) == "2026-12-07T13:01:00Z"
    with pytest.raises(AssertionError, match="no active backup"):
        probe.newest_backup([(failed, [{"state": "DELETING"}])])


def test_the_probes_restore_is_the_sources_machine_unreachable_and_deletable() -> None:
    args = probe.restore_args("ds/clone", "ikic-12071144-p", "2026-12-07T13:01:00Z", "r1")
    assert args[:6] == [
        "sql", "instances", "point-in-time-restore", "ds/clone", "ikic-12071144-p",
        "2026-12-07T13:01:00Z",
    ]  # fmt: skip
    joined = " ".join(args)
    assert "--edition ENTERPRISE_PLUS --tier db-perf-optimized-N-2" in joined
    assert "--no-deletion-protection" in args and "--ssl-mode ENCRYPTED_ONLY" in joined
    assert "authorized-networks" not in joined


def test_each_permission_an_audit_entry_checked_is_one_finding() -> None:
    entries = [
        {
            "timestamp": "2026-12-07T13:23:35Z",
            "protoPayload": {
                "methodName": "cloudsql.instances.clone",
                "authenticationInfo": {"principalEmail": "admin@recovery"},
                "status": {"code": 7},
                "authorizationInfo": [
                    {
                        "permission": "cloudsql.instances.clone",
                        "resource": "i/src",
                        "granted": False,
                    }
                ],
            },
        },
        {"timestamp": "2026-12-07T13:24:00Z", "protoPayload": {"methodName": "x"}},
    ]
    assert probe.checks(entries) == [
        {
            "at": "2026-12-07T13:23:35Z",
            "method": "cloudsql.instances.clone",
            "principal": "admin@recovery",
            "permission": "cloudsql.instances.clone",
            "resource": "i/src",
            "granted": False,
            "status": 7,
        }
    ]
    since = datetime.datetime(2026, 12, 7, 13, 20, tzinfo=datetime.UTC)
    assert probe.audit_filter(since, "ikic-12071144") == (
        'timestamp >= "2026-12-07T13:20:00Z" AND protoPayload.serviceName = '
        '"cloudsql.googleapis.com" AND protoPayload.resourceName : "/instances/ikic-12071144"'
    )


def test_a_backup_already_running_is_waited_out_and_anything_else_fails() -> None:
    busy = (
        "ERROR: (gcloud.backup-dr.backup-plan-associations.trigger-backup) "
        "ResponseError: code=409, message=unable to queue the operation"
    )
    assert gcp_recovery.backup_busy(busy)
    assert not gcp_recovery.backup_busy("ResponseError: code=403, message=permission denied")
    assert not gcp_recovery.backup_busy("ResponseError: code=409, message=already exists")


# --- restore-database.sh ----------------------------------------------------------------------

RESTORE = Path(__file__).resolve().parents[1] / "scripts" / "restore-database.sh"

#: gcloud as Cloud SQL answers a restore: the instance is missing until the restore makes it
#: (or THERE says it's there), its CA mode is CA until a patch changes it, and it has a name of
#: its own under Private Services Access only with Certificate Authority Service's CA.
FAKE_SQL = r"""#!/usr/bin/env bash
echo "gcloud $*" >>"$CALLS"
ca=$(cat "$CA_FILE")
case "$1 $2 $3" in
  "sql instances describe")
    [[ -f $MADE ]] || exit 1
    case "$*" in
      *"value(state)"*) echo RUNNABLE ;;
      *serverCaMode*) echo "$ca" ;;
      *json*)
        scope=CLUSTER
        [[ $ca == GOOGLE_MANAGED_CAS_CA && -z ${NO_NAME:-} ]] && scope=INSTANCE
        printf '{"dnsNames": [{"connectionType": "PRIVATE_SERVICES_ACCESS", '
        printf '"dnsScope": "%s"}]}' "$scope" ;;
    esac ;;
  "sql instances point-in-time-restore" | "sql instances clone") touch "$MADE" ;;
  "sql instances patch") echo GOOGLE_MANAGED_CAS_CA >"$CA_FILE" ;;
esac
"""


def restore_database(
    tmp_path: Path, kind: str, ca: str, *, there: bool = False, **env: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "gcloud").write_text(FAKE_SQL)
    (tools / "gcloud").chmod(0o755)
    (tmp_path / "ca").write_text(ca + "\n")
    made = tmp_path / "made"
    if there:
        made.touch()
    calls = tmp_path / "calls"
    calls.touch()
    result = subprocess.run(  # noqa: S603 - the script under test
        [
            str(RESTORE),
            *("lab-recovery", "iki-lab-r", "us-central1", "net", "range", "key"),
            *("ENTERPRISE_PLUS", "db-perf-optimized-N-2", "2026-12-07T21:56:16.609Z"),
            *(kind, "source"),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{tools}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "CALLS": str(calls),
            "CA_FILE": str(tmp_path / "ca"),
            "MADE": str(made),
            **env,
        },
    )
    return result, calls.read_text().splitlines()


PATCH_CA = (
    "gcloud sql instances patch iki-lab-r --project lab-recovery"
    " --server-ca-mode GOOGLE_MANAGED_CAS_CA --quiet"
)


@pytest.mark.parametrize("there", [False, True])
def test_a_database_restored_from_the_vault_gets_its_certificate_from_cas(
    tmp_path: Path, there: bool
) -> None:
    """A vault's point-in-time restore made the instance with Cloud SQL's internal CA, so it
    had no name of its own under Private Services Access, and the apply that would adopt it
    stopped on the private zone's precondition (live run ikic-12072111). Patched to
    Certificate Authority Service's CA, it got one (checked on that run's instance)."""
    result, calls = restore_database(
        tmp_path, "--data-source", "GOOGLE_MANAGED_INTERNAL_CA", there=there
    )
    assert result.returncode == 0, result.stderr
    assert calls.count(PATCH_CA) == 1
    restores = [i for i, c in enumerate(calls) if "point-in-time-restore" in c]
    if there:
        assert not restores
    else:
        assert len(restores) == 1 and restores[0] < calls.index(PATCH_CA)


def test_a_clone_that_kept_its_sources_certificate_is_not_patched(tmp_path: Path) -> None:
    result, calls = restore_database(tmp_path, "--source-instance", "GOOGLE_MANAGED_CAS_CA")
    assert result.returncode == 0, result.stderr
    assert not [c for c in calls if " patch " in c]


def test_a_restored_database_with_no_name_of_its_own_stops_the_restore(tmp_path: Path) -> None:
    result, _ = restore_database(
        tmp_path, "--data-source", "GOOGLE_MANAGED_INTERNAL_CA", NO_NAME="1"
    )
    assert result.returncode == 1
    assert "no name of its own under Private Services Access" in result.stderr


def test_the_restored_deployment_has_the_window_the_standard_checks_read(tmp_path: Path) -> None:
    # Live run ikic-12081544: the VM-tier check read gcp-window.json from the restored
    # deployment's work directory, which had none, and failed after its run had passed.
    since = datetime.datetime(2026, 12, 8, 17, 40, tzinfo=datetime.UTC)
    rs = settings(tmp_path)
    tools = cast(live.Gcp, object())
    restored = gcp_recovery.restored_deployment(rs, tools, "suite", since)
    assert restored.settings == rs.restored
    assert restored.workdir == rs.restored.workdir
    assert restored.tools is tools
    window = json.loads((rs.restored.workdir / "gcp-window.json").read_text())
    assert window == {"start": since.isoformat()}
