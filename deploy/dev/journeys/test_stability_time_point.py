"""A stability study's 3-month time point, evaluated against its shelf-life specification.

A mAb drug substance's stability study (ICH Q1A(R2) conditions for a refrigerated drug
substance) started three months ago, so its 3-month pulls are due today. Its shelf-life
specification (illustrative, after ICH Q6B: purity by SEC NLT 95.0%, appearance essentially
free of visible particles) is approved and published. Alice, who coordinates the pulls,
schedules them against the specification, which pins the version in force on the study's
start. She draws the accelerated condition's tube for its 3-month pull, scanning its label,
and closes the pull. She records its purity, 94.96%, which is reported to the limit's
places as 95.0 and passes, and its appearance, which shows particles: out of specification,
and its investigation opens with it. Bob, who recorded neither, signs off the purity, and
the study's results over time show it meeting its criterion.

The study, its specification, lot and tubes are arranged as the seed arranges them
(deploy/dev/sso.py's stability_study); the journey is the time point's work.

On a dev cluster of your own (make dev-up), run it with

    deploy/dev/journeys.sh -k stability
"""

import calendar
import json
import re
import secrets
from datetime import UTC, date, datetime
from typing import Any

from deploy.dev import sso
from deploy.dev.journeys.lab import (
    ROOT,
    Lab,
    Person,
    SignIn,
    created,
    give_lab_roles,
    pick,
    run_action,
    set_state,
    sign,
    start_run,
    step,
    tab,
    toast,
    totp,
)
from playwright.sync_api import Locator, Page, expect

STABILITY = "iki/stability."
SPECIFICATION = ROOT / "plugins/qc/tests/data/mab07-drug-substance-shelf-life.json"
ACCELERATED = "25 °C ± 2 °C / 60% RH ± 5% RH"
TESTS = [
    "Purity (SEC)",
    "High molecular weight species (SEC)",
    "Relative potency",
    "pH",
    "Appearance",
]


def months_before(day: date, months: int) -> date:
    year, month = divmod(day.month - 1 - months, 12)
    year += day.year
    last = calendar.monthrange(year, month + 1)[1]
    return day.replace(year=year, month=month + 1, day=min(day.day, last))


def value_of(page: Page, label: str) -> Locator:
    """A value as the record's Overview shows it, by its field's label (read as it's seen:
    its field's description, there to open, isn't)."""
    term = page.locator("dt").filter(has_text=re.compile(rf"^\s*{re.escape(label)}"))
    return page.locator("div.field-row").filter(has=term).locator("dd")


