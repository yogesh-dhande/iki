"""The live AWS test's own helpers, and teardown.sh's start, checked offline: they need no
account, so they run everywhere, CI included, while test_aws_live.py's checks don't."""

import dataclasses
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_aws_live as live
import yaml
from aws_inventory import Aws, Settings

SETTINGS = Settings(
    role_arn="arn:aws:iam::000000000000:role/r",
    token_command="true",
    name="iki-test-x",
    region="us-east-1",
    dr_region="us-west-2",
    zones=("us-east-1a", "us-east-1b"),
    system_type="m7i-flex.large",
    runs_type="c7i-flex.large",
    database_class="db.t4g.micro",
    cap_hours=2,
    workdir=Path("/nonexistent"),
)


class FakeCodeBuild:
    """CodeBuild with one build still running, which stops once asked to."""

    def __init__(self, ids: list[str]) -> None:
        self.ids = ids
        self.stopped: list[str] = []

    def account(self) -> str:
        return "000000000000"

    def run(self, *argv: str, check: bool = True) -> Any:
        if argv[1:3] == ("codebuild", "list-builds-for-project"):
            assert argv[argv.index("--project-name") + 1] == "iki-test-x-images"
            return SimpleNamespace(returncode=0, stdout=json.dumps({"ids": self.ids}), stderr="")
        assert argv[1:3] == ("codebuild", "stop-build"), argv
        self.stopped.append(argv[argv.index("--id") + 1])
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    def aws_json(self, *args: str, region: str | None = None) -> Any:
        assert args[:2] == ("codebuild", "batch-get-builds")
        running = "iki-test-x-images:running" not in self.stopped
        return {
            "builds": [
                {
                    "id": "iki-test-x-images:done",
                    "buildStatus": "SUCCEEDED",
                    "startTime": "2026-11-18T03:26:08.603000+00:00",
                    "endTime": "2026-11-18T03:28:49.538000+00:00",
                },
                {
                    "id": "iki-test-x-images:running",
                    "buildStatus": "IN_PROGRESS" if running else "STOPPED",
                    "startTime": "2026-11-18T03:30:00+00:00",
                    **({} if running else {"endTime": "2026-11-18T03:40:30+00:00"}),
                },
            ]
        }


def test_a_build_left_running_is_stopped_and_every_build_is_timed() -> None:
    """A stand-up that fails before the images are done leaves CodeBuild billing: tearing
    down stops it, and the cost report gets each build's minutes, not only a finished one's."""
    codebuild = FakeCodeBuild(["iki-test-x-images:done", "iki-test-x-images:running"])
    timed = live.stop_and_time_builds(codebuild, SETTINGS, within=1)  # type: ignore[arg-type]
    assert codebuild.stopped == ["iki-test-x-images:running"]
    assert timed == [
        {"id": "iki-test-x-images:done", "seconds": 161},
        {"id": "iki-test-x-images:running", "seconds": 630},
    ]


def test_no_builds_nothing_to_time() -> None:
    assert live.stop_and_time_builds(FakeCodeBuild([]), SETTINGS) == []  # type: ignore[arg-type]


def test_a_url_is_signed_for_the_bucket_on_s3s_names_for_its_region() -> None:
    """Live run iki-test-11180446's URLs named S3's global host, as the SDK signs in
    us-east-1; anywhere else only the region's own."""
    assert live.s3_hosts("b", "us-east-1") == {"b.s3.us-east-1.amazonaws.com", "b.s3.amazonaws.com"}
    assert live.s3_hosts("b", "eu-west-1") == {"b.s3.eu-west-1.amazonaws.com"}
    assert "other.s3.amazonaws.com" not in live.s3_hosts("b", "us-east-1")


TEARDOWN = Path(__file__).resolve().parents[1] / "scripts" / "teardown.sh"

FAKE_TOFU = """#!/usr/bin/env bash
# deploy/aws/production's variables through `tofu console`, which fails while a lock is held.
[[ $2 == console ]] || exit 1
if [[ -n ${LOCKED:-} && " $* " != *" -lock=false "* ]]; then
  echo "Error acquiring the state lock" >&2
  exit 1
fi
[[ -z ${BROKEN:-} ]] || { echo "Error: Failed to load state" >&2; exit 1; }
case $(cat) in
  var.name) echo '"iki-test-x"' ;;
  var.region) echo '"us-east-1"' ;;
  var.dr_region) echo '"us-west-2"' ;;
esac
"""


def teardown(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """teardown.sh up to its question, with fake tofu and aws: it is answered no."""
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "tofu").write_text(FAKE_TOFU)
    (tools / "aws").write_text("#!/usr/bin/env bash\necho 000000000000\n")
    for tool in tools.iterdir():
        tool.chmod(0o755)
    (tmp_path / "deploy" / "aws" / "production" / ".terraform").mkdir(parents=True)
    return subprocess.run(  # noqa: S603 - the script under test
        [str(TEARDOWN), "iki-test-x"],
        input="no\n",
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), **env},
    )


