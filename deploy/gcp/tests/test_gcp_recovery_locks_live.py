"""The day-2 check of a live recovery run's locks (row 62ah), for the run IKI_GCP_NAME:
`make check-gcp-recovery-locks`, once the vault's lock is in effect (gcp_recovery_locks).

Nothing is made, and nothing bills. The source's identity (IKI_GCP_TOKEN_COMMAND) and the
recovery administrators (IKI_GCP_RECOVERY_TOKEN_COMMAND) each try to delete or shorten the
vault, its backups and the locked bucket's retention; every attempt must be refused, and
what the locks keep must read the same after. The result goes beside the run's evidence
(locks.json) and ticks its follow-up in the ledger."""

import datetime
import time
from collections.abc import Iterator, Mapping
from typing import Any

import gcp_recovery_locks as locks
import iki_live
import pytest
import requests
import test_gcp_live as live
from gcp_recovery import RecoverySettings

pytestmark = pytest.mark.gcp_live


class Asker:
    """REST as one identity, with its token minted by its token command."""

    def __init__(self, settings: live.Settings) -> None:
        self.gcp = live.Gcp(settings)

    def __enter__(self) -> "Asker":
        self.gcp.token.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.gcp.stop()

    def request(
        self, method: str, url: str, params: Mapping[str, str] | None = None, body: Any = None
    ) -> requests.Response:
        for wait in (0, 5, 20, 60):
            time.sleep(wait)
            answer = requests.request(
                method,
                url,
                params=params,
                json=body,
                headers={"Authorization": f"Bearer {self.gcp.access_token()}"},
                timeout=60,
            )
            if answer.status_code != 429 and answer.status_code < 500:
                return answer
        return answer

    def get(self, url: str, params: Mapping[str, str]) -> dict[str, Any]:
        answer = self.request("GET", url, params)
        assert answer.status_code == 200, f"{url}: HTTP {answer.status_code} {answer.text[:300]}"
        found: dict[str, Any] = answer.json()
        return found

    def attempt(self, attempt: locks.Attempt) -> dict[str, Any]:
        answer = self.request(attempt.method, attempt.url, attempt.params, attempt.body)
        body = _json(answer)
        operation = None
        if answer.status_code == 200 and str(body.get("name", "")).count("/operations/"):
            operation = self.wait(body["name"])
        return {
            "what": attempt.what,
            "status": answer.status_code,
            "verdict": locks.verdict(answer.status_code, body, operation),
            "detail": (operation or {}).get("error") or body.get("error", {}).get("message"),
        }

    def wait(self, name: str) -> dict[str, Any]:
        """A Backup and DR operation, once done (or after 10 minutes, as it stands)."""
        deadline = time.monotonic() + 600
        while True:
            answer = self.request("GET", locks.BACKUPDR + name)
            operation = _json(answer)
            if operation.get("done") or time.monotonic() > deadline:
                return operation
            time.sleep(10)


def _json(answer: requests.Response) -> dict[str, Any]:
    try:
        found = answer.json()
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


class Check:
    def __init__(self, rs: RecoverySettings) -> None:
        self.rs = rs
        self.results: dict[str, Any] = {"run": rs.source.name, "identities": {}}
        self.held: locks.Held | None = None


@pytest.fixture(scope="module")
def check(request: pytest.FixtureRequest) -> Iterator[Check]:
    locks.env_name()
    rs = RecoverySettings.from_env(new=False)
    due = locks.due(rs)
    assert due, f"no vault lock time in {rs.copies.workdir}: not a recovery run's work directory"
    now = datetime.datetime.now(datetime.UTC)
    assert now >= due, f"Not yet: the vault's lock is in effect from {due.isoformat()}"
    c = Check(rs)
    c.results["started"] = now.isoformat()
    yield c
    # Each check's outcome, as the conftest records it for the live runs.
    recorded = request.session.stash.get(iki_live.OUTCOMES, {})
    defined = [name for name in globals() if name.startswith("test_")]
    outcomes = {name: recorded.get(f"{request.node.nodeid}::{name}", "not run") for name in defined}
    c.results["outcomes"] = outcomes
    c.results["finished"] = datetime.datetime.now(datetime.UTC).isoformat()
    c.results["passed"] = all(outcome == "passed" for outcome in outcomes.values())
    path = locks.record_result(rs, c.results)
    print(f"\nThe locks check of {rs.source.name}: {path}")  # noqa: T201 - the run's record


def read(check: Check) -> locks.Held:
    configuration = locks.configuration(check.rs)
    with Asker(check.rs.copies) as admin:
        return locks.read_held(admin.get, configuration["vault"], configuration["files_bucket"])


def test_the_vault_and_bucket_are_locked_for_the_window(check: Check) -> None:
    held = read(check)
    check.held = held
    check.results["before"] = held
    now = datetime.datetime.now(datetime.UTC)
    assert not locks.problems_before(held, check.rs.window_days, now)


def attempt_all(check: Check, settings: live.Settings, who: str) -> None:
    assert check.held, "the first check reads what the locks keep"
    with Asker(settings) as asker:
        found = [
            asker.attempt(a)
            for a in locks.attempts(check.held, datetime.datetime.now(datetime.UTC))
        ]
    check.results["identities"][who] = {"summary": locks.summary(found), "attempts": found}
    accepted = [r for r in found if r["verdict"] != "refused"]
    assert not accepted, f"{who}: not refused: {accepted}"


def test_the_sources_identity_cannot_delete_or_shorten_them(check: Check) -> None:
    attempt_all(check, check.rs.source, "source")


def test_the_recovery_administrators_cannot_either(check: Check) -> None:
    attempt_all(check, check.rs.copies, "recovery administrators")


def test_everything_the_locks_keep_reads_the_same_after(check: Check) -> None:
    assert check.held
    after = read(check)
    check.results["after"] = after
    assert not locks.unchanged(check.held, after)
