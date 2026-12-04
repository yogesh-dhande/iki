# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Instrument collection rules in real browsers (row 62ak): a project's Admin makes a rule
for the plate reader in Lab 3 from the project's Files tab, then moves its effective date
to the start of the month, which keeps its approval. A Compute admin approves its source
under Compute → Workers; the Admin reads the dry run, runs another, starts collecting and
stops again. A file nothing matched is linked to its sample by hand, beside a later version
of another and a file that changed at the source. Each page passes axe, keeps its targets
24 pixels at least, fits a phone's width, and holds still once it's shown."""

import hashlib
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Page, expect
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
from test_notebook_entries import fixture_file

from iki_server.audit.models import AuditEvent
from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.files import instrument_collection
from iki_server.files.collection_config import CollectionRuleConfig
from iki_server.files.collection_models import (
    Collection,
    CollectionAcquisition,
    CollectionFlag,
    CollectionLink,
    CollectionPreviewEntry,
    CollectionRule,
    CollectionSource,
)
from iki_server.runs import workers
from iki_server.runs.models import Worker, WorkerAdmission

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
SAMPLE = "acme/protein.Sample"
FOLDER = "D:\\Exports\\Plates"
TWO_FRAMES = "() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))"


def collector(world: World) -> Worker:
    """The plate reader PC's collector in Lab 3, approved for the team's projects."""
    token, _ = workers.create_registration(
        label="Lab 3 plate readers",
        tier="self_hosted",
        by=world.users["compute_admin"],
        scope=workers.make_scope([world.team.pk], []),
        labels=["plates"],
        collection_only=True,
    )
    worker = Worker.objects.create(
        name="Reader 12 PC",
        tier="self_hosted",
        collection_only=True,
        registration=token,
        admission=WorkerAdmission.APPROVED,
        key_fingerprint="q3J8mZp1Xc7Vb2Nw5Ty9Rk4Lh6Gd0Fs8Ae3Uo1Ii7Pe",
        hostname="LAB3-PR12",
        operating_system="windows",
        version="0.9.2",
        labels=["plates"],
    )
    worker.teams.set([world.team])
    return worker


def rule(world: World, pc: Worker, **config: Any) -> CollectionRule:
    return instrument_collection.configure(
        world.project,
        world.users["admin"],
        CollectionRuleConfig.model_validate(
            {
                "instrument": "Plate reader 12",
                "folder": FOLDER,
                "worker_id": str(pc.pk),
                "include": ["**/*.csv"],
                "effective_from": "2026-11-01T08:00:00Z",
                "grouping": {"by": "folder"},
                "linking": {"content_field": "plate_id", "entity_type": SAMPLE},
                **config,
            }
        ),
    )


def fits(page: Page) -> None:
    for width, height in [(390, 844), (1440, 900)]:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate(TWO_FRAMES)
        assert page.evaluate(NO_SIDEWAYS_SCROLL), (width, height)
    page.set_viewport_size({"width": 1440, "height": 900})


def big_enough(page: Page, *names: str) -> None:
    """WCAG 2.5.8: each control is a 24 pixel target at least."""
    for name in names:
        box = page.get_by_role("button", name=name, exact=True).first.bounding_box()
        assert box is not None and box["width"] >= 24 and box["height"] >= 24, (name, box)


def holds_still(page: Page, name: str) -> None:
    """Once shown, the page's last section stays where it was drawn: nothing read late
    pushes it down."""
    last = page.get_by_role("heading", name=name, exact=True)
    last.wait_for()
    drawn = last.bounding_box()
    page.evaluate(TWO_FRAMES)
    page.wait_for_timeout(300)
    assert last.bounding_box() == drawn


def test_an_admin_makes_a_rule_and_moves_its_date_without_losing_approval(
    open_as: Any, world: World
) -> None:
    pc = collector(world)
    page = open_as("admin", f"/projects/{world.project.slug}/files/", "dark")
    page.get_by_role("navigation", name="Files").get_by_role(
        "link", name="Collection rules"
    ).click()
    rules = page.get_by_role("region", name="Collection rules")
    expect(rules).to_contain_text("No rules yet.")
    assert_clean(page)
    rules.get_by_role("link", name="New rule").click()

    form = page.get_by_role("region", name="New collection rule")
    form.get_by_role("button", name="Make rule").click()
    instrument = form.get_by_role("textbox", name="Instrument")
    expect(instrument).to_be_focused()
    expect(form.get_by_text("Name the instrument.")).to_be_visible()
    instrument.fill("Plate reader 12")
    form.get_by_role("combobox", name="Collector").select_option(value=str(pc.pk))
    form.get_by_role("textbox", name="Folder").fill(FOLDER)
    form.get_by_role("textbox", name="Files to collect").fill("**/*.csv")
    form.get_by_role("textbox", name="Files to leave (optional)").fill("**/qc-*.csv")
    form.get_by_role("radio", name="All files: those already there too").check()
    form.get_by_role("radio", name="Are in the same folder").check()
    form.get_by_role("radio", name="A record in this project").check()
    form.get_by_role("combobox", name="Record type").select_option(value=SAMPLE)
    form.get_by_role("combobox", name="Found in the file as").select_option(label="Plate ID")
    fits(page)
    assert_clean(page)
    form.get_by_role("button", name="Make rule").click()

    expect(page.get_by_text("Made a rule for Plate reader 12.")).to_be_visible()
    made = CollectionRule.objects.get()
    expect(page).to_have_url(re.compile(f"/files/collection/{made.pk}/$"))
    summary = page.get_by_role("region", name="Plate reader 12", exact=True)
    expect(summary).to_contain_text("Waiting for a Compute admin to approve it.")
    start = summary.get_by_role("button", name="Start")
    expect(start).to_have_attribute("aria-disabled", "true")
    expect(start).to_have_accessible_description("A Compute admin approves the source first.")
    holds_still(page, "Editions")
    fits(page)
    assert_clean(page)

    # Approved since; its date moves to the start of the month, which keeps the approval.
    instrument_collection.set_state(made.pk, 1, world.users["compute_admin"], "approve")
    summary.get_by_role("link", name="Edit").click()
    form = page.get_by_role("region", name="Edit Plate reader 12")
    form.get_by_role("radio", name="From a date and time").check()
    when = form.get_by_label("Effective from")
    when.fill("2026-11-01T08:00")
    expect(form.get_by_text("This changes its source.")).to_have_count(0)
    assert_clean(page)
    form.get_by_role("button", name="Save edition").click()
    expect(page.get_by_text("Saved edition 2 of Plate reader 12.")).to_be_visible()
    made.refresh_from_db()
    assert made.version == 2 and made.approved_at is not None
    assert made.versions.get(version=2).config["effective_from"].startswith("2026-11-01")
    editions = page.get_by_role("region", name="Editions")
    expect(editions.get_by_role("row")).to_have_count(3)
    page.context.close()


def test_a_compute_admin_approves_the_source_and_the_admin_runs_it(
    open_as: Any, world: World
) -> None:
    pc = collector(world)
    made = rule(world, pc)
    page = open_as("compute_admin", "/admin/compute/workers/")
    card = page.get_by_role("region", name="Collection rules to approve")
    card.get_by_role("button", name=f"Approve Plate reader 12 in {world.project.name}").click()
    dialog = page.get_by_role("alertdialog", name="Approve Plate reader 12’s source?")
    expect(dialog).to_contain_text(FOLDER)
    expect(dialog).to_contain_text("Reader 12 PC")
    assert_clean(page)
    dialog.get_by_role("button", name="Approve").click()
    expect(card).to_contain_text("No collection rules are waiting for approval.")
    made.refresh_from_db()
    assert made.approved_at is not None and made.preview_id is not None
    page.context.close()

    # What the collector found on its dry run.
    plate = entities.create(world.users["admin"], SAMPLE, world.project, {"label": "Plate 12"})
    hrid = Entity.objects.get(pk=plate.entity.pk).hrid
    for path, modified, linked in [
        ("2026-10/Plate-000003.csv", datetime(2026, 10, 3, tzinfo=UTC), None),
        ("2026-11/Plate-000012.csv", datetime(2026, 11, 2, tzinfo=UTC), plate.entity.pk),
    ]:
        CollectionPreviewEntry.objects.create(
            rule=made,
            preview=made.preview_id,
            path_key=hashlib.sha256(path.encode()).hexdigest(),
            relative_path=path,
            size=2048,
            complete=True,
            modified_at=modified,
            acquisition=path.split("/")[0],
            entity_id=linked,
        )
    CollectionRule.objects.filter(pk=made.pk).update(preview_at=datetime.now(UTC))

    page = open_as("admin", f"/projects/{world.project.slug}/files/collection/{made.pk}/")
    dry = page.get_by_role("region", name="Dry run")
    expect(dry.get_by_role("status")).to_contain_text("1 file on or after Nov 1, 2026")
    expect(dry.get_by_role("status")).to_contain_text("1 file before it wouldn’t.")
    row = dry.get_by_role("row", name="2026-11/Plate-000012.csv")
    expect(row.get_by_role("link", name=hrid)).to_be_visible()
    expect(dry.get_by_role("row", name="2026-10/Plate-000003.csv")).to_contain_text("No match")
    big_enough(page, "Start", "Dry run")
    holds_still(page, "Editions")
    fits(page)
    assert_clean(page)

    page.get_by_role("button", name="Dry run").click()
    expect(
        page.get_by_text("Asked the collector for Plate reader 12 for a dry run.")
    ).to_be_visible()
    expect(dry.get_by_role("status")).to_contain_text("The collector is still listing the folder.")

    page.get_by_role("button", name="Start").click()
    expect(page.get_by_text("Started collecting for Plate reader 12.")).to_be_visible()
    summary = page.get_by_role("region", name="Plate reader 12", exact=True)
    expect(summary).to_contain_text("Starting")
    expect(summary).to_contain_text("Waiting for its collector’s first report")
    assert_clean(page)

    summary.get_by_role("button", name="Stop").click()
    stop = page.get_by_role("alertdialog", name="Stop collecting for Plate reader 12?")
    expect(stop).to_contain_text(FOLDER)
    stop.get_by_role("button", name="Stop").click()
    expect(
        page.get_by_text("Stopped collecting for Plate reader 12. What it collected stays.")
    ).to_be_visible()
    made.refresh_from_db()
    assert made.started_at is None
    assert [e.action for e in AuditEvent.objects.filter(target_id=str(made.pk)).order_by("id")][
        -4:
    ] == [
        "collection.rule_approve",
        "collection.rule_preview",
        "collection.rule_start",
        "collection.rule_stop",
    ]
    page.context.close()


def file_name(item: Collection) -> str:
    assert item.file is not None
    return item.file.name


def collected(
    made: CollectionRule, pc: Worker, world: World, path: str, sha: str, **fields: Any
) -> Collection:
    source, _ = CollectionSource.objects.get_or_create(
        rule=made,
        path_key=hashlib.sha256(path.encode()).hexdigest(),
        defaults={
            "folder": FOLDER,
            "relative_path": path,
            "observed_at": datetime.now(UTC),
            "current_sha256": sha * 64,
        },
    )
    acquisition, _ = CollectionAcquisition.objects.get_or_create(
        rule=made,
        key_digest=hashlib.sha256(path.split("/")[0].encode()).hexdigest(),
        defaults={"folder": FOLDER, "key": path.split("/")[0]},
    )
    file = fixture_file(world, "text/csv", sha)
    return Collection.objects.create(
        source=source,
        edition=made.versions.get(version=made.version),
        worker=pc,
        sha256=sha * 64,
        size=12,
        source_modified_at=datetime(2026, 11, 2, 9, 15, tzinfo=UTC),
        observed_at=datetime.now(UTC),
        first_seen_at=datetime(2026, 11, 2, 9, 15, 5, tzinfo=UTC),
        collected_at=datetime.now(UTC),
        file=file,
        acquisition=acquisition,
        **fields,
    )


def test_an_unmatched_file_is_linked_to_its_sample_by_hand(open_as: Any, world: World) -> None:
    pc = collector(world)
    made = rule(world, pc)
    instrument_collection.set_state(made.pk, 1, world.users["compute_admin"], "approve")
    instrument_collection.set_state(made.pk, 1, world.users["admin"], "start")
    unmatched = collected(made, pc, world, "2026-11-02/Plate-000014.csv", "a")
    first = collected(made, pc, world, "2026-11-02/Plate-000015.csv", "b")
    later = collected(made, pc, world, "2026-11-02/Plate-000015.csv", "c", original=first)
    CollectionFlag.objects.create(
        source=first.source,
        edition=first.edition,
        worker=pc,
        kind="changed",
        previous_sha256="b" * 64,
        observed_sha256="c" * 64,
        observed_at=datetime(2026, 11, 3, 10, 0, tzinfo=UTC),
    )
    plate = entities.create(world.users["admin"], SAMPLE, world.project, {"label": "Plate 14"})
    hrid = Entity.objects.get(pk=plate.entity.pk).hrid
    for item in (first, later):
        CollectionLink.objects.create(collection=item, entity_id=plate.entity.pk)

    page = open_as("admin", f"/projects/{world.project.slug}/files/collection/{made.pk}/")
    files = page.get_by_role("region", name="Collected files")
    later_row = files.get_by_role("row", name=file_name(later))
    expect(later_row).to_contain_text("Later version")
    expect(later_row.get_by_role("link", name="Original")).to_have_attribute(
        "href", f"/files/{first.file_id}/"
    )
    flags = page.get_by_role("region", name="Changes at the source")
    flag = flags.get_by_role("row", name="2026-11-02/Plate-000015.csv")
    expect(flag).to_contain_text("b" * 64)
    expect(flag).to_contain_text("c" * 64)
    holds_still(page, "Editions")
    fits(page)
    assert_clean(page)

    # It's kept in the address: the box shows it once the address has it.
    unmatched_only = files.get_by_role("checkbox", name="Unmatched only")
    unmatched_only.click()
    expect(unmatched_only).to_be_checked()
    expect(page).to_have_url(re.compile(r"\?show=unmatched$"))
    expect(files.get_by_role("row")).to_have_count(2)
    big_enough(page, f"Link {file_name(unmatched)}")
    files.get_by_role("button", name=f"Link {file_name(unmatched)}").click()
    dialog = page.get_by_role("alertdialog", name=f"Link {file_name(unmatched)}")
    picker = dialog.get_by_role("combobox", name="Record or run")
    picker.fill(hrid[:4])
    dialog.get_by_role("option", name=hrid).first.click()
    assert_clean(page)
    dialog.get_by_role("button", name="Link", exact=True).click()
    expect(page.get_by_text(f"Linked {file_name(unmatched)} to {hrid}.")).to_be_visible()
    expect(files).to_contain_text("Every file it collected is linked to a record or run.")
    link = CollectionLink.objects.get(collection=unmatched)
    assert link.entity_id == plate.entity.pk
    event = AuditEvent.objects.get(action="collection.linked", target_id=str(unmatched.pk))
    assert event.actor == world.users["admin"]

    # The acquisition's link narrows the list to its files.
    unmatched_only.click()
    expect(unmatched_only).not_to_be_checked()
    files.get_by_role("link", name="Only acquisition 2026-11-02").first.click()
    expect(page).to_have_url(re.compile(f"acquisition={unmatched.acquisition_id}$"))
    expect(files).to_contain_text("2026-11-02 only.")
    page.context.close()
