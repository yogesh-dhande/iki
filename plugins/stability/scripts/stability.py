"""Generate the dated pulls of a study revision or record one planned stability test.

A study's protocol plans its pulls: each condition, time point and replicate it
assigns a tube and amount to, and the tests each gets. That's every condition at every
time point, or a reduced schedule that says why. Time points count from the
start in calendar months, weeks or days (ADR 0243).

Scheduled against its shelf-life specification, a study pins the version in force on its
start date, and each test it lists is one of that version's criteria. A measurement is
evaluated against its criterion as a release test is, and one outside it opens its
investigation in the same run (ADR 0319)."""

from __future__ import annotations

import calendar
import math
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation
from itertools import pairwise
from typing import Any

import iki_action as iki

PLUGIN = "iki/stability"
#: The procedure a study's measurements are reviewed under, which its project's Stability
#: study starter chooses (ADR 0305), and the flows in which a final measurement is signed.
PROCEDURE = "iki/core.result_review@1"
FLOWS = ("research", "regulated_qc")
#: A criterion's fields a study pins for each of its tests: iki/qc's AcceptanceCriterion.
CRITERION = ("test", "method", "kind", "unit", "lower", "upper", "rounding", "acceptance")


def reviewed(study: dict[str, Any]) -> None:
    """A study's measurements are signed before they're final: its pin is core's Research
    or Regulated QC result review."""
    if study.get("review_procedure") != PROCEDURE or study.get("review_flow") not in FLOWS:
        raise ValueError(
            "The study must be reviewed under core's Research or Regulated QC result review, "
            "as the Stability study starter chooses."
        )


# The reportable value, as iki/qc_release's release tests compute it: keep the two identical.
#: A limit as a specification states it: a plain decimal, to its last significant place.
#: The criterion's pattern says the same.
LIMIT = re.compile(r"-?(0|[1-9][0-9]{0,8})([.][0-9]{1,6})?")
#: How a criterion compares a result with its limits (USP General Notices 7.20).
ROUNDING = ("limit_places", "unrounded")
#: Enough digits to round any finite double to a limit's places without losing one.
EXACT = Context(prec=400)


def number(value: object) -> Decimal:
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("An observed value or acceptance limit must be a finite number.") from None
    if not amount.is_finite():
        raise ValueError("An observed value or acceptance limit must be a finite number.")
    return amount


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


def reportable(measured: Decimal, criterion: dict[str, Any]) -> Decimal:
    """The value a numeric criterion compares with its limits. USP General Notices 7.20
    rounds the final result to the limit expression's places, considering only the next
    digit: below 5 it's dropped, 5 or more rounds up. The limits are fixed, and the
    observed value is kept as measured (21 CFR 211.194(a)(5))."""
    if rounding(criterion) == "unrounded":
        return measured
    bounds = (limit(criterion, "lower"), limit(criterion, "upper"))
    stated = next(bound for bound in bounds if bound is not None)
    step = Decimal(1).scaleb(-places(stated))
    return measured.quantize(step, rounding=ROUND_HALF_UP, context=EXACT)


def kind(row: dict[str, Any]) -> str:
    """A test's or criterion's kind of result: a number against limits, or conforms or not."""
    return str(row.get("kind") or "numeric")


def calendar_date(value: object) -> date:
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        raise ValueError("Give the start and effective dates as YYYY-MM-DD.") from None
    if value != day.isoformat():
        raise ValueError("Give the start and effective dates as YYYY-MM-DD.")
    return day


