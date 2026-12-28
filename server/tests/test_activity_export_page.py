"""What the audit log's page says of an activity CSV: each state, each reason there isn't a
file, and the way back to one."""

import html
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from activity_csv import PATH, ask, download
from browser import Browser, Response
from org_world import World, build_world, post

from iki_server.accounts.models import User
from iki_server.audit import exports, log
from iki_server.core.postgresql import clock
from iki_server.entities import record_exports
from iki_server.entities.models import EntityExport
from iki_server.org import holds
from iki_server.tasks.runner import Runner

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("s3")]

LOG = "/admin/audit/"
ASKED = datetime(2026, 12, 21, 17, 0, tzinfo=UTC)
READY = {
    "state": "ready",
    "done": 10_000,
    "size": 43_890_395,
    "sha256": "0" * 64,
    "finished_at": ASKED + timedelta(minutes=2),
    "expires_at": ASKED + timedelta(days=7, minutes=2),
}


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def auditor(world: World) -> Browser:
    browser = world.browser("auditor")
    browser.cookies["iki_time_zone"] = "America/Los_Angeles"
    return browser


def made(by: User, **values: Any) -> EntityExport:
    return EntityExport.objects.create(
        **{
            "requested_by": by,
            "via": "web",
            "format": record_exports.ACTIVITY,
            "selection": "Organization audit log",
            "search": {"tz": "America/Los_Angeles"},
            "entities": [],
            "name": "Organization audit log.csv",
            "created_at": ASKED,
            "background": True,
            **values,
        }
    )


def words(part: str) -> str:
    """The text a reader sees: no tags, one space between words."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", part)).split()).replace(" .", ".")


def state_of(response: Response) -> str:
    """The export's part of the page."""
    found = re.search(r'<section class="alert export-state.*?</section>', response.text, re.S)
    assert found, response.text
    return found[0]


@pytest.mark.parametrize("state", ["queued", "writing"])
def test_a_file_being_prepared_says_so_and_is_asked_for_again(
    world: World, auditor: Browser, state: str
) -> None:
    file = made(world.users["auditor"], state=state)
    address = f"/admin/audit/exports/{file.pk}/"
    page = auditor.get(address)
    shown = state_of(page)
    assert "Preparing your CSV" in words(shown)
    assert "It covers activity up to 21 Dec 2026, 09:00 PST." in words(shown)
    assert "This page will say when it’s ready. You can also leave and come back: " in words(shown)
    # No internal words, and nothing that counts what isn't counted.
    assert not re.search(r"queued|writing|snapshot|cutoff| 0 ", words(shown), re.I)
    assert f'data-refresh="{address}?state"' in shown
    assert "/download/" not in shown and "Export again" not in shown
    alone = auditor.get(address + "?state")
    assert state_of(alone) == shown and "<html" not in alone.text
    assert "no-store" in alone["Cache-Control"]


def test_a_ready_file_says_what_it_holds_and_until_when(world: World, auditor: Browser) -> None:
    file = made(world.users["auditor"], **READY)
    page = auditor.get(f"/admin/audit/exports/{file.pk}/")
    shown = state_of(page)
    assert words(shown) == (
        "Your CSV is ready 10,000 rows, 41.9 MB. It covers activity up to 21 Dec 2026, 09:00 PST. "
        "You can download it until 28 Dec 2026, 09:02 PST. Then it’s deleted. Download CSV"
    )
    assert f'href="/admin/audit/exports/{file.pk}/download/"' in shown
    assert "data-refresh" not in shown
    EntityExport.objects.update(done=1, size=900, search={"action": "project.created", "tz": "UTC"})
    assert (
        "1 row, 900 bytes. It covers activity up to 21 Dec 2026, 17:00 UTC that matches the "
        "filters below."
    ) in words(state_of(auditor.get(f"/admin/audit/exports/{file.pk}/")))


def test_a_file_a_legal_hold_keeps_says_why(world: World, auditor: Browser) -> None:
    past = clock.now() - timedelta(days=1)
    file = made(
        world.users["auditor"], **{**READY, "expires_at": past}, projects=[world.project.pk]
    )
    holds.place(world.users["org_admin"], world.project, "Keep these records.")
    shown = words(state_of(auditor.get(f"/admin/audit/exports/{file.pk}/")))
    assert "It was due to be deleted on" in shown
    assert "a project in it is on legal hold. It’s kept until the hold is released." in shown
    assert "Then it’s deleted" not in shown and "Download CSV" in shown
    assert "was due to be deleted on" in words(auditor.get(LOG).text)


