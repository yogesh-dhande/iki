"""The deleted-source probe of a live recovery run (row 62ah; gcp_recovery_probe), for the
run IKI_GCP_NAME once its teardown has deleted the source: `make check-gcp-recovery-probe`.

As the recovery administrators only, a point-in-time restore from the vault's data source
for the deleted instance, into the recovery project. Allowed or refused, both projects'
audit logs say which permissions Cloud SQL checked; whatever was made is deleted. The
result goes beside the run's evidence (probe.json). It bills only the probe's instance,
for as long as the restore and its deletion take."""

import datetime
import json
import time
from collections.abc import Iterator
from functools import partial
from typing import Any

import gcp_recovery_locks as locks
import gcp_recovery_probe as probe
import gcp_release_exercise as release
import pytest
import requests
import test_gcp_live as live
from gcp_recovery import RecoverySettings
from iki_live import until

pytestmark = pytest.mark.gcp_live

LOGGING = "https://logging.googleapis.com/v2/entries:list"


class Probe:
    def __init__(self, rs: RecoverySettings) -> None:
        self.rs = rs
        self.admin = live.Gcp(rs.copies)
        self.source = live.Gcp(rs.source)
        self.instance = rs.source.name + probe.SUFFIX
        self.results: dict[str, Any] = {"run": rs.source.name, "instance": self.instance}

    def get(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        answer = requests.get(
            url,
            params=params,
            headers={"Authorization": f"Bearer {self.admin.access_token()}"},
            timeout=60,
        )
        assert answer.status_code == 200, f"{url}: HTTP {answer.status_code} {answer.text[:300]}"
        found: dict[str, Any] = answer.json()
        return found

    def pages(self, url: str, field: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        params: dict[str, str] = {}
        while True:
            page = self.get(url, params)
            found += page.get(field, [])
            if not (token := page.get("nextPageToken")):
                return found
            params = {"pageToken": token}

    def state(self) -> str:
        done = self.admin.run(
            "gcloud", "sql", "instances", "describe", self.instance,
            "--project", self.rs.project, "--format=value(state)", check=False,
        )  # fmt: skip
        return done.stdout.strip() if done.returncode == 0 else ""

    def delete(self) -> None:
        """The probe's instance, gone: no deletion protection, then deleted once Cloud SQL
        runs no other operation on it."""
        if not self.state():
            return
        for change in (
            ("patch", self.instance, "--no-deletion-protection", "--quiet"),
            ("delete", self.instance, "--async", "--quiet"),
        ):
            until(f"{self.instance}: {change[0]}", partial(self.idle_then, change), 1800, every=30)
        until(f"{self.instance} to be deleted", lambda: not self.state() or None, 1800, every=30)

    def idle_then(self, change: tuple[str, ...]) -> bool:
        if not self.state():
            return True
        done = self.admin.run(
            "gcloud", "sql", "instances", *change, "--project", self.rs.project, check=False
        )
        if done.returncode == 0:
            return True
        assert release.busy(done.stderr), f"{change[0]} {self.instance}: {done.stderr[-600:]}"
        return False

    def audit(self, gcp: live.Gcp, project: str, start: datetime.datetime) -> list[Any]:
        answer = requests.post(
            LOGGING,
            json={
                "resourceNames": [f"projects/{project}"],
                "filter": probe.audit_filter(start, self.rs.source.name),
                "orderBy": "timestamp asc",
                "pageSize": 200,
            },
            headers={"Authorization": f"Bearer {gcp.access_token()}"},
            timeout=60,
        )
        assert answer.status_code == 200, f"audit log: HTTP {answer.status_code}"
        return probe.checks(answer.json().get("entries", []))


@pytest.fixture(scope="module")
def run() -> Iterator[Probe]:
    locks.env_name()
    p = Probe(RecoverySettings.from_env(new=False))
    p.admin.token.start()
    p.source.token.start()
    p.results["started"] = datetime.datetime.now(datetime.UTC).isoformat()
    try:
        yield p
    finally:
        try:
            p.delete()
            p.results["deleted"] = not p.state()
        finally:
            p.results["finished"] = datetime.datetime.now(datetime.UTC).isoformat()
            path = p.rs.source.workdir / "probe.json"
            path.write_text(json.dumps(p.results, indent=1, default=str))
            print(f"\nThe deleted-source probe of {p.rs.source.name}: {path}")  # noqa: T201
            p.admin.stop()
            p.source.stop()


def test_a_point_in_time_restore_of_the_deleted_source_as_the_recovery_administrators(
    run: Probe,
) -> None:
    rs = run.rs
    described = run.source.run(
        "gcloud", "sql", "instances", "list", "--project", rs.source.project,
        f"--filter=name~^{rs.source.name}", "--format=value(name)",
    ).stdout.split()  # fmt: skip
    assert not described, f"the source's instances are still there: {described}"
    vault = locks.configuration(rs)["vault"]
    sources = run.pages(f"{locks.BACKUPDR}{vault}/dataSources", "dataSources")
    data_source, consistency = probe.newest_backup(
        (s, run.pages(f"{locks.BACKUPDR}{s['name']}/backups", "backups")) for s in sources
    )
    at = probe.point(consistency)
    run.results |= {"data_source": data_source, "point": at, "backup_at": consistency}
    start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
    asked = run.admin.run(
        "gcloud", *probe.restore_args(data_source, run.instance, at, rs.source.region),
        "--async", "--project", rs.project, check=False, timeout=600,
    )  # fmt: skip
    run.results["asked"] = {"returncode": asked.returncode, "stderr": asked.stderr[-1500:]}
    if asked.returncode == 0:
        state = until(
            f"{run.instance} to be restored",
            lambda: s if (s := run.state()) not in ("", "PENDING_CREATE", "MAINTENANCE") else None,
            3600,
            every=60,
        )
        run.results["state"] = state
    time.sleep(120)  # Audit entries reach the log within a minute or two.
    run.results["checks"] = {
        "source": run.audit(run.source, rs.source.project, start),
        "recovery": run.audit(run.admin, rs.project, start),
    }
    assert asked.returncode == 0, f"refused: {asked.stderr[-600:]}"
    assert run.results["state"] == "RUNNABLE", run.results["state"]