def in_force(schedule: dict[str, Any], start: date) -> dict[str, Any]:
    """The approved version of a schedule in force on ``start``, from its published versions
    in effective-date order, as the run pinned them."""
    versions = schedule.get("included", {}).get("versions") or []
    if [version["id"] for version in versions] != (schedule["values"].get("versions") or []):
        raise ValueError("The specification schedule's pinned version list is incomplete.")
    dated = []
    for version in versions:
        values = version["values"]
        if values.get("schedule") != schedule["id"] or values.get("approval") != "approved":
            raise ValueError("Each published version on the schedule must be its own, approved.")
        dated.append((calendar_date(values.get("effective_from")), version))
    if any(left[0] >= right[0] for left, right in pairwise(dated)):
        raise ValueError(
            "Published specification versions must have strictly increasing effective dates."
        )
    found = next((row for day, row in reversed(dated) if day <= start), None)
    if found is None:
        raise ValueError(
            f"No approved specification version was in force on the study's start date, "
            f"{start.isoformat()}."
        )
    return found


#: The specification schedules a study is scheduled against: those whose criteria serve
#: for shelf life, alone or with release (ICH Q1A(R2) §2.2.5, Q6A §2.2).
FOR_SHELF_LIFE = ("shelf_life", "release_and_shelf_life")


def specified(
    study: dict[str, Any], schedule: dict[str, Any], start: date
) -> tuple[dict[str, Any], dict[str, Any]]:
    """What a study pins from its shelf-life specification, and the schedule's update: each
    of its tests is one of the version's criteria, with the criterion's method, kind and
    unit (ADR 0319). The schedule says its criteria serve for shelf life (ADR 0327)."""
    values = study["values"]
    if schedule["values"].get("material") != values["material"]:
        raise ValueError("The specification schedule must be for the study's material.")
    if schedule["values"].get("serves") not in FOR_SHELF_LIFE:
        raise ValueError(
            f"{schedule['hrid']} states the material's release acceptance criteria, and a "
            "stability study is tested against its shelf-life criteria (ICH Q1A(R2) §2.2.5, "
            "Q6A §2.2). Choose a specification that serves for shelf life."
        )
    version = in_force(schedule, start)
    name = version["values"].get("version") or version["hrid"]
    by_test = {row.get("test"): row for row in version["values"].get("criteria") or []}
    criteria = []
    for row in values["tests"]:
        test = row["test"]
        criterion = by_test.get(test)
        if criterion is None:
            raise ValueError(
                f"{test} isn't one of {name}'s criteria. List each test as the "
                "specification names it."
            )
        for field, label in (("method", "method"), ("kind", "kind of result"), ("unit", "unit")):
            ours = kind(row) if field == "kind" else row.get(field) or None
            theirs = kind(criterion) if field == "kind" else criterion.get(field) or None
            if ours != theirs:
                raise ValueError(
                    f"{test}'s {label} is {ours or 'none'} in the study and "
                    f"{theirs or 'none'} in {name}."
                )
        pinned = {field: criterion.get(field) for field in CRITERION}
        pinned["kind"] = kind(criterion)
        if pinned["kind"] == "numeric":
            if limit(criterion, "lower") is None and limit(criterion, "upper") is None:
                raise ValueError(f"{name} needs an acceptance limit for {test}.")
            pinned["rounding"] = rounding(criterion)
        elif not str(criterion.get("acceptance") or "").strip():
            raise ValueError(f"{name} needs the requirement for {test}.")
        criteria.append({k: v for k, v in pinned.items() if v is not None})
    tested = schedule["values"].get("tested_through")
    latest = max(start, calendar_date(tested)) if tested is not None else start
    pins = {
        "specification_schedule": schedule["id"],
        "specification": version["id"],
        "specification_revision": version["revision"],
        "criteria": criteria,
    }
    # Rewriting the versions takes and checks the schedule's lock, so a successor published
    # meanwhile can't change which version was in force; the latest pinned date keeps any
    # later successor after the study's start.
    update = {
        "entity": schedule["id"],
        "require_unchanged": True,
        "values": {
            "versions": schedule["values"].get("versions") or [],
            "tested_through": latest.isoformat(),
        },
    }
    return pins, update


