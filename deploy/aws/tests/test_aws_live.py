"""Iki deployed for real on AWS, checked end to end, then torn down.

    IKI_AWS_ROLE_ARN=<role> IKI_AWS_TOKEN_COMMAND=<command> make check-aws-live

It follows deploy/aws/production/README.md's runbook in the role's account: the
bootstrap, the infrastructure (made small: two system nodes, a runs pool from none to one,
the smallest Multi-AZ database, one NAT gateway), the AWS Load Balancer Controller, the
Cluster Autoscaler, ExternalDNS and External Secrets, the secrets and database roles, and
Iki's chart, with server and worker images CodeBuild makes there. Iki is served by an
internal ALB only, named in the VPC's private zone, with a certificate this test makes and
imports into ACM; the test reaches it by `kubectl port-forward`, its backend worker
through the ALB. Then it checks what a deployment must do, and always tears it down with
deploy/aws/scripts/teardown.sh, even when setting up or a check failed. Last, it lists the
account again and fails if anything of the deployment's is left but what AWS keeps (KMS
keys pending deletion, and service-linked roles AWS made for its services). A run that
passes whole, of a clean tree, is recorded in deploy/live-runs.json
(deploy/live/live_runs.py): commit it.

It costs: EKS's fee and two or three small nodes, a Multi-AZ db.t4g.small, a NAT gateway,
nine interface endpoints in two zones, an internal ALB, a CodeBuild build and a dozen KMS
keys for an hour: a few US dollars for its two hours or less (``make aws-live-cost`` after,
``aws_cost.py --estimate`` before). It never runs on CI (conftest.py), and never longer
than IKI_AWS_CAP_HOURS (2) before it tears down. What it shares with the Google Cloud one
is deploy/live/iki_live.py.

Who it acts as is IKI_AWS_ROLE_ARN, assumed with the web identity token
IKI_AWS_TOKEN_COMMAND prints (its last line: an OpenID Connect ID token the role trusts,
such as a Google service account's, audience sts.amazonaws.com), run again every 20
minutes (``aws_inventory.Aws``). No AWS keys, and none of your AWS configuration, are used.
Other settings:

- IKI_AWS_NAME: the deployment's name; by default each run gets its own,
  ``iki-test-<MMDDHHMM>`` (UTC), since some names can't be used again for a while (KMS
  aliases' keys wait 30 days, the database's final snapshot). Everything it makes is named
  for it, and tagged ``iki-test=true`` and ``iki-deployment=<name>``.
- IKI_AWS_REGION, IKI_AWS_DR_REGION, IKI_AWS_ZONES (comma separated): us-east-1,
  us-west-2, and the region's a and b zones by default.
- IKI_AWS_DATABASE_REPLICA: the regional recovery tier (ADR 0368), a read replica of the
  database in the DR region, of its class, in IKI_AWS_DR_ZONES (the DR region's a and b
  zones by default). Unset (or ``then-on``), the run starts without it, checks there is no
  replica and that the replicated backups alone are the copy, against 30 minutes; then
  applies ``database_replica``, upgrades Iki with the replica named to Backup Health, and
  checks the replica and both copies' targets. That's the run the release gate counts
  (deploy/live/live_runs.py), and it adds about 40 minutes, the replica's hours, storage
  and cross-Region transfer, and IKI_AWS_CAP_HOURS defaults to 3 for it. ``1`` has the
  replica from the start, ``0`` never: for looking into one tier state alone.
- IKI_AWS_SYSTEM_TYPE, IKI_AWS_RUNS_TYPE, IKI_AWS_DATABASE_CLASS: m7i-flex.large,
  c7i-flex.large and db.t4g.small (the database module refuses anything smaller).
- IKI_AWS_CAP_HOURS: how long a run may go before tearing down starts, 2 by default.
- IKI_AWS_WORKDIR: where it keeps OpenTofu's state, the kubeconfig and the certificate,
  ``build/aws-live/<name>`` by default. If a run is killed before tearing down, run
  ``IKI_TEARDOWN_YES=1 deploy/aws/scripts/teardown.sh <name> --bootstrap --purge``
  from there (build/aws-live/last-run holds the last run's name), as the role.
"""

import datetime
import ipaddress
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aws_cost
import iki_live
import pytest
import requests
import yaml
from aws_inventory import Aws, Inventory, Settings, expected, inventory, leftovers
from iki_live import REPO, Iki, until

pytestmark = pytest.mark.aws_live

#: Bumped when what the suite checks changes: recorded with each passing run.
SUITE_VERSION = "7"
EKS_VERSION = "1.37"
#: The database's PostgreSQL major version, the module's default, asked for by name so the
#: preconditions can check RDS offers it.
DATABASE_ENGINE = "18"
#: The most nodes each pool may have: what the account's vCPU quota must allow.
SYSTEM_NODES, RUNS_NODES = 3, 1
#: Service Quotas' codes: VPCs per Region, and On-Demand Standard (A, C, D, H, I, M, R, T,
#: Z) instances' vCPUs.
VPC_QUOTA, STANDARD_VCPU_QUOTA = "L-F678F1CE", "L-1216C47A"
#: Checks that run only when asked for, and skip otherwise without keeping the run out of
#: deploy/live-runs.json (iki_live.unrecorded): supplied keys need keys made outside the
#: run (IKI_AWS_LIVE_DEPLOYMENT_KEY_ARNS, deploy/aws/production/README.md).
OPT_IN_CHECKS = frozenset({"test_supplied_keys_are_used_by_the_running_deployment"})
#: The cluster's controllers, as the runbook installs them: (repository, chart, version).
LOAD_BALANCER_CONTROLLER = (
    "https://aws.github.io/eks-charts",
    "aws-load-balancer-controller",
    "3.6.3",
)
CLUSTER_AUTOSCALER = ("https://kubernetes.github.io/autoscaler", "cluster-autoscaler", "9.60.0")
EXTERNAL_DNS = ("https://kubernetes-sigs.github.io/external-dns", "external-dns", "1.23.0")
#: Iki's secrets External Secrets copies in (not iki-run-secrets: with no plugin secrets,
#: its JSON object is empty, and External Secrets makes no Secret of nothing).
#: RDS's master user, which signs in with IAM tokens alone (ADR 0371).
MASTER_USER = "iki_admin"
#: How long the read replica may take to replay past the master's rds_iam grant.
READ_REPLICA_GRANT_WAIT_SECONDS = 600
SECRETS = (
    "iki-secret-key",
    "iki-encryption-keys",
    "iki-bundle-signing-key",
    "iki-database",
    "iki-database-migrator",
)
IMAGES = ("iki-server-base", "iki-server", "iki-worker-base", "iki-worker")


def tags(s: Settings) -> dict[str, str]:
    """Every run's tags, besides the modules' iki.ikisci.org/deployment=<name>."""
    return {"iki-test": "true", "iki-deployment": s.name}


def cli_tags(s: Settings, key: str = "Key", value: str = "Value") -> list[str]:
    return [f"{key}={k},{value}={v}" for k, v in tags(s).items()]


# --- The deployment --------------------------------------------------------------------------


@dataclass
class Deployment(iki_live.Live):
    settings: Settings = None  # type: ignore[assignment]
    #: Whether the regional recovery tier is on now: from the start, or once turned on.
    replica_on: bool = False
    #: The production root's variables as last applied, and Helm's command for Iki.
    configuration: dict[str, Any] = field(default_factory=dict)
    chart: tuple[str, ...] = ()

    @property
    def aws(self) -> Aws:
        assert isinstance(self.tools, Aws)
        return self.tools

    def inventory(self) -> Inventory:
        return inventory(self.aws)

    def preconditions(self) -> None:
        check_preconditions(self.aws, self.settings, self.before)

    def stand_up(self) -> None:
        stand_up(self)

    def diagnose(self) -> None:
        iki_live.diagnose(self.aws, "public.ecr.aws/docker/library/postgres:17")

    def leftovers(self, before: Inventory, after: Inventory) -> list[str]:
        problems = leftovers(before, after, self.settings.name)
        kept = expected(before, after, self.settings.name)
        (self.workdir / "aws-expected-leftovers.txt").write_text("\n".join(kept) + "\n")
        return problems

    def cost_report(self, start: datetime.datetime) -> str:
        return cost_report(self, start)

    def teardown_steps(self) -> list[tuple[str, Callable[[], object]]]:
        s, aws = self.settings, self.aws
        before = self.before
        return [
            ("the facts the cost report needs", lambda: record_facts(aws, s)),
            ("teardown.sh", lambda: run_teardown(aws, s)),
            ("the images and their build", lambda: delete_build(aws, s)),
            (
                "the internal certificate",
                lambda: delete_certificates(aws, s),
            ),
            (
                "RDS's monitoring log groups, where the run made them",
                lambda: delete_rds_os_metrics(aws, s, before),
            ),
        ]


