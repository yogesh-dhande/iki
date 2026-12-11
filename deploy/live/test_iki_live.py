"""The live tests' shared harness, checked offline: the token, run names, inventories, the
skip rules and the shape of a run's life. No cloud, no credentials."""

import ast
import datetime
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import iki_live
import live_cost
import pytest
import requests


def command(tmp_path: Path, body: str) -> str:
    script = tmp_path / "mint.py"
    script.write_text(body)
    return f"{sys.executable} {script}"


@pytest.mark.parametrize("cloud", ["aws", "gcp"])
def test_a_copied_cloud_deployment_keeps_its_role_setup(cloud: str, tmp_path: Path) -> None:
    iki_live.copy_cloud_deployment(cloud, tmp_path)
    deploy = tmp_path / "deploy"
    assert (deploy / cloud / "scripts/create-database-roles.sh").is_file()
    assert (deploy / "sql/create-database-roles.sql").read_text() == (
        iki_live.REPO / "deploy/sql/create-database-roles.sql"
    ).read_text()


def test_the_live_aws_check_rejects_a_short_dr_window() -> None:
    primary = {"BackupRetentionPeriod": 35}
    iki_live.check_aws_dr_recovery_window(primary, {"BackupRetentionPeriod": 35})
    with pytest.raises(AssertionError):
        iki_live.check_aws_dr_recovery_window(primary, {"BackupRetentionPeriod": 34})


#: A read replica in us-west-2 as RDS describes it, of a database in us-east-1.
SOURCE_ARN = "arn:aws:rds:us-east-1:123456789012:db:iki-test"
DR_KEY = "arn:aws:kms:us-west-2:123456789012:key/dr"
REPLICA = {
    "DBInstanceArn": "arn:aws:rds:us-west-2:123456789012:db:iki-test-dr",
    "ReadReplicaSourceDBInstanceIdentifier": SOURCE_ARN,
    "StorageEncrypted": True,
    "KmsKeyId": DR_KEY,
    "PubliclyAccessible": False,
    "DeletionProtection": True,
    "DBInstanceClass": "db.t4g.small",
    "EngineVersion": "18.1",
    "StatusInfos": [{"StatusType": "read replication", "Normal": True, "Status": "replicating"}],
    "PerformanceInsightsEnabled": True,
    "PerformanceInsightsKMSKeyId": DR_KEY,
    "MonitoringInterval": 30,
    "EnabledCloudwatchLogsExports": ["postgresql", "upgrade"],
    "IAMDatabaseAuthenticationEnabled": True,
    "MasterUsername": "iki_admin",
}
SOURCE = {
    "DBInstanceArn": SOURCE_ARN,
    "DBInstanceClass": "db.t4g.small",
    "EngineVersion": "18.1",
    "MasterUsername": "iki_admin",
}
BACKUPS = {"KmsKeyId": DR_KEY, "Status": "replicating"}


def test_the_live_aws_check_accepts_a_read_replica_as_adr_0368_promises() -> None:
    iki_live.check_aws_read_replica(REPLICA, SOURCE, BACKUPS, lambda: 4.0)


@pytest.mark.parametrize(
    ("replica", "backups"),
    [
        ({**REPLICA, "ReadReplicaSourceDBInstanceIdentifier": None}, BACKUPS),
        ({**REPLICA, "StorageEncrypted": False}, BACKUPS),
        ({**REPLICA, "KmsKeyId": "arn:aws:kms:us-west-2:123456789012:key/other"}, BACKUPS),
        ({**REPLICA, "PubliclyAccessible": True}, BACKUPS),
        ({**REPLICA, "DeletionProtection": False}, BACKUPS),
        ({**REPLICA, "DBInstanceClass": "db.t4g.micro"}, BACKUPS),
        # Not monitored or logged as the database is.
        ({**REPLICA, "PerformanceInsightsEnabled": False}, BACKUPS),
        (
            {**REPLICA, "PerformanceInsightsKMSKeyId": "arn:aws:kms:us-west-2:123456789012:key/pi"},
            BACKUPS,
        ),
        ({**REPLICA, "MonitoringInterval": 0}, BACKUPS),
        ({**REPLICA, "EnabledCloudwatchLogsExports": ["postgresql"]}, BACKUPS),
        # Its master, once promoted, couldn't sign in with an IAM token (ADR 0371).
        ({**REPLICA, "IAMDatabaseAuthenticationEnabled": False}, BACKUPS),
        ({**REPLICA, "MasterUsername": "postgres"}, BACKUPS),
        (
            {
                **REPLICA,
                "StatusInfos": [
                    {"StatusType": "read replication", "Normal": False, "Status": "error"}
                ],
            },
            BACKUPS,
        ),
        # The replicated backups gone: nothing to fall back to.
        (REPLICA, {**BACKUPS, "Status": "retained"}),
    ],
)
def test_the_live_aws_check_rejects_a_read_replica_short_of_it(
    replica: dict[str, Any], backups: dict[str, Any]
) -> None:
    with pytest.raises(AssertionError):
        iki_live.check_aws_read_replica(replica, SOURCE, backups, lambda: 4.0)


@pytest.mark.parametrize("lag", [None, 301.0])
def test_the_live_aws_check_waits_for_a_read_replica_within_five_minutes(
    monkeypatch: pytest.MonkeyPatch, lag: float | None
) -> None:
    monkeypatch.setattr(iki_live, "READ_REPLICA_WAIT_SECONDS", 0)
    with pytest.raises(AssertionError, match="within 300 seconds"):
        iki_live.check_aws_read_replica(REPLICA, SOURCE, BACKUPS, lambda: lag)


