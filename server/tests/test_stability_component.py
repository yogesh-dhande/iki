# ruff: noqa: F811 - browser fixtures imported by name are parameters here.
"""The stability study tabs present pull windows and reviewed measurements."""

from collections.abc import Iterator
from typing import Any

import pytest
from component_frames import ERRORS, PLUGINS, open_frame, place, serving
from playwright.sync_api import Browser, Page, expect
from test_browser import (  # noqa: F401 - fixtures
    AXE,
    RUN_AXE,
    WCAG_22_AA,
    browser,
    browser_name,
    playwright,
)

SCHEDULE = "stability-pull-schedule"
TREND = "stability-measurement-trend"
INVESTIGATIONS = "stability-study-investigations"
SCHEDULE_MODULE = "pull-schedule.js"
TREND_MODULE = "measurement-trend.js"
INVESTIGATIONS_MODULE = "study-investigations.js"
ACTION = "iki/stability.schedule_pulls"

# Synthetic pull dates and readings. Their condition labels follow ICH Q1A(R2), §2.2.7.1.
# https://database.ich.org/sites/default/files/Q1A%28R2%29%20Guideline.pdf
CONDITIONS = [
    {"code": "long_term", "label": "25 °C / 60% RH"},
    {"code": "accelerated", "label": "40 °C / 75% RH"},
]
STUDY = {"values": {"conditions": CONDITIONS}}


@pytest.fixture(scope="module")
def frame_server() -> Iterator[str]:
    elements = {
        SCHEDULE_MODULE: SCHEDULE,
        TREND_MODULE: TREND,
        INVESTIGATIONS_MODULE: INVESTIGATIONS,
    }
    with serving(PLUGINS / "stability" / "components", elements) as origin:
        yield origin


def give(page: Page, element: str, items: list[dict[str, Any]], **updates: Any) -> None:
    state = {"items": items, "more": False, "limited": False, "loading": False, "error": None}
    page.locator(element).evaluate("(el, value) => { el.entities = value; }", state | updates)


def listen(page: Page, element: str) -> None:
    page.locator(element).evaluate("""el => {
        window.opened = [];
        window.refinements = [];
        window.pages = 0;
        el.addEventListener('iki-open', event => window.opened.push(event.detail.entity));
        el.addEventListener('iki-refine', event => window.refinements.push(event.detail));
        el.addEventListener('iki-more', () => window.pages++);
    }""")


def pull(number: int, *, condition: int = 0, **changes: Any) -> dict[str, Any]:
    settings = CONDITIONS[condition]
    return {
        "hrid": f"STP-{number:06}",
        "values": {
            "condition": settings["code"],
            "condition_label": settings["label"],
            "time_point": f"M{number}",
            "replicate": 1,
            "opens_on": "2020-03-01",
            "due_on": "2020-03-03",
            "closes_on": "2020-03-05",
            "tube": "a-tube-id",
            "amount": 10,
            "amount_unit": "uL",
            "tests": ["Assay"],
            "status": "scheduled",
            **changes,
        },
        "refs": {"a-tube-id": {"hrid": "TUB-000001"}},
        # The project's date, by which the window is judged (DA-S-5): not this browser's.
        "calendar": {"time_zone": "Asia/Tokyo", "today": "2020-03-06"},
        # The ledger's date and zone for a pulled one's draw.
        "draws": (
            [{"time_zone": "Asia/Tokyo", "today": changes["pulled_on"]}]
            if changes.get("status") == "pulled" and "pulled_on" in changes
            else []
        ),
    }


def reading(number: int, *, condition: int = 0, **changes: Any) -> dict[str, Any]:
    settings = CONDITIONS[condition]
    return {
        "hrid": f"STM-{number:06}",
        "values": {
            "condition": settings["code"],
            "condition_label": settings["label"],
            "time_point": f"M{number}",
            "elapsed_days": 30 * number,
            "replicate": 1,
            "pulled_on": "2020-03-08",
            "test": "Assay",
            "method": "Example method 1",
            "unit": "%",
            "value": 99.7,
            "review": "signed_off",
            **changes,
        },
    }