def run_teardown(aws: Aws, s: Settings) -> None:
    """teardown.sh, and once more if it fails: it skips what's gone, so a second run
    finishes what a passing failure (an API's hiccup, a slow network interface) stopped.
    If setting up stopped before the production root was initialized, nothing of it was
    made, and teardown.sh, which reads that root, can't run: only the bootstrap goes."""
    if not (s.workdir / "deploy/aws/production/.terraform").is_dir():
        tear_down_bootstrap(aws, s)
        return
    for attempt in (1, 2):
        try:
            aws.stream(
                "deploy/aws/scripts/teardown.sh",
                s.name,
                "--bootstrap",
                "--purge",
                log="teardown.log",
                timeout=5400,
            )
            return
        except AssertionError:
            if attempt == 2:
                raise


def tear_down_bootstrap(aws: Aws, s: Settings) -> None:
    """deploy/aws/bootstrap destroyed as teardown.sh --bootstrap does it: the state bucket,
    which OpenTofu keeps (prevent_destroy), forgotten, the rest destroyed (its key scheduled
    for deletion), then the bucket emptied of every version and deleted."""
    boot = "-chdir=deploy/aws/bootstrap"
    if aws.run("tofu", boot, "state", "list", check=False).stdout.strip():
        aws.run("tofu", boot, "state", "rm", "aws_s3_bucket.state", check=False)
        aws.tofu(
            "bootstrap",
            "destroy",
            "-input=false",
            "-auto-approve",
            "-var",
            f"name={s.name}",
            "-var",
            f"region={s.region}",
            log="teardown.log",
        )
    bucket = f"{s.name}-tofu-state-{aws.account()}"
    if aws.run("aws", "s3api", "head-bucket", "--bucket", bucket, check=False).returncode:
        return
    while True:
        listed = aws.aws_json("s3api", "list-object-versions", "--bucket", bucket) or {}
        objects = [
            {"Key": o["Key"], "VersionId": o["VersionId"]}
            for o in [*(listed.get("Versions") or []), *(listed.get("DeleteMarkers") or [])]
        ][:1000]
        if not objects:
            break
        aws.aws(
            "s3api",
            "delete-objects",
            "--bucket",
            bucket,
            "--delete",
            json.dumps({"Objects": objects, "Quiet": True}),
        )
    aws.aws("s3api", "delete-bucket", "--bucket", bucket)


def build_names(aws: Aws, s: Settings) -> dict[str, str]:
    account = aws.account()
    return {
        "bucket": f"{s.name}-build-{account}",
        "project": f"{s.name}-images",
        "role": f"{s.name}-codebuild",
        "registry": f"{account}.dkr.ecr.{s.region}.amazonaws.com",
        "logs": f"/aws/codebuild/{s.name}-images",
    }


def delete_build(aws: Aws, s: Settings) -> None:
    """What the test made to build the images: ECR's repositories, CodeBuild's project,
    its role and logs, and the bucket the source went up in."""
    names = build_names(aws, s)
    for image in IMAGES:
        aws.run(
            "aws",
            "ecr",
            "delete-repository",
            "--repository-name",
            f"{s.name}/{image}",
            "--force",
            check=False,
        )
    aws.run("aws", "codebuild", "delete-project", "--name", names["project"], check=False)
    aws.run(
        "aws",
        "iam",
        "delete-role-policy",
        "--role-name",
        names["role"],
        "--policy-name",
        "build",
        check=False,
    )
    aws.run("aws", "iam", "delete-role", "--role-name", names["role"], check=False)
    aws.run("aws", "logs", "delete-log-group", "--log-group-name", names["logs"], check=False)
    aws.run("aws", "s3", "rm", f"s3://{names['bucket']}", "--recursive", check=False)
    aws.run("aws", "s3api", "delete-bucket", "--bucket", names["bucket"], check=False)


def delete_certificates(aws: Aws, s: Settings) -> None:
    listed = aws.aws_json("acm", "list-certificates")["CertificateSummaryList"]
    for arn in [c["CertificateArn"] for c in listed if c["DomainName"] == s.host]:

        def deleted(arn: str = arn) -> bool:
            run = aws.run("aws", "acm", "delete-certificate", "--certificate-arn", arn, check=False)
            return run.returncode == 0

        # ACM lets go of a certificate a few minutes after its load balancer goes.
        until(f"ACM to let go of {s.host}'s certificate", deleted, 900, every=30)


def delete_rds_os_metrics(aws: Aws, s: Settings, before: Inventory | None) -> None:
    """RDS's enhanced monitoring writes to RDSOSMetrics, a log group it makes in each region
    with a monitored database: the database's, and the read replica's DR region. Deleted in
    each region the run made it in, and only those."""
    if before is None:
        return
    listed = before.listings.get("log groups", set())
    for region in s.regions:
        if f"{region} RDSOSMetrics" in listed:
            continue
        aws.run(
            "aws",
            "logs",
            "delete-log-group",
            "--log-group-name",
            "RDSOSMetrics",
            "--region",
            region,
            check=False,
        )


def record_facts(aws: Aws, s: Settings) -> None:
    """What the cost report needs to know before it's gone: each billable resource of the
    deployment's, and how much it carried (aws_cost.py)."""
    path = s.workdir / "aws-facts.json"
    facts: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {}
    window = json.loads((s.workdir / "aws-window.json").read_text())
    resources: dict[str, list[dict[str, Any]]] = {}
    facts["resources"] = resources
    region = s.region

    def q(*args: str, where: str = region) -> Any:
        return aws.aws_json(*args, region=where)

    if s.name in q("eks", "list-clusters")["clusters"]:
        resources["eks cluster"] = [{"id": s.name, "region": region}]
    instances = q(
        "ec2", "describe-instances", "--filters", f"Name=tag:eks:cluster-name,Values={s.name}"
    )
    resources["instance"] = []
    for i in (i for r in instances["Reservations"] for i in r["Instances"]):
        volumes = q(
            "ec2",
            "describe-volumes",
            "--filters",
            f"Name=attachment.instance-id,Values={i['InstanceId']}",
        )["Volumes"]
        resources["instance"].append(
            {
                "id": i["InstanceId"],
                "type": i["InstanceType"],
                "launched": i["LaunchTime"],
                "disk_gib": sum(v["Size"] for v in volumes) or 52,
                "region": region,
            }
        )
    vpc = aws.run("tofu", "-chdir=deploy/aws/production", "output", "-raw", "vpc_id", check=False)
    vpc_id = vpc.stdout.strip() if vpc.returncode == 0 and vpc.stdout.startswith("vpc-") else ""
    if vpc_id:
        on_vpc = ("--filter", f"Name=vpc-id,Values={vpc_id}")
        nats = [
            n
            for n in q("ec2", "describe-nat-gateways", *on_vpc)["NatGateways"]
            if n["State"] != "deleted"
        ]
        resources["nat gateway"] = [
            {
                "id": n["NatGatewayId"],
                "region": region,
                "bytes": nat_bytes(aws, s, n["NatGatewayId"], window["start"]),
            }
            for n in nats
        ]
        resources["address"] = [
            {"id": a["AllocationId"], "region": region}
            for n in nats
            for a in n.get("NatGatewayAddresses", [])
            if a.get("AllocationId")
        ]
        endpoints = q("ec2", "describe-vpc-endpoints", "--filters", f"Name=vpc-id,Values={vpc_id}")
        resources["vpc endpoint"] = [
            {
                "id": e["VpcEndpointId"],
                "label": e["ServiceName"].rsplit(".", 1)[-1],
                "zones": len(e.get("SubnetIds", [])),
                "region": region,
            }
            for e in endpoints["VpcEndpoints"]
            if e["VpcEndpointType"] == "Interface"
        ]
    balancers = q(
        "resourcegroupstaggingapi",
        "get-resources",
        "--resource-type-filters",
        "elasticloadbalancing:loadbalancer",
        "--tag-filters",
        f"Key=elbv2.k8s.aws/cluster,Values={s.name}",
    )["ResourceTagMappingList"]
    resources["load balancer"] = [
        {"id": b["ResourceARN"], "label": b["ResourceARN"].split("/")[-2], "region": region}
        for b in balancers
    ]
    resources["db instance"] = []
    # The database, and its read replica in the DR region if the run made one.
    for identifier, where in ((s.name, region), (f"{s.name}-dr", s.dr_region)):
        found = aws.run(
            "aws",
            "rds",
            "describe-db-instances",
            "--db-instance-identifier",
            identifier,
            "--region",
            where,
            "--output",
            "json",
            check=False,
        )
        if found.returncode == 0:
            db = json.loads(found.stdout)["DBInstances"][0]
            resources["db instance"].append(
                {
                    "id": identifier,
                    "class": db["DBInstanceClass"],
                    "storage_gib": db["AllocatedStorage"],
                    "multi_az": db["MultiAZ"],
                    "region": where,
                }
            )
    resources["kms key"] = []
    resources["secret"] = []
    for where in s.regions:
        for key in q("kms", "list-keys", where=where)["Keys"]:
            meta = q("kms", "describe-key", "--key-id", key["KeyId"], where=where)["KeyMetadata"]
            if meta.get("Description", "").startswith(f"{s.name}:"):
                resources["kms key"].append(
                    {"id": meta["KeyId"], "label": meta["Description"], "region": where}
                )
    for secret in q("secretsmanager", "list-secrets", "--filters", f"Key=name,Values={s.name}/")[
        "SecretList"
    ]:
        resources["secret"].append(
            {
                "id": secret["Name"],
                "replicas": len(secret.get("ReplicationStatus") or []),
                "region": region,
            }
        )
    zones = q("route53", "list-hosted-zones-by-name", "--dns-name", s.host)["HostedZones"]
    resources["hosted zone"] = [
        {"id": z["Id"].rsplit("/", 1)[-1], "label": z["Name"], "region": region}
        for z in zones
        if z["Name"] == f"{s.host}."
    ]
    facts["log_bytes"] = {}
    for where in s.regions:
        for group in q("logs", "describe-log-groups", where=where)["logGroups"]:
            if s.name in group["logGroupName"] or group["logGroupName"] == "RDSOSMetrics":
                facts["log_bytes"][f"{where} {group['logGroupName']}"] = metric_sum(
                    aws,
                    where,
                    "AWS/Logs",
                    "IncomingBytes",
                    "LogGroupName",
                    group["logGroupName"],
                    window["start"],
                )
    facts["builds"] = stop_and_time_builds(aws, s)
    facts["image_bytes"] = 0
    for image in IMAGES:
        listed = aws.run(
            "aws",
            "ecr",
            "describe-images",
            "--repository-name",
            f"{s.name}/{image}",
            "--output",
            "json",
            check=False,
        )
        if listed.returncode == 0:
            facts["image_bytes"] += sum(
                d.get("imageSizeInBytes", 0) for d in json.loads(listed.stdout)["imageDetails"]
            )
    path.write_text(json.dumps(facts, indent=1))


