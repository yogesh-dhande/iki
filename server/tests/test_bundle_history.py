"""A bundle carries its records' audit events (ADR 0378). The importing deployment keeps them
as the source's provenance, byte for byte as signed, in a table of their own: never in its
audit log, which isn't backdated."""

import contextlib
import datetime as dt
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from api_client import Api, problem
from django.core.management import CommandError, call_command
from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from org_world import World
from test_bundle_imports import SOURCE, applied, bundle_of, made_at, upload, world
from test_signatures import provider

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export, members
from iki_server.bundles.models import BundleImport, ImportedEvent
from iki_server.entities import comments, services
from iki_server.entities.models import (
    CommentAnchor,
    CommentMessage,
    CommentThread,
    Entity,
    Revision,
)
from iki_server.org.models import ProjectRole
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db
__all__ = ["world"]

PREP = "Plasmid prep for pKD46"
#: pKD46's start: the bases don't matter here, only that it's a plasmid record.
BASES = "TCGCGCGTTTCGGTGATGACGGTGAAAACCTCTGACACATGCAGCTCCCGGAGACGGTCACAGC"
QUESTION = "The miniprep kit's lot number is missing from this prep. Which lot was it?"
ANSWER = "QIAprep Spin Miniprep, lot 172045881."
EDITED = "QIAprep Spin Miniprep kit, lot 172045881 (opened 2026-11-30)."


def reviewer() -> User:
    """A reviewer at the source, whom nobody here is: the import makes her a placeholder."""
    return User.objects.create_user("maria.chen@lab-a.example", "Maria Chen")


def plasmid(world: World) -> Entity:
    made = services.create(
        world.users["editor"], "acme/dna.Plasmid", world.project, {"name": PREP, "bases": BASES}
    ).entity
    return cast("Entity", made)


def discussed(world: World, prep: Entity) -> tuple[CommentThread, CommentMessage]:
    """At the source: the reviewer asks for the kit's lot number; the prep's author answers,
    mentioning her, then corrects the answer; she resolves the thread."""
    maria = reviewer()
    world.project.memberships.create(user=maria, role=ProjectRole.VIEWER)
    author = world.users["editor"]
    pin = Revision.objects.get(entity=prep, number=1)
    thread = comments.open_thread(
        pin, maria, anchor=CommentAnchor.ENTITY, block_id=None, row_id=None, body=QUESTION
    )
    answer = comments.reply(thread, author, ANSWER)
    comments.mention(answer, author, [maria.pk])
    comments.change_message(answer, author, EDITED)
    comments.set_resolved(thread, maria, resolved=True)
    return thread, answer


def same_editor(world: World) -> None:
    """The prep's author is the same person at Lab A and here: the identity provider both
    sign in with verified her address, so the import matches her by it (ADR 0382)."""
    User.objects.filter(pk=world.users["editor"].pk).update(email_verified_by=provider())


def moved(world: World, tmp_path: Path, make: Callable[[], list[Any]]) -> dict[str, Any]:
    """Bundles what ``make`` makes at Lab A, and applies it here."""
    same_editor(world)
    path = bundle_of(world, tmp_path, make, source=SOURCE)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["state"] == "planned", made
    assert made["plan"]["applicable"], made["plan"]["problems"]
    done: dict[str, Any] = applied(api, made)
    assert done["state"] == "applied", done
    return done


class _UndoError(Exception):
    pass


def two_bundles(
    world: World, tmp_path: Path, first: Callable[[], Any], then: Callable[[Any], None]
) -> tuple[Path, Path]:
    """Two bundles of the same records at Lab A: one after ``first``, a later one after
    ``then``. Both are then undone, as if made elsewhere."""
    one, two = tmp_path / "first.tar.gz", tmp_path / "later.tar.gz"
    with contextlib.suppress(_UndoError), transaction.atomic(), made_at(SOURCE):
        made = first()
        for out, reason in ((one, "Prep records for the core"), (two, "Prep records, updated")):
            if out is two:
                then(made)
            export.write(
                world.project,
                [Entity.objects.get(pk=made[0].pk)],
                out,
                by=world.users["admin"],
                reason=reason,
                selection=PREP,
            )
        raise _UndoError
    return one, two


def asked(world: World) -> list[Any]:
    """At the source: the reviewer asks for the kit's lot number, and the author answers."""
    prep = plasmid(world)
    pin = Revision.objects.get(entity=prep, number=1)
    thread = comments.open_thread(
        pin, reviewer(), anchor=CommentAnchor.ENTITY, block_id=None, row_id=None, body=QUESTION
    )
    return [prep, thread, comments.reply(thread, world.users["editor"], ANSWER)]


