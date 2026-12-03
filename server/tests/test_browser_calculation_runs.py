# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A record whose calculation is being worked out (ADR 0310), in each browser: its page
follows the run, and once it ends shows what it wrote, with no reload. A plasmid's map is
drawn from its annotation this way; the server's protein plugin declares a calculation, as
a lab's would, which weighs a protein from its sequence."""

from collections.abc import Iterator
from typing import Any

import pytest
from deployment_setups import declares_the_calculation
from iki_test_plugins import ensure_built
from org_world import World
from playwright.sync_api import expect
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    serving,
    world,
)
from test_calculations import _weighing
from test_workers import LOCAL, ROOMY

from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.runs import queue, workers
from iki_server.runs.models import ActionRun

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

#: What a page loaded once keeps until it's loaded again.
LOADED_ONCE = "window.__notReloaded = true"


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Server]:
    """The browser tests' server, its protein plugin declaring a calculation."""
    with django_db_blocker.unblock():
        plugins = ensure_built("calculation", declares_the_calculation)
        with serving(tmp_path_factory, _s3_endpoint, _s3_bucket, plugins) as running:
            yield running


def test_a_record_shows_what_its_calculation_wrote_once_the_run_ends(
    open_as: Any, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Declared in this process too, so making the record here starts its run.
    _weighing(monkeypatch)
    made = entities.create(
        world.users["editor"],
        "acme/protein.Protein",
        world.project,
        {"sequence": "MKVLAAGIVGLLLA", "name": "ABL1 kinase domain"},
    )
    protein = Entity.objects.get(pk=made.entity.pk)
    run = ActionRun.objects.get(inputs__entity_id=protein.pk)
    page = open_as("editor", f"/entities/{protein.hrid}/")
    note = page.get_by_role("status", name="Calculations")
    expect(note).to_contain_text("Its calculated values are being worked out again")
    expect(note).to_contain_text(f"{run.hrid} is working it out.")
    assert_clean(page)
    page.evaluate(LOADED_ONCE)

    # A worker weighs it: the page follows the run, and reads the record again as it ends.
    registration, _ = workers.create_registration(
        label="Pods", tier="backend", by=world.users["admin"], auto_approve=True
    )
    pod = workers.register(
        registration, name="pod-1", version="0.1.0", capacity=ROOMY, plugins=LOCAL
    )
    leased = queue.lease(pod)
    assert leased is not None
    job = leased[0]
    assert job.lease_token is not None
    queue.complete(
        pod,
        job.pk,
        job.lease_token,
        {
            "apiVersion": "iki/v1",
            "kind": "RunOutput",
            "updates": {
                "protein": [{"entity": str(protein.pk), "values": {"molecular_weight": 48_500}}]
            },
        },
    )
    expect(note).to_have_count(0)
    # 48,500 u, in its display unit and its own.
    expect(page.get_by_role("main")).to_contain_text("48.5 kDa (48,500 Da)")
    assert page.evaluate("window.__notReloaded") is True
    assert_clean(page)