def test_teardown_reads_its_variables_while_a_lock_is_held(tmp_path: Path) -> None:
    """A failed apply can still be letting go of its lock when teardown starts again: live
    run iki-test-11180346's retry stopped there, its deployment's name read as empty."""
    result = teardown(tmp_path, LOCKED="1")
    # Past its variables, to its question (asked silently without a terminal).
    assert result.stderr == ""
    assert result.stdout == "Nothing deleted.\n"


def test_teardown_stops_on_a_variable_it_cannot_read(tmp_path: Path) -> None:
    result = teardown(tmp_path, BROKEN="1")
    assert result.returncode != 0
    assert "Failed to load state" in result.stderr
    assert "Couldn't read var.name" in result.stderr
    assert "variables are for deployment" not in result.stderr


#: OpenTofu as a destroy that stopped partway left it: some of production's resources
#: are still in its state, but its outputs (the VPC's ID among them) are gone.
FAKE_TOFU_PARTLY_DESTROYED = """#!/usr/bin/env bash
if [[ "$1 $2" == "show -json" ]]; then
  echo "tofu show" >>"$CALLS"
  cat "$3"
  exit
fi
case ${1#-chdir=} in
  plan)
    for arg in "$@"; do
      if [[ "$arg" == -out=* ]]; then
        echo '{"resource_changes":[]}' >"${arg#-out=}"
      fi
    done
    echo "tofu plan" >>"$CALLS"
    exit ;;
  apply) echo "tofu apply" >>"$CALLS"; exit ;;
esac
case $2 in
  console)
    case $(cat) in
      var.name) echo '"iki-test-x"' ;;
      var.region) echo '"us-east-1"' ;;
      var.dr_region) echo '"us-west-2"' ;;
    esac ;;
  output) echo '{}' ;;
  state) echo 'module.network.aws_subnet.private[0]' ;;
  *) exit 1 ;;
esac
"""

#: The account after that destroy: the cluster is gone, the VPC (found only by the
#: deployment's tag) keeps two detached VPC CNI interfaces, and the cluster's groups are
#: left: the load balancer controller's, EKS's cluster group (each with a rule naming
#: the other) and one a node's interface still uses.
FAKE_AWS_LEFTOVERS = r"""#!/usr/bin/env bash
echo "aws $*" >>"$CALLS"
case "$1 $2" in
  "sts get-caller-identity") echo 000000000000 ;;
  "eks describe-cluster"|"s3api head-bucket") exit 254 ;;
  "ec2 describe-vpcs")
    [[ $* == *"Name=tag:iki.ikisci.org/deployment,Values=iki-test-x"* ]] && echo vpc-0left ;;
  "ec2 describe-network-interfaces")
    case $* in
      *"Name=vpc-id,Values=vpc-0left Name=status,Values=available"*)
        printf 'eni-cni1\teni-cni2\n' ;;
      *"Name=group-id,Values=sg-inuse"*) echo eni-node ;;
    esac ;;
  "ec2 describe-security-groups")
    case $* in
      *"Name=tag:elbv2.k8s.aws/cluster,Values=iki-test-x"*) echo sg-alb ;;
      *"Name=tag-key,Values=kubernetes.io/cluster/iki-test-x"*) printf 'sg-cluster\tsg-inuse\n' ;;
      *"Name=tag:aws:eks:cluster-name,Values=iki-test-x"*) echo sg-cluster ;;
    esac ;;
  "ec2 describe-security-group-rules")
    case $* in
      *sg-cluster*) printf 'sgr-in\tFalse\n' ;;
      *sg-alb*) printf 'sgr-out\tTrue\n' ;;
    esac ;;
esac
exit 0
"""