def evaluated(criterion: dict[str, Any], typed: dict[str, Any]) -> bool:
    """Set a result's criterion and outcome, as a release test's are, and say whether it's
    out of specification: a number rounded to its limits' places and compared with them
    inclusively (USP General Notices 7.20), or a requirement it conforms to or doesn't."""
    if typed["kind"] == "conforms":
        typed["acceptance"] = criterion["acceptance"]
        outside = typed["result"] == "does_not_conform"
    else:
        compared = reportable(number(typed["value"]), criterion)
        low, high = limit(criterion, "lower"), limit(criterion, "upper")
        outside = (low is not None and compared < low) or (high is not None and compared > high)
        typed |= {bound: criterion[bound] for bound in ("lower", "upper") if criterion.get(bound)}
        typed |= {"rounding": rounding(criterion), "reported": format(compared, "f")}
    typed["outcome"] = "oos" if outside else "pass"
    return outside


def storage(condition: dict[str, Any]) -> str:
    """A condition's set points, as every study writes them alike: ``25 °C / 60% RH``, or
    ``5 °C`` where humidity isn't controlled. Two pulls of a tube at the same storage may
    overlap, whichever studies plan them, and pulls at another may not (ADR 0327)."""

    def point(value: object) -> str:
        return format(number(value).normalize(), "f")

    text = f"{point(condition['temperature'])} °C"
    if condition.get("humidity") is not None:
        text += f" / {point(condition['humidity'])}% RH"
    return text


def anniversary(start: date, months: int) -> date:
    """Use calendar months from the original day, clamped at shorter months' end."""
    year, month = divmod(start.month - 1 + months, 12)
    year += start.year
    return date(year, month + 1, min(start.day, calendar.monthrange(year, month + 1)[1]))


def output(**effects: object) -> dict[str, Any]:
    return dict(effects)


def due_date(start: date, interval: int, unit: str) -> date:
    """A time point's due date: calendar months from the start day, or weeks or days."""
    if unit == "month":
        return anniversary(start, interval)
    return start + timedelta(days=interval * (7 if unit == "week" else 1))


