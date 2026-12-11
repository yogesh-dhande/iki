"""Read RDS database logs with the service's cursor and no CLI pagination."""

import json
from collections.abc import Iterator

from standby_seed import Tools


def log_portions(tools: Tools, *, region: str, database: str, filename: str) -> Iterator[str]:
    request = {
        "DBInstanceIdentifier": database,
        "LogFileName": filename,
        "Marker": "0",
        "NumberOfLines": 2000,
    }
    while True:
        response = tools.run(
            "aws",
            "rds",
            "download-db-log-file-portion",
            "--region",
            region,
            "--output",
            "json",
            "--no-paginate",
            "--cli-input-json",
            json.dumps(request),
            timeout=60,
        )
        page = json.loads(response.stdout)
        yield str(page["LogFileData"])
        if not page["AdditionalDataPending"]:
            return
        marker = page.get("Marker")
        if not isinstance(marker, str) or not marker or marker == request["Marker"]:
            raise ValueError("The RDS database log cursor did not advance.")
        request["Marker"] = marker
