"""The live recovery test's inventory of its second project, what it may leave there, the
source project's grants to the recovery administrators, the teardown's order and the day-8
follow-up (gcp_recovery_inventory.py), checked offline: no project, no credentials."""

import datetime
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import gcp_recovery_inventory as rec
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
                self.state.remove(argv[-1])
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
            ("artifacts", "packages", "list"): [(0, "iki-server\n", "")],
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
    emptied = log.index(
        (
            RECOVERY,
            "artifacts",
            "packages",
            "delete",
            "iki-server",
            "--repository",
            f"{RUN}-recovery-images",
            "--location=us-central1",
            "--quiet",
        )
    )
    assert emptied < destroy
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
    assert restored.log == []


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


def test_a_registry_never_made_has_nothing_to_empty(tmp_path: Path) -> None:
    gone = (1, "", "ERROR: NOT_FOUND: Repository not found")
    copies = Fake(RECOVERY, tmp_path, {("artifacts", "packages", "list"): [gone]})
    rec.empty_registry(copies, settings(tmp_path))  # type: ignore[arg-type]
    assert not [c for c in copies.log if "delete" in c]


def test_a_fence_already_gone_is_skipped_and_one_left_is_a_leftover(tmp_path: Path) -> None:
    gone = (1, "", "ERROR: The resource 'projects/shared-lab/global/firewalls/x' was not found")
    src = Fake("shared-lab", tmp_path, {("compute", "firewall-rules", "describe"): [gone]})
    rec.delete_fence(src, settings(tmp_path))  # type: ignore[arg-type]
    assert not [c for c in src.log if "delete" in c]
    after = inventory(firewalls={f"{RUN}-fence\t{RUN}"})
    assert live.leftovers(inventory(), after, SOURCE) == [f"firewalls: {RUN}-fence\t{RUN}"]