def schedule(run: dict[str, Any]) -> dict[str, Any]:
    study = run["inputs"]["study"][0]
    values = study["values"]
    if values.get("scheduled"):
        raise ValueError("Pulls have already been scheduled for this protocol revision.")
    reviewed(values)
    start = calendar_date(values["starts_on"])
    schedule_input = next(iter(run["inputs"].get("specification") or []), None)
    pins: dict[str, Any] = {}
    updates: dict[str, Any] = {}
    if schedule_input is not None:
        pins, update = specified(study, schedule_input, start)
        updates["specification"] = [update]
    elif values["review_flow"] == "regulated_qc":
        raise ValueError(
            "A Regulated QC study is tested against its shelf-life specification: choose the "
            "material's specification schedule to schedule its pulls."
        )
    conditions = {entry["code"]: entry for entry in values["conditions"]}
    time_points = {entry["code"]: entry for entry in values["time_points"]}
    tests = [row["test"] for row in values["tests"]]
    if not tests:
        raise ValueError("List the tests to run on each pull.")
    for row in values["tests"]:
        if (row.get("kind") or "numeric") == "numeric" and not row.get("unit"):
            raise ValueError(f"Give {row['test']}'s reporting unit.")
        if row.get("kind") == "conforms" and row.get("unit"):
            raise ValueError(f"{row['test']} conforms or doesn't: it has no reporting unit.")
    seen: dict[tuple[int, str], str] = {}
    for code, point in time_points.items():
        same = seen.setdefault((point["interval"], point["unit"]), code)
        if same != code:
            raise ValueError(f"Time points {same} and {code} are the same time from the start.")
    assignments = {
        (row["condition"], row["time_point"], row.get("replicate") or 1): row
        for row in values["assignments"]
    }
    if not assignments or len(assignments) != len(values["assignments"]):
        raise ValueError("Plan each condition, time point and replicate's pull once.")
    for condition, point, _ in assignments:
        if condition not in conditions:
            raise ValueError(f"Pull condition {condition} isn't one of the study's conditions.")
        if point not in time_points:
            raise ValueError(f"Pull time point {point} isn't one of the study's time points.")
    planned = {(condition, point) for condition, point, _ in assignments}
    for code, condition in conditions.items():
        if not any(c == code for c, _ in planned):
            raise ValueError(f"Plan at least one pull at {condition['label']}.")
    for code in time_points:
        if not any(t == code for _, t in planned):
            raise ValueError(f"Plan at least one pull at time point {code}.")
    reduced = planned != {(c, t) for c in conditions for t in time_points}
    plan: dict[tuple[str, str], set[str]] = {}
    if values.get("test_plan"):
        for row in values["test_plan"]:
            where = (row["condition"], row["time_point"])
            if where not in planned:
                raise ValueError(
                    f"The test plan tests {row['test']} at {where[0]}, {where[1]}, "
                    "where no pull is planned."
                )
            if row["test"] not in tests:
                raise ValueError(f"{row['test']} isn't one of the study's tests.")
            plan.setdefault(where, set()).add(row["test"])
        if missing := sorted(planned - plan.keys()):
            condition, point = missing[0]
            raise ValueError(f"Plan the tests for the pulls at {condition}, {point}.")
        reduced = reduced or any(len(chosen) < len(tests) for chosen in plan.values())
    else:
        plan = {where: set(tests) for where in planned}
    if reduced and not (values.get("design_justification") or "").strip():
        raise ValueError(
            "This design doesn't pull or test every condition at every time point: say why "
            "in its design justification, as its protocol does."
        )
    for condition in conditions.values():
        humidity = condition.get("humidity")
        tolerance = condition.get("humidity_tolerance")
        if tolerance is not None and (
            humidity is None or not 0 <= humidity - tolerance <= humidity + tolerance <= 100
        ):
            raise ValueError(f"Enter a valid humidity range for {condition['label']}.")
    includes = study["included"]
    tubes = {record["id"]: record for record in includes["assignments.tube"]}
    lot = includes["lot"][0]
    material_field = (lot.get("roles") or {}).get("material")
    material = lot["id"] if material_field == "id" else lot["values"].get(material_field or "")
    if not material:
        raise ValueError("The selected lot must identify its material before scheduling pulls.")
    if material != values["material"]:
        raise ValueError("The selected material does not match the lot.")
    tube_conditions: dict[str, str] = {}
    pulls = []
    order = {code: index for index, code in enumerate(time_points)}
    for (condition, code, replicate), assignment in sorted(
        assignments.items(), key=lambda item: (item[0][0], order[item[0][1]], item[0][2])
    ):
        tube = tubes.get(assignment["tube"])
        if tube is None or tube["values"].get("contents") != values["lot"]:
            raise ValueError(f"The tube for {condition}, {code} must hold the study lot.")
        previous = tube_conditions.setdefault(tube["id"], condition)
        if previous != condition:
            raise ValueError(
                f"Assign separate tubes to storage conditions {previous} and {condition}."
            )
        point = time_points[code]
        due = due_date(start, point["interval"], point["unit"])
        opens = due - timedelta(days=point["days_before"])
        closes = due + timedelta(days=point["days_after"])
        pulls.append(
            {
                "type": f"{PLUGIN}.Pull",
                "values": {
                    "study": study["id"],
                    "study_revision": study["revision"],
                    "lot": values["lot"],
                    "tube": assignment["tube"],
                    "amount": assignment["amount"],
                    "amount_unit": assignment.get("amount_unit") or "uL",
                    "condition": condition,
                    "condition_label": conditions[condition]["label"],
                    "storage": storage(conditions[condition]),
                    "stored_from": start.isoformat(),
                    "time_point": code,
                    "interval": point["interval"],
                    "interval_unit": point["unit"],
                    "elapsed_days": (due - start).days,
                    "replicate": replicate,
                    "tests": [test for test in tests if test in plan[(condition, code)]],
                    "opens_on": opens.isoformat(),
                    "due_on": due.isoformat(),
                    "closes_on": closes.isoformat(),
                    "owner": values["owner"],
                },
                # Made from the study. Its specification is the study's, pinned on it.
                "derived_from": [study["id"]],
            }
        )
    return output(
        creates=pulls,
        updates={
            "study": [
                {
                    "entity": study["id"],
                    "require_unchanged": True,
                    "values": {"scheduled": True, **pins},
                }
            ],
            **updates,
        },
    )