def stop_and_time_builds(aws: Aws, s: Settings, within: float = 600) -> list[dict[str, Any]]:
    """Every build of the run's project, each stopped first if it still runs: a stand-up
    that failed before the images were done leaves CodeBuild building, and billing by the
    minute, until it ends."""
    project = build_names(aws, s)["project"]
    listed = aws.run(
        "aws",
        "codebuild",
        "list-builds-for-project",
        "--project-name",
        project,
        "--output",
        "json",
        check=False,
    )
    ids = json.loads(listed.stdout)["ids"] if listed.returncode == 0 else []
    if not ids:
        return []

    def builds() -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = aws.aws_json("codebuild", "batch-get-builds", "--ids", *ids)[
            "builds"
        ]
        return found

    for build in builds():
        if build["buildStatus"] == "IN_PROGRESS":
            aws.run("aws", "codebuild", "stop-build", "--id", build["id"], check=False)

    def all_ended() -> list[dict[str, Any]] | None:
        found = builds()
        return found if all(b["buildStatus"] != "IN_PROGRESS" for b in found) else None

    ended = until("CodeBuild to stop the run's builds", all_ended, within, every=15)
    return [{"id": b["id"], "seconds": build_seconds(b)} for b in ended]


def build_seconds(build: dict[str, Any]) -> int:
    started = datetime.datetime.fromisoformat(build["startTime"])
    ended = datetime.datetime.fromisoformat(build["endTime"])
    return round((ended - started).total_seconds())


def metric_sum(
    aws: Aws, region: str, namespace: str, metric: str, dimension: str, value: str, start: str
) -> float:
    found = aws.aws_json(
        "cloudwatch",
        "get-metric-statistics",
        "--namespace",
        namespace,
        "--metric-name",
        metric,
        "--dimensions",
        f"Name={dimension},Value={value}",
        "--start-time",
        start,
        "--end-time",
        datetime.datetime.now(datetime.UTC).isoformat(),
        "--period",
        "3600",
        "--statistics",
        "Sum",
        region=region,
    )
    return float(sum(p["Sum"] for p in found["Datapoints"]))


def nat_bytes(aws: Aws, s: Settings, nat: str, start: str) -> float:
    """What a NAT gateway processed: both ways, from the VPC and back to it."""
    return sum(
        metric_sum(aws, s.region, "AWS/NATGateway", m, "NatGatewayId", nat, start)
        for m in ("BytesInFromSource", "BytesInFromDestination")
    )


def cost_report(d: Deployment, start: datetime.datetime) -> str:
    """What the run cost, at list prices (aws_cost.py), in the work directory."""
    s = d.settings
    end = datetime.datetime.now(datetime.UTC)
    (s.workdir / "aws-window.json").write_text(
        json.dumps({"start": start.isoformat(), "end": end.isoformat()})
    )
    window = aws_cost.Window(s.name, s.regions, start, end)
    text = aws_cost.cost(d.aws.aws_json, window, s.workdir)
    d.cost_usd = json.loads((s.workdir / "aws-cost.json").read_text())["total"]
    return text


def check_preconditions(aws: Aws, s: Settings, before: Inventory) -> None:
    """Refuses to start where applying would change what isn't the test's."""
    for name in ("aws", "tofu", "kubectl", "helm", "jq", "curl", "openssl", "uv", "git"):
        iki_live.tool(name)
    me = aws.aws_json("sts", "get-caller-identity")["Arn"]
    assert f":assumed-role/{s.role_arn.rsplit('/', 1)[-1]}/" in me, f"acting as {me}, not the role"
    taken = [
        line
        for found in before.sections().values()
        for line in found
        if s.name in line and not line.endswith(("PendingDeletion", "DELETING"))
    ]
    assert not taken, f"{s.name}'s resources already exist; tear them down first: {taken[:10]}"
    for kind in (s.system_type, s.runs_type):
        offered = aws.aws_json(
            "ec2",
            "describe-instance-type-offerings",
            "--location-type",
            "availability-zone",
            "--filters",
            f"Name=instance-type,Values={kind}",
        )["InstanceTypeOfferings"]
        missing = set(s.zones) - {o["Location"] for o in offered}
        assert not missing, f"{kind} isn't offered in {sorted(missing)}: set IKI_AWS_ZONES"
    # What the variables look up, and what AWS must offer and allow, before anything is made.
    kubernetes_version(aws)
    check_capacity(aws, s)
    check_permissions(aws, s)


#: What the run does as the role beyond making the deployment: the master's one-time
#: password and IAM sign-in (create-database-roles.sh, ADR 0371), and the password RDS
#: makes the database with.
SIGN_IN_ACTIONS = ("rds-db:connect", "rds:ModifyDBInstance", "secretsmanager:GetRandomPassword")


def check_permissions(aws: Aws, s: Settings) -> None:
    """The role may do what the run will ask of it as the master, as IAM's policy simulator
    says; a deny policy that has fired (a budget's) says no here, before anything's made."""
    found = aws.aws_json(
        "iam",
        "simulate-principal-policy",
        "--policy-source-arn",
        s.role_arn,
        "--action-names",
        *SIGN_IN_ACTIONS,
    )["EvaluationResults"]
    denied = {
        r["EvalActionName"]: r["EvalDecision"] for r in found if r["EvalDecision"] != "allowed"
    }
    assert not denied and len(found) == len(SIGN_IN_ACTIONS), f"{s.role_arn} may not: {denied}"


def check_capacity(aws: Aws, s: Settings) -> None:
    """RDS offers the database's class and version in each zone the run puts it in (the read
    replica's in the DR Region, unless the tier stays off); each Region has room for the
    VPC the run adds there; and the nodes the pools may grow to fit in the vCPUs the account
    may run besides what runs now."""
    places = [(s.region, s.zones)]
    if s.replica_mode != "off":
        places.append((s.dr_region, s.dr_zones))
    for region, zones in places:
        options = aws.aws_json(
            "rds",
            "describe-orderable-db-instance-options",
            "--engine",
            "postgres",
            "--db-instance-class",
            s.database_class,
            region=region,
        )["OrderableDBInstanceOptions"]
        offered = {
            zone["Name"]
            for option in options
            if option["EngineVersion"].split(".")[0] == DATABASE_ENGINE
            for zone in option["AvailabilityZones"]
        }
        missing = sorted(set(zones) - offered)
        assert not missing, (
            f"RDS doesn't offer PostgreSQL {DATABASE_ENGINE} on {s.database_class} in {missing}"
        )
        vpcs = len(aws.aws_json("ec2", "describe-vpcs", region=region)["Vpcs"])
        allowed = quota(aws, "vpc", VPC_QUOTA, region)
        assert vpcs < allowed, f"{region} has {vpcs} of its {allowed:g} VPCs: no room for one more"
    types = aws.aws_json(
        "ec2", "describe-instance-types", "--instance-types", s.system_type, s.runs_type
    )["InstanceTypes"]
    vcpus = {t["InstanceType"]: t["VCpuInfo"]["DefaultVCpus"] for t in types}
    needed = SYSTEM_NODES * vcpus[s.system_type] + RUNS_NODES * vcpus[s.runs_type]
    running = aws.aws_json(
        "ec2",
        "describe-instances",
        "--filters",
        "Name=instance-state-name,Values=pending,running",
    )["Reservations"]
    used = sum(
        i["CpuOptions"]["CoreCount"] * i["CpuOptions"]["ThreadsPerCore"]
        for r in running
        for i in r["Instances"]
        if i["InstanceType"][0] in "acdhimrtz"
    )
    allowed = quota(aws, "ec2", STANDARD_VCPU_QUOTA, s.region)
    assert used + needed <= allowed, (
        f"the nodes may need {needed} vCPUs, and {used} of the {allowed:g} allowed in "
        f"{s.region} are in use"
    )