def accessible(page: Page) -> None:
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(AXE.read_text())
    assert page.evaluate(RUN_AXE, WCAG_22_AA) == []
    assert ERRORS[page] == []
    assert page.evaluate("window.refused") == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_pull_schedule_distinguishes_overdue_missed_and_late_pulls(
    browser: Browser, frame_server: str, scheme: str
) -> None:
    page = open_frame(
        browser,
        frame_server,
        SCHEDULE_MODULE,
        STUDY,
        viewport={"width": 390, "height": 844},
        color_scheme=scheme,
        locale="en-US",
        bypass_csp=True,
    )
    listen(page, SCHEDULE)
    expect(page.get_by_role("status")).to_have_text("Loading pulls…")
    place(page, SCHEDULE, {"slot": "entity.tab", "label": "Schedule", "runs": [ACTION]})
    page.get_by_role("button", name="Schedule pulls").click()
    assert page.evaluate("window.ran") == [ACTION]
    page.locator(SCHEDULE).evaluate(
        "(el, study) => { el.entity = study; }", {"values": STUDY["values"] | {"scheduled": True}}
    )
    give(
        page,
        SCHEDULE,
        [
            pull(1),
            pull(2, status="missed"),
            pull(3, condition=1, status="pulled", pulled_on="2020-03-08", window_note="Tube held"),
            pull(4, condition=1, status="pulled", pulled_on="2020-02-28", amount=13),
            # A pull by mass, drawn as a volume at its tube's concentration, in duplicate.
            pull(
                5, amount=50, amount_unit="ug", replicate=2, status="pulled", pulled_on="2020-03-03"
            ),
        ],
        more=True,
    )
    expect(page.get_by_role("button", name="Schedule pulls")).to_have_count(0)
    for status in ("Overdue", "Missed", "Pulled late", "Pulled early"):
        expect(page.get_by_role("list").get_by_text(status, exact=True)).to_be_visible()
    expect(page.get_by_text("Planned amount", exact=True)).to_have_count(2)
    by_mass = page.get_by_role("listitem").filter(has_text="M5 · Replicate 2")
    expect(by_mass.get_by_text("50 µg", exact=True)).to_be_visible()
    late = page.get_by_role("listitem").filter(has_text="Pulled late")
    expect(late.get_by_text("Mar 8, 2020", exact=True)).to_have_attribute("datetime", "2020-03-08")
    expect(late).to_contain_text("Draw recorded on Mar 8, 2020 in Asia/Tokyo (UTC+9)")
    expect(late).to_contain_text("Mar 1, 2020 – Mar 5, 2020 in Asia/Tokyo (UTC+9)")
    expect(late.get_by_text("10 µL", exact=True)).to_be_visible()
    expect(late.get_by_text("TUB-000001", exact=True)).to_be_visible()
    expect(late.get_by_text("Tube held", exact=True)).to_be_visible()
    page.get_by_role("combobox", name="Condition").select_option("accelerated")
    assert page.evaluate("window.refinements") == [
        {"where": {"field": "condition", "op": "eq", "value": "accelerated"}}
    ]
    page.get_by_role("combobox", name="Pull status").select_option("late")
    expect(page.get_by_role("listitem")).to_have_count(1)
    late.get_by_role("button", name="Open pull STP-000003").press("Enter")
    assert page.evaluate("window.opened") == ["STP-000003"]
    page.get_by_role("button", name="Show more pulls").click()
    assert page.evaluate("window.pages") == 1
    accessible(page)
    page.context.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_stability_trend_keeps_only_signed_results_in_the_same_test_series(
    browser: Browser, frame_server: str, scheme: str
) -> None:
    page = open_frame(
        browser,
        frame_server,
        TREND_MODULE,
        STUDY,
        viewport={"width": 390, "height": 844},
        color_scheme=scheme,
        locale="en-US",
        bypass_csp=True,
    )
    listen(page, TREND)
    give(
        page,
        TREND,
        [
            reading(1, time_point="T0", elapsed_days=0),
            # Weeks and months share one axis by their days from the start.
            reading(2, time_point="W2", elapsed_days=14, review="released", value=99.1),
            reading(3, review="reviewed", value=123),
            reading(4, method="Example method 2", value=5),
            reading(5, unit="mg/mL", value=48),
            reading(6, condition=1, value=73),
            # A conforming test's results are a table, not a plot.
            reading(
                8,
                test="Appearance",
                method="Visual 1",
                unit=None,
                kind="conforms",
                value=None,
                result="does_not_conform",
            ),
        ],
        more=True,
    )
    expect(page.get_by_role("img", name="Assay in % by scheduled time point")).to_be_visible()
    expect(page.get_by_role("row")).to_have_count(3)
    expect(page.get_by_text("99.7", exact=True)).to_be_visible()
    expect(page.get_by_text("99.1", exact=True)).to_be_visible()
    expect(page.get_by_text("123", exact=True)).to_have_count(0)
    series = page.get_by_role("combobox", name="Test series")
    expect(series.locator("option")).to_have_count(5)
    series.select_option(label="Appearance · Visual 1 · conforms · 25 °C / 60% RH")
    expect(page.get_by_role("img")).to_have_count(0)
    expect(page.get_by_text("Does not conform", exact=True)).to_be_visible()
    series.select_option(label="Assay · Example method 2 · % · 25 °C / 60% RH")
    expect(page.get_by_role("row")).to_have_count(2)
    expect(page.get_by_text("5", exact=True)).to_be_visible()
    page.get_by_role("combobox", name="Condition").select_option("accelerated")
    expect(series.locator("option")).to_have_count(1)
    expect(page.get_by_text("73", exact=True)).to_be_visible()
    assert page.evaluate("window.refinements") == [
        {"where": {"field": "condition", "op": "eq", "value": "accelerated"}}
    ]
    page.get_by_role("button", name="Open reviewed result STM-000006").press("Enter")
    assert page.evaluate("window.opened") == ["STM-000006"]
    page.get_by_role("button", name="Show more reviewed results").click()
    assert page.evaluate("window.pages") == 1
    accessible(page)
    give(page, TREND, [reading(7, condition=1, review="submitted")])
    expect(page.get_by_role("img")).to_have_count(0)
    expect(page.get_by_role("status")).to_have_text(
        "No signed or QA-released results are visible for this condition."
    )
    page.context.close()