@pytest.mark.parametrize(
    ("values", "said"),
    [
        (
            {"state": "failed", "error": "The CSV exceeds 78 GiB. Choose a shorter date range."},
            "Your CSV couldn’t be made The CSV exceeds 78 GiB. Choose a shorter date range.",
        ),
        (
            {**READY, "state": "expired"},
            "This CSV was deleted Files are kept for 7 days. Export again for a new one with the "
            "same filters.",
        ),
    ],
)
def test_without_a_file_the_same_one_can_be_asked_for_again(
    world: World, auditor: Browser, values: dict[str, Any], said: str
) -> None:
    log.record("project.created", project=world.project)
    file = made(world.users["auditor"], search={"action": "project.created", "tz": "UTC"}, **values)
    shown = state_of(auditor.get(f"/admin/audit/exports/{file.pk}/"))
    assert words(shown) == f"{said} Export again"
    assert "data-refresh" not in shown and "/download/" not in shown
    action = re.search(r'action="([^"]+)"', shown)
    assert action
    again = post(auditor, html.unescape(action[1]))
    assert again.status_code == 302
    fresh = auditor.get(again["Location"]).context["activity_export"]
    assert fresh.state == "ready" and fresh.search == file.search


def test_every_way_on_from_a_files_page_leads_to_the_log(world: World, auditor: Browser) -> None:
    from iki_server.audit import views

    for _ in range(views.PAGE_SIZE + 1):
        log.record("project.created", project=world.project)
    page = auditor.get(ask(auditor, action="project.created")).text
    main = page[page.index("<main") :]
    assert re.search(r'<form method="get" action="/admin/audit/"', main)
    links = [html.unescape(link) for link in re.findall(r'href="([^"]+)"', main)]
    assert not [link for link in links if link.startswith("?")]
    [older] = [link for link in links if "before=" in link]
    assert older.startswith(LOG + "?") and auditor.get(older).status_code == 200
    # The breadcrumb leads back too.
    crumbs = page[page.index('aria-label="Breadcrumb"') : page.index("<main")]
    assert 'href="/admin/audit/">Audit log</a>' in crumbs
    assert '<span aria-current="page">CSV</span>' in crumbs


def test_asking_while_three_are_being_prepared_says_to_wait(world: World, auditor: Browser) -> None:
    for _ in range(3):
        made(world.users["auditor"], state="queued", created_at=clock.now() - timedelta(minutes=5))
    log.record("project.created", project=world.project)
    # A short one is written at once, whatever is waiting.
    assert post(auditor, PATH + "?action=project.created").status_code == 302
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(record_exports, "INLINE", 0)
        refused = post(auditor, PATH + "?action=project.created")
    assert refused.status_code == 429 and refused["Retry-After"] == "60"
    said = words(refused.text)
    assert "Your CSV wasn’t started You already have 3 files being prepared" in said
    assert "Export again when one of them is ready." in said
    # The page it was asked from, with its filters, and the three to wait for.
    assert '<option value="project.created" selected>' in refused.text
    assert said.count("Being prepared") == 3
    assert "data-focus-on-load" in refused.text


def test_filters_that_cant_be_read_are_named_beside_the_problem(auditor: Browser) -> None:
    for page in (
        post(auditor, PATH + "?since=yesterday"),
        auditor.get(LOG, {"since": "yesterday"}),
    ):
        said = words(page.text)
        assert "There’s a problem From: Enter a valid date." in said
        assert "Correct the filters above, then select Apply." in said
        # It would ask with the same filters again.
        assert "Export as CSV" not in said
    assert post(auditor, PATH + "?since=yesterday").status_code == 400
    assert not EntityExport.objects.exists()


def test_without_file_storage_the_page_says_who_can_set_it_up(
    auditor: Browser, settings: Any
) -> None:
    settings.IKI_FILES_BUCKET = ""
    refused = post(auditor, PATH)
    assert refused.status_code == 503
    assert "Your CSV wasn’t started File storage isn’t set up" in words(refused.text)
    assert "Your administrator sets it up" in words(refused.text)