def quota(aws: Aws, service: str, code: str, region: str) -> float:
    found: float = aws.aws_json(
        "service-quotas",
        "get-service-quota",
        "--service-code",
        service,
        "--quota-code",
        code,
        region=region,
    )["Quota"]["Value"]
    return found


def variables(
    s: Settings, aws: Aws, state_key: str, certificate: str, me: str, *, replica: bool
) -> dict[str, Any]:
    """The production root's variables: the runbook's, as small as the modules allow, and
    with the regional recovery tier if replica."""
    return {
        "name": s.name,
        "region": s.region,
        "dr_region": s.dr_region,
        "zones": list(s.zones),
        "kubernetes_version": kubernetes_version(aws),
        "single_nat_gateway": True,
        # The role this runs as administers the cluster, from this machine's address only.
        "admin_principal_arns": [s.role_arn],
        "public_access_cidrs": [me],
        "node_pools": {
            "system": {
                "instance_types": [s.system_type],
                "min_size": 2,
                "max_size": SYSTEM_NODES,
                "disk_size_gib": 50,
            },
            "runs": {
                "instance_types": [s.runs_type],
                "min_size": 0,
                "max_size": RUNS_NODES,
                "disk_size_gib": 50,
            },
        },
        "database": {
            "engine_version": DATABASE_ENGINE,
            "instance_class": s.database_class,
            "allocated_storage_gib": 20,
            "max_allocated_storage_gib": 40,
        },
        # The regional recovery tier, when the run asks for it (ADR 0368).
        **(replica_variable(s) if replica else {}),
        "secrets_recovery_window_days": 7,
        "state_kms_key_arn": state_key,
        "public_host": s.host,
        "certificate_arn": certificate,
        "internal": True,
        "optional_secrets": ["backend-worker-token"],
        "tags": tags(s),
    }


def replica_variable(s: Settings) -> dict[str, Any]:
    """database_replica, as the runbook turns the regional recovery tier on (ADR 0368)."""
    return {"database_replica": {"zones": list(s.dr_zones)}}


def kubernetes_version(aws: Aws) -> str:
    """Use the example's version, which matches the autoscaler's Kubernetes minor."""
    # EKS takes one filter at a time: the version asked for, whose status says the rest.
    versions = aws.aws_json("eks", "describe-cluster-versions", "--cluster-versions", EKS_VERSION)[
        "clusterVersions"
    ]
    assert any(
        row["clusterVersion"] == EKS_VERSION and row.get("versionStatus") == "STANDARD_SUPPORT"
        for row in versions
    ), f"EKS {EKS_VERSION} must be available in standard support: {versions}"
    return EKS_VERSION


def public_address() -> str:
    """This machine's public address, the one network the cluster's API admits."""
    found = requests.get("https://checkip.amazonaws.com", timeout=30).text.strip()
    return f"{ipaddress.IPv4Address(found)}/32"


#: CodeBuild's own Docker daemon builds each image in a BuildKit container of its own
#: (buildx's docker-container driver), as Cloud Build does for the GCP test, which pushes
#: it: the bases too, since such a builder can't see images in the daemon. Docker Hub's
#: images come through Google's mirror of it, which CodeBuild's shared addresses aren't
#: rate-limited at. The source is the repository at HEAD with the plugins built for it.
BUILDSPEC = """
version: 0.2
env:
  shell: bash
phases:
  build:
    commands:
      - aws s3 cp "s3://$BUCKET/source.tar.gz" /tmp/source.tar.gz
      - mkdir -p /tmp/src && tar -xzf /tmp/source.tar.gz -C /tmp/src
      - aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY"
      - printf '[registry."docker.io"]\\n  mirrors = ["mirror.gcr.io"]\\n' > /tmp/buildkitd.toml
      - docker buildx create --name iki --driver docker-container
        --config /tmp/buildkitd.toml --bootstrap
      - |
        cd /tmp/src
        build() { docker buildx build --builder iki --provenance=false "$@" --push; }
        (build -f server/Dockerfile -t "$SERVER_BASE" . &&
          build -f deploy/plugins.Dockerfile --build-arg "IKI_SERVER_IMAGE=$SERVER_BASE" \\
            -t "$SERVER" build/aws-live/server) &
        server=$!
        (build -f worker/Dockerfile -t "$WORKER_BASE" . &&
          build -f deploy/worker.Dockerfile --build-arg "IKI_WORKER_IMAGE=$WORKER_BASE" \\
            -t "$WORKER" build/aws-live/worker) &
        worker=$!
        wait "$server" && wait "$worker"
"""


def start_build(d: Deployment, archive: Path) -> str:
    """ECR's repositories, and CodeBuild building the images into them: started, not
    followed, so they build while the cluster and database are made."""
    s, aws = d.settings, d.aws
    names = build_names(aws, s)
    for image in IMAGES:
        aws.aws(
            "ecr",
            "create-repository",
            "--repository-name",
            f"{s.name}/{image}",
            "--image-tag-mutability",
            "MUTABLE",
            "--encryption-configuration",
            "encryptionType=AES256",
            "--tags",
            *cli_tags(s),
        )
    bucket = names["bucket"]
    create = ["s3api", "create-bucket", "--bucket", bucket]
    if s.region != "us-east-1":
        create += ["--create-bucket-configuration", f"LocationConstraint={s.region}"]
    aws.aws(*create)
    aws.aws(
        "s3api",
        "put-bucket-tagging",
        "--bucket",
        bucket,
        "--tagging",
        json.dumps({"TagSet": [{"Key": k, "Value": v} for k, v in tags(s).items()]}),
    )
    aws.aws(
        "s3api",
        "put-public-access-block",
        "--bucket",
        bucket,
        "--public-access-block-configuration",
        "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true",
    )
    aws.aws("s3", "cp", str(archive), f"s3://{bucket}/source.tar.gz", timeout=1800)
    account = aws.account()
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "codebuild.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {"StringEquals": {"aws:SourceAccount": account}},
            }
        ],
    }
    repositories = [f"arn:aws:ecr:{s.region}:{account}:repository/{s.name}/{i}" for i in IMAGES]
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                "Resource": f"arn:aws:logs:{s.region}:{account}:log-group:{names['logs']}*",
            },
            {"Effect": "Allow", "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{bucket}/*"},
            {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
            {
                "Effect": "Allow",
                "Action": [
                    "ecr:BatchCheckLayerAvailability",
                    "ecr:BatchGetImage",
                    "ecr:GetDownloadUrlForLayer",
                    "ecr:InitiateLayerUpload",
                    "ecr:UploadLayerPart",
                    "ecr:CompleteLayerUpload",
                    "ecr:PutImage",
                ],
                "Resource": repositories,
            },
        ],
    }
    aws.aws(
        "iam",
        "create-role",
        "--role-name",
        names["role"],
        "--description",
        f"CodeBuild, building {s.name}'s images for its live test",
        "--assume-role-policy-document",
        json.dumps(trust),
        "--tags",
        *cli_tags(s),
    )
    aws.aws(
        "iam",
        "put-role-policy",
        "--role-name",
        names["role"],
        "--policy-name",
        "build",
        "--policy-document",
        json.dumps(policy),
    )
    registry = names["registry"]
    environment = {
        "type": "LINUX_CONTAINER",
        "image": "aws/codebuild/amazonlinux-x86_64-standard:6.0",
        "computeType": "BUILD_GENERAL1_LARGE",
        "privilegedMode": True,
        "environmentVariables": [
            {"name": "BUCKET", "value": bucket},
            {"name": "REGISTRY", "value": registry},
            *(
                {"name": key, "value": f"{registry}/{s.name}/{image}:live"}
                for key, image in (
                    ("SERVER_BASE", "iki-server-base"),
                    ("SERVER", "iki-server"),
                    ("WORKER_BASE", "iki-worker-base"),
                    ("WORKER", "iki-worker"),
                )
            ),
        ],
    }
    project = [
        "codebuild",
        "create-project",
        "--name",
        names["project"],
        "--source",
        json.dumps({"type": "NO_SOURCE", "buildspec": BUILDSPEC}),
        "--artifacts",
        "type=NO_ARTIFACTS",
        "--environment",
        json.dumps(environment),
        "--service-role",
        f"arn:aws:iam::{account}:role/{names['role']}",
        "--timeout-in-minutes",
        "90",
        "--logs-config",
        json.dumps({"cloudWatchLogs": {"status": "ENABLED", "groupName": names["logs"]}}),
        "--tags",
        *cli_tags(s, "key", "value"),
    ]
    # A new role takes a few seconds to be one CodeBuild can assume.
    until(
        "CodeBuild's project",
        lambda: aws.run("aws", *project, check=False).returncode == 0,
        180,
        every=15,
    )
    build: str = until(
        "CodeBuild's build",
        lambda: (
            json.loads(
                aws.run(
                    "aws",
                    "codebuild",
                    "start-build",
                    "--project-name",
                    names["project"],
                    "--output",
                    "json",
                    check=False,
                ).stdout
                or "{}"
            )
            .get("build", {})
            .get("id")
        ),
        180,
        every=15,
    )
    return build


