"""Publish an approved specification version on its material's schedule (ADR 0241).

Release testing and stability studies pin the version in force on a date from a schedule
(ADR 0319), and keep the reading of a schedule's versions they need themselves."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from itertools import pairwise
from typing import Any

import iki_action as iki

SUCCESSOR_POLICIES = {"future", "same_day", "backdated"}
#: A limit as a specification states it: a plain decimal, to its last significant place.
#: The criterion's pattern says the same.
LIMIT = re.compile(r"-?(0|[1-9][0-9]{0,8})([.][0-9]{1,6})?")
#: How a criterion compares a result with its limits (USP General Notices 7.20).
ROUNDING = ("limit_places", "unrounded")


def output(name: str, record: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """An update checked against the input revision the run read."""
    return {
        "updates": {name: [{"entity": record["id"], "values": values, "require_unchanged": True}]}
    }


def included(record: dict[str, Any], field: str) -> list[dict[str, Any]]:
    return record.get("included", {}).get(field) or []


def calendar_date(value: object) -> date:
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        raise ValueError("Give the testing and effective dates as YYYY-MM-DD.") from None
    if value != day.isoformat():
        raise ValueError("Give the testing and effective dates as YYYY-MM-DD.")
    return day


def kind(criterion: dict[str, Any]) -> str:
    """A criterion's kind of result: a number against limits, or conforms or not."""
    return str(criterion.get("kind") or "numeric")


def limit(criterion: dict[str, Any], name: str) -> Decimal | None:
    """A limit as its specification states it, significant to its last digit shown."""
    text = criterion.get(name)
    if text is None:
        return None
    if not isinstance(text, str) or not LIMIT.fullmatch(text):
        raise ValueError(
            f"State the {name} limit for {criterion.get('test')} as a decimal number, "
            "to its last significant place, such as 99.0."
        )
    return Decimal(text)


def places(amount: Decimal) -> int:
    exponent = amount.as_tuple().exponent
    return max(0, -exponent) if isinstance(exponent, int) else 0


def rounding(criterion: dict[str, Any]) -> str:
    rule = criterion.get("rounding") or "limit_places"
    if rule not in ROUNDING:
        raise ValueError(
            f"Compare {criterion.get('test')} rounded to its limits' places, or unrounded."
        )
    return str(rule)


def criteria(version: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = version["values"].get("criteria") or []
    if not rows:
        raise ValueError("The specification must have at least one acceptance criterion.")
    by_test = {}
    for row in rows:
        test = row.get("test")
        if not all(str(row.get(field) or "").strip() for field in ("test", "method")):
            raise ValueError("Every criterion needs a test and a method.")
        if test in by_test:
            raise ValueError(f"The specification repeats the test {test}.")
        if kind(row) == "conforms":
            if not str(row.get("acceptance") or "").strip():
                raise ValueError(f"The specification needs the requirement for {test}.")
            if row.get("lower") is not None or row.get("upper") is not None:
                raise ValueError(f"{test} conforms to a requirement: it has no limits.")
            by_test[test] = row
            continue
        if not str(row.get("unit") or "").strip():
            raise ValueError(f"The specification needs a reporting unit for {test}.")
        lower, upper = limit(row, "lower"), limit(row, "upper")
        if lower is None and upper is None:
            raise ValueError(f"The specification needs an acceptance limit for {test}.")
        if lower is not None and upper is not None:
            if lower > upper:
                raise ValueError(f"The acceptance limits for {test} are reversed.")
            if rounding(row) == "limit_places" and places(lower) != places(upper):
                raise ValueError(
                    f"State both limits for {test} to the same decimal place, such as "
                    "98.0 and 102.0: a result is rounded to the limits' last place."
                )
        rounding(row)
        by_test[test] = row
    return by_test


def approved(version: dict[str, Any], schedule: dict[str, Any]) -> date:
    values = version["values"]
    if values.get("schedule") != schedule["id"]:
        raise ValueError("Choose a specification version that belongs to this material schedule.")
    if values.get("approval") != "approved":
        raise ValueError("Approve the specification version before publishing or using it.")
    return calendar_date(values.get("effective_from"))


def scheduled_versions(schedule: dict[str, Any]) -> list[tuple[date, dict[str, Any]]]:
    versions = included(schedule, "versions")
    if [version["id"] for version in versions] != (schedule["values"].get("versions") or []):
        raise ValueError("The specification schedule's pinned version list is incomplete.")
    dated = [(approved(version, schedule), version) for version in versions]
    if any(left[0] >= right[0] for left, right in pairwise(dated)):
        raise ValueError(
            "Published specification versions must have strictly increasing effective dates."
        )
    return dated


def successor(run: dict[str, Any], schedule: dict[str, Any], day: date, previous: date) -> None:
    """A successor starts after its predecessor and every pinned date, and today or earlier
    only as the deployment's policy allows."""
    policy = run.get("settings", {}).get("successor_effective_dates", "future")
    if policy not in SUCCESSOR_POLICIES:
        raise ValueError("Choose future, same_day or backdated for successor effective dates.")
    reason = str(run["params"].get("backdated_because") or "").strip()
    today = calendar_date(run["run"]["calendar"]["today"])
    if day <= previous:
        raise ValueError("A successor version must start after its predecessor.")
    tested = schedule["values"].get("tested_through")
    if tested is not None and day <= calendar_date(tested):
        raise ValueError(
            f"A release case or stability study has already pinned the version in force on "
            f"{tested}. A successor must start after that date."
        )
    if policy == "future" and day <= today:
        raise ValueError("A successor version must start on a future date after its predecessor.")
    if policy == "same_day" and day < today:
        raise ValueError("A successor version must start today or later, after its predecessor.")
    if day < today and not reason:
        raise ValueError(
            "Say why this version took effect in the past, such as importing an approved history."
        )
    if day >= today and reason:
        raise ValueError(
            "Leave the backdating reason empty for a version that starts today or later."
        )


def publish_version(run: dict[str, Any]) -> dict[str, Any]:
    schedule = run["inputs"]["schedule"][0]
    version = run["inputs"]["version"][0]
    dated = scheduled_versions(schedule)
    day = approved(version, schedule)
    criteria(version)
    ids = [row["id"] for _, row in dated]
    if version["id"] in ids:
        return output("schedule", schedule, {"versions": ids})
    if dated:
        successor(run, schedule, day, dated[-1][0])
    elif str(run["params"].get("backdated_because") or "").strip():
        raise ValueError("A schedule's first version needs no backdating reason.")
    return output("schedule", schedule, {"versions": [*ids, version["id"]]})


ACTIONS = {"publish_version": publish_version}


if __name__ == "__main__":
    iki.main(ACTIONS, refuse=ValueError)
