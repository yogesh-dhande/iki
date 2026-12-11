"""The log inspector uses the RDS API marker instead of an AWS CLI starting token."""

import json
from subprocess import CompletedProcess

import pytest
from rds_audit import log_portions


class FakeLog:
    def __init__(self, pages: list[dict[str, str | bool]]) -> None:
        self.pages = pages
        self.markers: list[str] = []

    def run(self, *args: str, timeout: float) -> CompletedProcess[str]:
        assert args[:3] == ("aws", "rds", "download-db-log-file-portion")
        assert timeout > 0
        assert "--no-paginate" in args
        assert "--starting-token" not in args
        body = json.loads(args[args.index("--cli-input-json") + 1])
        assert body["DBInstanceIdentifier"] == "ikic-test"
        assert body["LogFileName"] == "error/postgresql.log"
        self.markers.append(body["Marker"])
        return CompletedProcess(args, 0, json.dumps(self.pages.pop(0)), "")


def test_rds_log_inspector_reads_every_page() -> None:
    tools = FakeLog(
        [
            {"LogFileData": "first\n", "AdditionalDataPending": True, "Marker": "0:4096"},
            {"LogFileData": "second\n", "AdditionalDataPending": False, "Marker": "0:8192"},
        ]
    )
    assert list(
        log_portions(
            tools, region="us-east-1", database="ikic-test", filename="error/postgresql.log"
        )
    ) == [
        "first\n",
        "second\n",
    ]
    assert tools.markers == ["0", "0:4096"]


def test_rds_log_inspector_refuses_a_stuck_cursor() -> None:
    tools = FakeLog([{"LogFileData": "", "AdditionalDataPending": True, "Marker": "0"}])
    with pytest.raises(ValueError, match="cursor did not advance"):
        list(
            log_portions(
                tools, region="us-east-1", database="ikic-test", filename="error/postgresql.log"
            )
        )