def arrange_study(lab: Lab, project: dict[str, Any]) -> dict[str, Any]:
    """What the lab had in place before today: roles, the review choice, the material, its
    approved and published shelf-life specification, the lot, its tubes in their box, and
    the study planned on them."""
    alice = lab.api("alice")
    give_lab_roles(
        lab,
        project,
        "alice",
        "iki/lab_roles.coordinator",
        "iki/lab_roles.analyst",
        "iki/lab_roles.qa",
        "iki/lots.qa",
    )
    give_lab_roles(lab, project, "bob", "iki/lab_roles.reviewer")
    sso.choose_review(alice, project, STABILITY + "Study")
    token = secrets.token_hex(4)
    me = sso.api_call(alice, "GET", "/me").json()["id"]
    material = sso.created(
        alice,
        project,
        "iki/protein.Protein",
        {"name": "mAb-07 (illustrative IgG1)", "sequence": sso.MAB07_STANDIN},
    )
    specification = json.loads(SPECIFICATION.read_text(encoding="utf-8"))
    schedule = sso.created(
        alice,
        project,
        "iki/qc.SpecificationSchedule",
        {"material": sso.entry_of(material), "context": "Shelf life", "serves": "shelf_life"},
    )
    version = sso.created(
        alice,
        project,
        "iki/qc.SpecificationVersion",
        {"schedule": schedule["id"], **specification},
    )
    # Alice's authenticator code for this signature isn't one a later one reuses.
    totp("alice")
    approved = sso.signing(alice, version, "approved", "alice", field="approval")
    assert approved["status"] == "signed", approved
    sso.launch(
        alice,
        project,
        "iki/qc.publish_version",
        {"schedule": schedule["id"], "version": version["id"]},
    )
    lot = sso.created(
        alice,
        project,
        "iki/lots.GenericLot",
        {"lot_number": f"DS-24-0117-{token}", "of": sso.entry_of(material), "unit": "mg"},
    )
    box = sso.created(
        alice,
        project,
        "iki/inventory.Box",
        {"name": "mAb-07 stability", "rows": 1, "columns": 2},
    )
    tubes = {
        code: sso.created(
            alice,
            project,
            "iki/inventory.Tube",
            {"barcode": f"STB-{code}-{token}", "contents": lot["id"]},
            amount={"value": "5000", "unit": "uL"},
        )
        for code in ("LT", "ACC")
    }
    sso.moved(
        alice,
        [(tubes["LT"], box, "A1"), (tubes["ACC"], box, "A2")],
        "Store each condition's study tube at its assigned position.",
    )
    by_test = {c["test"]: c for c in specification["criteria"]}
    starts_on = months_before(datetime.now(UTC).date(), 3)
    study = sso.created(
        alice,
        project,
        STABILITY + "Study",
        {
            "name": "mAb-07 drug substance stability",
            "material": sso.entry_of(material),
            "lot": lot["id"],
            "protocol": "STP-DS-0107 mAb-07 drug substance stability protocol",
            "protocol_revision": "3",
            "owner": me,
            "starts_on": starts_on.isoformat(),
            "conditions": [
                {
                    "code": "LT",
                    "label": "5 °C ± 3 °C",
                    "temperature": 5,
                    "temperature_tolerance": 3,
                },
                {
                    "code": "ACC",
                    "label": ACCELERATED,
                    "temperature": 25,
                    "temperature_tolerance": 2,
                    "humidity": 60,
                    "humidity_tolerance": 5,
                },
            ],
            "time_points": [
                {
                    "code": code,
                    "interval": months,
                    "unit": "month",
                    "days_before": 7,
                    "days_after": 7,
                }
                for code, months in (("M3", 3), ("M6", 6))
            ],
            "assignments": [
                {
                    "condition": condition,
                    "time_point": point,
                    "replicate": 1,
                    "tube": tubes[condition]["id"],
                    "amount": 1000,
                    "amount_unit": "uL",
                }
                for condition in ("LT", "ACC")
                for point in ("M3", "M6")
            ],
            "tests": [
                {
                    "test": name,
                    "method": by_test[name]["method"],
                    "kind": by_test[name]["kind"],
                    **({"unit": by_test[name]["unit"]} if by_test[name].get("unit") else {}),
                }
                for name in TESTS
            ],
        },
    )
    return {
        "study": study["hrid"],
        "schedule": schedule["hrid"],
        "tube": tubes["ACC"]["hrid"],
        "barcode": tubes["ACC"]["values"]["barcode"],
    }


def record_measurement(person: Person, pull: str, test: str, **result: str) -> Page:
    """Records one of the pull's planned tests, with its report, from the pull's page."""
    page = run_action(person, pull, "Record stability measurement")
    page.get_by_role("textbox", name="Test", exact=True).fill(test)
    if "value" in result:
        page.get_by_role("textbox", name="Value (optional)", exact=True).fill(result["value"])
    if "conforms" in result:
        page.get_by_role("combobox", name="Conforms (optional)").select_option(result["conforms"])
        page.get_by_role("textbox", name="Observation (optional)").fill(result["observation"])
    report = f"test,result\n{test},{result.get('value', result.get('conforms'))}\n"
    name = "ACC-M3-" + re.sub(r"[^a-z0-9]+", "-", test.lower()).strip("-") + ".csv"
    group = page.get_by_role("group", name="Test report (optional)", exact=True)
    group.get_by_label("Upload a file").set_input_files(
        {"name": name, "mimeType": "text/csv", "buffer": report.encode()}
    )
    expect(group.get_by_role("button", name=f"Remove {name}")).to_be_visible()
    start_run(page)
    return page


