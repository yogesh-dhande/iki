# ruff: noqa: F811 - shared Playwright fixtures are injected by name.
"""An action's declared launch checks, as the launch form says them in real browsers: as
it's filled in, before Start, and as Start refuses."""

import re
from typing import Any

import pytest
from first_party_dependencies import FIRST_PARTY, PLUGINS
from org_world import World
from playwright.sync_api import Route, expect
from test_browser import (  # noqa: F401 - fixtures
    PAGE_ERRORS,
    _orm_beside_playwright,
    assert_clean,
    browser,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.api.entities import field_out
from iki_server.entities import schema
from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_spec.validate import load_plugin

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

NAME = "iki/plasmid.record_plasmid_verification"
SAMPLE = "acme/protein.Sample"


@pytest.fixture(scope="module")
def verification() -> Any:
    loaded = load_plugin(PLUGINS / "plasmid", dependencies=FIRST_PARTY[PLUGINS / "plasmid"])
    assert loaded.plugin is not None, loaded.problems
    return loaded.plugin.actions[NAME.removeprefix("iki/plasmid.")]


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_the_servers_launch_checks_are_said_on_the_params_they_name(
    open_as: Any, world: World, verification: Any, color_scheme: str
) -> None:
    """Plasmid verification's own params and check messages, on the fixture plugin's types:
    a Sample stands in for the physical prep and a Protein for its alignment. The server's
    evaluation of the checks is tested with the run API; this is how the form says them."""
    admin = world.users["admin"]
    made = [
        entities.create(admin, SAMPLE, world.project, {"label": "Synthetic prep 7"}),
        entities.create(
            admin,
            "acme/protein.Protein",
            world.project,
            {"name": "Synthetic alignment", "sequence": "MKV"},
        ),
    ]
    prep, alignment = (Entity.objects.get(pk=m.entity.pk) for m in made)
    page = open_as("admin", "/projects/kinase-atlas/", color_scheme)
    page.set_viewport_size({"width": 390, "height": 844})
    base = page.request.get("/api/v1/actions/acme/protein.compute_properties").json()
    inputs = {i["name"]: i for i in base["inputs"]}
    action_out = {
        **base,
        "name": NAME,
        "plugin": "iki/plasmid",
        "label": verification.label,
        "description": verification.description,
        "inputs": [
            {**inputs["protein"], "name": "prep", "label": "Physical prep", "type": SAMPLE},
            {
                **inputs["protein"],
                "name": "alignment",
                "label": "Alignment",
                "optional": True,
                "description": verification.inputs["alignment"].description,
            },
        ],
        "params": [
            {
                **field_out(name, p, verification.plugin),
                "default": p.default,
                "min": p.min,
                "max": p.max,
                "min_length": p.min_length,
                "max_length": p.max_length,
                "pattern": p.pattern,
            }
            for name, p in verification.params.items()
        ],
        "params_schema": schema.for_params(verification.label, dict(verification.params)),
        "creates": [],
        "updates": [],
        "has_launch_checks": True,
    }
    checks = verification.checks
    sent: list[dict[str, Any]] = []
    checked: list[dict[str, Any]] = []

    def take(route: Route) -> None:
        route.fulfill(json={"items": [action_out], "next_cursor": None})

    def failed(body: dict[str, Any]) -> list[Any]:
        """The checks a launch fails, as the server reads them, by the inputs and params."""
        params = body["params"]
        if "alignment" not in body["inputs"] and params.get("report") is None:
            return [checks["evidence"]]
        if params.get("outcome") == "match" and not (params.get("override_reason") or "").strip():
            return [checks["override_verdict"]]
        return []

    def refuse(route: Route, failures: list[Any]) -> None:
        """As the server refuses a launch its checks fail: each message on its param."""
        route.fulfill(
            status=422,
            json={
                "type": "about:blank",
                "title": "Unprocessable Content",
                "status": 422,
                "detail": "Some inputs or params are invalid.",
                "code": "validation_failed",
                "errors": [
                    {"pointer": f"#/params/{c.param}", "detail": c.message} for c in failures
                ],
            },
        )

    def launch(route: Route) -> None:
        body = route.request.post_data_json
        assert isinstance(body, dict)
        sent.append(body)
        failures = failed(body)
        assert failures, "Only refusals are answered here."
        refuse(route, failures)

    def check(route: Route) -> None:
        """As the server answers the checks, read before Start and without queueing."""
        body = route.request.post_data_json
        assert isinstance(body, dict)
        checked.append(body)
        failures = failed(body)
        if failures:
            refuse(route, failures)
        else:
            route.fulfill(json={"ok": True})

    def settled() -> None:
        """Its 422s are the answers it expects: the console notes them, but nothing failed."""
        PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 422" not in e]
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth <= 1")
        assert_clean(page)

    page.route(re.compile(r"/api/v1/actions\?takes="), take)
    page.route(f"**/api/v1/actions/{NAME}/runs", launch)
    page.route(f"**/api/v1/actions/{NAME}/runs/check", check)
    page.goto(f"/projects/kinase-atlas/runs/new/?entities={prep.hrid}&action={NAME}")
    page.get_by_role("heading", level=2, name="Run an action").wait_for()
    page.get_by_role("combobox", name="Outcome").select_option("match")

    # Neither an alignment nor a report: said on the report as it's filled in, before Start,
    # heard politely, with focus left where it was and no summary.
    evidence = checks["evidence"].message
    report = page.locator('[aria-invalid="true"]')
    expect(report).to_have_count(1)
    expect(report).to_have_accessible_description(re.compile(re.escape(evidence)))
    expect(page.locator(".field-error", has_text=evidence)).to_be_visible()
    expect(page.locator('[role="status"]', has_text=evidence)).to_have_count(1)
    expect(page.locator('[aria-invalid="true"]:focus')).to_have_count(0)
    expect(page.get_by_role("alert")).to_have_count(0)
    assert sent == []
    assert checked[-1]["inputs"] == {"prep": str(prep.pk)}
    settled()

    # Start says it as it always did: the summary, and focus on the field.
    page.get_by_role("button", name="Start run").click()
    expect(page.get_by_role("alert")).to_contain_text("Check the highlighted fields.")
    focused = page.locator('[aria-invalid="true"]:focus')
    expect(focused).to_have_count(1)
    expect(focused).to_have_accessible_description(re.compile(re.escape(evidence)))
    expect(page.locator(".field-error", has_text=evidence)).to_be_visible()
    # Heard as focus moves to it, not again from the status.
    expect(page.locator('[role="status"]', has_text=evidence)).to_have_count(0)
    settled()

    # An alignment that reports differences, recorded as a match: said on the reason as soon
    # as it's chosen, and Start's message about evidence goes with its summary.
    picker = page.get_by_role("combobox", name=re.compile(r"^Alignment"))
    picker.fill(alignment.hrid)
    page.get_by_role("option", name=re.compile(alignment.hrid)).click()
    override = checks["override_verdict"].message
    reason = page.get_by_role("textbox", name=re.compile(r"^Reason for overriding the verdict"))
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_have_accessible_description(re.compile(re.escape(override)))
    expect(reason).not_to_be_focused()
    expect(page.get_by_text(evidence, exact=True)).to_have_count(0)
    expect(page.get_by_role("alert")).to_have_count(0)
    expect(page.locator('[role="status"]', has_text=override)).to_have_count(1)
    assert checked[-1]["inputs"] == {"prep": str(prep.pk), "alignment": str(alignment.pk)}
    assert len(sent) == 1
    settled()

    # Start, pressed anyway, refuses as before.
    page.get_by_role("button", name="Start run").click()
    expect(reason).to_be_focused()
    expect(page.get_by_role("alert")).to_contain_text("Check the highlighted fields.")
    expect(reason).to_have_accessible_description(re.compile(re.escape(override)))
    assert sent[-1]["inputs"] == {"prep": str(prep.pk), "alignment": str(alignment.pk)}
    settled()

    # Given a reason, the checks pass: the message and the summary go.
    reason.fill("The second report explains this discrepancy.")
    expect(reason).not_to_have_attribute("aria-invalid", "true")
    expect(page.get_by_text(override, exact=True)).to_have_count(0)
    expect(page.get_by_role("alert")).to_have_count(0)
    assert len(sent) == 2
    settled()
    page.unroute_all(behavior="wait")
