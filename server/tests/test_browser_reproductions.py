# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Running a run again, in real browsers. Reproduce exactly (ADR 0057): a run that fetched a
versioned record from its source, reproduced, fetches it again at another time. Its page says
it reproduced, what was compared and what wasn't, and when each run fetched the record. Try
again: a run that failed because its source was unavailable says so, and starts again from
the keyboard. A run whose agent's grant was revoked once it had finished keeps its results and
offers neither (ADR 0072). A reproduction of such a run names it as why it can't be
reproduced. The pages pass axe in both themes and fit a phone's width."""

import re
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from django.utils import timezone
from org_world import World
from playwright.sync_api import expect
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

from iki_server.audit import log as audit
from iki_server.audit.log import AgentInfo
from iki_server.audit.models import Agent
from iki_server.entities import services as entities
from iki_server.oauth.models import GrantRestriction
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


def unavailable(world: World) -> ActionRun:
    """A run on ABL1 that failed because UniProt wasn't answering, as a worker reports it (ADR
    0043): it wrote nothing. The test server gives runs no network access, so an action that
    reaches UniProt can't launch here; the test plugin's own action stands in for one."""
    admin = world.users["admin"]
    action = catalog.action("acme/protein.compute_properties")
    assert action is not None
    abl1 = entities.create(
        admin, "acme/protein.Protein", world.project, {"sequence": "MLEICLKLVG", "name": "ABL1"}
    ).entity
    run = runs.launch(admin, action, world.project, {"protein": [abl1.pk]}, {})
    error = {
        "code": "outside_service_unavailable",
        "message": "UniProt isn't answering right now. Try again in a few minutes.",
        "service": "UniProt",
        "retryable": True,
    }
    Job.objects.filter(run=run).update(state=JobState.FAILED, error=error)
    ActionRun.objects.filter(pk=run.pk).update(
        status=RunStatus.FAILED, error=error, finished_at=timezone.now()
    )
    return run


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_run_whose_source_was_unavailable_is_tried_again(
    open_as: Any, world: World, color_scheme: str
) -> None:
    failed = unavailable(world)
    page = open_as("admin", f"/runs/{failed.hrid}/", color_scheme)
    alert = page.get_by_role("alert").filter(has_text="was unavailable")
    expect(alert).to_contain_text("UniProt was unavailable when this ran. It changed no entities.")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    assert_clean(page)
    alert.get_by_role("button", name="Try again").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_text(re.compile(r"^Started RUN-\d+\.$"))).to_be_visible()
    made = ActionRun.objects.exclude(pk=failed.pk).get()
    expect(page.get_by_text(f"Started {made.hrid}.")).to_be_visible()
    assert page.url.endswith(f"/runs/{made.hrid}/")
    assert (made.action, made.params, made.status) == (failed.action, failed.params, "queued")
    assert list(made.inputs.values_list("entity_id", flat=True)) == list(
        failed.inputs.values_list("entity_id", flat=True)
    )


def revoke(world: World, run: ActionRun) -> None:
    """Makes the finished ``run`` one Claude asked for through the admin's grant, which the
    admin has revoked since."""
    grant = uuid4()
    identity = AgentInfo(client_id="c-81f3", client_name="Claude", grant=grant)
    agent = Agent.objects.create(key=identity.key(), **asdict(identity))
    now = timezone.now()
    ActionRun.objects.filter(pk=run.pk).update(agent=agent, started_at=now, finished_at=now)
    event = audit.record("oauth.consent_revoked", actor=world.users["admin"], agent=None)
    GrantRestriction.objects.create(grant=grant, event=event, narrowed=False)


def revoked_after(world: World) -> ActionRun:
    """A run on ABL1 whose grant was revoked once it had finished."""
    admin = world.users["admin"]
    action = catalog.action("acme/protein.compute_properties")
    assert action is not None
    abl1 = entities.create(
        admin, "acme/protein.Protein", world.project, {"sequence": "MLEICLKLVG", "name": "ABL1"}
    ).entity
    run = runs.launch(admin, action, world.project, {"protein": [abl1.pk]}, {})
    finished(run, fetched("2026-11-30T05:24:14Z"))
    revoke(world, run)
    return run


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_run_whose_grant_was_revoked_keeps_its_results_and_starts_nothing_more(
    open_as: Any, world: World, color_scheme: str
) -> None:
    run = revoked_after(world)
    page = open_as("admin", f"/runs/{run.hrid}/", color_scheme)
    note = page.get_by_role("status").filter(has_text="Grant revoked")
    expect(note).to_contain_text(
        re.compile(
            r"’s grant to Claude was revoked [^.]+\. Its results stay as recorded, under .+ "
            r"through Claude\. It can’t be retried or reproduced under that grant\. To run it "
            r"again, start a new run\."
        )
    )
    expect(page.get_by_role("region", name="Details")).to_contain_text("grant")
    expect(page.get_by_role("button", name="Reproduce exactly")).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("again"))).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    assert_clean(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_reproduction_names_the_run_whose_grant_was_revoked(
    open_as: Any, world: World, color_scheme: str
) -> None:
    first, again = reproduced(world)
    revoke(world, first)
    page = open_as("admin", f"/runs/{again.hrid}/", color_scheme)
    note = page.get_by_role("status").filter(has_text="Can’t be reproduced")
    expect(note).to_contain_text(
        re.compile(
            rf"This run reproduces {first.hrid}, which used access that was revoked [^.]+\. "
            r"To run it again, start a new run\."
        )
    )
    expect(page.get_by_text("Grant revoked", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Reproduce exactly")).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    assert_clean(page)
    note.get_by_role("link", name=first.hrid).focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("status").filter(has_text="Grant revoked")).to_be_visible()
    assert page.url.endswith(f"/runs/{first.hrid}/")