def build_status(aws: Aws, build: str) -> dict[str, Any]:
    found: dict[str, Any] = aws.aws_json("codebuild", "batch-get-builds", "--ids", build)["builds"][
        0
    ]
    return found


def finish_build(d: Deployment, build: str) -> dict[str, str]:
    """Waits for the build and returns each image's digest. (Its minutes are recorded as
    tearing down starts, with any other build's: stop_and_time_builds.)"""
    s, aws = d.settings, d.aws
    status = until(
        "CodeBuild",
        lambda: b if (b := build_status(aws, build))["buildStatus"] != "IN_PROGRESS" else None,
        5400,
        every=30,
    )
    logs = build_names(aws, s)["logs"]
    assert status["buildStatus"] == "SUCCEEDED", (
        f"build {build}: {status['buildStatus']} (its log: CloudWatch {logs})"
    )
    digests = {}
    for image in ("iki-server", "iki-worker"):
        details = aws.aws_json(
            "ecr",
            "describe-images",
            "--repository-name",
            f"{s.name}/{image}",
            "--image-ids",
            "imageTag=live",
        )["imageDetails"]
        digests[image] = details[0]["imageDigest"]
    return digests


def write_kubeconfig(aws: Aws, s: Settings) -> None:
    """kubectl to the cluster's endpoint, authenticated by `aws eks get-token` as the
    role: what update-kubeconfig writes, but in the work directory."""
    cluster = aws.aws_json("eks", "describe-cluster", "--name", s.name)["cluster"]
    config = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [
            {
                "name": s.name,
                "cluster": {
                    "server": cluster["endpoint"],
                    "certificate-authority-data": cluster["certificateAuthority"]["data"],
                },
            }
        ],
        "users": [
            {
                "name": s.name,
                "user": {
                    "exec": {
                        "apiVersion": "client.authentication.k8s.io/v1beta1",
                        "command": "aws",
                        "args": [
                            "eks",
                            "get-token",
                            "--cluster-name",
                            s.name,
                            "--region",
                            s.region,
                            "--output",
                            "json",
                        ],
                        "interactiveMode": "Never",
                    }
                },
            }
        ],
        "contexts": [{"name": s.name, "context": {"cluster": s.name, "user": s.name}}],
        "current-context": s.name,
    }
    path = aws.root / "kubeconfig"
    path.write_text(yaml.safe_dump(config))
    path.chmod(0o600)


def helm_install(aws: Aws, chart: tuple[str, str, str], namespace: str, *args: str) -> None:
    repository, name, version = chart
    aws.helm("repo", "add", name, repository)
    aws.helm(
        "upgrade",
        "--install",
        name,
        f"{name}/{name}",
        "--version",
        version,
        "--namespace",
        namespace,
        "--create-namespace",
        *args,
        "--wait",
        "--timeout",
        "10m",
    )