def test_a_download_that_isnt_there_shows_the_files_state(world: World, auditor: Browser) -> None:
    by = world.users["auditor"]
    for state, said in [
        ("queued", "Preparing your CSV"),
        ("failed", "Your CSV couldn’t be made"),
        ("expired", "This CSV was deleted"),
    ]:
        file = made(by, state=state, error="Ask for it again." if state == "failed" else "")
        refused = auditor.get(f"/admin/audit/exports/{file.pk}/download/")
        assert refused.status_code == 409
        assert said in words(state_of(refused))


def test_a_file_with_comments_no_longer_readable_can_be_made_without_them(
    world: World, auditor: Browser
) -> None:
    file = made(world.users["auditor"], **READY)
    EntityExport.objects.update(references=[file.pk])  # no record of theirs
    refused = auditor.get(f"/admin/audit/exports/{file.pk}/download/")
    assert refused.status_code == 409
    assert words(state_of(refused)) == (
        "You can’t download this CSV It includes comments on a record you can no longer read. "
        "Export again for a file without them. Export again"
    )


def test_someone_who_lost_the_role_or_never_asked_gets_a_page(world: World) -> None:
    file = made(world.users["org_admin"], **READY)
    address = f"/admin/audit/exports/{file.pk}/"
    for principal, status, said in [
        ("org_admin", 403, "You don’t have access to this page"),
        ("auditor", 404, "There’s nothing at this address."),
    ]:
        for url in (address, address + "?state", address + "download/"):
            refused = world.browser(principal).get(url)
            assert refused.status_code == status
            assert said in words(refused.text)


def test_the_log_lists_the_auditors_files_until_they_are_deleted(
    world: World, auditor: Browser
) -> None:
    by = world.users["auditor"]
    assert "Your CSV files" not in auditor.get(LOG).text
    now = clock.now()
    made(world.users["org_admin"], **READY)
    made(by, **{**READY, "state": "expired"}, created_at=now)
    made(by, state="failed", created_at=now - record_exports.KEPT - timedelta(hours=1))
    assert "Your CSV files" not in auditor.get(LOG).text
    ready = made(
        by,
        **{**READY, "expires_at": now + timedelta(days=1)},
        created_at=now - timedelta(days=6),
        search={
            "project": str(world.project.pk),
            "action": "project.created",
            "since": "2026-12-01",
            "tz": "Europe/London",
        },
    )
    failed = made(by, state="failed", error="Ask for it again.", created_at=now)
    page = auditor.get(LOG)
    said = words(page.text)
    assert (
        "What: Created a project · Project: Kinase Atlas · From: 1 Dec 2026 (Europe/London)" in said
    )
    assert "10,000 rows, 41.9 MB · will be deleted on" in said
    assert said.count("Couldn’t be made") == 1
    assert [file.pk for file, _ in page.context["files"]] == [failed.pk, ready.pk]
    # On a file's own page it isn't listed twice.
    own = auditor.get(f"/admin/audit/exports/{ready.pk}/")
    assert [file.pk for file, _ in own.context["files"]] == [failed.pk]
    assert "Your other CSV files" in own.text


def test_the_list_takes_as_many_queries_however_many_files_it_holds(world: World) -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from iki_server.audit.filters import described

    by = world.users["auditor"]
    counts = []
    for _ in range(2):
        for project in (world.project, world.archived):
            made(by, **READY, search={"project": str(project.pk), "tz": "UTC"})
        with CaptureQueriesContext(connection) as queries:
            described([file.search or {} for file in exports.kept(by)])
        counts.append(len(queries))
    assert counts[0] == counts[1]


def test_asking_by_address_leads_to_the_log_with_its_filters(auditor: Browser) -> None:
    """As signing in again after asking does."""
    back = auditor.get(PATH + "?action=project.created&tz=UTC")
    assert back.status_code == 302
    assert back["Location"] == LOG + "?action=project.created&tz=UTC"
    assert auditor.get(PATH)["Location"] == LOG


def test_a_background_file_goes_from_prepared_to_ready_at_its_address(
    world: World, auditor: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    log.record("project.created", project=world.project)
    monkeypatch.setattr(record_exports, "INLINE", 0)
    url = ask(auditor, action="project.created")
    assert "data-refresh" in state_of(auditor.get(url + "?state"))
    assert Runner(queues=["default"]).run_ready() == 1
    alone = state_of(auditor.get(url + "?state"))
    assert "data-refresh" not in alone and "1 row," in words(alone)
    assert download(auditor, url)
