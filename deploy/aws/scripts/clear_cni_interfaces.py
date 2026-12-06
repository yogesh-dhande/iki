"""Deletes the network interfaces a deployment's VPC CNI left detached, for teardown.sh.

The VPC CNI gives each node interfaces of its own, and doesn't always delete them when the
node goes: one left detached keeps its subnet from being deleted, and a destroy waits on
it until it times out. teardown.sh runs this once the node groups are gone and before the
subnets go, and again before it retries a destroy.

    python3 deploy/aws/scripts/clear_cni_interfaces.py <deployment>

In AWS_REGION, as whoever runs teardown.sh. It deletes an interface only if it's detached
(available), the VPC CNI's (eks:eni:owner amazon-vpc-cni) and tagged with this cluster's
name (cluster.k8s.amazonaws.com/name): AWS filters by all three, and each is checked again
here before anything is deleted. Each deletion is logged; one that fails is reported, and
the destroy's retry tries again.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from typing import Any

OWNER_TAG, OWNER = "eks:eni:owner", "amazon-vpc-cni"
CLUSTER_TAG = "cluster.k8s.amazonaws.com/name"


def filters(cluster: str) -> list[str]:
    """What AWS is asked to filter by: the same three conditions ``leaked`` checks."""
    return [
        "Name=status,Values=available",
        f"Name=tag:{OWNER_TAG},Values={OWNER}",
        f"Name=tag:{CLUSTER_TAG},Values={cluster}",
    ]


def leaked(interfaces: list[dict[str, Any]], cluster: str) -> list[dict[str, Any]]:
    """The interfaces that are detached, the VPC CNI's and tagged for this cluster."""
    found = []
    for interface in interfaces:
        tags = {t.get("Key"): t.get("Value") for t in interface.get("TagSet") or []}
        if (
            interface.get("Status") == "available"
            and not interface.get("Attachment")
            and tags.get(OWNER_TAG) == OWNER
            and tags.get(CLUSTER_TAG) == cluster
        ):
            found.append(interface)
    return found


def aws(*args: str) -> str:
    return subprocess.run(  # noqa: S603 - a fixed program and separate arguments
        ["aws", *args],  # noqa: S607 - aws from PATH, as teardown.sh runs it
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("deployment", help="The deployment, which names its cluster.")
    cluster = parser.parse_args().deployment
    listed = json.loads(
        aws(
            "ec2",
            "describe-network-interfaces",
            "--filters",
            *filters(cluster),
            "--output",
            "json",
        )
    )["NetworkInterfaces"]
    failed = 0
    for interface in leaked(listed, cluster):
        eni = interface["NetworkInterfaceId"]
        print(  # noqa: T201 - operator CLI
            f"Deleting {eni} in {interface.get('SubnetId')}: detached, the VPC CNI's, "
            f"tagged for cluster {cluster} ({interface.get('Description', '')})."
        )
        try:
            aws("ec2", "delete-network-interface", "--network-interface-id", eni)
        except subprocess.CalledProcessError as error:
            failed += 1
            message = f"Couldn't delete {eni}: {error.stderr.strip()}"
            print(message, file=sys.stderr)  # noqa: T201 - operator CLI
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