def answered_later(world: World, made: list[Any]) -> None:
    """Later, there: the author corrects the answer, and the reviewer thanks them."""
    _, thread, answer = made
    comments.change_message(answer, world.users["editor"], EDITED)
    comments.reply(thread, User.objects.get(email="maria.chen@lab-a.example"), "Thanks.")


def reimported(world: World, tmp_path: Path) -> tuple[Api, Entity, dict[str, Any]]:
    """The first bundle applied here, and the later one uploaded and planned."""
    one, two = two_bundles(
        world, tmp_path, lambda: asked(world), lambda made: answered_later(world, made)
    )
    api = Api(world.browser("admin"))
    assert applied(api, upload(api, world.project, one))["state"] == "applied"
    prep = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    return api, prep, upload(api, world.project, two)


def history(api: Api, record: str) -> list[dict[str, Any]]:
    return api.every(f"/entities/{record}/imported-history")


def test_a_records_source_history_arrives_as_provenance_with_its_people(
    world: World, tmp_path: Path
) -> None:
    def made_there() -> list[Any]:
        prep = plasmid(world)
        discussed(world, prep)
        return [prep]

    same_editor(world)
    path = bundle_of(world, tmp_path, made_there, source=SOURCE)
    before = set(AuditEvent.objects.values_list("pk", flat=True))
    started = timezone.now()
    admin = Api(world.browser("admin"))
    done = applied(admin, upload(admin, world.project, path))
    assert done["state"] == "applied", done
    prep = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    plan = done["plan"]["sections"]["audit"]
    assert plan["events"] == 4 and plan["here_already"] == 0
    earliest, latest = (dt.datetime.fromisoformat(plan[k]) for k in ("earliest", "latest"))
    assert earliest < latest < started

    # Anyone who reads the record reads what happened to it there, newest first.
    viewer = Api(world.browser("viewer"))
    events = history(viewer, str(prep.pk))
    assert [e["action"] for e in reversed(events)] == [
        "comment.opened",
        "comment.replied",
        "comment.edited",
        "comment.resolved",
    ]
    assert {e["deployment"] for e in events} == {SOURCE}
    maria = User.objects.get(imported_identity__email="maria.chen@lab-a.example")
    assert not maria.is_active and maria.imported_from == SOURCE
    by_action = {e["action"]: e for e in events}
    opened = by_action["comment.opened"]
    # Said as this deployment's audit log says the action, for the record's page.
    assert opened["action_label"] == "Opened a comment thread"
    assert opened["actor_label"] == "maria.chen@lab-a.example"
    assert opened["actor"]["id"] == str(maria.pk)
    assert (opened["target"]["type"], opened["target"]["id"]) == ("entity", str(prep.pk))
    assert opened["data"]["anchor"] == "record"
    # The author is someone here: matched by her verified email.
    assert by_action["comment.replied"]["actor"]["id"] == str(world.users["editor"].pk)
    # A reader who isn't the import's admin isn't given the import to open.
    assert {e["bundle_import"] for e in events} == {None}
    assert {e["import_project_slug"] for e in events} == {None}
    assert {(e["bundle_import"], e["import_project_slug"]) for e in history(admin, prep.hrid)} == {
        (done["id"], world.project.slug)
    }
    # Narrowed to a person as the trail is: the one the source's actor is here.
    hers = viewer.every(f"/entities/{prep.pk}/imported-history", person=str(maria.pk))
    assert [e["action"] for e in hers] == ["comment.resolved", "comment.opened"]
    outsider = Api(world.browser("outsider"))
    problem(outsider.get(f"/entities/{prep.pk}/imported-history"), 404, "not_found")

    # This deployment's audit log gains only its own events, at their own times: none of the
    # source's, and nothing backdated.
    added = AuditEvent.objects.exclude(pk__in=before)
    assert not added.filter(action__startswith="comment.").exists()
    assert not added.filter(occurred_at__lt=started).exists()
    assert not added.filter(target_id=str(prep.pk)).exists()
    assert added.filter(action="bundle.imported").get().data["audit"] == {
        "events": plan["events"],
        "new": plan["events"],
    }
    # Stored as signed: the lines, byte for byte, and no client address.
    stored = ImportedEvent.objects.filter(bundle_import_id=done["id"]).order_by("number")
    assert [row.number for row in stored] == list(range(1, plan["events"] + 1))
    assert all(b"client_ip" not in bytes(row.line) for row in stored)


