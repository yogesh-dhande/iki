# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A deployment whose compute.yaml binds an environment to a Slurm cluster
(deployment_setups.with_slurm), in a real browser: Compute → Slurm says what runs there, on
what, charged to whom and what doesn't, and offers its Compute admins only what they can
change here; nobody else sees it. Signing reads as it does anywhere else. In Chromium, as
test_browser_deployment_setups explains."""

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from deployment_setups import with_slurm
from org_world import World
from playwright.sync_api import Browser, Page, Playwright, expect
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser_name,
    open_as,
    playwright,
    serving,
    world,
)
from test_browser_deployment_setups import SIGNATURE_IS, analyst, made
from test_signatures import LOT, ready

from iki_server.runs import catalog

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]


@pytest.fixture(scope="module")
def compute_file(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """The tests' compute, with colabfold on the `hpc1` cluster, here and in the server."""
    data = with_slurm(json.loads(Path(os.environ["IKI_COMPUTE_FILE"]).read_text()))
    path = tmp_path_factory.mktemp("compute") / "compute.json"
    path.write_text(json.dumps(data))
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("IKI_COMPUTE_FILE", str(path))
        catalog.compute.cache_clear()
        yield path
    catalog.compute.cache_clear()


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
    compute_file: Path,
) -> Iterator[Server]:
    with (
        django_db_blocker.unblock(),
        serving(
            tmp_path_factory, _s3_endpoint, _s3_bucket, IKI_COMPUTE_FILE=str(compute_file)
        ) as running,
    ):
        yield running


@pytest.fixture(scope="module")
def browser(playwright: Playwright) -> Iterator[Browser]:
    launched = playwright.chromium.launch()
    try:
        yield launched
    finally:
        launched.close()


def cell(row: Any, page: Page, column: str) -> Any:
    table = page.get_by_role("table").filter(has=page.get_by_role("columnheader", name=column))
    index = table.get_by_role("columnheader", name=column, exact=True).evaluate(
        "th => th.cellIndex"
    )
    return row.locator(":scope > td, :scope > th").nth(index)


def test_compute_slurm_says_what_runs_on_the_bound_cluster_and_offers_what_can_change(
    open_as: Any,
) -> None:
    page: Page = open_as("compute_admin", "/admin/compute/slurm/")
    cluster = page.get_by_role("region", name="hpc1", exact=True)
    cluster.wait_for()
    # No worker on its login node yet: its runs wait, and it says how to add one.
    expect(cluster.get_by_role("status").filter(has_text="No worker")).to_have_text(
        "No worker on its login nodes is online, so its runs wait. Make a Container token for "
        "hpc1 under Workers, and register a worker with it on a login node."
    )
    row = cluster.get_by_role("row").filter(has=page.get_by_role("rowheader", name="hpc-gpu"))
    expect(cell(row, page, "Partition")).to_contain_text("gpu")
    expect(cell(row, page, "Partition")).to_contain_text("QOS normal")
    expect(cell(row, page, "Default account")).to_have_text("rd-shared")
    expect(cell(row, page, "Time limit")).to_have_text("2 days")
    expect(cell(row, page, "Most one job may ask for")).to_contain_text("4 GPUs (80 GiB)")
    expect(cell(row, page, "Most one job may ask for")).to_contain_text("GPU type a100")
    # Its nodes reach no egress proxy: actions that reach the internet don't run there.
    expect(cell(row, page, "Internet")).to_have_text(
        "NoneActions that reach the internet don’t run here."
    )
    # Templates change only in compute.yaml; projects' accounts change here.
    page.get_by_text("change them there.", exact=False).wait_for()
    expect(cluster.get_by_role("button", name="Give a project an account")).to_be_visible()
    expect(cluster.get_by_role("button", name=re.compile("template", re.I))).to_have_count(0)
    assert_clean(page)

    # A project's Admin, who isn't a Compute admin, isn't shown it.
    other: Page = open_as("admin", "/admin/compute/slurm/")
    other.get_by_text("There’s nothing here, or you don’t have access to it.").wait_for()
    assert other.get_by_text("hpc1").count() == 0


def test_the_sign_dialog_reads_the_same_on_a_slurm_deployment(open_as: Any, world: World) -> None:
    ready(world)
    analyst(world)
    lot = made(world, LOT, {"label": "LOT 2611-B"})
    page: Page = open_as("editor", f"/entities/{lot.hrid}/")
    heading = page.get_by_role("heading", name="Signatures", exact=True)
    heading.wait_for()
    page.locator("section", has=heading).get_by_role("button", name="Sign: Authorship").click()
    dialog = page.get_by_role("alertdialog", name=f"Sign {lot.hrid}: Authorship")
    expect(dialog.get_by_text(re.compile("^Next, "))).to_have_text(
        f"Next, Test SSO asks you to sign in again. {SIGNATURE_IS}"
    )
    expect(dialog.get_by_role("button", name="Sign in again to sign")).to_be_enabled()