class Collected:
    """A deployment's shell, answering check_replica_target's question with a line."""

    def __init__(self, line: str) -> None:
        self.line = line

    def shell(self, code: str) -> str:
        return f"chatter\n{self.line}\n"


@pytest.mark.parametrize(
    ("provider", "read_replica", "line"),
    [
        ("aws", False, "1800 good 780 None None"),
        ("aws", True, "300 good 45 1800 good"),
        # The replicated backups only warn: the replica still holds the recovery point.
        ("aws", True, "300 good 45 1800 warning"),
        ("gcp", False, "300 good 12 None None"),
    ],
)
def test_the_live_check_reads_each_tiers_target(
    provider: str, read_replica: bool, line: str
) -> None:
    iki_live.check_replica_target(Collected(line), provider, read_replica=read_replica)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("read_replica", "line"),
    [
        # The tier on, but the deployment measures against the backups' 30 minutes.
        (True, "1800 good 780 None None"),
        # The tier off, but the deployment thinks it has a read replica.
        (False, "300 good 45 1800 good"),
        (True, "300 failing 400 1800 good"),
        # The fallback unreadable, or gone.
        (True, "300 good 45 1800 unknown"),
        (True, "300 good 45 None None"),
    ],
)
def test_the_live_check_rejects_a_tier_measured_wrong(read_replica: bool, line: str) -> None:
    with pytest.raises(AssertionError):
        iki_live.check_replica_target(Collected(line), "aws", read_replica=read_replica)  # type: ignore[arg-type]


def test_the_live_check_uses_the_keys_reported_by_aws() -> None:
    configured = {"database_backup_replica": "arn:aws:kms:us-west-2:123456789012:key/backup"}
    iki_live.check_aws_external_keys(configured, configured)
    with pytest.raises(AssertionError, match="database_backup_replica"):
        iki_live.check_aws_external_keys(configured, {"database_backup_replica": "another-key"})


def test_the_live_gcp_check_rejects_a_short_soft_delete_window() -> None:
    database = {
        "settings": {
            "backupConfiguration": {
                "pointInTimeRecoveryEnabled": True,
                "transactionLogRetentionDays": 35,
            }
        }
    }
    iki_live.check_gcp_file_recovery_window(
        database, {"softDeletePolicy": {"retentionDurationSeconds": str(35 * 86400)}}
    )
    with pytest.raises(AssertionError):
        iki_live.check_gcp_file_recovery_window(
            database, {"softDeletePolicy": {"retentionDurationSeconds": str(34 * 86400)}}
        )


def test_the_live_gcp_check_takes_the_deployments_own_window() -> None:
    """A deployment with recovery copies keeps PITR for their window (7 days in the live
    recovery run), not the default 35: the check reads the configured window."""
    database = {
        "settings": {
            "backupConfiguration": {
                "pointInTimeRecoveryEnabled": True,
                "transactionLogRetentionDays": 7,
            }
        }
    }
    bucket = {"softDeletePolicy": {"retentionDurationSeconds": str(35 * 86400)}}
    iki_live.check_gcp_file_recovery_window(database, bucket, 7)
    with pytest.raises(AssertionError):
        iki_live.check_gcp_file_recovery_window(database, bucket)
    short = {"softDeletePolicy": {"retentionDurationSeconds": str(6 * 86400)}}
    with pytest.raises(AssertionError):
        iki_live.check_gcp_file_recovery_window(database, short, 7)