def test_evaluate_a_stability_time_point_against_its_shelf_life_specification(
    lab: Lab, sign_in: SignIn
) -> None:
    project = lab.project("mAb-07 stability", members={"bob": "editor"})
    arranged = arrange_study(lab, project)
    study, tube = arranged["study"], arranged["tube"]
    alice = sign_in("alice", project)

    with step("Alice schedules the study's pulls against its shelf-life specification"):
        frame = tab(alice, study, "Schedule")
        frame.get_by_role("heading", name="Pull schedule").wait_for()
        frame.get_by_role("button", name="Schedule pulls").click()
        page = alice.page
        page.get_by_role("heading", name="Run an action").wait_for()
        pick(
            page.get_by_role("combobox", name="Specification (optional)"),
            arranged["schedule"],
            re.compile(re.escape(arranged["schedule"])),
        )
        start_run(page)
        assert len(created(page, "STP")) == 4

    with step("Alice finds the accelerated condition's 3-month pull, due today"):
        frame = tab(alice, study, "Schedule")
        row = frame.get_by_role("listitem").filter(
            has=frame.get_by_role("heading", name=f"{ACCELERATED} · M3", exact=True)
        )
        opener = row.get_by_role("button", name=re.compile(r"^Open pull STP-"))
        expect(opener).to_be_visible()
        label = opener.get_attribute("aria-label") or ""
        pull = label.removeprefix("Open pull ")
        expect(row).to_contain_text(tube)

    with step("Alice draws the pull's millilitre from its tube, scanning the tube's label"):
        page = alice.record(tube)
        page.get_by_role("region", name="Volume").get_by_role("button", name="Draw").click()
        dialog = page.get_by_role("alertdialog", name=f"Draw from {tube}")
        dialog.get_by_role("combobox", name="Purpose").select_option(label="QA sampling")
        pick(dialog.get_by_role("combobox", name="Used in (optional)"), pull, re.compile(pull))
        dialog.get_by_role("textbox", name="Scan its label").fill(arranged["barcode"])
        dialog.get_by_role("textbox", name="How much").fill("1000")
        dialog.get_by_role("textbox", name="Unit").fill("uL")
        dialog.get_by_role("textbox", name=re.compile(r"^Reason")).fill(
            "3-month pull at 25 °C / 60% RH."
        )
        dialog.get_by_role("button", name="Draw").click()
        toast(page, f"{tube} has 4000 μL now.")

    with step("Alice records the pull's date and closes it as pulled"):
        page = alice.record(pull)
        page.get_by_role("link", name="Edit", exact=True).click()
        page.get_by_label("Pulled on (optional)").fill(datetime.now(UTC).date().isoformat())
        page.get_by_role("textbox", name=re.compile(r"^Reason")).fill("Pulled today.")
        page.get_by_role("button", name="Save changes").click()
        toast(page, re.compile(rf"^Saved revision \d+ of {pull}\.$"))
        set_state(page, pull, "Status", "Pulled")

    with step("Alice records its purity, 94.96%: reported as 95.0, it meets NLT 95.0%"):
        page = record_measurement(alice, pull, "Purity (SEC)", value="94.96")
        [purity] = created(page, "STM")
        page = alice.record(purity)
        expect(value_of(page, "Reportable value")).to_have_text("95.0", use_inner_text=True)
        expect(value_of(page, "Outcome")).to_have_text("Pass", use_inner_text=True)

    with step("Alice records its appearance, with particles: out of specification"):
        page = record_measurement(
            alice,
            pull,
            "Appearance",
            conforms="does_not_conform",
            observation="Few white proteinaceous particles visible against the black background.",
        )
        [appearance] = created(page, "STM")
        [investigation] = created(page, "STO")
        page = alice.record(appearance)
        expect(value_of(page, "Outcome")).to_have_text("Out of specification", use_inner_text=True)

    with step("Alice sees the appearance's investigation open on the study"):
        frame = tab(alice, study, "Investigations")
        frame.get_by_role("heading", name="Out-of-specification investigations").wait_for()
        expect(frame.get_by_role("button", name=f"Open {investigation}")).to_be_visible()
        expect(frame.get_by_role("listitem").filter(has_text=investigation)).to_contain_text(
            "Being investigated · No conclusion yet"
        )

    with step("Bob, who recorded neither, signs off the purity"):
        bob = sign_in("bob", project)
        sign(bob, purity, "Review", "Review", "Signed off")

    with step("Bob sees the signed purity on the study's results over time, meeting it"):
        frame = tab(bob, study, "Results over time")
        frame.get_by_role("heading", name="Reviewed results over time").wait_for()
        expect(frame.get_by_role("button", name=f"Open reviewed result {purity}")).to_be_visible()
        expect(frame.get_by_text("Meets criterion")).to_be_visible()