def test_teardown_clears_the_clusters_leftovers_once_production_lost_its_outputs(
    tmp_path: Path,
) -> None:
    """A destroy that stopped partway drops OpenTofu's outputs: teardown then found no VPC
    and cleared nothing, so the next destroy failed on the same leftovers again."""
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "tofu").write_text(FAKE_TOFU_PARTLY_DESTROYED)
    (tools / "aws").write_text(FAKE_AWS_LEFTOVERS)
    for tool in tools.iterdir():
        tool.chmod(0o755)
    jq = shutil.which("jq")
    assert jq, "teardown.sh needs jq"
    (tools / "jq").symlink_to(jq)
    (tools / "python3").symlink_to(sys.executable)
    aws_root = tmp_path / "deploy" / "aws"
    (aws_root / "production" / ".terraform").mkdir(parents=True)
    checker = Path(TEARDOWN).parents[1] / "modules/key-reference/check_plan.py"
    module = aws_root / "modules" / "key-reference"
    module.mkdir(parents=True)
    shutil.copy(checker, module)
    calls = tmp_path / "calls"
    result = subprocess.run(  # noqa: S603 - the script under test
        [str(TEARDOWN), "iki-test-x"],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={
            "PATH": f"{tools}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "IKI_TEARDOWN_YES": "1",
            "CALLS": str(calls),
        },
    )
    assert result.returncode == 0, result.stderr
    made = calls.read_text().splitlines()
    cleared = [c for c in made if " delete-" in c or " revoke-" in c]
    assert cleared == [
        "aws ec2 delete-network-interface --network-interface-id eni-cni1",
        "aws ec2 delete-network-interface --network-interface-id eni-cni2",
        "aws ec2 revoke-security-group-egress --group-id sg-alb --security-group-rule-ids sgr-out",
        "aws ec2 revoke-security-group-ingress --group-id sg-cluster"
        " --security-group-rule-ids sgr-in",
        "aws ec2 delete-security-group --group-id sg-alb",
        "aws ec2 delete-security-group --group-id sg-cluster",
    ]
    # Cleared before OpenTofu destroys the rest; the group a node still uses is left.
    assert made.index(cleared[-1]) < made.index("tofu plan")
    assert [c for c in made if c.startswith("tofu ")] == ["tofu plan", "tofu show", "tofu apply"]
    assert not any("sg-inuse" in c for c in cleared)


# --- The regional recovery tier (ADR 0368) -----------------------------------------------