def test_a_token_is_written_whole_and_private(tmp_path: Path) -> None:
    token = iki_live.Token(command(tmp_path, "print('chatter'); print('ya29.a0-token_value')"), "T")
    try:
        token.mint(attempts=1)
        assert token.path.read_text() == "ya29.a0-token_value"
        # Only this user may enter the directory or read the file.
        assert stat.S_IMODE(token.dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(token.path.stat().st_mode) == 0o600
        assert not token.path.with_name("token.new").exists()
        assert token.read() == "ya29.a0-token_value"
    finally:
        token.stop()
    assert not token.dir.exists()


def test_a_jwt_is_a_token(tmp_path: Path) -> None:
    jwt = "eyJhbGciOiJSUzI1NiJ9.eyJhdWQiOiJzdHMuYW1hem9uYXdzLmNvbSJ9.c2lnbmF0dXJl"
    token = iki_live.Token(command(tmp_path, f"print({jwt!r})"), "T")
    try:
        token.mint(attempts=1)
        assert token.path.read_text() == jwt
    finally:
        token.stop()


def test_a_failed_mint_names_the_variable_never_the_output(tmp_path: Path) -> None:
    secret = "ya29.leaked-if-printed"
    script = f"import sys; print({secret!r}); print('oops', file=sys.stderr); sys.exit(3)"
    token = iki_live.Token(command(tmp_path, script), "IKI_X_TOKEN_COMMAND")
    try:
        with pytest.raises(iki_live.TokenError) as raised:
            token.mint(attempts=2, wait=0)
        assert "IKI_X_TOKEN_COMMAND" in str(raised.value) and "exit 3" in str(raised.value)
        assert secret not in str(raised.value)
        assert not token.path.exists()
    finally:
        token.stop()


def test_a_line_that_isnt_a_token_isnt_written(tmp_path: Path) -> None:
    token = iki_live.Token(command(tmp_path, "print('ERROR: (gcloud) not signed in')"), "T")
    try:
        with pytest.raises(iki_live.TokenError):
            token.mint(attempts=1)
    finally:
        token.stop()


def test_a_stale_token_stops_the_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = iki_live.Token(command(tmp_path, "print('abc')"), "T")
    try:
        token.mint(attempts=1)
        token.minted -= token.MAX_AGE + 1
        with pytest.raises(iki_live.TokenError):
            token.read()
        tools = iki_live.Tools(tmp_path, token, {}, set())
        with pytest.raises(iki_live.TokenError):
            tools.run("true")
    finally:
        token.stop()


def test_a_reader_never_sees_a_token_half_written(tmp_path: Path) -> None:
    path = tmp_path / "token"
    iki_live.write_private(path, "a" * 4096)
    seen: set[int] = set()
    done = threading.Event()

    def read() -> None:
        while not done.is_set():
            seen.add(len(path.read_text()))

    reader = threading.Thread(target=read)
    reader.start()
    for i in range(200):
        iki_live.write_private(path, ("b" if i % 2 else "a") * 4096)
    done.set()
    reader.join()
    assert seen == {4096}


def test_the_tools_drop_the_callers_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAEXAMPLE")
    monkeypatch.setenv("KUBECONFIG", "/home/me/.kube/config")
    token = iki_live.Token(command(tmp_path, "print('abc')"), "T")
    try:
        token.mint(attempts=1)
        tools = iki_live.Tools(tmp_path, token, {"EXTRA": "1"}, {"AWS_ACCESS_KEY_ID", "KUBECONFIG"})
        env = tools._env()
        assert "AWS_ACCESS_KEY_ID" not in env
        assert env["KUBECONFIG"] == str(tmp_path / "kubeconfig")
        assert env["EXTRA"] == "1" and env["IKI_TEARDOWN_YES"] == "1"
        out = tools.run(sys.executable, "-c", "import os; print(os.environ.get('EXTRA'))").stdout
        assert out.strip() == "1"
    finally:
        token.stop()


def test_a_new_run_has_a_name_of_its_own_and_a_later_look_finds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(iki_live, "REPO", tmp_path)
    name = iki_live.run_name("aws", "", new=True)
    assert name.startswith("iki-test-") and len(name) == len("iki-test-") + 8
    assert iki_live.run_name("aws", "", new=False) == name
    assert iki_live.run_name("aws", "iki-test-mine", new=True) == "iki-test-mine"
    assert (tmp_path / "build/aws-live/last-run").read_text() == name


def test_inventories_are_compared_by_section() -> None:
    before = {"vpcs": {"vpc-1"}, "roles": {"a", "b"}}
    after = {"vpcs": {"vpc-1", "vpc-2"}, "roles": {"a"}, "keys": {"k"}}
    assert iki_live.added(before, after) == {"vpcs": {"vpc-2"}, "keys": {"k"}}
    assert iki_live.removed(before, after) == {"roles": {"b"}}


def test_an_inventory_is_written_sorted(tmp_path: Path) -> None:
    iki_live.write_sections(tmp_path / "i.txt", {"b": {"z", "y"}, "a": set()}, ["=== tail", "x"])
    assert (tmp_path / "i.txt").read_text() == "=== b\ny\nz\n\n=== a\n\n=== tail\nx\n"


class Config:
    def __init__(self, flag: bool) -> None:
        self.flag = flag

    def getoption(self, name: str) -> bool:
        return self.flag


@pytest.mark.parametrize(
    ("env", "flag", "expected"),
    [
        ({"CI": "true", "IKI_X": "1"}, True, "never runs on CI"),
        ({"IKI_X": "1"}, False, "run it with --x-live"),
        ({}, True, "needs IKI_X"),
        ({"IKI_X": "1"}, True, None),
    ],
)
def test_a_live_test_runs_only_when_asked_and_never_on_ci(
    env: dict[str, str], flag: bool, expected: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("IKI_X", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    reason = iki_live.skip_reason(
        Config(flag),  # type: ignore[arg-type]
        cloud="X",
        flag="--x-live",
        required={"IKI_X": "the account"},
    )
    assert reason is None if expected is None else expected in (reason or "")


class Fake(iki_live.Live):
    """A deployment whose steps only say what was done."""

    def __init__(self, tmp_path: Path, tools: iki_live.Tools, fail: str = "") -> None:
        super().__init__("x", "iki-test-x", tmp_path, tools, "1")
        self.done: list[str] = []
        self.fail = fail

    def step(self, what: str) -> None:
        self.done.append(what)
        if what == self.fail:
            raise RuntimeError(what)

    def inventory(self) -> Any:
        self.done.append("inventory")

        class Inventory:
            def write(self, path: Path) -> None:
                path.write_text("")

        return Inventory()

    def preconditions(self) -> None:
        self.step("preconditions")

    def stand_up(self) -> None:
        self.step("stand up")

    def diagnose(self) -> None:
        self.done.append("diagnose")

    def teardown_steps(self) -> list[tuple[str, Any]]:
        return [("teardown", lambda: self.step("teardown"))]

    def leftovers(self, before: Any, after: Any) -> list[str]:
        return []

    def cost_report(self, start: datetime.datetime) -> str:
        self.cost_usd = 1.5
        return "cost\n"


def fake_tools(tmp_path: Path) -> iki_live.Tools:
    return iki_live.Tools(
        tmp_path, iki_live.Token(command(tmp_path, "print('abc')"), "T"), {}, set()
    )


class Request:
    """What lifecycle reads of pytest's request: nothing ran, so nothing is recorded."""

    class node:  # noqa: N801 - pytest's attribute
        obj = sys.modules[__name__]

    class session:  # noqa: N801
        items: ClassVar[list[Any]] = []
        stash: ClassVar[dict[Any, Any]] = {}


def test_standing_up_fails_then_it_diagnoses_and_still_tears_down(tmp_path: Path) -> None:
    d = Fake(tmp_path, fake_tools(tmp_path), fail="stand up")
    life = iki_live.lifecycle(d, Request)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="stand up"):
        next(life)
    assert d.done == ["inventory", "preconditions", "stand up", "diagnose", "teardown", "inventory"]
    assert not d.tools.token.dir.exists()


FAKE_KUBECTL = """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
def condition(ready):
    return {"type": "Ready", "status": "True" if ready else "False",
            "reason": "" if ready else "ContainersNotReady",
            "message": "" if ready else "containers with unready status: [web]"}
if args[-3:] == ["pods", "-o", "json"]:
    pods = [
        {"metadata": {"name": "iki-web-old"}, "spec": {"nodeName": "a"},
         "status": {"phase": "Running", "conditions": [condition(True)]}},
        {"metadata": {"name": "iki-web-new"}, "spec": {"nodeName": "b"},
         "status": {"phase": "Running", "conditions": [condition(False)],
                    "containerStatuses": [{"name": "web", "restartCount": 0,
                                           "state": {"running": {}}}]}},
        {"metadata": {"name": "iki-migrate-x"}, "spec": {},
         "status": {"phase": "Succeeded", "conditions": [condition(False)]}},
    ]
    print(json.dumps({"items": pods}))
elif "logs" in args:
    print("readiness check failed check=database_role problems=['owns tables']")
elif args[-2:] == ["events", "--sort-by=.lastTimestamp"]:
    print("Warning Unhealthy pod/iki-web-new Readiness probe failed: HTTP 503")
else:
    print("kubectl", *args)
"""


@pytest.fixture
def failing_helm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[iki_live.Tools]:
    """Tools whose helm fails and whose kubectl says one web pod never turned ready."""
    bin = tmp_path / "bin"
    bin.mkdir()
    (bin / "kubectl").write_text(FAKE_KUBECTL.replace("python3", sys.executable, 1))
    (bin / "helm").write_text(
        "#!/bin/sh\necho 'Error: UPGRADE FAILED: Progress deadline'\nexit 1\n"
    )
    for tool in ("kubectl", "helm"):
        (bin / tool).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin}:{os.environ['PATH']}")
    tools = fake_tools(tmp_path)
    tools.mint()
    yield tools
    tools.stop()


def test_a_failed_rollout_says_which_pods_never_turned_ready_and_why(
    tmp_path: Path, failing_helm: iki_live.Tools
) -> None:
    tools = failing_helm
    with pytest.raises(AssertionError) as failed:
        tools.helm("upgrade", "iki", "--namespace", "iki", "--wait")
    said = str(failed.value)
    assert "UPGRADE FAILED" in said
    assert "Not ready in iki: 1 of 3 pods" in said
    assert "Pod iki-web-new (Running, node b):" in said
    assert "Ready=False ContainersNotReady containers with unready status: [web]" in said
    assert "| readiness check failed check=database_role" in said
    assert "Readiness probe failed: HTTP 503" in said
    assert "iki-web-old" not in said and "iki-migrate-x" not in said
    kept = (tmp_path / "logs" / "rollout.log").read_text()
    assert "kubectl describe nodes" in kept
    assert "kubectl -n iki describe pod iki-web-new" in kept
    assert "describe pod iki-web-old" not in kept


FAKE_NETPROBE_KUBECTL = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
mode = open(os.environ["NETPROBE_CALLS"] + ".mode").read()
with open(os.environ["NETPROBE_CALLS"], "a") as calls:
    calls.write(" ".join(a.splitlines()[0] if a else a for a in args) + "\\n")
if "jsonpath={.spec.template.spec.containers[0].image}" in args:
    print("registry.example/iki-server@sha256:" + "a" * 64)
elif args[-4:] == ["-l", "app.kubernetes.io/component=web", "-o", "json"]:
    def pod(name, made, phase):
        made = {"name": name, "creationTimestamp": made}
        return {"metadata": made, "status": {"phase": phase}}
    print(json.dumps({"items": [
        pod("iki-web-a", "2026-12-06T10:00:00Z", "Running"),
        pod("iki-web-b", "2026-12-06T11:00:00Z", "Running"),
        pod("iki-web-c", "2026-12-06T12:00:00Z", "Pending"),
    ]}))
elif "jsonpath={.status.podIP}" in args:
    print("10.0.9.9")
elif "exec" in args:
    code = args[args.index("-c", args.index("--")) + 1]
    if "getaddrinfo" in code:
        print("RESOLVED")
    elif "iki-netprobe" in args:
        print("CONNECTED")
    else:
        print("CONNECTED" if mode == "open" else "BLOCKED TimeoutError")
elif args[:3] == ["get", "events", "-A"]:
    items = []
    if mode == "sandbox":
        items.append({
            "reason": "FailedCreatePodSandBox",
            "involvedObject": {"namespace": "iki", "name": "iki-web-x"},
            "message": "plugin type=aws-cni failed (add): add cmd: failed to setup network policy",
        })
    items.append({
        "reason": "FailedCreatePodSandBox",
        "involvedObject": {"namespace": "iki", "name": "iki-web-y"},
        "message": "failed to pull the pause image",
    })
    print(json.dumps({"items": items}))
"""


@pytest.fixture
def netprobe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[iki_live.Tools]:
    """Tools whose kubectl plays a cluster with two running web pods and a third starting;
    the mode it's set to says whether the policies hold (enforced), don't (open), or a pod
    was refused a network over them (sandbox)."""
    bin = tmp_path / "bin"
    bin.mkdir()
    (bin / "kubectl").write_text(FAKE_NETPROBE_KUBECTL.replace("python3", sys.executable, 1))
    (bin / "kubectl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin}:{os.environ['PATH']}")
    monkeypatch.setenv("NETPROBE_CALLS", str(tmp_path / "calls"))
    tools = fake_tools(tmp_path)
    tools.mint()
    yield tools
    tools.stop()


def calls(tmp_path: Path) -> list[str]:
    return (tmp_path / "calls").read_text().splitlines()


def test_network_policies_hold_when_a_fresh_web_pod_reaches_dns_and_not_the_listener(
    tmp_path: Path, netprobe: iki_live.Tools
) -> None:
    (tmp_path / "calls.mode").write_text("enforced")
    iki_live.check_network_policies_hold(netprobe)
    made = calls(tmp_path)
    assert made[:2] == [
        "-n iki rollout restart deploy/iki-web",
        "-n iki rollout status deploy/iki-web --timeout=10m",
    ]
    # The newest running web pod is the one probed, three times, after its DNS answered.
    tried = [c for c in made if c.startswith("-n iki exec")]
    assert tried and all(c.startswith("-n iki exec iki-web-b -c web") for c in tried)
    assert [c for c in tried if c.endswith("10.0.9.9 8080")] == tried[1:] and len(tried) == 4
    # The listener answered a pod no policy selects; the probe's namespace is gone after.
    assert any(c.startswith("-n iki-netprobe exec client") for c in made)
    assert made[-2].startswith("delete namespace iki-netprobe")
    assert made[-1] == "get events -A -o json"


def test_a_web_pod_that_reaches_a_port_no_policy_allows_fails_the_run(
    tmp_path: Path, netprobe: iki_live.Tools
) -> None:
    (tmp_path / "calls.mode").write_text("open")
    with pytest.raises(AssertionError, match="the policies aren't enforced"):
        iki_live.check_network_policies_hold(netprobe)
    assert any(c.startswith("delete namespace iki-netprobe") for c in calls(tmp_path))


def test_a_pod_refused_a_network_over_its_policies_fails_the_run(
    tmp_path: Path, netprobe: iki_live.Tools
) -> None:
    """Other sandbox failures (a pause image's pull) aren't this one."""
    (tmp_path / "calls.mode").write_text("sandbox")
    with pytest.raises(AssertionError) as failed:
        iki_live.check_network_policies_hold(netprobe)
    assert "iki/iki-web-x: plugin type=aws-cni failed (add)" in str(failed.value)
    assert "iki-web-y" not in str(failed.value)


#: What GKE's control plane said to a helm upgrade in live run ikic-12081915.
UNAVAILABLE = (
    'Error: UPGRADE FAILED: create: failed to create: an error on the server ("Internal Server '
    'Error: \\"/api/v1/namespaces/iki/secrets\\": the server is currently unable to handle the '
    'request") has prevented the request from succeeding (post secrets)'
)


def helm_answering(tmp_path: Path, *answers: tuple[int, str]) -> Path:
    """A helm that answers each call in turn (its exit code and what it prints), the last
    for good, and counts its calls in `calls`."""
    bin = tmp_path / "bin"
    bin.mkdir(exist_ok=True)
    script = ["#!/bin/sh", f"n=$(($(cat {tmp_path}/calls 2>/dev/null || echo 0) + 1))"]
    script.append(f"echo $n > {tmp_path}/calls")
    for i, (code, said) in enumerate(answers, 1):
        test = f'[ "$n" -eq {i} ]' if i < len(answers) else "true"
        script.append(f"if {test}; then echo {shlex.quote(said)}; exit {code}; fi")
    (bin / "helm").write_text("\n".join(script) + "\n")
    (bin / "helm").chmod(0o755)
    return tmp_path / "calls"


def test_a_helm_command_the_api_server_was_briefly_unavailable_for_runs_again(
    tmp_path: Path,
    failing_helm: iki_live.Tools,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(iki_live, "HELM_BACKOFF", 0)
    calls = helm_answering(tmp_path, (1, UNAVAILABLE), (0, "Release upgraded"))
    failing_helm.helm("upgrade", "iki", "--namespace", "iki", "--wait")
    assert calls.read_text().strip() == "2"
    assert "the API server was briefly unavailable (try 1 of 3)" in capsys.readouterr().err
    assert (
        "# helm upgrade iki: the API server was briefly unavailable"
        in (tmp_path / "logs" / "helm.log").read_text()
    )


def test_helm_tries_a_briefly_unavailable_api_server_a_bounded_number_of_times(
    tmp_path: Path, failing_helm: iki_live.Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(iki_live, "HELM_BACKOFF", 0)
    calls = helm_answering(tmp_path, (1, UNAVAILABLE))
    with pytest.raises(AssertionError, match="unable to handle the request"):
        failing_helm.helm("upgrade", "iki", "--namespace", "iki", "--wait")
    assert calls.read_text().strip() == str(iki_live.HELM_TRIES)


def test_any_other_helm_failure_fails_at_once_even_after_an_earlier_unavailable_one(
    tmp_path: Path, failing_helm: iki_live.Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(iki_live, "HELM_BACKOFF", 0)
    # An earlier command's 503 is still in the log's tail: only this command's output counts.
    helm_answering(tmp_path, (1, UNAVAILABLE), (0, "Release upgraded"))
    failing_helm.helm("upgrade", "iki", "--namespace", "iki", "--wait")
    (tmp_path / "calls").unlink()
    calls = helm_answering(tmp_path, (1, "Error: UPGRADE FAILED: Progress deadline"))
    with pytest.raises(AssertionError, match="Progress deadline"):
        failing_helm.helm("upgrade", "iki", "--namespace", "iki", "--wait")
    assert calls.read_text().strip() == "1"


def test_a_helm_command_that_doesnt_wait_fails_with_helms_words_alone(
    tmp_path: Path, failing_helm: iki_live.Tools
) -> None:
    """check_upgrade_recovery_gate expects the hook to refuse: nothing rolled out to explain."""
    tools = failing_helm
    with pytest.raises(AssertionError) as failed:
        tools.helm("upgrade", "iki", "--namespace", "iki")
    assert "Not ready" not in str(failed.value)
    assert not (tmp_path / "logs" / "rollout.log").exists()


def test_a_teardown_step_that_fails_doesnt_stop_the_rest(tmp_path: Path) -> None:
    d = Fake(tmp_path, fake_tools(tmp_path), fail="teardown")
    life = iki_live.lifecycle(d, Request)  # type: ignore[arg-type]
    next(life)
    with pytest.raises(pytest.fail.Exception, match="teardown: teardown"):
        next(life, None)
    assert d.done[-1] == "inventory"


class Unlisted(Fake):
    """The account can't be listed after tearing down."""

    def inventory(self) -> Any:
        if "teardown" in self.done:
            self.done.append("inventory")
            raise AssertionError("buckets: gcloud storage buckets list exited 1: denied")
        return super().inventory()


def test_an_account_that_cant_be_listed_after_tearing_down_is_never_taken_as_clean(
    tmp_path: Path,
) -> None:
    d = Unlisted(tmp_path, fake_tools(tmp_path))
    life = iki_live.lifecycle(d, Request)  # type: ignore[arg-type]
    next(life)
    problems = d.tear_down()
    assert len(problems) == 1 and "unknown" in problems[0] and "denied" in problems[0]
    # Asked again, as the run's end does: the same, not an empty list.
    assert d.tear_down() == problems
    with pytest.raises(pytest.fail.Exception, match="unknown"):
        next(life, None)
    assert not d.tools.token.dir.exists()


class Unstepped(Fake):
    """Its teardown's steps can't be made (G1's paired inventory lacked what they read)."""

    def teardown_steps(self) -> list[tuple[str, Any]]:
        raise AttributeError("'Both' object has no attribute 'listings'")


def test_teardown_steps_that_cant_be_made_still_list_whats_left(tmp_path: Path) -> None:
    d = Unstepped(tmp_path, fake_tools(tmp_path))
    life = iki_live.lifecycle(d, Request)  # type: ignore[arg-type]
    next(life)
    problems = d.tear_down()
    assert problems == [
        "the teardown's steps: AttributeError(\"'Both' object has no attribute 'listings'\")"
    ]
    assert d.done.count("inventory") == 2
    with pytest.raises(pytest.fail.Exception, match="teardown's steps"):
        next(life, None)


def test_preconditions_that_fail_make_nothing(tmp_path: Path) -> None:
    d = Fake(tmp_path, fake_tools(tmp_path), fail="preconditions")
    with pytest.raises(RuntimeError):
        next(iki_live.lifecycle(d, Request))  # type: ignore[arg-type]
    assert "stand up" not in d.done and "teardown" not in d.done


def test_a_stopped_process_is_reaped() -> None:
    """A process terminated but never waited for is still running as far as Python knows:
    pytest fails the whole live run over the ResourceWarning its Popen raises."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    iki_live.stop(process)
    assert process.returncode is not None


def test_a_process_that_ignores_terminate_is_killed() -> None:
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
            " print('ready', flush=True); time.sleep(600)",
        ],
        stdout=subprocess.PIPE,
    )
    assert process.stdout is not None
    with process.stdout:
        process.stdout.readline()
        iki_live.stop(process, grace=0.5)
    assert process.returncode is not None


class Slow(Fake):
    """Standing up takes longer than the cap."""

    def stand_up(self) -> None:
        self.step("stand up")
        time.sleep(5)
        self.step("stood up")


def test_at_the_cap_it_stops_and_tears_down(tmp_path: Path) -> None:
    d = Slow(tmp_path, fake_tools(tmp_path))
    d.cap_seconds = 1
    life = iki_live.lifecycle(d, Request)  # type: ignore[arg-type]
    with pytest.raises(iki_live.CapReachedError):
        next(life)
    assert "stood up" not in d.done and d.done[-2:] == ["teardown", "inventory"]
    assert iki_live.CAPPED.is_set()

    class Item:
        name = "test_a_check"

    with pytest.raises(pytest.fail.Exception, match="cap"):
        iki_live.fail_if_capped(Item)  # type: ignore[arg-type]
    Item.name = "test_tearing_down_leaves_nothing"
    iki_live.fail_if_capped(Item)  # type: ignore[arg-type]
    iki_live.CAPPED.clear()


def test_without_a_cap_nothing_is_cut_short(tmp_path: Path) -> None:
    d = Fake(tmp_path, fake_tools(tmp_path))
    life = iki_live.lifecycle(d, Request)  # type: ignore[arg-type]
    next(life)
    next(life, None)
    assert not iki_live.CAPPED.is_set()
    assert signal.getsignal(signal.SIGALRM) == signal.SIG_DFL


def test_the_cost_frameworks_lines_add_up() -> None:
    report = live_cost.Report(window={"name": "n", "start": "s", "end": "e"})
    report.lines += [
        live_cost.Line("a", 1, 1, "h", "S1", "d", 0.1, 0.1),
        live_cost.Line("b", 2, 1, "h", "S2", "d", 0.2, 0.4, note="why"),
    ]
    assert report.total == pytest.approx(0.5)
    assert "why" in report.text() and "0.5000" in report.text()
    assert live_cost.prorate(7.3, "GB-Mo", 10) == pytest.approx(0.1)
    assert live_cost.prorate(0.1, "Hrs", 10) == pytest.approx(1.0)


def test_os_environment_is_untouched_by_the_tools(tmp_path: Path) -> None:
    before = dict(os.environ)
    tools = fake_tools(tmp_path)
    tools.token.stop()
    assert dict(os.environ) == before


LIVE_SUITES = ["deploy/aws/tests/test_aws_live.py", "deploy/gcp/tests/test_gcp_live.py"]


def test_a_run_is_recorded_only_when_every_check_passed_or_an_opt_in_one_skipped() -> None:
    defined = {"test_a", "test_b", "test_keys"}
    opt_in = frozenset({"test_keys"})
    passing = {"test_a": "passed", "test_b": "passed"}
    assert iki_live.unrecorded(defined, {**passing, "test_keys": "skipped"}, opt_in) == []
    assert iki_live.unrecorded(defined, {**passing, "test_keys": "passed"}, opt_in) == []
    # An opt-in check that ran and failed, or never ran, still keeps the run out.
    assert iki_live.unrecorded(defined, {**passing, "test_keys": "failed"}, opt_in) == ["test_keys"]
    assert iki_live.unrecorded(defined, passing, opt_in) == ["test_keys"]
    # Only the checks a module names opt in: another skipped one keeps the run out.
    skipped = {"test_a": "skipped", "test_b": "passed", "test_keys": "skipped"}
    assert iki_live.unrecorded(defined, skipped, opt_in) == ["test_a"]
    assert iki_live.unrecorded(defined, skipped, frozenset()) == ["test_a", "test_keys"]


def top_level_tests(path: str) -> list[str]:
    tree = ast.parse((iki_live.REPO / path).read_text())
    return [
        n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
    ]


@pytest.mark.parametrize("path", LIVE_SUITES)
def test_tearing_down_is_each_live_suites_last_check(path: str) -> None:
    """pytest runs a module's tests in the order they're defined: a check after the one that
    tears down would find nothing to check."""
    tests = top_level_tests(path)
    assert tests[-1].startswith("test_tearing_down"), tests[-1]
    assert sum(t.startswith("test_tearing_down") for t in tests) == 1


@pytest.mark.parametrize("path", LIVE_SUITES)
def test_a_suites_opt_in_checks_are_its_own(path: str) -> None:
    tree = ast.parse((iki_live.REPO / path).read_text())
    opt_in: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "OPT_IN_CHECKS" for t in node.targets
        ):
            opt_in = {
                c.value
                for c in ast.walk(node.value)
                if isinstance(c, ast.Constant) and isinstance(c.value, str)
            }
    tests = top_level_tests(path)
    assert opt_in <= set(tests), opt_in - set(tests)
    assert not any(t.startswith("test_tearing_down") for t in opt_in)


EVIDENCE = (
    '{"marker":"01a24cb8-169c-715b-9a1b-cf6a52638c0a","restorable_at":"2026-12-06T18:00:00Z",'
    '"files_checked":12,"signature":"ab"}'
)
ATTEMPT = "01a24cc0-0000-7000-8000-000000000001"


def point(**changed: Any) -> str:
    recorded = {"attempt": ATTEMPT, "finished": True, "recovery": json.loads(EVIDENCE)}
    return "Some log line\n" + json.dumps({**recorded, **changed}) + "\n"


def test_the_evidence_secret_is_immutable_and_holds_the_verified_evidence() -> None:
    secret = iki_live.evidence_secret("iki-recovery-point-1", EVIDENCE)
    assert secret["immutable"] is True
    assert secret["stringData"] == {"evidence.json": EVIDENCE}
    with pytest.raises(json.JSONDecodeError):
        iki_live.evidence_secret("iki-recovery-point-1", "not evidence")


APPROVED = json.dumps({"verdict": "approved", "approval": "a" * 64})


def test_the_preflight_secret_holds_only_an_approved_report_immutably() -> None:
    secret = iki_live.preflight_secret("iki-preflight-1", APPROVED)
    assert secret["immutable"] is True
    assert secret["stringData"] == {"report.json": APPROVED}
    for refused in ({"verdict": "refused", "approval": None}, {"verdict": "approved"}):
        with pytest.raises(AssertionError):
            iki_live.preflight_secret("iki-preflight-1", json.dumps(refused))


class Recorded:
    """Stands in for the tools: records kubectl and helm calls; the migrate log names the
    attempt and rollback_point prints the verified point."""

    def __init__(self) -> None:
        self.kubectl_calls: list[tuple[tuple[str, ...], str | None]] = []
        self.helm_calls: list[tuple[str, ...]] = []

    def kubectl(self, *argv: str, input: str | None = None, check: bool = True) -> str:
        self.kubectl_calls.append((argv, input))
        return f"Deployment audit record {ATTEMPT}.\n" if "logs" in argv else ""

    def helm(self, *argv: str) -> None:
        self.helm_calls.append(argv)

    def server(self, *_: str) -> str:
        self.kubectl_calls.append((("server",), None))
        return point()


def test_the_deploy_record_is_read_once_the_upgrades_rollout_is_done() -> None:
    """A command in a web pod the rollout is replacing is killed partway (exit 137, live run
    ikic-12080024), so the record is read after the rollout, not straight after Helm."""
    tools = Recorded()
    iki_live.upgrade_from_verified_point(tools, ("upgrade", "iki"), EVIDENCE, APPROVED)  # type: ignore[arg-type]
    calls = [argv for argv, _ in tools.kubectl_calls]
    rollout = calls.index(("-n", "iki", "rollout", "status", "deploy/iki-web", "--timeout=600s"))
    assert rollout < calls.index(("server",))


def test_a_production_upgrade_carries_its_preflight_report_and_both_secrets_go_after() -> None:
    tools = Recorded()
    found = iki_live.upgrade_from_verified_point(tools, ("upgrade", "iki"), EVIDENCE, APPROVED)  # type: ignore[arg-type]
    assert found == ATTEMPT
    made = [json.loads(body or "") for argv, body in tools.kubectl_calls if argv[:1] == ("create",)]
    assert [m["stringData"] for m in made] == [
        {"evidence.json": EVIDENCE},
        {"report.json": APPROVED},
    ]
    names = [m["metadata"]["name"] for m in made]
    (helm,) = tools.helm_calls
    assert f"migrate.recovery.evidenceSecret={names[0]}" in helm
    assert f"migrate.preflightSecret={names[1]}" in helm
    deleted = [argv[4] for argv, _ in tools.kubectl_calls if "delete" in argv]
    assert deleted == names


def test_an_upgrade_without_a_preflight_report_sets_no_preflight_secret() -> None:
    tools = Recorded()
    iki_live.upgrade_from_verified_point(tools, ("upgrade", "iki"), EVIDENCE)  # type: ignore[arg-type]
    (helm,) = tools.helm_calls
    assert not any("preflightSecret" in arg for arg in helm)


def test_an_upgrade_counts_only_when_its_record_names_the_verified_point() -> None:
    log = f"Migrating...\nDeployment audit record {ATTEMPT}.\n"
    assert iki_live.recorded_upgrade(EVIDENCE, log, point()) == ATTEMPT
    with pytest.raises(AssertionError, match="no single deploy record"):
        iki_live.recorded_upgrade(EVIDENCE, "Migrating...\n", point())
    with pytest.raises(AssertionError, match="didn't record finishing"):
        iki_live.recorded_upgrade(EVIDENCE, log, point(finished=False))
    other = {**json.loads(EVIDENCE), "marker": "01a24cb8-169c-715b-9a1b-000000000000"}
    with pytest.raises(AssertionError, match="another recovery point"):
        iki_live.recorded_upgrade(EVIDENCE, log, point(recovery=other))
    with pytest.raises(AssertionError):
        iki_live.recorded_upgrade(
            EVIDENCE, log, point(attempt="01a24cc0-0000-7000-8000-00000000000f")
        )


def test_a_lost_port_forward_is_made_again_and_the_request_sent_once_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rollout takes the forward's pod away (live run ikic-12070343's lab check lost
    its forward that way): the client forwards to a ready pod and asks again, once."""
    ports = iter([2002])
    client = iki_live.Iki(2001, "iki.example.com", lambda: next(ports))
    sent: list[str] = []

    def request(method: str, url: str, **_: Any) -> Any:
        sent.append(url)
        if ":2001/" in url:
            raise requests.ConnectionError("Remote end closed connection without response")
        return SimpleNamespace(status_code=200, cookies=[])

    monkeypatch.setattr(client.http, "request", request)
    assert client.request("GET", "/projects/").status_code == 200
    assert sent == ["http://127.0.0.1:2001/projects/", "http://127.0.0.1:2002/projects/"]
    assert client.port == 2002


def test_without_a_way_to_reconnect_a_lost_forward_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    client = iki_live.Iki(2001, "iki.example.com")

    def request(*_: Any, **__: Any) -> Any:
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(client.http, "request", request)
    with pytest.raises(requests.ConnectionError):
        client.request("GET", "/projects/")


def test_the_source_revision_is_the_archived_commit() -> None:
    revision = iki_live.source_revision()
    assert re.fullmatch(r"[0-9a-f]{40}", revision)
    head = subprocess.run(  # noqa: S603 - argv built here
        [iki_live.tool("git"), "-C", str(iki_live.REPO), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert revision == head.stdout.strip()


def test_a_failed_live_test_is_shown_as_it_fails(capsys: pytest.CaptureFixture[str]) -> None:
    # Live run ikic-12081544: pytest showed the failure only after teardown.
    item = SimpleNamespace(nodeid="t.py::test_runs_its_plugins", session=SimpleNamespace())
    item.session.stash = pytest.Stash()
    failed = SimpleNamespace(
        when="call", outcome="failed", failed=True, longreprtext="E   FileNotFoundError: x"
    )
    iki_live.record_outcome(item, failed)  # type: ignore[arg-type]
    shown = capsys.readouterr().err
    assert "t.py::test_runs_its_plugins (call) FAILED" in shown
    assert "E   FileNotFoundError: x" in shown
    assert item.session.stash[iki_live.OUTCOMES] == {"t.py::test_runs_its_plugins": "failed"}
    passed = SimpleNamespace(when="call", outcome="passed", failed=False, longreprtext="")
    iki_live.record_outcome(item, passed)  # type: ignore[arg-type]
    assert capsys.readouterr().err == ""