def stand_up(d: Deployment) -> None:
    """The runbook, steps 1 to 5, in the work directory's copy of deploy/aws."""
    s, aws = d.settings, d.aws
    work = s.workdir
    shutil.copytree(
        REPO / "deploy" / "aws",
        work / "deploy" / "aws",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(
            ".terraform", "*.tfstate*", "terraform.tfvars*", "backend.hcl"
        ),
    )
    (work / "aws-facts.json").write_text("{}")

    # EC2 Auto Scaling's service-linked role, which the nodes' disk key names: AWS makes
    # it the first time an account uses Auto Scaling, and keeps it.
    if (
        aws.run(
            "aws", "iam", "get-role", "--role-name", "AWSServiceRoleForAutoScaling", check=False
        ).returncode
        != 0
    ):
        aws.aws(
            "iam", "create-service-linked-role", "--aws-service-name", "autoscaling.amazonaws.com"
        )

    # 1. The state's bucket and key.
    boot = work / "deploy/aws/bootstrap"
    (boot / "terraform.tfvars.json").write_text(
        json.dumps({"name": s.name, "region": s.region, "tags": tags(s)})
    )
    aws.tofu("bootstrap", "init", "-input=false", "-lockfile=readonly", log="bootstrap.log")
    aws.tofu("bootstrap", "apply", "-input=false", "-auto-approve", log="bootstrap.log")
    backend = aws.run("tofu", "-chdir=deploy/aws/bootstrap", "output", "-raw", "backend_hcl").stdout
    (work / "deploy/aws/production/backend.hcl").write_text(backend)
    state_key = aws.run(
        "tofu", "-chdir=deploy/aws/bootstrap", "output", "-raw", "state_kms_key_arn"
    ).stdout

    # The internal ALB's certificate, imported into ACM as the runbook's reader would.
    ca, chain, key = iki_live.make_certificate(work, s.host)
    end = "-----END CERTIFICATE-----\n"
    leaf = work / "tls" / "leaf-only.crt"
    leaf.write_text(chain.read_text().split(end, 1)[0] + end)
    certificate = aws.aws_json(
        "acm",
        "import-certificate",
        "--certificate",
        f"fileb://{leaf}",
        "--certificate-chain",
        f"fileb://{ca}",
        "--private-key",
        f"fileb://{key}",
        "--tags",
        *cli_tags(s),
    )["CertificateArn"]

    # The images, built while the rest is made.
    iki_live.build_plugins(work)
    archive = iki_live.source_archive(work, "build/aws-live")
    build = start_build(d, archive)

    # Check the same saved plans an operator applies. External keys are an explicit opt-in
    # within the live suite and must already be usable by the deployment's role and AWS services.
    production = work / "deploy/aws/production"
    d.replica_on = s.replica_from_the_start
    configuration = variables(
        s, aws, state_key, certificate, public_address(), replica=d.replica_on
    )
    if supplied := os.environ.get("IKI_AWS_LIVE_DEPLOYMENT_KEY_ARNS"):
        configuration["deployment_key_arns"] = json.loads(Path(supplied).read_text())
    d.configuration = configuration
    init_production(aws, work, configuration)
    for exclusions in [("-exclude=module.cluster",), ()]:
        apply_reviewed(aws, work, configuration, *exclusions)
        early = build_status(aws, build)["buildStatus"]
        assert early in ("IN_PROGRESS", "SUCCEEDED"), f"build {build}: {early}"

    # 3. The cluster's controllers, each bound to its role by Pod Identity.
    write_kubeconfig(aws, s)
    helm_install(
        aws,
        LOAD_BALANCER_CONTROLLER,
        "kube-system",
        "--set",
        f"clusterName={s.name}",
        "--set",
        f"region={s.region}",
        "--set",
        f"vpcId={aws.output('vpc_id')}",
        "--set",
        "serviceAccount.name=aws-load-balancer-controller",
    )
    helm_install(
        aws,
        CLUSTER_AUTOSCALER,
        "kube-system",
        "--set",
        f"autoDiscovery.clusterName={s.name}",
        "--set",
        f"awsRegion={s.region}",
        "--set",
        "rbac.serviceAccount.name=cluster-autoscaler",
    )
    dns_values = work / "external-dns.yaml"
    dns_values.write_text(aws.output("external_dns_values"))
    helm_install(aws, EXTERNAL_DNS, "kube-system", "-f", str(dns_values))
    aws.helm("repo", "add", "external-secrets", iki_live.EXTERNAL_SECRETS[0])
    aws.helm(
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

    # 4. Secrets and the database's roles.
    aws.run("sh", "-c", aws.output("put_secrets"), timeout=300)
    aws.run("deploy/aws/scripts/create-database-roles.sh", s.name, timeout=1500)
    aws.kubectl("apply", "-f", "-", input=aws.output("external_secrets"))
    iki_live.wait_for_secrets(aws, SECRETS)

    # 5. Iki.
    digests = finish_build(d, build)
    registry = build_names(aws, s)["registry"]
    (production / "values-aws.yaml").write_text(aws.output("helm_values"))
    live: dict[str, Any] = {
        "environment": "aws-live",
        "image": {"repository": f"{registry}/{s.name}/iki-server", "digest": digests["iki-server"]},
        # Its plugins come from this checkout, not commits a lockfile pins.
        "plugins": {"allowLocal": True},
        "web": {
            "replicas": 2,
            "autoscaling": {"minReplicas": 2},
            "podDisruptionBudget": {"minAvailable": 1},
        },
        "tasks": {"replicas": 1},
        "egressProxy": {"replicas": 1},
    }
    (production / "values-live.yaml").write_text(yaml.safe_dump(live))
    chart = (
        "upgrade",
        "--install",
        "iki",
        str(REPO / "deploy/helm/iki"),
        "--namespace",
        "iki",
        "-f",
        str(REPO / "deploy/helm/values-production.yaml"),
        "-f",
        str(production / "values-aws.yaml"),
        "-f",
        str(production / "values-live.yaml"),
    )
    d.chart = chart
    aws.helm(*chart, "--wait", "--timeout", "20m")
    # Iki sets CORS and checks the lifecycle rule installed by OpenTofu.
    aws.server("setup_storage", "--managed-lifecycle")
    # The ALB, which the controller makes from Iki's Ingress, and its name in the VPC.
    until(
        "the internal ALB",
        lambda: aws.kubectl(
            "-n",
            "iki",
            "get",
            "ingress",
            "iki-web",
            "-o",
            "jsonpath={.status.loadBalancer.ingress[0].hostname}",
        ).strip(),
        900,
    )

    # Backend workers: a registration token a Compute admin makes, kept in Secrets Manager
    # and copied in by External Secrets; they trust the test's CA and the public ones.
    token = aws.server(
        "create_registration_token",
        "--tier",
        "backend",
        "--auto-approve",
        "--label",
        "AWS live test",
    ).strip()
    aws.run(
        "aws",
        "secretsmanager",
        "put-secret-value",
        "--secret-id",
        f"{s.name}/backend-worker-token",
        "--secret-string",
        "file:///dev/stdin",
        input=token,
    )
    aws.kubectl(
        "-n",
        "iki",
        "annotate",
        "externalsecret",
        "iki-backend-worker-token",
        f"force-sync={int(time.time())}",
        "--overwrite",
    )
    iki_live.wait_for_secrets(aws, ("iki-backend-worker-token",))
    import certifi  # the public CAs, for S3's presigned URLs

    bundle = work / "tls" / "workers-ca.crt"
    bundle.write_text(ca.read_text() + Path(certifi.where()).read_text())
    aws.kubectl(
        "-n", "iki", "create", "secret", "generic", "iki-test-ca", f"--from-file=ca.crt={bundle}"
    )
    live["backendWorkers"] = {
        "enabled": True,
        "image": {"repository": f"{registry}/{s.name}/iki-worker", "digest": digests["iki-worker"]},
        "registrationToken": {"existingSecret": "iki-backend-worker-token", "key": "token"},
        "caSecret": {"name": "iki-test-ca", "key": "ca.crt"},
        "replicas": 1,
    }
    (production / "values-live.yaml").write_text(yaml.safe_dump(live))
    iki_live.check_upgrade_recovery_gate(aws, chart)
    iki_live.check_backup_health(aws, "aws")


def write_variables(work: Path, configuration: dict[str, Any]) -> None:
    production = work / "deploy/aws/production"
    (production / "terraform.tfvars.json").write_text(json.dumps(configuration, indent=1))


def init_production(aws: Aws, work: Path, configuration: dict[str, Any]) -> None:
    """The production root initialized with its variables in place: its state's encryption
    takes the Region and the state's key from them, even to initialize. They're what
    teardown.sh reads too, so once it's initialized, it can always be torn down."""
    write_variables(work, configuration)
    aws.tofu(
        "production", "init", "-input=false", "-lockfile=readonly", "-backend-config=backend.hcl"
    )


def apply_reviewed(aws: Aws, work: Path, configuration: dict[str, Any], *args: str) -> None:
    """Applies configuration to the production root as an operator does: a saved plan, which
    check_plan.py reviews first."""
    production = work / "deploy/aws/production"
    write_variables(work, configuration)
    with tempfile.TemporaryDirectory(dir=work, prefix="plan-") as directory:
        plan = str(Path(directory) / "reviewed.tfplan")
        aws.tofu("production", "plan", "-input=false", *args, f"-out={plan}")
        aws.run(sys.executable, "../modules/key-reference/check_plan.py", plan, cwd=production)
        aws.tofu("production", "apply", "-input=false", plan)


def turn_the_replica_on(d: Deployment) -> None:
    """The regional recovery tier, turned on in the running deployment as
    docs/disaster-recovery.md says: database_replica applied, then Iki upgraded with the
    new helm_values, which name the replica to Backup Health."""
    s, aws = d.settings, d.aws
    d.configuration = {**d.configuration, **replica_variable(s)}
    apply_reviewed(aws, s.workdir, d.configuration)
    d.replica_on = True
    production = s.workdir / "deploy/aws/production"
    values = aws.output("helm_values")
    told = yaml.safe_load(values)["backupHealth"]
    assert told["replicaInstance"] == f"{s.name}-dr", told
    (production / "values-aws.yaml").write_text(values)
    # An upgrade, so the migration hook asks for a recovery point, as at stand-up.
    aws.helm(
        *d.chart,
        "--set-string",
        "migrate.recovery.overrideOperator=live-harness",
        "--set-string",
        "migrate.recovery.overrideReason=Turn the regional recovery tier on",
        "--wait",
        "--timeout",
        "20m",
    )


@pytest.fixture(scope="module")
def deployment(request: pytest.FixtureRequest) -> Iterator[Deployment]:
    s = Settings.from_env(new=True)
    d = Deployment(
        cloud="aws",
        name=s.name,
        workdir=s.workdir,
        tools=Aws(s),
        suite_version=SUITE_VERSION,
        cap_seconds=s.cap_hours * 3600,
        settings=s,
        variant=s.variant,
    )
    yield from iki_live.lifecycle(d, request)


@pytest.fixture(scope="module")
def iki(deployment: Deployment) -> Iki:
    """A web pod, through a port-forward, with no one signed in."""
    return iki_live.forward_to_web(deployment.aws, deployment.forwards, deployment.settings.host)


@pytest.fixture(scope="module")
def admin(deployment: Deployment, iki: Iki) -> Iki:
    """The same, signed in as an Org Admin in a team of their own (iki_live.sign_in_admin)."""
    signed_in, deployment.team = iki_live.sign_in_admin(deployment.aws, iki, "AWS live test")
    return signed_in


@pytest.fixture(scope="module")
def project(deployment: Deployment, admin: Iki) -> dict[str, Any]:
    return iki_live.make_project(admin, deployment.team)


# --- The checks ------------------------------------------------------------------------------


def test_web_pods_are_ready_with_their_database(iki: Iki) -> None:
    iki_live.check_ready(iki)


def test_the_database_is_reached_privately_and_over_verified_tls(deployment: Deployment) -> None:
    aws, s = deployment.aws, deployment.settings
    found = iki_live.database_connection(aws)
    # The network module's database subnets, in vpc_cidr's default 10.40.0.0/16.
    assert ipaddress.IPv4Address(found["address"]) in ipaddress.IPv4Network("10.40.0.0/16"), found
    db = aws.aws_json("rds", "describe-db-instances", "--db-instance-identifier", s.name)[
        "DBInstances"
    ][0]
    assert not db["PubliclyAccessible"] and db["StorageEncrypted"] and db["MultiAZ"], db
    assert db["DBSubnetGroup"]["VpcId"] == aws.output("vpc_id")


def test_the_master_signs_in_with_an_iam_token_alone(deployment: Deployment) -> None:
    """No password of RDS's master user is kept anywhere (ADR 0371): RDS manages none in
    Secrets Manager, and the master, a member of rds_iam, signs in with IAM tokens (which
    RDS puts first for rds_iam's members, whatever their password). create-database-roles.sh
    showed its one-time password refused once it granted rds_iam."""
    aws, s = deployment.aws, deployment.settings
    db = aws.aws_json("rds", "describe-db-instances", "--db-instance-identifier", s.name)[
        "DBInstances"
    ][0]
    assert "MasterUserSecret" not in db, db.get("MasterUserSecret")
    assert db["IAMDatabaseAuthenticationEnabled"] and db["MasterUsername"] == MASTER_USER, db
    answer = as_master(
        aws, s, "SELECT current_user, pg_has_role(current_user, 'rds_iam', 'member');"
    )
    assert answer == f"{MASTER_USER}|t", answer


def test_the_setup_link_opens_the_wizard(deployment: Deployment, iki: Iki) -> None:
    iki_live.check_setup_link(deployment.aws, iki, deployment.settings.host)


def test_an_org_admin_creates_a_project_and_an_entity(admin: Iki, project: dict[str, Any]) -> None:
    iki_live.check_project_and_entity(admin, project)


def s3_hosts(bucket: str, region: str) -> set[str]:
    """The names a URL for the bucket is signed for: its region's, and in us-east-1 S3's
    global one too, which the SDK signs for there."""
    hosts = {f"{bucket}.s3.{region}.amazonaws.com"}
    if region == "us-east-1":
        hosts.add(f"{bucket}.s3.amazonaws.com")
    return hosts


def test_a_file_goes_up_and_comes_down_through_urls_signed_with_short_lived_credentials(
    deployment: Deployment, admin: Iki, project: dict[str, Any]
) -> None:
    s, aws = deployment.settings, deployment.aws
    hosts = s3_hosts(f"{s.name}-files-{aws.account()}", s.region)

    def signed(url: str) -> None:
        parts = urlsplit(url)
        assert parts.hostname in hosts, url
        query = parse_qs(parts.query)
        assert query.get("X-Amz-Algorithm") == ["AWS4-HMAC-SHA256"], url
        # The web pod's role, through Pod Identity: a session's key (ASIA...) and its token,
        # never a user's long-lived one (AKIA...).
        assert query["X-Amz-Credential"][0].startswith("ASIA") and "X-Amz-Security-Token" in query

    iki_live.check_file_round_trip(admin, project, signed, signed)


def test_a_backend_worker_computes_a_proteins_properties(
    admin: Iki, project: dict[str, Any]
) -> None:
    iki_live.check_backend_run(admin, project)


def test_the_alb_is_internal_and_named_only_inside_the_vpc(deployment: Deployment) -> None:
    aws, s = deployment.aws, deployment.settings
    host = aws.kubectl(
        "-n",
        "iki",
        "get",
        "ingress",
        "iki-web",
        "-o",
        "jsonpath={.status.loadBalancer.ingress[0].hostname}",
    ).strip()
    balancers = aws.aws_json("elbv2", "describe-load-balancers")["LoadBalancers"]
    balancer = next(b for b in balancers if b["DNSName"] == host)
    assert balancer["Scheme"] == "internal", balancer
    listeners = aws.aws_json(
        "elbv2", "describe-listeners", "--load-balancer-arn", balancer["LoadBalancerArn"]
    )
    assert [(x["Protocol"], x["Port"]) for x in listeners["Listeners"]] == [("HTTPS", 443)], (
        listeners
    )
    assert all(
        x["SslPolicy"].startswith("ELBSecurityPolicy-TLS13-1-2-") for x in listeners["Listeners"]
    )
    zones = aws.aws_json("route53", "list-hosted-zones-by-name", "--dns-name", s.host)[
        "HostedZones"
    ]
    zone = next(z for z in zones if z["Name"] == f"{s.host}.")
    assert zone["Config"]["PrivateZone"], zone
    records = aws.aws_json("route53", "list-resource-record-sets", "--hosted-zone-id", zone["Id"])[
        "ResourceRecordSets"
    ]
    alias = [r for r in records if r["Name"] == f"{s.host}." and r["Type"] == "A"]
    assert alias and alias[0]["AliasTarget"]["DNSName"].rstrip(".").endswith(host.strip()), records


def test_setup_storage_finds_the_bucket_as_iki_needs_it(deployment: Deployment) -> None:
    iki_live.check_setup_storage(deployment.aws)


def test_the_app_role_cannot_delete_durable_file_versions(deployment: Deployment) -> None:
    iki_live.check_durable_file_version_is_protected(deployment.aws)


def test_the_dr_backup_covers_the_database_recovery_window(deployment: Deployment) -> None:
    aws, settings = deployment.aws, deployment.settings
    (database,) = aws.aws_json(
        "rds", "describe-db-instances", "--db-instance-identifier", settings.name
    )["DBInstances"]
    (replica,) = (
        copy["DBInstanceAutomatedBackupsArn"]
        for copy in database["DBInstanceAutomatedBackupsReplications"]
        if copy["DBInstanceAutomatedBackupsArn"].split(":")[3] == settings.dr_region
    )
    (backup,) = aws.aws_json(
        "rds",
        "describe-db-instance-automated-backups",
        "--db-instance-automated-backups-arn",
        replica,
        region=settings.dr_region,
    )["DBInstanceAutomatedBackups"]
    iki_live.check_aws_dr_recovery_window(database, backup)


def test_supplied_keys_are_used_by_the_running_deployment(deployment: Deployment) -> None:
    aws, settings = deployment.aws, deployment.settings
    expected = aws.output_json("external_deployment_keys")
    if not expected:
        pytest.skip("Set IKI_AWS_LIVE_DEPLOYMENT_KEY_ARNS for the external key checks.")

    (database,) = aws.aws_json(
        "rds", "describe-db-instances", "--db-instance-identifier", settings.name
    )["DBInstances"]
    observed = {
        "database": database.get("KmsKeyId"),
        "database_performance_insights": database.get("PerformanceInsightsKMSKeyId"),
    }
    if "database_backup_replica" in expected:
        (replica,) = (
            copy["DBInstanceAutomatedBackupsArn"]
            for copy in database["DBInstanceAutomatedBackupsReplications"]
            if copy["DBInstanceAutomatedBackupsArn"].split(":")[3] == settings.dr_region
        )
        (backup,) = aws.aws_json(
            "rds",
            "describe-db-instance-automated-backups",
            "--db-instance-automated-backups-arn",
            replica,
            region=settings.dr_region,
        )["DBInstanceAutomatedBackups"]
        observed["database_backup_replica"] = backup.get("KmsKeyId")

    for role, bucket, region in (
        ("files", aws.output("files_bucket"), settings.region),
        ("files_replica", f"{settings.name}-files-dr-{aws.account()}", settings.dr_region),
    ):
        if role in expected:
            (rule,) = aws.aws_json(
                "s3api", "get-bucket-encryption", "--bucket", bucket, region=region
            )["ServerSideEncryptionConfiguration"]["Rules"]
            observed[role] = rule["ApplyServerSideEncryptionByDefault"].get("KMSMasterKeyID")

    (cluster,) = aws.aws_json("eks", "describe-cluster", "--name", settings.name)["cluster"][
        "encryptionConfig"
    ]
    observed["eks_secrets"] = cluster["provider"]["keyArn"]
    for role, group in (
        ("eks_logs", f"/aws/eks/{settings.name}/cluster"),
        ("flow_logs", f"/aws/vpc/{settings.name}/flow-logs"),
        ("database_logs", f"/aws/rds/instance/{settings.name}/postgresql"),
    ):
        if role in expected:
            logs = aws.aws_json("logs", "describe-log-groups", "--log-group-name-prefix", group)
            (log,) = [entry for entry in logs["logGroups"] if entry["logGroupName"] == group]
            observed[role] = log.get("kmsKeyId")

    if "eks_nodes" in expected:
        groups = aws.aws_json("eks", "list-nodegroups", "--cluster-name", settings.name)
        for node_group in groups["nodegroups"]:
            template = aws.aws_json(
                "eks",
                "describe-nodegroup",
                "--cluster-name",
                settings.name,
                "--nodegroup-name",
                node_group,
            )["nodegroup"]["launchTemplate"]
            (version,) = aws.aws_json(
                "ec2",
                "describe-launch-template-versions",
                "--launch-template-id",
                template["id"],
                "--versions",
                template["version"],
            )["LaunchTemplateVersions"]
            disks = version["LaunchTemplateData"]["BlockDeviceMappings"]
            assert disks and all(disk["Ebs"]["KmsKeyId"] == expected["eks_nodes"] for disk in disks)
        assert groups["nodegroups"]
        observed["eks_nodes"] = expected["eks_nodes"]

    iki_live.check_aws_external_keys(expected, observed)


def test_the_collectors_file_replication_lag_is_measured(deployment: Deployment) -> None:
    iki_live.check_backup_health(
        deployment.aws, "aws", require_lag=True, read_replica=deployment.replica_on
    )


def test_the_read_replica_is_there_only_when_asked_and_encrypted_in_the_dr_region(
    deployment: Deployment,
) -> None:
    check_the_tier(deployment)


def test_the_regional_recovery_tier_turns_on_in_the_running_deployment(
    deployment: Deployment,
) -> None:
    """then-on: the deployment, checked without the tier above, gets it as an operator would
    turn it on, and the same checks then find the replica, and Backup Health measuring it
    against 5 minutes and the replicated backups against 30. With the tier on from the start
    or never, there's nothing to turn on: the checks above were of that state."""
    if deployment.settings.replica_mode != "then-on":
        return
    assert not deployment.replica_on, "then-on starts without the tier"
    turn_the_replica_on(deployment)
    check_the_tier(deployment)
    check_the_replica_has_the_masters_grant(deployment)
    iki_live.check_backup_health(deployment.aws, "aws", require_lag=True, read_replica=True)


def check_the_replica_has_the_masters_grant(deployment: Deployment) -> None:
    """The master signs in with an IAM token alone (ADR 0371), and the replica will let it
    once promoted: nothing reaches the replica to sign in before then (ADR 0368), but it
    replays the database's WAL, catalogs and all, so once its replay passes the point the
    master was found a member of rds_iam, it has the grant too, and the promoted replica
    and a database restored from it sign in the same way."""
    aws, s = deployment.aws, deployment.settings
    member, lsn = as_master(
        aws, s, "SELECT pg_has_role(current_user, 'rds_iam', 'member'), pg_current_wal_lsn();"
    ).split("|")
    assert member == "t", "the master isn't a member of rds_iam: it would sign in with a password"
    assert re.fullmatch(r"[0-9A-F]+/[0-9A-F]+", lsn), lsn
    passed = f"SELECT count(*) FROM pg_stat_replication WHERE replay_lsn >= '{lsn}'::pg_lsn;"  # noqa: S608 - an LSN, checked
    until(
        f"the read replica replaying past {lsn}, where the master has rds_iam",
        lambda: as_master(aws, s, passed) != "0",
        READ_REPLICA_GRANT_WAIT_SECONDS,
        every=20,
    )


def as_master(aws: Aws, s: Settings, sql: str) -> str:
    """psql's unaligned answer to sql, run in a pod as RDS's master user signing in with an
    IAM token, the only way it can (ADR 0371). The token goes to the pod in a Secret,
    deleted after, never on a command line."""
    host = aws.output("database_address")
    token = aws.run(
        "aws",
        "rds",
        "generate-db-auth-token",
        "--hostname",
        host,
        "--port",
        "5432",
        "--username",
        MASTER_USER,
        "--region",
        s.region,
    ).stdout.strip()
    pod, image = "iki-live-as-master", "public.ecr.aws/docker/library/postgres:17"
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": pod, "namespace": "iki"},
        "type": "Opaque",
        "stringData": {"PGPASSWORD": token},
    }
    spec = {
        "spec": {
            "automountServiceAccountToken": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 70,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "volumes": [{"name": "ca", "secret": {"secretName": "iki-database-ca"}}],
            "containers": [
                {
                    "name": pod,
                    "image": image,
                    "command": ["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", sql],
                    "envFrom": [{"secretRef": {"name": pod}}],
                    "env": [
                        {"name": "PGHOST", "value": host},
                        {"name": "PGUSER", "value": MASTER_USER},
                        {"name": "PGDATABASE", "value": "iki"},
                        {"name": "PGSSLMODE", "value": "verify-full"},
                        {"name": "PGSSLROOTCERT", "value": "/ca/ca.crt"},
                    ],
                    "volumeMounts": [{"name": "ca", "mountPath": "/ca", "readOnly": True}],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                }
            ],
        }
    }
    try:
        aws.kubectl("apply", "-f", "-", input=json.dumps(secret))
        aws.kubectl(
            "-n",
            "iki",
            "run",
            pod,
            "--restart=Never",
            "--quiet",
            f"--image={image}",
            f"--overrides={json.dumps(spec)}",
        )

        def finished() -> str:
            phase = aws.kubectl("-n", "iki", "get", "pod", pod, "-o", "jsonpath={.status.phase}")
            return phase if phase in ("Succeeded", "Failed") else ""

        phase = until(f"psql as the master ({sql})", finished, 180, every=3)
        answer = aws.kubectl("-n", "iki", "logs", pod).strip()
        assert phase == "Succeeded", f"psql as the master failed: {answer}"
        return answer
    finally:
        aws.run("kubectl", "-n", "iki", "delete", "pod", pod, "--ignore-not-found", check=False)
        aws.run("kubectl", "-n", "iki", "delete", "secret", pod, "--ignore-not-found", check=False)


