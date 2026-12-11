# ruff: noqa: F811 - shared Playwright fixtures are injected by name.
"""An action's declared launch checks, as the launch form says them in real browsers."""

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
    }
    checks = verification.checks
    sent: list[dict[str, Any]] = []

    def take(route: Route) -> None:
        route.fulfill(json={"items": [action_out], "next_cursor": None})

    def check(route: Route) -> None:
        """As the server answers a launch its checks refuse: each message on its param."""
        body = route.request.post_data_json
        assert isinstance(body, dict)
        sent.append(body)
        params = body["params"]
        failed = []
        if "alignment" not in body["inputs"] and params.get("report") is None:
            failed.append(checks["evidence"])
        elif params.get("outcome") == "match" and not (params.get("override_reason") or "").strip():
            failed.append(checks["override_verdict"])
        assert failed, "Only refusals are answered here."
        route.fulfill(
            status=422,
            json={
                "type": "about:blank",
                "title": "Unprocessable Content",
                "status": 422,
                "detail": "Some inputs or params are invalid.",
                "code": "validation_failed",
                "errors": [{"pointer": f"#/params/{c.param}", "detail": c.message} for c in failed],
            },
        )

    page.route(re.compile(r"/api/v1/actions\?takes="), take)
    page.route(f"**/api/v1/actions/{NAME}/runs", check)
    page.goto(f"/projects/kinase-atlas/runs/new/?entities={prep.hrid}&action={NAME}")
    page.get_by_role("heading", level=2, name="Run an action").wait_for()
    page.get_by_role("combobox", name="Outcome").select_option("match")
    assert_clean(page)

    # Neither an alignment nor a report: said on the report, which takes focus.
    page.get_by_role("button", name="Start run").click()
    evidence = checks["evidence"].message
    expect(page.get_by_role("alert")).to_contain_text("Check the highlighted fields.")
    focused = page.locator('[aria-invalid="true"]:focus')
    expect(focused).to_have_count(1)
    expect(focused).to_have_accessible_description(re.compile(re.escape(evidence)))
    expect(page.get_by_text(evidence, exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth <= 1")
    PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 422" not in e]
    assert_clean(page)

    # An alignment that reports differences, recorded as a match: said on the reason.
    picker = page.get_by_role("combobox", name=re.compile(r"^Alignment"))
    picker.fill(alignment.hrid)
    page.get_by_role("option", name=re.compile(alignment.hrid)).click()
    page.get_by_role("button", name="Start run").click()
    override = checks["override_verdict"].message
    reason = page.get_by_role("textbox", name=re.compile(r"^Reason for overriding the verdict"))
    expect(reason).to_be_focused()
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_have_accessible_description(re.compile(re.escape(override)))
    expect(page.get_by_text(evidence, exact=True)).to_have_count(0)
    assert sent[-1]["inputs"] == {"prep": str(prep.pk), "alignment": str(alignment.pk)}
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth <= 1")
    PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 422" not in e]
    assert_clean(page)
    page.unroute_all(behavior="wait")
