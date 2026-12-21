"""Asking for a detached plugin's purge (ADR 0092): a dry run, a typed confirmation, a wait."""

import datetime as dt
import re
from collections.abc import Callable
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from org_world import World, build_world, post
from test_signatures import lab, lot, signed

from iki_server.audit.models import AuditEvent
from iki_server.entities import registry, services
from iki_server.entities.models import Entity, Tombstone
from iki_server.org import holds
from iki_server.org.services import Refused
from iki_server.plugins import purge
from iki_server.plugins.models import PluginPurge, PluginState

pytestmark = pytest.mark.django_db

__all__ = ["lab"]

PLUGINS = ("acme/dna", "acme/protein", "acme/prediction")


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def deployed(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Installs the fixture plugins as a lockfile would, some of them detached."""

    def deploy(*detached: str) -> None:
        found = {
            "plugins": [
                {
                    "name": name,
                    "state": "detached" if name in detached else "active",
                    "version": "1.0.0",
                    "sha": "a" * 40,
                }
                for name in PLUGINS
            ]
        }
        monkeypatch.setattr(registry, "installed", lambda: found)

    return deploy


def sequences(world: World) -> list[Any]:
    editor = world.users["editor"]
    made = [
        services.create(editor, "acme/dna.DNASequence", world.project, {"bases": bases}).entity
        for bases in ("ACGT", "GGCC")
    ]
    services.create(
        editor, "iki/core.Collection", world.project, {"name": "Plasmids", "members": [made[0].pk]}
    )
    return made


def test_the_dry_run_says_what_would_go_and_what_refers_to_it(
    world: World, deployed: Callable[..., None]
) -> None:
    sequences(world)
    deployed(*PLUGINS)
    found = purge.report("acme/dna")
    # The project's records, and their registry entries (ADR 0115).
    assert (found["entities"], found["entries"]) == (2, 2)
    assert found["types"] == [
        {"type": "acme/dna.DNASequence", "label": "DNA sequences", "count": 2}
    ]
    assert [(p["name"], p["held"]) for p in found["projects"]] == [(world.project.name, False)]
    assert [r["count"] for r in found["references"]] == [1]  # the collection's member


def test_purge_acknowledges_signed_and_locked_records_once_each(
    lab: World, deployed: Callable[..., None]
) -> None:
    ref = lot(lab)["id"]
    signed(lab, "editor", ref, "in_review")
    signed(lab, "admin", ref, "approved")
    signed(lab, "viewer", ref, "approved")
    plugin = "acme/protein"
    deployed(plugin)
    admin = lab.users["org_admin"]
    impact = purge.report(plugin)
    assert (impact["signed_records"], impact["locked_records"]) == (1, 1)
    with pytest.raises(Refused, match="Tick the box to confirm"):
        purge.request(admin, plugin, "Retention over", plugin)
    assert purge.pending(plugin) is None
    scheduled = purge.request(admin, plugin, "Retention over", plugin, acknowledge=True)
    assert scheduled.report["acknowledged"] is True
    event = AuditEvent.objects.get(action="plugin.purge_requested")
    assert event.data["signed_records"] == event.data["locked_records"] == 1
    assert event.data["acknowledged"] is True


SIGNATURES_BEFORE = (
    " The signatures stay, but once the records’ content and history are gone, "
    "Iki can’t check them."
)
SIGNATURES_AFTER = (
    " The signatures stay, but the records’ content and history are gone, so Iki can’t check them."
)
SIGNED_BOX = (
    "I understand that this deletes signed or locked records, and that Iki can’t check their "
    "signatures afterwards."
)
LOCKED_BOX = "I understand that this deletes locked records."
TICK_IT = "Tick the box to confirm that this deletes signed or locked records."


def shown_impact(page: str) -> str | None:
    """The report's paragraph on signed and locked records, if it has one."""
    found = re.search(r"<p>(\d+ of them (?:is|are|was|were) [^<]*)</p>", page)
    return found[1] if found else None


@pytest.mark.parametrize(
    ("signed_records", "locked_records", "before", "after"),
    [
        (0, 0, None, None),
        (
            1,
            0,
            f"1 of them is signed.{SIGNATURES_BEFORE}",
            f"1 of them was signed.{SIGNATURES_AFTER}",
        ),
        (
            4,
            0,
            f"4 of them are signed.{SIGNATURES_BEFORE}",
            f"4 of them were signed.{SIGNATURES_AFTER}",
        ),
        (0, 1, "1 of them is locked.", "1 of them was locked."),
        (0, 3, "3 of them are locked.", "3 of them were locked."),
        (
            4,
            1,
            f"4 of them are signed and 1 is locked. Some can be both.{SIGNATURES_BEFORE}",
            f"4 of them were signed and 1 was locked. Some may have been both.{SIGNATURES_AFTER}",
        ),
        (
            1,
            3,
            f"1 of them is signed and 3 are locked. Some can be both.{SIGNATURES_BEFORE}",
            f"1 of them was signed and 3 were locked. Some may have been both.{SIGNATURES_AFTER}",
        ),
    ],
)
def test_the_page_says_how_many_records_are_signed_or_locked(
    world: World,
    deployed: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    signed_records: int,
    locked_records: int,
    before: str | None,
    after: str | None,
) -> None:
    sequences(world)
    deployed(*PLUGINS)
    counted = purge.report
    monkeypatch.setattr(
        purge,
        "report",
        lambda plugin: {
            **counted(plugin),
            "signed_records": signed_records,
            "locked_records": locked_records,
        },
    )
    admin = world.browser("org_admin")
    page = admin.get("/admin/plugins/acme/dna/").content.decode()
    assert shown_impact(page) == before
    # The box is there only when something's signed or locked, and says which.
    assert ('name="acknowledge"' in page) == bool(signed_records or locked_records)
    assert (SIGNED_BOX in page) == bool(signed_records)
    assert (LOCKED_BOX in page) == bool(locked_records and not signed_records)

    # Scheduled, and its entities tombstoned, but its tables still there.
    scheduled = purge.request(
        world.users["org_admin"], "acme/dna", "Retention over", "acme/dna", acknowledge=True
    )
    for tombstoned_at in (None, timezone.now()):
        PluginPurge.objects.filter(pk=scheduled.pk).update(tombstoned_at=tombstoned_at)
        page = admin.get("/admin/plugins/acme/dna/").content.decode()
        assert "What the purge deletes" in page
        assert shown_impact(page) == before
        assert 'name="acknowledge"' not in page

    # Done: the deploy dropped its tables, and it's no longer installed.
    now = timezone.now()
    PluginPurge.objects.filter(pk=scheduled.pk).update(tombstoned_at=now, done_at=now)
    PluginState.objects.update_or_create(
        name="acme/dna", defaults={"state": "purged", "version": "1.0.0", "sha": "b" * 40}
    )
    installed = {n: p for n, p in registry.plugins().items() if n != "acme/dna"}
    monkeypatch.setattr(registry, "plugins", lambda: installed)
    page = admin.get("/admin/plugins/acme/dna/").content.decode()
    assert "What the purge deleted" in page
    assert shown_impact(page) == after
    assert 'name="acknowledge"' not in page


def test_an_earlier_report_without_the_counts_shows_none(
    world: World, deployed: Callable[..., None]
) -> None:
    sequences(world)
    deployed(*PLUGINS)
    scheduled = purge.request(world.users["org_admin"], "acme/dna", "Retention over", "acme/dna")
    earlier = {
        k: v
        for k, v in scheduled.report.items()
        if k not in ("signed_records", "locked_records", "acknowledged")
    }
    PluginPurge.objects.filter(pk=scheduled.pk).update(report=earlier)
    page = world.browser("org_admin").get("/admin/plugins/acme/dna/").content.decode()
    assert "2 DNA sequences" in page
    assert shown_impact(page) is None
    assert "signatures stay" not in page


def test_a_record_signed_after_the_page_was_opened_needs_the_box_ticked(
    lab: World, deployed: Callable[..., None]
) -> None:
    ref = lot(lab)["id"]
    plugin = "acme/protein"
    path = f"/admin/plugins/{plugin}/"
    deployed(plugin)
    admin = lab.browser("org_admin")
    opened = admin.get(path).content.decode()
    assert "Schedule the purge" in opened
    assert 'name="acknowledge"' not in opened

    # Attached again, signed for, and detached again before the form is sent.
    deployed()
    signed(lab, "editor", ref, "in_review")
    signed(lab, "admin", ref, "approved")
    signed(lab, "viewer", ref, "approved")
    deployed(plugin)

    sent = {"action": "purge", "reason": "Retention over", "confirm": plugin}
    refused = post(admin, path, sent)
    assert refused.status_code == 200
    page = refused.content.decode()
    # In the summary, which links to the box, and beside it.
    assert f'<li><a href="#id_acknowledge">{TICK_IT}</a></li>' in page
    assert f'<p class="field-error" id="id_acknowledge_error">{TICK_IT}</p>' in page
    box = re.search(r'<input type="checkbox"[^>]*>', page)
    assert box is not None
    assert 'aria-describedby="id_acknowledge_error"' in box[0]
    assert "checked" not in box[0]
    assert SIGNED_BOX in page
    impact = shown_impact(page)
    assert impact is not None and impact.startswith("1 of them is signed and 1 is locked.")
    assert purge.pending(plugin) is None

    # Ticked, it stays ticked when something else is refused.
    again = post(admin, path, {**sent, "acknowledge": "on", "confirm": "protein"})
    page = again.content.decode()
    assert "Type acme/protein to confirm." in page
    assert TICK_IT not in page
    box = re.search(r'<input type="checkbox"[^>]*>', page)
    assert box is not None and "checked" in box[0]

    assert post(admin, path, {**sent, "acknowledge": "on"}).status_code == 302
    scheduled = purge.pending(plugin)
    assert scheduled is not None
    assert scheduled.report["acknowledged"] is True


def test_only_a_detached_plugin_not_on_hold_can_be_purged(
    world: World, deployed: Callable[..., None]
) -> None:
    sequences(world)
    deployed()
    assert "isn’t detached" in (purge.why_not("acme/dna") or "")
    deployed(*PLUGINS)
    assert purge.why_not("acme/dna") is None
    hold = holds.place(world.users["org_admin"], world.project, "Case 24-117")
    assert purge.why_not("acme/dna") == (
        f"Some of its data is in {world.project.name}, which is on legal hold. It can be "
        "purged once the hold is released."
    )
    with pytest.raises(Refused, match="legal hold"):
        purge.request(world.users["org_admin"], "acme/dna", "Retention over", "acme/dna")
    holds.release(world.users["org_admin"], hold, reason="Matter resolved")
    assert purge.why_not("acme/dna") is None
    assert purge.why_not("nothing") == "There’s no plugin nothing installed."


def test_an_org_admin_schedules_it_with_a_reason_and_its_name(
    world: World, deployed: Callable[..., None], settings: Any
) -> None:
    sequences(world)
    deployed(*PLUGINS)
    admin = world.users["org_admin"]
    with pytest.raises(PermissionDenied):
        purge.request(world.users["admin"], "acme/dna", "Retention over", "acme/dna")
    with pytest.raises(Refused, match="Type acme/dna to confirm"):
        purge.request(admin, "acme/dna", "Retention over", "ACME/DNA")
    with pytest.raises(Refused, match="Say why"):
        purge.request(admin, "acme/dna", "  ", "acme/dna")

    settings.IKI_PURGE_WAIT = 30 * 86400
    scheduled = purge.request(
        admin, "acme/dna", "Retention of 10 years over; QA approved.", " acme/dna "
    )
    assert scheduled.run_after - timezone.now() > dt.timedelta(days=29, hours=23)
    assert scheduled.report["entities"] == 2
    with pytest.raises(Refused, match="already scheduled"):
        purge.request(admin, "acme/dna", "Again", "acme/dna")
    assert purge.pending("acme/dna") == scheduled

    purge.cancel(admin, scheduled)
    assert purge.pending("acme/dna") is None
    assert PluginPurge.objects.get().cancelled_by == admin
    events = AuditEvent.objects.filter(action__startswith="plugin.purge").order_by("occurred_at")
    assert [(e.action, e.actor, e.data["plugin"]) for e in events] == [
        ("plugin.purge_requested", admin, "acme/dna"),
        ("plugin.purge_cancelled", admin, "acme/dna"),
    ]
    assert events[0].data["entities"] == 2
    assert events[0].data["reason"] == "Retention of 10 years over; QA approved."


def test_the_plugins_page(world: World, deployed: Callable[..., None]) -> None:
    sequences(world)
    deployed(*PLUGINS)
    admin = world.browser("org_admin")
    listing = admin.get("/admin/plugins/").content.decode()
    assert "Detached" in listing
    page = admin.get("/admin/plugins/acme/dna/").content.decode()
    assert "<dt>Works with</dt><dd>Iki <code>&gt;=0.1</code></dd>" in page
    assert (
        '<dt><code>acme.com/owner</code></dt><dd class="preserve-lines">Molecular biology' in page
    )
    assert "x-acme-reviewed" not in page
    assert "What a purge would delete" in page
    assert "2 DNA sequences" in page
    assert "the 2 registry entries they’re records of" in page

    refused = post(
        admin, "/admin/plugins/acme/dna/", {"action": "purge", "reason": "Over", "confirm": "x"}
    )
    assert refused.status_code == 200
    assert "Type acme/dna to confirm." in refused.content.decode()
    made = post(
        admin,
        "/admin/plugins/acme/dna/",
        {"action": "purge", "reason": "Over", "confirm": "acme/dna"},
    )
    assert made.status_code == 302
    assert "Purge scheduled" in admin.get("/admin/plugins/acme/dna/").content.decode()
    assert "Purge on" in admin.get("/admin/plugins/").content.decode()
    cancelled = post(admin, "/admin/plugins/acme/dna/", {"action": "cancel"})
    assert cancelled.status_code == 302
    assert purge.pending("acme/dna") is None

    assert world.browser("auditor").get("/admin/plugins/").status_code == 403
    assert admin.get("/admin/plugins/nothing/").status_code == 404


# --- Once the wait is over -----------------------------------------------------------------


def due(world: World, deployed: Callable[..., None]) -> tuple[list[Any], PluginPurge]:
    made = sequences(world)
    deployed(*PLUGINS)
    scheduled = purge.request(world.users["org_admin"], "acme/dna", "Retention over", "acme/dna")
    PluginPurge.objects.filter(pk=scheduled.pk).update(run_after=timezone.now())
    return made, scheduled


def test_each_entity_leaves_a_tombstone_that_proves_what_it_was(
    world: World, deployed: Callable[..., None]
) -> None:
    made, scheduled = due(world, deployed)
    expected = {e.pk: purge.fingerprint(e, services.current_values(e)) for e in made}
    # Each record and its registry entry.
    assert purge.tombstone_due() == 4
    assert purge.tombstone_due() == 0
    stones = {t.entity_id: t for t in Tombstone.objects.filter(purge=scheduled)}
    assert set(stones) == set(expected) | {e.entry_id for e in made}
    assert {pk: t.content_sha256 for pk, t in stones.items() if pk in expected} == expected
    assert all(e.purged_at is not None for e in Entity.objects.filter(pk__in=expected))
    scheduled.refresh_from_db()
    assert scheduled.tombstoned_at is not None
    event = AuditEvent.objects.get(action="plugin.purge_tombstoned")
    assert event.data == {"plugin": "acme/dna", "entities": 4}
    with pytest.raises(Refused, match="already purged"):
        purge.cancel(world.users["org_admin"], scheduled)


def test_a_purged_entity_is_gone_but_named(world: World, deployed: Callable[..., None]) -> None:
    made, _ = due(world, deployed)
    purge.tombstone_due()
    api = world.browser("viewer")
    hrid = made[0].hrid
    gone = api.get(f"/api/v1/entities/{hrid}")
    assert gone.status_code == 410
    body = gone.json()
    assert body["code"] == "purged"
    assert body["detail"].startswith(f"{hrid} was purged on ")
    assert body["entity"]["hrid"] == hrid
    assert len(body["entity"]["content_sha256"]) == 64
    # It's in no list, and what referred to it still names it.
    listed = api.get("/api/v1/entities", {"project": str(world.project.pk)}).json()["items"]
    assert hrid not in {e["hrid"] for e in listed}
    (collection,) = [e for e in listed if e["type"] == "iki/core.Collection"]
    # Its member is the registry entry, purged with it.
    assert collection["refs"][str(made[0].entry_id)] == {
        "hrid": hrid,
        "title": hrid,
        "type": "acme/dna.DNASequence",
        "archived": False,
        "purged": True,
        "formerly": [],
        "code": None,
        "superseded": None,
        "relabelled": None,
    }
    # Outsiders aren't told it existed.
    assert world.browser("outsider").get(f"/api/v1/entities/{hrid}").status_code == 404
    with pytest.raises(Refused, match="was purged"):
        services.set_archived(world.users["editor"], Entity.objects.get(pk=made[0].pk), True)


def test_a_hold_placed_during_the_wait_stops_it(
    world: World, deployed: Callable[..., None]
) -> None:
    due(world, deployed)
    hold = holds.place(world.users["org_admin"], world.project, "Case 24-117")
    assert purge.tombstone_due() == 0
    assert not Tombstone.objects.exists()
    holds.release(world.users["org_admin"], hold, reason="Matter resolved")
    assert purge.tombstone_due() == 4


def test_a_purged_plugin_stays_on_record(world: World) -> None:
    admin = world.users["org_admin"]
    now = timezone.now()
    PluginState.objects.create(name="acme/lims", state="purged", version="2.1.0", sha="b" * 40)
    PluginPurge.objects.create(
        plugin="acme/lims",
        reason="Retention of 10 years over",
        report={
            "plugin": "acme/lims",
            "entities": 3,
            "types": [{"type": "acme/lims.Sample", "label": "Samples", "count": 3}],
            "projects": [],
            "references": [],
        },
        requested_by=admin,
        run_after=now,
        tombstoned_at=now,
        done_at=now,
    )
    browser = world.browser("org_admin")
    listing = browser.get("/admin/plugins/").content.decode()
    assert f"Purged on {now:%Y-%m-%d}" in listing
    page = browser.get("/admin/plugins/acme/lims/").content.decode()
    assert "What the purge deleted" in page
    assert "3 Samples" in page
    assert "Retention of 10 years over" in page
    assert "dropped its tables" in page
    assert "Schedule the purge" not in page
    assert "Cancel the purge" not in page
    again = post(browser, "/admin/plugins/acme/lims/", {"action": "cancel"})
    assert again.status_code == 200
    assert PluginPurge.objects.get().done_at == now