def settings_from(monkeypatch: Any, tmp_path: Path, **env: str) -> Settings:
    monkeypatch.setenv("IKI_AWS_ROLE_ARN", "arn:aws:iam::000000000000:role/r")
    monkeypatch.setenv("IKI_AWS_TOKEN_COMMAND", "true")
    monkeypatch.setenv("IKI_AWS_NAME", "iki-test-x")
    monkeypatch.setenv("IKI_AWS_WORKDIR", str(tmp_path))
    for name in ("IKI_AWS_DATABASE_REPLICA", "IKI_AWS_CAP_HOURS", "IKI_AWS_DR_ZONES"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings.from_env()


@pytest.mark.parametrize(
    ("value", "mode", "cap"),
    [("", "then-on", 3), ("then-on", "then-on", 3), ("1", "on", 2), ("0", "off", 2)],
)
def test_a_run_turns_the_tier_on_in_place_unless_told_otherwise(
    monkeypatch: Any, tmp_path: Path, value: str, mode: str, cap: float
) -> None:
    """Unset, a run checks both tier states, the only run the release gate counts; and
    making the replica in the running deployment takes longer, so its cap is an hour more."""
    s = settings_from(monkeypatch, tmp_path, IKI_AWS_DATABASE_REPLICA=value)
    assert (s.replica_mode, s.cap_hours, s.variant) == (mode, cap, f"database_replica={mode}")
    assert s.replica_from_the_start == (mode == "on")
    assert s.dr_zones == ("us-west-2a", "us-west-2b")


def test_a_replica_setting_that_isnt_one_is_refused(monkeypatch: Any, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="then-on"):
        settings_from(monkeypatch, tmp_path, IKI_AWS_DATABASE_REPLICA="yes")


class FakeDeploymentAws(Aws):
    """The CLI, OpenTofu and Helm as the tier's helpers use them, recording each call: an
    Aws in name only, with no identity of its own."""

    def __init__(
        self, workdir: Path, values: dict[str, Any], log_groups: tuple[str, ...] = ()
    ) -> None:  # no identity to start, so Aws's __init__ isn't called
        self.workdir = workdir
        self.values = values
        self.log_groups = list(log_groups)
        self.calls: list[tuple[str, ...]] = []
        self.tfvars: list[dict[str, Any]] = []

    def tofu(self, root: str, *args: str, **_: Any) -> None:
        self.calls.append(("tofu", root, *args))
        if args[0] == "plan":
            path = self.workdir / "deploy/aws/production/terraform.tfvars.json"
            self.tfvars.append(json.loads(path.read_text()))

    def run(self, *argv: str, check: bool = True, **_: Any) -> Any:
        self.calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def output(self, name: str) -> str:
        assert name == "helm_values"
        return yaml.safe_dump(self.values)

    def helm(self, *args: str, timeout: float = 1800) -> None:
        self.calls.append(("helm", *args))

    def aws_json(self, *args: str, region: str | None = None) -> Any:
        assert args[:2] == ("logs", "describe-log-groups") and region == "us-west-2", args
        prefix = args[args.index("--log-group-name-prefix") + 1]
        return {"logGroups": [{"logGroupName": g} for g in self.log_groups if g.startswith(prefix)]}


def deployment_with(aws: FakeDeploymentAws, tmp_path: Path, mode: str) -> live.Deployment:
    (tmp_path / "deploy/aws/production").mkdir(parents=True, exist_ok=True)
    s = dataclasses.replace(
        SETTINGS, workdir=tmp_path, replica_mode=mode, dr_zones=("us-west-2a", "us-west-2b")
    )
    d = live.Deployment(
        cloud="aws",
        name=s.name,
        workdir=tmp_path,
        tools=aws,
        suite_version=live.SUITE_VERSION,
        settings=s,
        variant=s.variant,
    )
    d.configuration = {"name": s.name, "region": s.region}
    d.chart = ("upgrade", "--install", "iki", "chart")
    return d


def test_turning_the_tier_on_applies_a_reviewed_plan_then_upgrades_iki(tmp_path: Path) -> None:
    aws = FakeDeploymentAws(tmp_path, {"backupHealth": {"replicaInstance": "iki-test-x-dr"}})
    d = deployment_with(aws, tmp_path, "then-on")
    live.turn_the_replica_on(d)
    assert d.replica_on
    # The plan saw the runbook's variable, and check_plan.py reviewed it before it applied.
    assert aws.tfvars == [
        {
            "name": "iki-test-x",
            "region": "us-east-1",
            "database_replica": {"zones": ["us-west-2a", "us-west-2b"]},
        }
    ]
    steps = [c[:3] if c[0] == "tofu" else c[:2] for c in aws.calls]
    plan = steps.index(("tofu", "production", "plan"))
    review = next(i for i, c in enumerate(aws.calls) if "check_plan.py" in " ".join(c))
    apply = steps.index(("tofu", "production", "apply"))
    assert plan < review < apply
    (helm,) = [c for c in aws.calls if c[0] == "helm"]
    assert helm[1:5] == d.chart and "--wait" in helm
    assert "migrate.recovery.overrideReason=Turn the regional recovery tier on" in helm
    values = yaml.safe_load((tmp_path / "deploy/aws/production/values-aws.yaml").read_text())
    assert values["backupHealth"]["replicaInstance"] == "iki-test-x-dr"


def test_turning_the_tier_on_stops_if_iki_wouldnt_be_told_the_replica(tmp_path: Path) -> None:
    aws = FakeDeploymentAws(tmp_path, {"backupHealth": {"replicaInstance": ""}})
    d = deployment_with(aws, tmp_path, "then-on")
    with pytest.raises(AssertionError, match="replicaInstance"):
        live.turn_the_replica_on(d)
    assert not any(c[0] == "helm" for c in aws.calls)


@pytest.mark.parametrize("mode", ["on", "off"])
def test_only_then_on_turns_the_tier_on(tmp_path: Path, mode: str) -> None:
    aws = FakeDeploymentAws(tmp_path, {})
    d = deployment_with(aws, tmp_path, mode)
    live.test_the_regional_recovery_tier_turns_on_in_the_running_deployment(d)
    assert aws.calls == []


def test_then_on_starts_without_the_tier(tmp_path: Path) -> None:
    d = deployment_with(FakeDeploymentAws(tmp_path, {}), tmp_path, "then-on")
    d.replica_on = True
    with pytest.raises(AssertionError, match="starts without"):
        live.test_the_regional_recovery_tier_turns_on_in_the_running_deployment(d)


def test_the_variables_have_the_tier_only_when_asked() -> None:
    class Versions:
        def aws_json(self, *args: str, region: str | None = None) -> Any:
            return {
                "clusterVersions": [
                    {"clusterVersion": live.EKS_VERSION, "versionStatus": "STANDARD_SUPPORT"}
                ]
            }

    s = dataclasses.replace(SETTINGS, dr_zones=("us-west-2a", "us-west-2b"))
    off = live.variables(s, Versions(), "key", "cert", "203.0.113.7/32", replica=False)  # type: ignore[arg-type]
    on = live.variables(s, Versions(), "key", "cert", "203.0.113.7/32", replica=True)  # type: ignore[arg-type]
    assert "database_replica" not in off
    assert on == {**off, "database_replica": {"zones": ["us-west-2a", "us-west-2b"]}}


def inventory_with(*log_groups: str) -> Any:
    return SimpleNamespace(listings={"log groups": set(log_groups)})


@pytest.mark.parametrize(
    ("before", "deleted"),
    [
        # Neither region had it: the database's and the replica's monitoring made both.
        ((), ["us-east-1", "us-west-2"]),
        # Another database's in the primary region: only the DR region's is the run's.
        (("us-east-1 RDSOSMetrics",), ["us-west-2"]),
        (("us-east-1 RDSOSMetrics", "us-west-2 RDSOSMetrics"), []),
    ],
)
def test_rds_monitoring_logs_go_from_each_region_the_run_made_them_in(
    tmp_path: Path, before: tuple[str, ...], deleted: list[str]
) -> None:
    aws = FakeDeploymentAws(tmp_path, {})
    live.delete_rds_os_metrics(aws, SETTINGS, inventory_with(*before))
    assert [c[c.index("--region") + 1] for c in aws.calls] == deleted
    assert all(
        c[1:6] == ("logs", "delete-log-group", "--log-group-name", "RDSOSMetrics", "--region")
        for c in aws.calls
    )


def test_without_a_first_inventory_no_monitoring_logs_are_deleted(tmp_path: Path) -> None:
    aws = FakeDeploymentAws(tmp_path, {})
    live.delete_rds_os_metrics(aws, SETTINGS, None)
    assert aws.calls == []


def test_the_replicas_log_groups_left_in_the_dr_region_are_found(tmp_path: Path) -> None:
    aws = FakeDeploymentAws(
        tmp_path,
        {},
        (
            "/aws/rds/instance/iki-test-x-dr/postgresql",
            "/aws/vpc/iki-test-x-dr/flow-logs",
            "/aws/rds/instance/iki-test-y-dr/postgresql",
        ),
    )
    assert live.replica_log_groups(aws, SETTINGS) == [
        "/aws/rds/instance/iki-test-x-dr/postgresql",
        "/aws/vpc/iki-test-x-dr/flow-logs",
    ]
    assert live.replica_log_groups(FakeDeploymentAws(tmp_path, {}), SETTINGS) == []


class FakeEks(FakeDeploymentAws):
    """EKS's versions, as describe-cluster-versions lists the one asked for."""

    def __init__(self, workdir: Path, status: str) -> None:
        super().__init__(workdir, {})
        self.status = status

    def aws_json(self, *args: str, region: str | None = None) -> Any:
        self.calls.append(args)
        assert args[:2] == ("eks", "describe-cluster-versions"), args
        asked = args[args.index("--cluster-versions") + 1]
        return {"clusterVersions": [{"clusterVersion": asked, "versionStatus": self.status}]}


def test_the_clusters_version_is_looked_up_with_one_filter_eks_accepts(tmp_path: Path) -> None:
    aws = FakeEks(tmp_path, "STANDARD_SUPPORT")
    assert live.kubernetes_version(aws) == live.EKS_VERSION
    # EKS refuses a request with more than one of its filters (--version-status among them).
    assert aws.calls == [("eks", "describe-cluster-versions", "--cluster-versions", "1.37")]


def test_a_version_out_of_standard_support_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="standard support"):
        live.kubernetes_version(FakeEks(tmp_path, "EXTENDED_SUPPORT"))


