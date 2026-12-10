"""Publish an approved specification version under the deployment's successor policy, with
synthetic versions and dates (ADR 0241)."""

from __future__ import annotations

import importlib
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

PLUGIN = Path(__file__).resolve().parents[1]


@pytest.fixture
def qc_actions(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(PLUGIN / "scripts"))
    return importlib.import_module("qc")


def record(identity: str, revision: int, **values: Any) -> dict[str, Any]:
    return {"id": identity, "hrid": identity.upper(), "revision": revision, "values": values}


def schedule_with(first: date, **schedule: Any) -> dict[str, Any]:
    """A schedule whose one published version took effect on ``first``. Its criterion and
    source are synthetic."""
    version = record(
        "v1",
        1,
        schedule="sched1",
        version="1",
        effective_from=first.isoformat(),
        approval="approved",
        source="Synthetic specification",
        criteria=[{"test": "Assay", "method": "Synthetic", "unit": "AU", "lower": "1"}],
    )
    found = record("sched1", 2, material="material1", versions=["v1"], **schedule)
    found["included"] = {"versions": [version]}
    return found


def publish(
    qc_actions: ModuleType,
    schedule: dict[str, Any],
    starts: date,
    policy: str | None,
    reason: str | None = None,
) -> dict[str, Any]:
    version = deepcopy(schedule["included"]["versions"][0])
    version.update(id="v2", values={**version["values"], "version": "2"})
    version["values"]["effective_from"] = starts.isoformat()
    run: dict[str, Any] = {
        "inputs": {"schedule": [schedule], "version": [version]},
        "run": {"calendar": {"time_zone": "Asia/Tokyo", "today": TODAY.isoformat()}},
        "params": {"backdated_because": reason} if reason else {},
        "settings": {"successor_effective_dates": policy} if policy else {},
    }
    result: dict[str, Any] = qc_actions.publish_version(run)
    return result


TODAY = date(2026, 12, 10)
LONG_AGO = TODAY - timedelta(days=400)


@pytest.mark.parametrize(
    ("policy", "starts", "reason", "refused"),
    [
        # The incumbent policy: a successor starts after today.
        (None, TODAY + timedelta(days=1), None, None),
        (None, TODAY, None, "future date"),
        ("future", TODAY, None, "future date"),
        ("same_day", TODAY, None, None),
        ("same_day", TODAY - timedelta(days=1), None, "today or later"),
        ("backdated", TODAY - timedelta(days=30), None, "Say why"),
        ("backdated", TODAY - timedelta(days=30), "Importing the approved paper history", None),
        ("backdated", TODAY, "Importing", "Leave the backdating reason empty"),
        ("future", TODAY + timedelta(days=1), "Importing", "Leave the backdating reason empty"),
        ("backdated", LONG_AGO, "Importing", "after its predecessor"),
        ("weekly", TODAY + timedelta(days=1), None, "Choose future, same_day or backdated"),
    ],
)
def test_a_successor_starts_when_the_sites_policy_allows(
    qc_actions: ModuleType,
    policy: str | None,
    starts: date,
    reason: str | None,
    refused: str | None,
) -> None:
    schedule = schedule_with(LONG_AGO)
    if refused:
        with pytest.raises(ValueError, match=refused):
            publish(qc_actions, schedule, starts, policy, reason)
        return
    (update,) = publish(qc_actions, schedule, starts, policy, reason)["updates"]["schedule"]
    assert update == {
        "entity": "sched1",
        "values": {"versions": ["v1", "v2"]},
        "require_unchanged": True,
    }


@pytest.mark.parametrize("policy", ["same_day", "backdated"])
def test_no_policy_moves_a_testing_date_a_case_has_pinned(
    qc_actions: ModuleType, policy: str
) -> None:
    """A case tested today, or a study started ten days ago, already pinned the version in
    force then."""
    for tested in (TODAY, TODAY - timedelta(days=10)):
        schedule = schedule_with(LONG_AGO, tested_through=tested.isoformat())
        reason = "Importing" if tested < TODAY else None
        with pytest.raises(ValueError, match="already pinned the version in force"):
            publish(qc_actions, schedule, tested, policy, reason)
        if policy == "backdated":
            later = tested + timedelta(days=1)
            reason = "Importing" if later < TODAY else None
            assert publish(qc_actions, schedule, later, policy, reason)["updates"]


def test_a_version_already_published_is_published_once(qc_actions: ModuleType) -> None:
    schedule = schedule_with(TODAY - timedelta(days=30))
    version = schedule["included"]["versions"][0]
    run = {"inputs": {"schedule": [schedule], "version": [version]}, "params": {}}
    (update,) = qc_actions.publish_version(run)["updates"]["schedule"]
    assert update["values"] == {"versions": ["v1"]}
