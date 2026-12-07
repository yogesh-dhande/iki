"""teardown.sh's cleanup of the VPC CNI's detached interfaces, without AWS or credentials."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/clear_cni_interfaces.py"
TEARDOWN = Path(__file__).resolve().parents[1] / "scripts/teardown.sh"
CLUSTER = "iki-test-x"


def interface(
    eni: str,
    *,
    status: str = "available",
    attached: bool = False,
    tags: dict[str, str] | None = None,
) -> Any:
    """An interface as EC2 lists it: the VPC CNI's, for CLUSTER, unless ``tags`` say
    otherwise (an empty value leaves the tag off)."""
    tags = {
        "eks:eni:owner": "amazon-vpc-cni",
        "cluster.k8s.amazonaws.com/name": CLUSTER,
        **(tags or {}),
    }
    found: dict[str, Any] = {
        "NetworkInterfaceId": eni,
        "SubnetId": "subnet-1",
        "Status": status,
        "Description": f"aws-K8S-{eni}",
        "TagSet": [{"Key": k, "Value": v} for k, v in tags.items() if v],
    }
    if attached:
        found["Attachment"] = {"InstanceId": "i-1", "Status": "attached"}
    return found


#: Every way an interface can fall short of all three conditions, and the one that doesn't.
LISTED = [
    interface("eni-leaked"),
    interface("eni-in-use", status="in-use", attached=True),
    interface("eni-attaching", attached=True),
    interface("eni-other-cluster", tags={"cluster.k8s.amazonaws.com/name": "iki-test-y"}),
    interface("eni-untagged", tags={"cluster.k8s.amazonaws.com/name": ""}),
    interface("eni-not-cni", tags={"eks:eni:owner": "eks"}),
    interface("eni-no-owner", tags={"eks:eni:owner": ""}),
]


def run(tmp_path: Path, listed: list[Any], *, refuse: str = "") -> subprocess.CompletedProcess[str]:
    """The script, with an aws on PATH that lists ``listed`` whatever the filters (so the
    script's own check is what's tested) and records every call."""
    calls = tmp_path / "calls.jsonl"
    fake = tmp_path / "aws"
    fake.write_text(
        f"""#!{sys.executable}
import json, sys
open({str(calls)!r}, "a").write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[2] == "describe-network-interfaces":
    print(json.dumps({{"NetworkInterfaces": {listed!r}}}))
elif {refuse!r} and {refuse!r} in sys.argv:
    print("An error occurred (InvalidNetworkInterfaceID.InUse)", file=sys.stderr)
    sys.exit(254)
"""
    )
    fake.chmod(0o700)
    return subprocess.run(  # noqa: S603 - the script under test
        [sys.executable, str(SCRIPT), CLUSTER],
        capture_output=True,
        text=True,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        check=False,
    )


def calls(tmp_path: Path) -> list[list[str]]:
    lines = (tmp_path / "calls.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


def test_only_a_detached_cni_interface_of_this_cluster_is_deleted(tmp_path: Path) -> None:
    done = run(tmp_path, LISTED)
    assert done.returncode == 0, done.stderr
    describe, *deletes = calls(tmp_path)
    assert deletes == [["ec2", "delete-network-interface", "--network-interface-id", "eni-leaked"]]
    # AWS is asked to filter by the same three conditions.
    assert describe[:3] == ["ec2", "describe-network-interfaces", "--filters"]
    assert set(describe[3:6]) == {
        "Name=status,Values=available",
        "Name=tag:eks:eni:owner,Values=amazon-vpc-cni",
        f"Name=tag:cluster.k8s.amazonaws.com/name,Values={CLUSTER}",
    }
    # Each deletion is logged.
    assert "Deleting eni-leaked in subnet-1" in done.stdout and CLUSTER in done.stdout
    assert done.stdout.count("Deleting") == 1


def test_nothing_left_means_nothing_deleted(tmp_path: Path) -> None:
    done = run(tmp_path, LISTED[1:])
    assert done.returncode == 0 and done.stdout == ""
    assert len(calls(tmp_path)) == 1


def test_one_that_wont_delete_is_reported_and_the_rest_still_go(tmp_path: Path) -> None:
    done = run(tmp_path, [interface("eni-a"), interface("eni-b")], refuse="eni-a")
    assert done.returncode == 1
    assert "Couldn't delete eni-a" in done.stderr and "InUse" in done.stderr
    assert [c[-1] for c in calls(tmp_path)[1:]] == ["eni-a", "eni-b"]


@pytest.mark.parametrize(
    "line",
    [
        # The node groups go on their own first, then the interfaces, then the rest...
        "apply_production_plan --destroy -destroy -target=module.cluster.aws_eks_node_group.this",
        # ...and teardown carries on to the destroy, whose retry clears them again.
        'python3 deploy/aws/scripts/clear_cni_interfaces.py "$deployment" || true',
    ],
)
def test_teardown_clears_them_after_the_nodes_and_before_the_subnets(line: str) -> None:
    script = TEARDOWN.read_text()
    assert line in script
    nodes = script.index("-target=module.cluster.aws_eks_node_group.this")
    destroy = script.index("if ! apply_production_plan --destroy -destroy; then")
    assert nodes < script.index("\n  clear_cni_interfaces\n", nodes) < destroy
    retry = script[destroy : script.index("\nfi\n", destroy)]
    assert "clear_cni_interfaces" in retry