class FakeBootstrap(FakeDeploymentAws):
    """The bootstrap's state and its bucket's versions, as the CLI and OpenTofu see them."""

    def __init__(self, workdir: Path, state: str, pages: list[dict[str, Any]] | None) -> None:
        super().__init__(workdir, {})
        self.state = state
        #: Each listing of the bucket's versions in turn; None when there's no bucket.
        self.pages = pages

    def run(self, *argv: str, check: bool = True, **_: Any) -> Any:
        self.calls.append(argv)
        if argv[1:3] == ("-chdir=deploy/aws/bootstrap", "state") and argv[3] == "list":
            return SimpleNamespace(returncode=0, stdout=self.state, stderr="")
        if argv[1:3] == ("s3api", "head-bucket"):
            return SimpleNamespace(returncode=254 if self.pages is None else 0, stdout="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def stream(self, *argv: str, **_: Any) -> None:
        self.calls.append(argv)

    def account(self) -> str:
        return "000000000000"

    def aws_json(self, *args: str, region: str | None = None) -> Any:
        self.calls.append(args)
        assert args[:2] == ("s3api", "list-object-versions") and self.pages, args
        return self.pages.pop(0)

    def aws(self, *args: str, region: str | None = None, **_: Any) -> str:
        self.calls.append(args)
        return ""


def test_a_run_stopped_before_the_production_root_tears_down_only_the_bootstrap(
    tmp_path: Path,
) -> None:
    s = dataclasses.replace(SETTINGS, workdir=tmp_path)
    page = {
        "Versions": [{"Key": "production/terraform.tfstate", "VersionId": "v1"}],
        "DeleteMarkers": [{"Key": "production/terraform.tfstate", "VersionId": "m1"}],
    }
    aws = FakeBootstrap(tmp_path, "aws_kms_key.state\naws_s3_bucket.state\n", [page, {}])
    live.run_teardown(aws, s)
    boot = "-chdir=deploy/aws/bootstrap"
    bucket = "iki-test-x-tofu-state-000000000000"
    assert not any("teardown.sh" in c[0] for c in aws.calls)
    forget = ("tofu", boot, "state", "rm", "aws_s3_bucket.state")
    names = ("-var", "name=iki-test-x", "-var", "region=us-east-1")
    destroy = ("tofu", "bootstrap", "destroy", "-input=false", "-auto-approve", *names)
    assert aws.calls.index(forget) < aws.calls.index(destroy)
    deleted = [c for c in aws.calls if c[:2] == ("s3api", "delete-objects")]
    assert [json.loads(c[-1]) for c in deleted] == [
        {
            "Objects": [
                {"Key": "production/terraform.tfstate", "VersionId": "v1"},
                {"Key": "production/terraform.tfstate", "VersionId": "m1"},
            ],
            "Quiet": True,
        }
    ]
    assert aws.calls[-1] == ("s3api", "delete-bucket", "--bucket", bucket)


def test_a_bootstrap_already_gone_is_left_alone(tmp_path: Path) -> None:
    aws = FakeBootstrap(tmp_path, "", None)
    live.run_teardown(aws, dataclasses.replace(SETTINGS, workdir=tmp_path))
    assert not any(c[:2] == ("tofu", "bootstrap") for c in aws.calls)
    assert not any(c[0] in ("s3api",) for c in aws.calls)


def test_once_the_production_root_is_initialized_teardown_sh_tears_it_all_down(
    tmp_path: Path,
) -> None:
    (tmp_path / "deploy/aws/production/.terraform").mkdir(parents=True)
    aws = FakeBootstrap(tmp_path, "aws_s3_bucket.state\n", [])
    live.run_teardown(aws, dataclasses.replace(SETTINGS, workdir=tmp_path))
    assert aws.calls == [("deploy/aws/scripts/teardown.sh", "iki-test-x", "--bootstrap", "--purge")]


class FakeCapacity(FakeDeploymentAws):
    """What RDS offers, the VPCs, the instance types and the quotas, per Region."""

    def __init__(
        self,
        workdir: Path,
        *,
        offered: dict[str, list[str]],
        vpcs: int = 1,
        vcpu_quota: float = 16,
        running: int = 0,
    ) -> None:
        super().__init__(workdir, {})
        self.offered, self.vpcs, self.vcpu_quota, self.running = offered, vpcs, vcpu_quota, running

    def aws_json(self, *args: str, region: str | None = None) -> Any:
        self.calls.append((*args, f"region={region}"))
        if args[:2] == ("rds", "describe-orderable-db-instance-options"):
            assert region is not None
            zones = [{"Name": z} for z in self.offered.get(region, [])]
            return {
                "OrderableDBInstanceOptions": [
                    {"EngineVersion": "17.6", "AvailabilityZones": [{"Name": f"{region}z"}]},
                    {"EngineVersion": "18.7", "AvailabilityZones": zones},
                ]
            }
        if args[:2] == ("ec2", "describe-vpcs"):
            return {"Vpcs": [{}] * self.vpcs}
        if args[:2] == ("service-quotas", "get-service-quota"):
            code = args[args.index("--quota-code") + 1]
            return {"Quota": {"Value": 5.0 if code == live.VPC_QUOTA else self.vcpu_quota}}
        if args[:2] == ("ec2", "describe-instance-types"):
            return {
                "InstanceTypes": [
                    {"InstanceType": t, "VCpuInfo": {"DefaultVCpus": 2}} for t in args[3:]
                ]
            }
        if args[:2] == ("ec2", "describe-instances"):
            cpu = {"CoreCount": 1, "ThreadsPerCore": 2}
            instances = [{"InstanceType": "m7i.large", "CpuOptions": cpu}] * self.running
            return {"Reservations": [{"Instances": instances}]}
        raise AssertionError(args)


BOTH = {"us-east-1": ["us-east-1a", "us-east-1b"], "us-west-2": ["us-west-2a", "us-west-2b"]}


def capacity_settings(tmp_path: Path, mode: str = "then-on") -> Settings:
    return dataclasses.replace(
        SETTINGS, workdir=tmp_path, replica_mode=mode, dr_zones=("us-west-2a", "us-west-2b")
    )


def test_the_capacity_a_run_needs_is_checked_in_both_regions(tmp_path: Path) -> None:
    aws = FakeCapacity(tmp_path, offered=BOTH)
    live.check_capacity(aws, capacity_settings(tmp_path))
    asked = [c for c in aws.calls if c[1] == "describe-orderable-db-instance-options"]
    assert [c[-1] for c in asked] == ["region=us-east-1", "region=us-west-2"]
    assert all(c[4:6] == ("--db-instance-class", "db.t4g.micro") for c in asked)


def test_a_dr_zone_without_the_database_is_refused_unless_the_tier_stays_off(
    tmp_path: Path,
) -> None:
    offered = {**BOTH, "us-west-2": ["us-west-2a"]}
    with pytest.raises(AssertionError, match=r"PostgreSQL 18 on db.t4g.micro in \['us-west-2b'\]"):
        live.check_capacity(FakeCapacity(tmp_path, offered=offered), capacity_settings(tmp_path))
    live.check_capacity(FakeCapacity(tmp_path, offered=offered), capacity_settings(tmp_path, "off"))


def test_another_major_version_on_offer_isnt_enough(tmp_path: Path) -> None:
    offered = {**BOTH, "us-east-1": []}
    with pytest.raises(AssertionError, match="us-east-1a"):
        live.check_capacity(FakeCapacity(tmp_path, offered=offered), capacity_settings(tmp_path))


def test_a_region_with_no_room_for_a_vpc_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="5 VPCs"):
        live.check_capacity(
            FakeCapacity(tmp_path, offered=BOTH, vpcs=5), capacity_settings(tmp_path)
        )


