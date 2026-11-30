# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Reproduce exactly (ADR 0057), in real browsers: a run that fetched a versioned record from
its source, reproduced, fetches it again at another time. Its page says it reproduced, what
was compared and what wasn't, and when each run fetched the record. The page passes axe in
both themes and fits a phone's width."""

from types import SimpleNamespace
from typing import Any

import pytest
from org_world import World
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.entities import services as entities
from iki_server.runs import catalog, reuse
from iki_server.runs import services as runs
from iki_server.runs.models import ActionRun, Job, JobState, RunOutput, RunStatus

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
#: pUC19's lacZ alpha peptide, as its GenBank record (NCBI Nucleotide L09137.2) translates it.
LACZ_ALPHA = (
    "MTMITPSLHACRSTLEDPRVPSSNSLAVVLQRRDWENPGVTQLNRLAAHPPFASWRNSEEARTDRPSQQLRSLNGEWRLMRYF"
    "LLTHLCGISHRIWCTLSTICSDAA"
)


def fetched(at: str) -> dict[str, Any]:
    """An output creating pUC19's lacZ alpha peptide from NCBI's record of pUC19, version
    L09137.2, fetched at ``at``."""
    return {
        "apiVersion": "iki/v1",
        "kind": "RunOutput",
        "creates": [
            {
                "type": "acme/protein.Protein",
                "values": {"name": "pUC19 lacZ alpha", "sequence": LACZ_ALPHA},
                "origin": {
                    "source": "NCBI Nucleotide",
                    "id": "L09137",
                    "version": "L09137.2",
                    "url": "https://www.ncbi.nlm.nih.gov/nuccore/L09137.2",
                    "retrieved_at": at,
                },
            }
        ],
    }


def finished(run: ActionRun, document: dict[str, Any]) -> Job:
    """The run, ended with ``document`` as its output."""
    job = Job.objects.get(run=run)
    Job.objects.filter(pk=job.pk).update(state=JobState.SUCCEEDED)
    RunOutput.objects.create(job=job, run=run, document=document)
    ActionRun.objects.filter(pk=run.pk).update(status=RunStatus.SUCCEEDED)
    job.refresh_from_db()
    return job


def reproduced(world: World) -> tuple[ActionRun, ActionRun]:
    """A run, and its reproduction, which fetched the same record 12 seconds later."""
    admin = world.users["admin"]
    action = catalog.action("acme/protein.compute_properties")
    assert action is not None
    made = [
        entities.create(admin, "acme/protein.Protein", world.project, values).entity.pk
        for values in ({"sequence": "MKVL", "name": "ABL1"}, {"sequence": "MGSN", "name": "SRC"})
    ]
    (first, again) = runs.launch_each(admin, action, world.project, "protein", made, {}, {})
    finished(first, fetched("2026-11-30T05:24:14Z"))
    document = fetched("2026-11-30T05:24:26Z")
    job = finished(again, document)
    again.reproduces = first
    again.reproduction = reuse.compare(
        SimpleNamespace(environment_build=job.environment_build),  # type: ignore[arg-type]
        again,
        document,
    )
    again.save(update_fields=["reproduces", "reproduction"])
    return first, again


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_record_fetched_again_reproduces_and_says_when_each_was_fetched(
    open_as: Any, world: World, color_scheme: str
) -> None:
    first, again = reproduced(world)
    page = open_as("admin", f"/runs/{again.hrid}/", color_scheme, "UTC")
    note = page.get_by_role("status").filter(has_text="Reproduced")
    note.wait_for()
    text = note.text_content() or ""
    assert f"Its results are the same as {first.hrid}’s, in the same environment build." in text
    assert (
        "Compared: the records it creates and updates, the files it makes by their content, "
        "and its metrics. Not compared: its messages, and when it fetched each record from its "
        "source."
    ) in text
    assert "It fetched 1 record from its source again:" in text
    assert (
        f"NCBI Nucleotide L09137.2 at 30 Nov 2026, 05:24:26 UTC, where {first.hrid} fetched "
        "it at 30 Nov 2026, 05:24:14 UTC"
    ) in text
    assert "Didn’t reproduce" not in (page.locator("main").text_content() or "")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    assert_clean(page)