def test_imported_history_verifies_and_a_changed_line_is_found(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str], settings: Any
) -> None:
    def made_there() -> list[Any]:
        prep = plasmid(world)
        discussed(world, prep)
        return [prep]

    done = moved(world, tmp_path, made_there)
    call_command("verify_imported_history", done["id"])
    said = capsys.readouterr().out
    assert f"still trusts as {SOURCE}" in said
    assert "They match bundle.json, and bundle.json matches its signature" in said

    # Rows can't be changed, even by the table's owner.
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        ImportedEvent.objects.filter(bundle_import_id=done["id"]).update(action="comment.deleted")

    # A key the deployment stops trusting is said, and the events still check out.
    settings.IKI_BUNDLE_TRUSTED_KEYS = {}
    call_command("verify_imported_history", done["id"])
    assert f"no longer trusts as {SOURCE}" in capsys.readouterr().out

    # Someone with the power to lift the triggers rewrites the author's edit as a deletion.
    edited = ImportedEvent.objects.get(bundle_import_id=done["id"], action="comment.edited")
    with connection.cursor() as cursor:
        # Its foreign keys are checked at commit: now, so the table can be altered.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(
            "ALTER TABLE iki_bundle_imported_event DISABLE TRIGGER iki_history_no_change"
        )
        cursor.execute(
            "UPDATE iki_bundle_imported_event SET line = convert_to(replace("
            "convert_from(line, 'UTF8'), 'comment.edited', 'comment.deleted'), 'UTF8') "
            "WHERE id = %s",
            [edited.pk],
        )
        cursor.execute("ALTER TABLE iki_bundle_imported_event ENABLE TRIGGER iki_history_no_change")
    with pytest.raises(CommandError, match="a line was changed, added or removed"):
        call_command("verify_imported_history", done["id"])


def test_a_newer_bundle_adds_what_happened_since_and_each_event_shows_once(
    world: World, tmp_path: Path
) -> None:
    api, prep, made = reimported(world, tmp_path)
    seen_first = {e["id"] for e in history(api, str(prep.pk))}
    section = made["plan"]["sections"]["audit"]
    assert section["here_already"] == len(seen_first) == 2
    assert section["events"] == 4
    done = applied(api, made)
    assert done["state"] == "applied", done
    events = history(api, str(prep.pk))
    ids = [e["id"] for e in events]
    assert len(ids) == len(set(ids)) == 4
    assert seen_first < set(ids)
    assert [e["action"] for e in events[:2]] == ["comment.replied", "comment.edited"]
    # Each import kept every line it brought, so each verifies on its own.
    assert ImportedEvent.objects.filter(bundle_import_id=done["id"]).count() == 4
    call_command("verify_imported_history", done["id"])
    first = BundleImport.objects.exclude(pk=done["id"]).get()
    call_command("verify_imported_history", str(first.pk))


