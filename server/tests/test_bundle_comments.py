"""A bundle carries the comment threads on its records (ADR 0378): each message with every
version, which names the source's audit event the import keeps, and the people it mentions.
The discussion goes on here in this deployment's own audit log."""

import uuid
from pathlib import Path
from typing import Any

import pytest
import requests
from api_client import Api, seen
from org_world import World
from test_bundle_history import (
    ANSWER,
    EDITED,
    PREP,
    QUESTION,
    discussed,
    history,
    moved,
    plasmid,
    reimported,
    same_editor,
    two_bundles,
)
from test_bundle_imports import SOURCE, applied, bundle_of, run_tasks, upload, world

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.bundles import members
from iki_server.bundles.models import BundleImport
from iki_server.entities import comments, services
from iki_server.entities.models import (
    CommentAnchor,
    CommentMessage,
    CommentVersion,
    Entity,
    Revision,
)
from iki_server.notifications.models import Notification
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db
__all__ = ["world"]


def test_comments_arrive_with_their_history_and_go_on_here(world: World, tmp_path: Path) -> None:
    def made_there() -> list[Any]:
        prep = plasmid(world)
        discussed(world, prep)
        return [prep]

    done = moved(world, tmp_path, made_there)
    assert done["plan"]["sections"]["comments"] == {
        "threads": 1,
        "add": 1,
        "extend": 0,
        "here": 0,
        "conflict": 0,
        "messages": 2,
        "versions": 3,
        "diverged": 0,
    }
    prep = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    maria = User.objects.get(imported_identity__email="maria.chen@lab-a.example")
    editor = world.users["editor"]
    api = Api(world.browser("viewer"))
    (thread,) = api.every(f"/entities/{prep.pk}/comment-threads")
    assert thread["author"]["id"] == str(maria.pk)
    assert thread["resolved_at"] and thread["resolved_by"]["id"] == str(maria.pk)
    assert thread["revision"] == 1 and thread["version"] == 2
    path = f"/comment-threads/{thread['id']}"
    question, answer = api.every(path + "/messages")
    assert question["body"] == QUESTION and answer["body"] == EDITED
    assert answer["author"]["id"] == str(editor.pk) and answer["version"] == 2
    assert [m["id"] for m in answer["mentions"]] == [str(maria.pk)]
    versions = api.every(f"{path}/messages/{answer['id']}/history")
    assert [(v["number"], v["body"], v["actor"]["id"], v["imported_from"]) for v in versions] == [
        (1, ANSWER, str(editor.pk), SOURCE),
        (2, EDITED, str(editor.pk), SOURCE),
    ]
    # Each version names the source's event as the import keeps it, not an audit event here.
    for version in CommentVersion.objects.filter(message_id=answer["id"]):
        assert version.event_id is None
        assert version.imported_event is not None
        assert version.imported_event.action in ("comment.replied", "comment.edited")
    events = {e["id"]: e for e in history(api, str(prep.pk))}
    edit = CommentVersion.objects.get(message_id=answer["id"], number=2).imported_event
    assert edit is not None
    assert versions[1]["at"] == events[str(edit.event_id)]["occurred_at"]
    # Nobody here was told of what was said there.
    assert not Notification.objects.filter(comment_thread_id=thread["id"]).exists()

    # The discussion goes on here, in this deployment's own audit log.
    admin = Api(world.browser("admin"))
    reopened = admin.patch(path, {"resolved": False}, headers=seen(2))
    assert reopened.status_code == 200, reopened.content
    editor_api = Api(world.browser("editor"))
    later = editor_api.post(path + "/messages", {"body": "Lot certificate attached to the prep."})
    assert later.status_code == 201, later.content
    (replied,) = AuditEvent.objects.filter(target_id=str(prep.pk), action="comment.replied")
    assert replied.actor_id == editor.pk
    (version,) = editor_api.every(f"{path}/messages/{later.json()['id']}/history")
    assert version["imported_from"] is None and version["actor"]["id"] == str(editor.pk)
    # The record's trail lists only what happened here; its imported history, what didn't.
    here = [e["action"] for e in admin.every(f"/entities/{prep.pk}/comment-audit")]
    assert here == ["comment.replied", "comment.reopened"]
    assert "comment.reopened" not in {e["action"] for e in history(admin, str(prep.pk))}