def check_the_tier(deployment: Deployment) -> None:
    """With the regional recovery tier on (ADR 0368), the database has a read replica in the
    DR region: replicating from it, encrypted with the DR region's key (the one its
    replicated backups use), reached by no one, refusing deletion, monitored and logged as
    the database is, and within 5 minutes by CloudWatch's ReplicaLag, beside the replicated
    backups it falls back to. Off, there is none."""
    aws, s = deployment.aws, deployment.settings
    found = aws.run(
        "aws",
        "rds",
        "describe-db-instances",
        "--db-instance-identifier",
        f"{s.name}-dr",
        "--region",
        s.dr_region,
        "--output",
        "json",
        check=False,
    )
    if not deployment.replica_on:
        assert found.returncode != 0 and "DBInstanceNotFound" in found.stderr, found.stdout
        assert replica_output(aws) is None
        return
    assert found.returncode == 0, found.stderr
    (replica,) = json.loads(found.stdout)["DBInstances"]
    (database,) = aws.aws_json("rds", "describe-db-instances", "--db-instance-identifier", s.name)[
        "DBInstances"
    ]
    (copied,) = (
        c["DBInstanceAutomatedBackupsArn"]
        for c in database["DBInstanceAutomatedBackupsReplications"]
        if c["DBInstanceAutomatedBackupsArn"].split(":")[3] == s.dr_region
    )
    (backups,) = aws.aws_json(
        "rds",
        "describe-db-instance-automated-backups",
        "--db-instance-automated-backups-arn",
        copied,
        region=s.dr_region,
    )["DBInstanceAutomatedBackups"]
    iki_live.check_aws_read_replica(
        replica, database, backups, lambda: replica_lag(aws, s, f"{s.name}-dr")
    )
    named = replica_output(aws)
    assert named and named["arn"] == replica["DBInstanceArn"], named