@pytest.mark.parametrize(("quota", "running", "fits"), [(8, 0, True), (8, 1, False), (6, 0, False)])
def test_the_nodes_must_fit_in_the_vcpu_quota_beside_what_runs(
    tmp_path: Path, quota: float, running: int, fits: bool
) -> None:
    aws = FakeCapacity(tmp_path, offered=BOTH, vcpu_quota=quota, running=running)
    if fits:
        live.check_capacity(aws, capacity_settings(tmp_path))
    else:
        with pytest.raises(AssertionError, match="vCPUs"):
            live.check_capacity(aws, capacity_settings(tmp_path))


class FakeOutputs(FakeDeploymentAws):
    """The production root's outputs as `tofu output -json` prints them all."""

    def __init__(self, workdir: Path, outputs: dict[str, Any]) -> None:
        super().__init__(workdir, {})
        self.outputs = outputs

    def run(self, *argv: str, check: bool = True, **_: Any) -> Any:
        self.calls.append(argv)
        if argv == ("tofu", "-chdir=deploy/aws/production", "output", "-json"):
            return SimpleNamespace(returncode=0, stdout=json.dumps(self.outputs), stderr="")
        if argv[:3] == ("aws", "rds", "describe-db-instances"):
            error = "An error occurred (DBInstanceNotFound) when calling the DescribeDBInstances"
            return SimpleNamespace(returncode=254, stdout="", stderr=error)
        raise AssertionError(argv)