def test_a_bundle_made_before_these_members_still_applies(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def made_there() -> list[Any]:
        prep = plasmid(world)
        discussed(world, prep)
        return [prep]

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(members, "registered", list)
        path = bundle_of(world, tmp_path, made_there, source=SOURCE)
    bundle = reading.read(path, {}, limit=1024**3)
    assert "audit" not in bundle.manifest["counts"]
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["sections"]["audit"] == {
        "events": 0,
        "earliest": None,
        "latest": None,
        "here_already": 0,
    }
    assert made["plan"]["sections"]["comments"]["threads"] == 0
    done = applied(api, made)
    assert done["state"] == "applied", done
    prep = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    assert history(api, str(prep.pk)) == []
    assert not CommentThread.objects.exists()
    call_command("verify_imported_history", done["id"])
    assert "0 source audit events kept" in capsys.readouterr().out


def test_a_whole_project_carries_every_event_recorded_in_it(world: World, tmp_path: Path) -> None:
    admin = world.users["admin"]
    prep = plasmid(world)
    pin = Revision.objects.get(entity=prep, number=1)
    thread = comments.open_thread(
        pin, admin, anchor=CommentAnchor.ENTITY, block_id=None, row_id=None, body=QUESTION
    )
    with audit.using(audit.Context(via="web", client_ip="203.0.113.7")):
        changed = audit.record(
            "project.updated",
            actor=admin,
            target=world.project,
            project=world.project,
            data={"description": "Plasmid preps for the recombineering core"},
        )
        elsewhere = audit.record(
            "project.updated", actor=admin, target=world.archived, project=world.archived
        )
        deployment = audit.record("encryption.rotated", actor=admin)
    out = tmp_path / "project.tar.gz"
    export.write(
        world.project,
        None,
        out,
        by=admin,
        reason="Moving to the institute's Iki",
        selection="The whole project",
    )
    bundle = reading.read(out, {}, limit=1024**3)
    lines = {line["id"]: line for line in bundle.lines("audit.ndjson")}
    assert bundle.manifest["counts"]["audit"] == len(lines)
    assert str(changed.pk) in lines
    # Another project's events, and the deployment's own, aren't the project's history.
    assert str(elsewhere.pk) not in lines and str(deployment.pk) not in lines
    line = lines[str(changed.pk)]
    assert line["via"] == "web" and line["actor"] == str(admin.pk)
    assert line["data"]["description"] == "Plasmid preps for the recombineering core"
    assert "client_ip" not in line and "oauth_client" not in line
    opened = AuditEvent.objects.get(action="comment.opened", target_id=str(prep.pk))
    assert lines[str(opened.pk)]["data"]["thread"] == str(thread.pk)
    (threads,) = bundle.lines("comments.ndjson")
    assert threads["id"] == str(thread.pk) and threads["revision"] == 1
    ordered = list(lines.values())
    assert ordered == sorted(
        ordered, key=lambda e: (dt.datetime.fromisoformat(e["occurred_at"]), e["id"])
    )


def test_import_routes_only_offer_rendered_data() -> None:
    """Review any new way to retrieve an import, including a redirect to object storage."""
    from iki_server.api.v1 import api

    schema = api.get_openapi_schema()
    reads = set()
    for path, operations in schema["paths"].items():
        if not {"imports", "move-imports", "imported-history", "origins"}.intersection(
            path.split("/")
        ):
            continue
        if "get" in operations:
            reads.add(path.removeprefix("/api/v1"))
        for operation in operations.values():
            for code, response in operation["responses"].items():
                if str(code).startswith(("2", "3")):
                    assert str(code) in {"200", "201", "202", "204"}, path
                    expected = set() if str(code) == "204" else {"application/json"}
                    assert set(response.get("content", {})) == expected, path
    assert reads == {
        "/projects/{project_id}/imports",
        "/imports/{import_id}",
        "/imports/{import_id}/entities",
        "/imports/{import_id}/people",
        "/entities/{ref}/imported-history",
        "/entities/{ref}/origins",
        "/move-imports",
        "/move-imports/{move_id}",
        "/move-imports/{move_id}/receipt",
    }
    for name in ("ImportOut", "ImportedEventOut"):
        fields = schema["components"]["schemas"][name]["properties"]
        assert {"manifest", "signature", "line"}.isdisjoint(fields)


def test_routes_and_exports_render_history_without_reading_the_signed_bytes(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def made_there() -> list[Any]:
        prep = plasmid(world)
        discussed(world, prep)
        return [prep]

    done = moved(world, tmp_path, made_there)
    record = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    made = BundleImport.objects.get(pk=done["id"])
    assert made.manifest and made.signature
    event = ImportedEvent.objects.get(bundle_import=made, action="comment.opened")
    assert event.line

    # Guard the sources themselves, including a conversion to e.g. base64 before serving.
    def guard(model: type[Any], fields: set[str]) -> None:
        def checked(instance: Any, name: str) -> Any:
            assert name not in fields, f"Only verification needs {model.__name__}.{name}"
            return object.__getattribute__(instance, name)

        monkeypatch.setattr(model, "__getattribute__", checked)

    guard(BundleImport, {"manifest", "signature"})
    guard(ImportedEvent, {"line"})
    api = Api(world.browser("admin"))
    for path in (
        f"/projects/{world.project.pk}/imports",
        f"/imports/{made.pk}",
        f"/imports/{made.pk}/people",
        f"/imports/{made.pk}/entities",
        f"/entities/{record.pk}/origins",
        f"/entities/{record.pk}/imported-history",
    ):
        response = api.get(path)
        assert response.status_code == 200, path
        assert response["Content-Type"].startswith("application/json")
        assert "Content-Disposition" not in response
    for path in (
        f"/bundles/{made.pk}/content",
        f"/files/{made.upload_id}/content",
        f"/files/{made.upload_id}/content-url",
        f"/uploads/{made.upload_id}",
    ):
        assert api.get(path).status_code == 404, path
    out = tmp_path / "next.tar.gz"
    export.write(world.project, None, out, by=world.users["admin"], reason="Move", selection="All")
    bundle = reading.read(out, {}, limit=1024**3)
    assert any(
        row["id"] == str(event.event_id) and row.get("deployment") == SOURCE
        for row in bundle.lines("audit.ndjson")
    )