def test_an_inspection_pack_reads_imported_comments(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta

    from iki_server.core.postgresql import clock

    def made_there() -> list[Any]:
        prep = plasmid(world)
        discussed(world, prep)
        return [prep]

    moved(world, tmp_path, made_there)
    prep = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    api = Api(world.browser("admin"))
    # The receiving clock is behind the one that dated the discussion.
    here = clock.now() - timedelta(hours=1)
    monkeypatch.setattr(clock, "now", lambda: here)
    started = api.post(
        f"/projects/{world.project.pk}/inspection-exports",
        {
            "kind": "pack",
            "entities": [{"entity": str(prep.pk)}],
            "reason": "Supplier audit of plasmid preps",
            "linked": False,
        },
    )
    assert started.status_code == 202, started.content
    url = f"/inspection-exports/{started.json()['id']}"
    run_tasks()
    assert api.get(url).json()["state"] == "ready"
    link = api.get(url + "/content-url").json()["url"]
    archive = tmp_path / "pack.tar.gz"
    archive.write_bytes(requests.get(link, timeout=30).content)
    (copy,) = reading.read(archive, {}, limit=1024**3).lines("inspection.ndjson")
    assert all(datetime.fromisoformat(c["at"]) > here for c in copy["comments"])
    said = [(c["action"], c["actor"], c["body"], c.get("imported_from")) for c in copy["comments"]]
    assert said == [
        ("comment.opened", "maria.chen@lab-a.example", QUESTION, SOURCE),
        ("comment.replied", world.users["editor"].email, ANSWER, SOURCE),
        ("comment.edited", world.users["editor"].email, EDITED, SOURCE),
        ("comment.resolved", "maria.chen@lab-a.example", None, SOURCE),
    ]
    # They're the source's: not in this deployment's audit trail of the record.
    assert not any(row["action"].startswith("comment.") for row in copy["audit"])


def test_a_message_changed_on_both_sides_stays_as_it_is_here(world: World, tmp_path: Path) -> None:
    def first() -> list[Any]:
        prep = plasmid(world)
        pin = Revision.objects.get(entity=prep, number=1)
        thread = comments.open_thread(
            pin,
            world.users["viewer"],
            anchor=CommentAnchor.ENTITY,
            block_id=None,
            row_id=None,
            body=QUESTION,
        )
        answer = comments.reply(thread, world.users["editor"], ANSWER)
        return [prep, thread, answer]

    def then(made: list[Any]) -> None:
        comments.change_message(made[2], world.users["editor"], EDITED)

    same_editor(world)
    one, two = two_bundles(world, tmp_path, first, then)
    api = Api(world.browser("admin"))
    applied(api, upload(api, world.project, one))
    answer = CommentMessage.objects.get(body=ANSWER)
    comments.change_message(answer, world.users["editor"], "Lot 172045881; certificate in LIMS.")

    made = upload(api, world.project, two)
    section = made["plan"]["sections"]["comments"]
    assert (section["here"], section["diverged"], section["versions"]) == (1, 1, 0)
    assert applied(api, made)["state"] == "applied"
    answer.refresh_from_db()
    assert answer.body == "Lot 172045881; certificate in LIMS." and answer.version == 2


def test_a_record_in_conflict_brings_no_comments(world: World, tmp_path: Path) -> None:
    prep = plasmid(world)

    def changed_there() -> list[Any]:
        services.update(
            world.users["editor"], prep, {"name": f"{PREP} (re-run)"}, expected_revision=1
        )
        discussed(world, prep)
        return [Entity.objects.get(pk=prep.pk)]

    path = bundle_of(world, tmp_path, changed_there, source=SOURCE)
    services.update(world.users["editor"], prep, {"name": f"{PREP} (failed)"}, expected_revision=1)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    section = made["plan"]["sections"]["comments"]
    assert (section["conflict"], section["add"], section["messages"]) == (1, 0, 0)
    # The record's conflict is what keeps it from being applied, not its comments.
    assert made["plan"]["applicable"] is False
    assert not [p for p in made["plan"]["problems"] if "comment" in p]
    assert made["plan"]["sections"]["audit"]["events"] == 4


def test_a_comment_whose_event_isnt_carried_is_a_problem(world: World, tmp_path: Path) -> None:
    def made_there() -> list[Any]:
        prep = plasmid(world)
        discussed(world, prep)
        return [prep]

    real = members.registered

    def without_its_events() -> list[members.Member]:
        listed = real()
        audit_member = next(m for m in listed if m.name == "audit")
        return [
            members.Member(
                audit_member.name,
                audit_member.line,
                lambda context: (
                    line
                    for line in audit_member.export(context)
                    if line["action"] != "comment.edited"
                ),
                audit_member.plan,
                audit_member.apply,
            )
            if m is audit_member
            else m
            for m in listed
        ]

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(members, "registered", without_its_events)
        path = bundle_of(world, tmp_path, made_there, source=SOURCE)
    made = upload(Api(world.browser("admin")), world.project, path)
    assert made["plan"]["applicable"] is False
    (said,) = [p for p in made["plan"]["problems"] if "audit event" in p]
    assert said.startswith("A comment on ")
    assert "names an audit event the bundle doesn't carry" in said


def test_a_newer_bundle_brings_the_messages_and_versions_that_arent_here(
    world: World, tmp_path: Path
) -> None:
    api, prep, made = reimported(world, tmp_path)
    # The record is here as it is: only what isn't here comes.
    assert made["plan"]["sections"]["comments"] == {
        "threads": 1,
        "add": 0,
        "extend": 1,
        "here": 0,
        "conflict": 0,
        "messages": 1,
        "versions": 2,
        "diverged": 0,
    }
    done = applied(api, made)
    assert done["state"] == "applied", done
    (thread,) = api.every(f"/entities/{prep.pk}/comment-threads")
    _, answer, thanks = api.every(f"/comment-threads/{thread['id']}/messages")
    assert (answer["body"], answer["version"], thanks["body"]) == (EDITED, 2, "Thanks.")
    # A version the second import added names its event's row from that import; one both
    # brought names the first's, which every reader shows.
    first = BundleImport.objects.exclude(pk=done["id"]).get()
    by_number = {
        v.number: v.imported_event and v.imported_event.bundle_import_id
        for v in CommentVersion.objects.filter(message_id=answer["id"]).select_related(
            "imported_event"
        )
    }
    assert by_number == {1: first.pk, 2: uuid.UUID(done["id"])}