def measure(run: dict[str, Any]) -> dict[str, Any]:
    pull = run["inputs"]["pull"][0]
    values = pull["values"]
    if (
        values["status"] != "pulled"
        or not values.get("study_revision")
        or not values.get("pulled_on")
    ):
        raise ValueError("Reconcile the draw and close the pull before recording its test.")
    # Iki pins the measurement to its study's review procedure as it's created.
    study = pull["included"]["study"][0]["values"]
    reviewed(study)
    params = run["params"]
    test = next((row for row in study["tests"] if row["test"] == params["test"]), None)
    if test is None:
        raise ValueError("Choose a test listed on the study protocol.")
    if test["test"] not in (values.get("tests") or [test["test"]]):
        raise ValueError(f"The protocol doesn't plan {test['test']} at this pull.")
    typed: dict[str, Any] = {"kind": test.get("kind") or "numeric"}
    if typed["kind"] == "conforms":
        if params.get("value") is not None:
            raise ValueError(f"{test['test']} conforms or doesn't: say which, without a value.")
        if params.get("result") not in ("conforms", "does_not_conform"):
            raise ValueError(f"Say whether {test['test']} conforms.")
        typed["result"] = params["result"]
    else:
        value = params.get("value")
        if params.get("result") is not None:
            raise ValueError(f"{test['test']} is a number: give its observed value.")
        if value is None or not math.isfinite(value):
            raise ValueError("Enter a finite test result.")
        typed["value"] = value
    if seen := str(params.get("observation") or "").strip():
        typed["observation"] = seen
    # Tested against its shelf-life criterion, as the study pinned it when it was scheduled.
    outside = False
    if study.get("specification"):
        criterion = next(
            (row for row in study.get("criteria") or [] if row.get("test") == test["test"]), None
        )
        if criterion is None:
            raise ValueError(
                f"The study's pinned specification has no criterion for {test['test']}."
            )
        outside = evaluated(criterion, typed)
    elif study["review_flow"] == "regulated_qc":
        raise ValueError(
            "A Regulated QC study is tested against its shelf-life specification: schedule it "
            "against one before recording its results."
        )
    creates = [
        {
            "type": f"{PLUGIN}.Measurement",
            "values": {
                **{
                    name: values[name]
                    for name in (
                        "study",
                        "condition",
                        "condition_label",
                        "time_point",
                        "elapsed_days",
                        "replicate",
                        "pulled_on",
                    )
                },
                **{name: test[name] for name in ("test", "method") if name in test},
                **({"unit": test["unit"]} if test.get("unit") else {}),
                **typed,
                "pull": pull["id"],
                "pull_revision": pull["revision"],
                "report": params.get("report"),
                "notes": params.get("notes"),
            },
            "key": "measurement",
        }
    ]
    if outside:
        # The result is kept as recorded, and its investigation opened in the same run
        # (21 CFR 211.192; FDA OOS guidance): reviewed under the study's procedure.
        observer = run["run"].get("requested_by")
        if not observer:
            raise ValueError("Recording a result requires an authenticated run requester.")
        creates.append(
            {
                "type": f"{PLUGIN}.StabilityOOSInvestigation",
                "values": {
                    "found_in": values["study"],
                    # The study's lot, which isn't released while it's open (ADR 0320).
                    "lot": study["lot"],
                    "original": {"$create": "measurement"},
                    "observed_by": observer,
                },
            }
        )
    return output(creates=creates)


if __name__ == "__main__":
    iki.main(
        {"schedule": schedule, "measure": measure},
        refuse=(ValueError, KeyError, OSError, OverflowError),
    )