def test_with_the_tier_off_the_replica_output_is_absent_not_null(tmp_path: Path) -> None:
    # OpenTofu keeps no null output: `tofu output -json database_replica` would fail.
    aws = FakeOutputs(tmp_path, {"vpc_id": {"value": "vpc-1", "type": "string"}})
    assert live.replica_output(aws) is None
    d = deployment_with(aws, tmp_path, "then-on")
    live.check_the_tier(d)
    assert not any("database_replica" in c for c in aws.calls)


def test_with_the_tier_on_the_replica_output_names_it(tmp_path: Path) -> None:
    named = {"identifier": "iki-test-x-dr", "arn": "arn:aws:rds:us-west-2:0:db:iki-test-x-dr"}
    aws = FakeOutputs(tmp_path, {"database_replica": {"value": named}})
    assert live.replica_output(aws) == named


class FakeInit(FakeDeploymentAws):
    """OpenTofu's init, which needs the production root's variables to be there already."""

    def tofu(self, root: str, *args: str, **_: Any) -> None:
        self.calls.append(("tofu", root, *args))
        variables = self.workdir / "deploy/aws/production/terraform.tfvars.json"
        # The state's encryption reads var.region and var.state_kms_key_arn, even in init.
        assert variables.exists(), "Failed to request input from user for variable var.region"
        self.tfvars.append(json.loads(variables.read_text()))


def test_the_production_root_is_initialized_with_its_variables_in_place(tmp_path: Path) -> None:
    (tmp_path / "deploy/aws/production").mkdir(parents=True)
    aws = FakeInit(tmp_path, {})
    configuration = {"name": "iki-test-x", "region": "us-east-1", "state_kms_key_arn": "k"}
    live.init_production(aws, tmp_path, configuration)
    init = ("tofu", "production", "init", "-input=false", "-lockfile=readonly")
    assert aws.calls == [(*init, "-backend-config=backend.hcl")]
    assert aws.tfvars == [configuration]


class FakePolicy(FakeDeploymentAws):
    """IAM's policy simulator, deciding each action as ``decisions`` says (allowed if absent)."""

    def __init__(self, workdir: Path, decisions: dict[str, str]) -> None:
        super().__init__(workdir, {})
        self.decisions = decisions

    def aws_json(self, *args: str, region: str | None = None) -> Any:
        self.calls.append(args)
        assert args[:2] == ("iam", "simulate-principal-policy")
        actions = args[args.index("--action-names") + 1 :]
        return {
            "EvaluationResults": [
                {"EvalActionName": a, "EvalDecision": self.decisions.get(a, "allowed")}
                for a in actions
            ]
        }