def replica_output(aws: Aws) -> dict[str, Any] | None:
    """The production root's database_replica output, or None while the tier is off:
    OpenTofu keeps no output whose value is null, so `output database_replica` would say
    there's no such output, and the outputs together just don't have it."""
    outputs = json.loads(aws.run("tofu", "-chdir=deploy/aws/production", "output", "-json").stdout)
    found: dict[str, Any] | None = (outputs.get("database_replica") or {}).get("value")
    return found


def replica_lag(aws: Aws, s: Settings, identifier: str) -> float | None:
    """CloudWatch's newest ReplicaLag of the replica, in seconds: None if there's none yet,
    or RDS couldn't tell (-1)."""
    now = datetime.datetime.now(datetime.UTC)
    points = aws.aws_json(
        "cloudwatch",
        "get-metric-statistics",
        "--namespace",
        "AWS/RDS",
        "--metric-name",
        "ReplicaLag",
        "--dimensions",
        f"Name=DBInstanceIdentifier,Value={identifier}",
        "--start-time",
        (now - datetime.timedelta(minutes=15)).isoformat(),
        "--end-time",
        now.isoformat(),
        "--period",
        "60",
        "--statistics",
        "Maximum",
        region=s.dr_region,
    )["Datapoints"]
    if not points:
        return None
    newest = max(points, key=lambda p: p["Timestamp"])["Maximum"]
    return None if newest < 0 else float(newest)


def test_network_policies_hold_for_a_web_pod_made_after_stand_up(deployment: Deployment) -> None:
    """A fresh web pod reaches what its policies allow and nothing they don't, and no pod
    was refused a network over its policies (ADR 0372)."""
    iki_live.check_network_policies_hold(deployment.aws)


def test_recovery_pauses_and_resumes_the_real_task_queue(deployment: Deployment) -> None:
    iki_live.check_recovery_mode(deployment.aws)


def test_unfenced_database_cannot_be_offered_for_cutover(deployment: Deployment) -> None:
    iki_live.check_database_cutover_gate(deployment.aws)


def test_tearing_down_leaves_only_what_aws_keeps(deployment: Deployment) -> None:
    """Last: everything goes, and nothing else in the account changed; the read replica's
    log groups in the DR region too, if it had one."""
    problems = deployment.tear_down()
    deployment.torn_down_checked = True
    assert not problems, "\n".join(problems)
    s = deployment.settings
    left = replica_log_groups(deployment.aws, s)
    assert not left, f"the read replica's log groups in {s.dr_region}: {left}"


def replica_log_groups(aws: Aws, s: Settings) -> list[str]:
    """The read replica's log groups in the DR region: its Postgres logs and flow logs."""
    found = []
    for prefix in (f"/aws/rds/instance/{s.name}-dr/", f"/aws/vpc/{s.name}-dr/"):
        groups = aws.aws_json(
            "logs", "describe-log-groups", "--log-group-name-prefix", prefix, region=s.dr_region
        )["logGroups"]
        found += [g["logGroupName"] for g in groups]
    return found
