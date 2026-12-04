"""Check the versions shown to operators against AWS's standard support calendar."""

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, date, datetime
from pathlib import Path

from test_aws_live import EKS_VERSION

AWS = Path(__file__).resolve().parents[1]
CALENDAR = AWS / "modules/cluster/eks-standard-support.json"
VERSION_ASSIGNMENT = re.compile(r'(?m)^[ \t]*kubernetes_version\s*=\s*"(\d+\.\d+)"')
VERSION_DECLARATION = re.compile(r'(?ms)^variable\s+"kubernetes_version"\s*\{(.*?)^\}')
EXAMPLE_FIELD = re.compile(r"(?m)^[ \t]*(?:default|description|error_message)\s*=([^\n]*)")
MINOR = re.compile(r"(?<![\w.])\d+\.\d+(?![\w.])")


def mentioned_versions(root: Path) -> Iterator[tuple[Path, str]]:
    for pattern in ("*.tf", "*.tfvars.example", "*.tftest.hcl"):
        for path in sorted(root.rglob(pattern)):
            if ".terraform" in path.parts:
                continue
            source = path.read_text()
            for version in VERSION_ASSIGNMENT.findall(source):
                yield path.relative_to(root), version
            for block in VERSION_DECLARATION.findall(source):
                for value in EXAMPLE_FIELD.findall(block):
                    for version in MINOR.findall(value):
                        yield path.relative_to(root), version


def unsupported(
    examples: Iterable[tuple[Path, str]], ends: Mapping[str, date], *, today: date
) -> list[str]:
    failures: list[str] = []
    for path, version in examples:
        end = ends.get(version)
        if end is None:
            failures.append(f"{path} uses EKS {version}, missing from {CALENDAR.name}")
        elif today >= end:
            failures.append(f"{path} uses EKS {version}, whose standard support ended {end}")
    return failures


def test_examples_and_defaults_use_eks_versions_in_standard_support() -> None:
    calendar = json.loads(CALENDAR.read_text())
    ends = {
        version: date.fromisoformat(end)
        for version, end in calendar["end_of_standard_support"].items()
    }
    examples = list(mentioned_versions(AWS))
    assert (Path("production/terraform.tfvars.example"), EKS_VERSION) in examples
    examples.append((Path("tests/test_aws_live.py"), EKS_VERSION))
    failures = unsupported(examples, ends, today=datetime.now(UTC).date())
    assert not failures, "\n".join(
        [*failures, f"Review the AWS release calendar: {calendar['source']}"]
    )


def test_expired_default_and_unknown_example_are_detected(tmp_path: Path) -> None:
    (tmp_path / "variables.tf").write_text(
        'variable "kubernetes_version" {\n  default = "1.34"\n}\n'
    )
    (tmp_path / "terraform.tfvars.example").write_text('kubernetes_version = "1.99"\n')
    end = date(2026, 12, 2)
    ends = {"1.34": end}
    assert unsupported(mentioned_versions(tmp_path), ends, today=date(2026, 12, 1)) == [
        "terraform.tfvars.example uses EKS 1.99, missing from eks-standard-support.json"
    ]
    assert unsupported(mentioned_versions(tmp_path), ends, today=end) == [
        "variables.tf uses EKS 1.34, whose standard support ended 2026-12-02",
        "terraform.tfvars.example uses EKS 1.99, missing from eks-standard-support.json",
    ]