def test_the_role_must_be_allowed_to_sign_in_as_the_master(tmp_path: Path) -> None:
    aws = FakePolicy(tmp_path, {})
    live.check_permissions(aws, SETTINGS)
    (asked,) = aws.calls
    assert asked[asked.index("--policy-source-arn") + 1] == SETTINGS.role_arn
    assert set(asked[asked.index("--action-names") + 1 :]) == {
        "rds-db:connect",
        "rds:ModifyDBInstance",
        "secretsmanager:GetRandomPassword",
    }
    # A budget's deny policy that has fired, or a role without IAM sign-in, stops it first.
    for action in live.SIGN_IN_ACTIONS:
        with pytest.raises(AssertionError, match=action):
            live.check_permissions(FakePolicy(tmp_path, {action: "explicitDeny"}), SETTINGS)


class FakeMaster(FakeDeploymentAws):
    """psql as the master in a pod: each SQL answered from ``answers`` in turn, and the
    Secret and pod recorded."""

    def __init__(self, workdir: Path, answers: list[str], phase: str = "Succeeded") -> None:
        super().__init__(workdir, {})
        self.answers, self.phase = answers, phase
        self.secrets: list[dict[str, Any]] = []
        self.sql: list[str] = []

    def output(self, name: str) -> str:
        assert name == "database_address"
        return "db.example.internal"

    def kubectl(self, *args: str, input: str | None = None, **_: Any) -> str:
        self.calls.append(("kubectl", *args))
        if args[:3] == ("apply", "-f", "-"):
            assert input is not None
            self.secrets.append(json.loads(input))
        elif "run" in args:
            spec = json.loads(next(a for a in args if a.startswith("--overrides="))[12:])
            self.sql.append(spec["spec"]["containers"][0]["command"][-1])
        elif "get" in args:
            return self.phase
        elif "logs" in args:
            return self.answers.pop(0) + "\n"
        return ""

    def run(self, *argv: str, check: bool = True, **_: Any) -> Any:
        self.calls.append(argv)
        token = "iam-token" if argv[:3] == ("aws", "rds", "generate-db-auth-token") else ""
        return SimpleNamespace(returncode=0, stdout=token + "\n", stderr="")


def test_the_master_is_asked_with_an_iam_token_through_a_secret(tmp_path: Path) -> None:
    aws = FakeMaster(tmp_path, ["iki_admin|t"])
    assert live.as_master(aws, SETTINGS, "SELECT 1;") == "iki_admin|t"
    (secret,) = aws.secrets
    assert secret["stringData"] == {"PGPASSWORD": "iam-token"}
    # The token reaches the pod through the Secret alone, never a command line.
    assert not any("iam-token" in " ".join(c) for c in aws.calls if c[0] == "kubectl")
    token_call = next(c for c in aws.calls if c[:3] == ("aws", "rds", "generate-db-auth-token"))
    assert token_call[token_call.index("--username") + 1] == "iki_admin"
    # The pod and its Secret go afterwards.
    deleted = [c[4:6] for c in aws.calls if c[:4] == ("kubectl", "-n", "iki", "delete")]
    assert deleted == [("pod", "iki-live-as-master"), ("secret", "iki-live-as-master")]


def test_a_failed_sign_in_as_the_master_fails_and_still_cleans_up(tmp_path: Path) -> None:
    aws = FakeMaster(tmp_path, ['psql: FATAL:  PAM authentication failed for user "iki_admin"'])
    aws.phase = "Failed"
    with pytest.raises(AssertionError, match="PAM authentication failed"):
        live.as_master(aws, SETTINGS, "SELECT 1;")
    assert any(
        c[4:5] == ("secret",) for c in aws.calls if c[:4] == ("kubectl", "-n", "iki", "delete")
    )


def test_the_replica_has_the_masters_grant_once_it_replays_past_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _: None)
    aws = FakeMaster(tmp_path, ["t|0/3000060", "0", "1"])
    live.check_the_replica_has_the_masters_grant(deployment_with(aws, tmp_path, "then-on"))
    assert "pg_has_role(current_user, 'rds_iam', 'member')" in aws.sql[0]
    assert (
        aws.sql[1:]
        == ["SELECT count(*) FROM pg_stat_replication WHERE replay_lsn >= '0/3000060'::pg_lsn;"] * 2
    )


def test_a_master_without_rds_iam_fails_the_replica_check(tmp_path: Path) -> None:
    aws = FakeMaster(tmp_path, ["f|0/3000060"])
    with pytest.raises(AssertionError, match="rds_iam"):
        live.check_the_replica_has_the_masters_grant(deployment_with(aws, tmp_path, "then-on"))
