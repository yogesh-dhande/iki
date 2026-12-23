"""The off-database audit copy and the activity views read committed revisions."""

import csv
import hashlib
from datetime import datetime, timedelta
from io import StringIO
from typing import Any

import pytest
import test_bulk_imports as bulk
from activity_csv import exported_csv
from django.apps import apps
from django.db import connection, transaction
from django.db.migrations.state import ProjectState
from django.utils import timezone
from org_world import World
from test_agents import create, describe
from test_oauth import bearer, signed_in_token
from test_runs import world
from test_workers import keep_connection

from iki_server.audit import delivery, transport, views
from iki_server.audit.models import AuditEvent
from iki_server.core.postgresql import clock
from iki_server.entities import services
from iki_server.entities.models import Entity, Revision
from iki_server.oauth.models import Consent
from iki_server.plugins.operations import MigrateValues, SyncStates

__all__ = ["keep_connection", "world"]
pytestmark = pytest.mark.django_db


@pytest.fixture
def messages(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    logged: list[Any] = []
    monkeypatch.setattr(transport, "emit", lambda message, *args: logged.append(message))
    return logged


@pytest.mark.parametrize("rollback", [True, False])
@pytest.mark.parametrize("operation", ["edit", "migration", "states", "bulk"])
def test_only_committed_revisions_reach_the_stream(
    world: World,
    s3: Any,
    messages: list[Any],
    django_capture_on_commit_callbacks: Any,
    operation: str,
    rollback: bool,
) -> None:
    user = world.users["editor"]
    if operation == "bulk":
        run, _ = bulk.started(
            world,
            lambda file: bulk.lines(
                *(bulk.protein(seq, f"K{i}", file) for i, seq in enumerate(bulk.KINASES))
            ),
        )
    elif operation == "states":
        record = services.create(
            user, "acme/protein.Lot", world.project, {"label": "Sample"}
        ).entity
    else:
        record = services.create(
            user, "acme/protein.Protein", world.project, {"sequence": "MKV", "name": "First"}
        ).entity
    delivery.drain()
    messages.clear()
    before = clock.now()
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        if operation == "edit":
            assert isinstance(record, Entity)
            services.update(user, record, {"name": "Second"}, expected_revision=1)
            assert not AuditEvent.objects.filter(target_id=str(record.pk)).exists()
        elif operation == "states":
            state = ProjectState.from_apps(apps)
            with connection.schema_editor(atomic=False) as editor:
                SyncStates("Lot", "status", {"open": "in_review"}, [], []).database_forwards(
                    "acme__protein", editor, state, state
                )
        elif operation == "migration":
            state = ProjectState.from_apps(apps)
            migration = MigrateValues(
                "Protein",
                lambda row: {"name": "Second"},
                version="2.0",
                migration="0002_name",
                reason="Use the approved name",
            )
            with connection.schema_editor(atomic=False) as editor:
                migration.database_forwards("acme__protein", editor, state, state)
        else:
            assert bulk.finished(world, run)["status"] == "succeeded"
        assert not messages
        transaction.set_rollback(rollback)
    delivery.drain()
    logged = [m for m in messages if m["event"] != transport.CHECKPOINT]
    if rollback:
        assert not logged
    elif operation == "states":
        event = AuditEvent.objects.get(action="entity.state_changed")
        assert isinstance(record, Entity)
        change = Revision.objects.get(entity=record, number=2)
        assert before <= change.created_at <= event.occurred_at <= clock.now()
        assert change.project_name == event.project_name == world.project.name
        assert [m["audit_id"] for m in logged if "audit_id" in m] == [str(event.pk)]
        assert [m["count"] for m in logged if m["event"] == "revision.inserted"] == [1]
    elif operation == "bulk":
        assert not Revision.objects.filter(via="run", created_at__lt=before).exists()
        summaries = [m for m in logged if m["event"] == "revision.inserted"]
        assert len(summaries) == 2
        assert {m["entry"] for m in summaries} == {False, True}
        for summary in summaries:
            ids = (
                Revision.objects.filter(via="run", entity__registry__isnull=not summary["entry"])
                .order_by("pk")
                .values_list("pk", flat=True)
            )
            assert (
                not Revision.objects.filter(pk__in=ids)
                .exclude(
                    project_name=world.project.name, user_email=user.email, user_name=user.name
                )
                .exists()
            )
            assert summary["count"] == len(ids) == len(bulk.KINASES)
            assert summary["run_id"] == run["id"]
            assert (
                summary["revision_ids_sha256"]
                == hashlib.sha256(b"".join(i.bytes for i in ids)).hexdigest()
            )
    else:
        assert isinstance(record, Entity)
        change = Revision.objects.get(entity=record, number=2)
        (line,) = [m for m in logged if "revision_id" in m]
        assert line["event"] == "revision." + change.kind
        assert line["revision_id"] == str(change.pk)
        assert line["data"]["changed_fields"] == ["name"]
        if operation == "migration":
            event = AuditEvent.objects.get(action="entity.migrated")
            assert change.project_name == event.project_name == world.project.name
            assert before <= change.created_at <= event.occurred_at <= clock.now()
            assert [m.get("audit_id") for m in logged if m["event"] == event.action] == [
                str(event.pk)
            ]
        else:
            assert line["actor_id"] == str(user.pk)


@pytest.mark.usefixtures("s3")
def test_agent_and_grant_activity_page_and_export_include_revisions(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = world.users["admin"]
    client, tokens = signed_in_token(world, "admin")
    grant = Consent.objects.get(user=admin, client=client).grant
    describe(world, tokens["access_token"], "Lab")
    made = create(world, tokens["access_token"])
    _, other = signed_in_token(world, "admin")
    create(world, other["access_token"], "Other")
    revisions = set(Revision.objects.filter(agent__grant=grant).values_list("pk", flat=True))
    assert len(revisions) == 2
    expected = revisions | {AuditEvent.objects.get(action="project.updated").pk}
    auditor = world.browser("auditor")
    before = clock.now()
    monkeypatch.setattr(timezone, "now", lambda: before - timedelta(minutes=5))
    for params in (
        {"agent": client.client_id},
        {"grant": str(grant)},
        {"actor": str(admin.pk), "grant": str(grant)},
    ):
        exported = exported_csv(auditor, params)
        rows = list(csv.DictReader(StringIO(exported.decode())))
        assert {r["Event ID"] for r in rows} == {str(i) for i in expected}
        event = AuditEvent.objects.filter(action="audit.exported").latest("occurred_at")
        through = event.data["through"]
        assert before <= datetime.fromisoformat(through) <= event.occurred_at
        assert {r["Recorded through (UTC)"] for r in rows} == {through}
    monkeypatch.setattr(views, "PAGE_SIZE", 1)
    url = f"/admin/audit/?grant={grant}"
    found = []
    while url:
        page = auditor.get(url)
        event = page.context["events"][0][0]
        found.append(event.pk)
        older = page.context["older_query"]
        assert ("Older activity" in page.content.decode()) == bool(older)
        url = f"/admin/audit/?{older}" if older else ""
        assert len(found) <= len(expected)
    assert set(found) == expected
    page = world.browser("admin").get(f"/account/apps/grants/{grant}/")
    assert {e.pk for e, _ in page.context["events"]} == expected
    assert made["hrid"] in page.content.decode()


def test_a_revision_reads_as_what_was_done_to_which_record_beside_an_event(world: World) -> None:
    """The audit log and a person's grant history name a revision's action, its record
    and its number, and its ID as a revision's. An event beside it keeps its own."""
    admin = world.users["admin"]
    client, tokens = signed_in_token(world, "admin")
    token = tokens["access_token"]
    grant = Consent.objects.get(user=admin, client=client).grant
    made = create(world, token, **{"Iki-Agent-Model": "claude-opus-5-5"})
    edited = bearer(
        token,
        "PATCH",
        f"/entities/{made['id']}",
        {"values": {"name": "ABL1 kinase"}},
        {"If-Match": '"1"', "Iki-Agent-Model": "claude-opus-5-5"},
    )
    assert edited.status_code == 200, edited.content
    describe(world, token, "Kinases", **{"Iki-Agent-Model": "claude-opus-5-5"})
    revision = Revision.objects.get(entity_id=made["id"], number=2)
    event = AuditEvent.objects.get(action="project.updated", agent__grant=grant)
    edit = f"Edited a record: {made['hrid']}, revision 2"
    changed = "Changed a project: Kinase Atlas<"

    log = world.browser("auditor").get("/admin/audit/", {"grant": str(grant)}).content.decode()
    assert edit in log
    assert f"Created a record: {made['hrid']}, revision 1" in log
    assert changed in log
    assert f"<dt>Revision ID</dt><dd><code>{revision.pk}</code></dd>" in log
    assert f"<dt>Event ID</dt><dd><code>{event.pk}</code></dd>" in log
    # Who, through what, the same for both.
    through = f"{admin.name} ({admin.email}), through {client.display_name()}"
    assert log.count(through) == Revision.objects.filter(agent__grant=grant).count() + 1
    # Its own kind is one to filter by, apart from events.
    only = world.browser("auditor").get(
        "/admin/audit/", {"grant": str(grant), "action": "revision.edited"}
    )
    assert [e.pk for e, *_ in only.context["events"]] == [revision.pk]
    assert '<optgroup label="Record revisions">' in only.content.decode()

    mine = world.browser("admin").get(f"/account/apps/grants/{grant}/").content.decode()
    assert edit in mine
    assert changed in mine
    assert mine.count("says it’s claude-opus-5-5") == log.count(through)


def test_the_audit_log_names_people_and_projects_as_they_were_then(world: World) -> None:
    """After a rename, a row names who did it and the project by the names recorded then.
    Its details give today's, marked current, and the person's ID, which stays the same.
    A person's grant history gives the project's current name beside its recorded one."""
    admin = world.users["admin"]
    client, tokens = signed_in_token(world, "admin")
    grant = Consent.objects.get(user=admin, client=client).grant
    made = create(world, tokens["access_token"])
    describe(world, tokens["access_token"], "Kinases")
    then = f"{admin.name} ({admin.email}), through {client.display_name()}"
    project = world.project.name
    admin.name, admin.email = "Admin Renamed", "renamed@example.com"
    admin.save(update_fields=["name", "email"])
    world.project.name = "Kinase Atlas Renamed"
    world.project.save(update_fields=["name"])

    log = world.browser("auditor").get("/admin/audit/", {"grant": str(grant)}).content.decode()
    # The revisions, the record's and its registry entry's made through the project, and
    # the project's event alike.
    rows = Revision.objects.filter(agent__grant=grant).count() + 1
    assert rows == 3
    assert log.count(then) == rows
    assert log.count(f"· {project}\n") == rows
    assert log.count("<dt>Current name</dt><dd>Admin Renamed</dd>") == rows
    assert log.count("<dt>Current email</dt><dd>renamed@example.com</dd>") == rows
    assert log.count("<dt>Current project</dt><dd>Kinase Atlas Renamed</dd>") == rows
    assert log.count(f"<dt>Person ID</dt><dd><code>{admin.pk}</code></dd>") == rows

    mine = world.browser("admin").get(f"/account/apps/grants/{grant}/").content.decode()
    assert made["hrid"] in mine
    assert mine.count(f"· {project} (current name: Kinase Atlas Renamed)") == rows


@pytest.mark.usefixtures("s3")
def test_each_correction_explains_one_revision_in_activity_stream_and_csv(
    world: World, messages: list[Any], django_capture_on_commit_callbacks: Any
) -> None:
    import json

    from test_api_entities import api_as, patch
    from test_audit_trail import trail
    from test_review_pins import chosen, made

    chosen(world, "regulated_qc")
    ref = made(world, purity=90, run_on="2026-01-01")["id"]
    api = api_as(world, "editor")
    changes: dict[str, dict[str, Any]] = {
        "Rechecked the instrument sheet": {"values": {"purity": 91, "run_on": "2026-01-02"}},
        "Duplicate sample number": {"archived": True},
        "Sample number verified": {"archived": False},
    }
    delivery.drain()
    messages.clear()
    with django_capture_on_commit_callbacks(execute=True):
        for reason, change in changes.items():
            given = patch(
                api, ref, {**change, "reason": f" {reason} "}, api.get(f"/entities/{ref}")["ETag"]
            )
            assert given.status_code == 200, given.content
    delivery.drain()
    logged = [m for m in messages if m["event"] != transport.CHECKPOINT]
    author = world.users["editor"]
    recorded = author.name
    author.name = "Renamed editor"
    author.save(update_fields=["name"])
    auditor = world.browser("auditor")
    page = auditor.get("/admin/audit/", {"target": ref}).content.decode()
    csv_data = exported_csv(auditor, {"target": ref}).decode()
    rows = list(csv.DictReader(StringIO(csv_data)))
    fields = trail(api, ref)
    for number, reason in enumerate(changes, start=2):
        revision = Revision.objects.get(entity_id=ref, number=number)
        assert revision.reason == reason
        assert page.count(reason) == 1
        assert json.dumps(logged).count(reason) == 1
        (line,) = [m for m in logged if m.get("revision_id") == str(revision.pk)]
        assert line["data"]["reason"] == reason
        assert csv_data.count(reason) == 1
        (row,) = [r for r in rows if r["Event ID"] == str(revision.pk)]
        assert json.loads(row["Details"])["reason"] == reason
        assert row["Time (UTC)"] == revision.created_at.isoformat().replace("+00:00", "Z")
        assert row["Actor name"] == recorded
        assert row["Current actor name"] == author.name
        # Filtering to either corrected field must still explain the change.
        changed = [r for r in fields if r["Revision"] == str(number)]
        assert len(changed) == (2 if number == 2 else 1)
        for field in changed:
            assert field["Reason"] == reason
            assert field["Who"] == recorded
            assert field["When (UTC)"] == revision.created_at.strftime("%Y-%m-%d %H:%M:%S")