#: An illustrative mAb drug substance's shelf-life criteria, as its study pinned them: purity
#: by SEC not less than 95.0%, and an appearance requirement (ICH Q6B §4.1).
PURITY: dict[str, Any] = {
    "test": "Purity (SEC)",
    "method": "SEC-HPLC, ATM-0031 rev 4",
    "unit": "%",
    "lower": "95.0",
    "rounding": "limit_places",
}
APPEARANCE: dict[str, Any] = {
    "test": "Appearance",
    "method": "Visual inspection, ATM-0007 rev 2",
    "kind": "conforms",
    "unit": None,
    "value": None,
    "acceptance": "Clear to slightly opalescent, colourless to slightly yellow liquid",
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_stability_trend_shows_each_result_against_its_shelf_life_criterion(
    browser: Browser, frame_server: str, scheme: str
) -> None:
    page = open_frame(
        browser,
        frame_server,
        TREND_MODULE,
        STUDY,
        viewport={"width": 390, "height": 844},
        color_scheme=scheme,
        locale="en-US",
        bypass_csp=True,
    )
    listen(page, TREND)
    give(
        page,
        TREND,
        [
            reading(
                0,
                **PURITY,
                time_point="T0",
                elapsed_days=0,
                value=98.62,
                reported="98.6",
                outcome="pass",
            ),
            reading(3, **PURITY, value=96.41, reported="96.4", outcome="pass"),
            # 94.96% is reported as 95.0 and meets NLT 95.0%; 94.62% is 94.6, out of it.
            reading(6, **PURITY, value=94.96, reported="95.0", outcome="pass"),
            reading(9, **PURITY, value=94.62, reported="94.6", outcome="oos"),
            reading(6, **APPEARANCE, result="does_not_conform", outcome="oos"),
        ],
    )
    chart = page.get_by_role(
        "img", name="Purity (SEC) in % by scheduled time point, against NLT 95.0 %"
    )
    expect(chart).to_be_visible()
    expect(page.get_by_text("Shelf-life criterion: NLT 95.0 %")).to_be_visible()
    expect(page.get_by_text("A hollow diamond is out of specification.")).to_be_visible()
    table = page.get_by_role("table", name="Purity (SEC)")
    expect(table.get_by_role("columnheader")).to_have_text(
        ["Time point", "Pulled", "Value (%)", "Reportable", "Outcome", "Result"]
    )
    failed = table.get_by_role("row").filter(has_text="M9")
    expect(failed.get_by_role("cell")).to_have_text(
        ["Mar 8, 2020", "94.62", "94.6", "Out of specification", "STM-000009"]
    )
    passed = table.get_by_role("row").filter(has_text="M6")
    expect(passed.get_by_role("cell")).to_have_text(
        ["Mar 8, 2020", "94.96", "95.0", "Meets criterion", "STM-000006"]
    )
    expect(page.get_by_text("1 result is out of specification.", exact=False)).to_be_visible()
    accessible(page)
    series = page.get_by_role("combobox", name="Test series")
    series.select_option(label=f"Appearance · {APPEARANCE['method']} · conforms · 25 °C / 60% RH")
    expect(page.get_by_role("img")).to_have_count(0)
    expect(page.get_by_text(f"Shelf-life criterion: {APPEARANCE['acceptance']}")).to_be_visible()
    expect(page.get_by_role("columnheader")).to_have_text(
        ["Time point", "Pulled", "Conforms", "Outcome", "Result"]
    )
    expect(page.get_by_role("cell", name="Out of specification")).to_be_visible()
    accessible(page)
    page.context.close()


def investigation(number: int, measurement: int, **values: Any) -> dict[str, Any]:
    original = f"measurement-{measurement}"
    return {
        "hrid": f"STO-{number:06}",
        "values": {
            "original": original,
            "observed_by": "alice",
            "investigator": None,
            "resolution": None,
            "review": "recorded",
            **values,
        },
        "refs": {
            original: {"hrid": f"STM-{measurement:06}", "title": f"Purity (SEC) · M{measurement}"}
        },
        "people": {"alice": {"name": "Alice Ng"}, "bob": {"name": "Bob Osei"}},
    }


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_study_investigations_list_open_ones_first_with_their_conclusions(
    browser: Browser, frame_server: str, scheme: str
) -> None:
    page = open_frame(
        browser,
        frame_server,
        INVESTIGATIONS_MODULE,
        STUDY,
        viewport={"width": 390, "height": 844},
        color_scheme=scheme,
        locale="en-US",
        bypass_csp=True,
    )
    listen(page, INVESTIGATIONS)
    give(
        page,
        INVESTIGATIONS,
        [
            investigation(1, 3, investigator="bob", resolution="invalidated", review="signed_off"),
            investigation(2, 9, investigator="bob", resolution="confirmed", review="submitted"),
            investigation(3, 12),
        ],
        more=True,
    )
    rows = page.get_by_role("listitem")
    expect(rows).to_have_count(3)
    expect(rows.nth(0)).to_contain_text("Purity (SEC) · M9 · Open")
    expect(rows.nth(0)).to_contain_text(
        "STO-000002 · Submitted for review · Proposed: confirmed, the result stands · "
        "Observed by Alice Ng, investigated by Bob Osei"
    )
    expect(rows.nth(1)).to_contain_text("STO-000003 · Being investigated · No conclusion yet")
    expect(rows.nth(2)).to_contain_text("Purity (SEC) · M3 · Invalidated by an assignable cause")
    expect(rows.nth(2)).to_contain_text("STO-000001 · Signed off")
    page.get_by_role("button", name="Open STO-000002").press("Enter")
    assert page.evaluate("window.opened") == ["STO-000002"]
    page.get_by_role("button", name="Show more investigations").click()
    assert page.evaluate("window.pages") == 1
    accessible(page)
    give(page, INVESTIGATIONS, [])
    expect(page.get_by_role("status")).to_have_text(
        "No result of this study has been out of specification."
    )
    page.context.close()
