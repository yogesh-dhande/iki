"""Discussion follows the record's permissions and keeps the revision the author saw."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

import pytest
from activity_csv import exported_csv
from api_client import Api, problem, seen
from django.db import close_old_connections, connection, transaction
from django.db.utils import DatabaseError
from org_world import World
from test_notebook_capture import row, table
from test_notebook_entries import checkpoint, draft_path, make, prose, response, save, section
from test_notebook_entries import world as world
from test_signatures import signed

from iki_server.audit.models import AuditEvent
from iki_server.entities import comments
from iki_server.entities.models import Entity
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.signatures import services as signing

pytestmark = pytest.mark.django_db


def open_thread(api: Api, entry: dict[str, Any], **fields: Any) -> tuple[str, dict[str, Any]]:
    result = api.post(
        f"/entities/{entry['id']}/comment-threads",
        {"revision": entry["revision"], "body": "Review question", **fields},
    )
    thread = response(result, 201)
    assert result["ETag"] == '"1"'
    return f"/comment-threads/{thread['id']}", thread


def test_lifecycle_has_attributed_history_and_atomic_audit(world: World) -> None:
    editor = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    admin = Api(world.browser("admin"))
    entry = make(world, title="Keeping review comments")
    path, thread = open_thread(editor, entry)
    # Only what the caller may do differs: the author resolves it, a reader can't.
    assert reader.every(f"/entities/{entry['id']}/comment-threads") == [
        {**thread, "can": {"resolve": False}}
    ]
    assert thread["can"] == {"resolve": True}
    messages = path + "/messages"
    first = reader.every(messages)[0]
    assert first["author"]["id"] == str(world.users["editor"].pk)
    reply = reader.post(messages, {"body": "<p>Literal answer</p>"})
    reply_data = response(reply, 201)
    assert reply["ETag"] == '"1"' and reply_data["body"] == "<p>Literal answer</p>"
    reply_path = messages + "/" + reply_data["id"]
    problem(editor.patch(reply_path, {"body": "Different"}, headers=seen(1)), 403, "forbidden")
    problem(reader.patch(reply_path, {"body": "Revised answer"}), 428, "precondition_required")
    assert (
        response(reader.patch(reply_path, {"body": "Revised answer"}, headers=seen(1)))["version"]
        == 2
    )
    problem(reader.delete(reply_path, headers=seen(1)), 412, "stale")
    deleted = response(reader.delete(reply_path, headers=seen(2)))
    assert deleted["body"] is None and deleted["deleted_at"]
    assert reader.every(messages)[1]["body"] is None
    assert [(v["number"], v["body"]) for v in reader.every(reply_path + "/history")] == [
        (1, "<p>Literal answer</p>"),
        (2, "Revised answer"),
        (3, None),
    ]
    problem(reader.patch(path, {"resolved": True}, headers=seen(1)), 403, "forbidden")
    assert response(admin.patch(path, {"resolved": True}, headers=seen(1)))["resolved_at"]
    problem(reader.post(messages, {"body": "Too late"}), 409, "refused")
    problem(editor.patch(path, {"resolved": False}, headers=seen(1)), 412, "stale")
    assert response(editor.patch(path, {"resolved": False}, headers=seen(2)))["resolved_at"] is None
    response(reader.post(messages, {"body": "After reopening"}), 201)

    events = AuditEvent.objects.filter(target_id=entry["id"], action__startswith="comment.")
    assert list(events.order_by("occurred_at").values_list("action", flat=True)) == [
        "comment.opened",
        "comment.replied",
        "comment.edited",
        "comment.deleted",
        "comment.resolved",
        "comment.reopened",
        "comment.replied",
    ]
    assert all(e.data["thread"] == thread["id"] and e.data["revision"] == 1 for e in events)
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE iki_comment_version SET body = ''")


def test_private_target_and_access_revocation_cover_every_thread_read(world: World) -> None:
    editor = Api(world.browser("editor"))
    outsider = Api(world.browser("outsider"))
    entry = make(world, title="Private notebook")
    path, _ = open_thread(editor, entry)
    message = editor.every(path + "/messages")[0]
    for route in (
        f"/entities/{entry['id']}/comment-threads",
        path,
        path + "/messages",
        f"{path}/messages/{message['id']}/history",
    ):
        problem(outsider.get(route), 404, "not_found")
    problem(outsider.post(path + "/messages", {"body": "Hidden"}), 404, "not_found")


@pytest.mark.usefixtures("s3")
def test_organization_audit_and_csv_require_the_comment_target(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from activity_csv import ask, download

    from iki_server.entities import record_exports
    from iki_server.tasks.runner import Runner

    editor = Api(world.browser("editor"))
    entry = make(world, title="Private review")
    _, thread = open_thread(editor, entry)
    auditor = world.browser("auditor")
    query = {"action": "comment.opened", "target": entry["id"]}
    audit_page = "/admin/audit/"
    assert thread["id"].encode() not in exported_csv(auditor, query)
    assert b"Opened a comment thread:" not in auditor.get(audit_page, query).content
    membership = ProjectMembership.objects.create(
        project=world.project, user=world.users["auditor"], role=ProjectRole.VIEWER
    )
    url = ask(auditor, **query)
    assert thread["id"].encode() in download(auditor, url)
    assert b"Opened a comment thread:" in auditor.get(audit_page, query).content
    monkeypatch.setattr(record_exports, "INLINE", 0)
    pending = ask(auditor, **query)
    membership.delete()
    assert auditor.get(url + "download/").status_code == 409
    Runner(queues=["default"]).run_ready()
    assert thread["id"].encode() not in download(auditor, pending)


def test_stable_section_and_observation_positions_follow_the_revision(world: World) -> None:
    editor = Api(world.browser("editor"))
    first, second = row(None, "first", None, None, None), row(None, "second", None, None, None)
    entry = make(
        world,
        title="Pinned positions",
        body=[section(), {"kind": "table", "table": table(first, second)}],
    )
    url = draft_path(entry)
    draft = response(editor.get(url + "/draft"))
    heading, observations = draft["body"]
    section_path, _ = open_thread(editor, entry, anchor="section", block_id=heading["block_id"])
    observation_path, _ = open_thread(
        editor, entry, anchor="observation", block_id=observations["block_id"], row_id=second["id"]
    )
    problem(
        editor.post(
            f"/entities/{entry['id']}/comment-threads",
            {"revision": 1, "anchor": "section", "block_id": str(uuid4()), "body": "Missing"},
        ),
        422,
        "validation_failed",
    )
    observations["table"]["rows"] = [second, first]
    moved = response(save(editor, url, draft, [observations, heading]))
    checkpoint(editor, url, moved)
    section_thread = response(editor.get(section_path))
    assert section_thread["original_position"] == {"block_index": 0, "row_index": None}
    assert section_thread["current_position"] == {"block_index": 1, "row_index": None}
    observation_thread = response(editor.get(observation_path))
    assert observation_thread["original_position"] == {"block_index": 1, "row_index": 1}
    assert observation_thread["current_position"] == {"block_index": 0, "row_index": 0}
    draft = response(editor.get(url + "/draft"))
    shortened = response(save(editor, url, draft, [heading]))
    checkpoint(editor, url, shortened)
    observation_thread = response(editor.get(observation_path))
    assert observation_thread["revision"] == 1 and observation_thread["current_revision"] == 3
    assert observation_thread["current_position"] is None


def test_locked_signed_content_and_its_proof_stay_intact(world: World) -> None:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Reviewed notebook", body=[section(), prose("Recorded work")])
    url = draft_path(entry)
    checkpoint(editor, url, response(editor.get(url + "/draft")), "sign")
    signature = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert signature is not None
    record = Entity.objects.get(pk=entry["id"])
    assert record.locked_by
    entry["revision"] = record.revision
    path, _ = open_thread(editor, entry)
    response(editor.post(path + "/messages", {"body": "A note beside the signed content"}), 201)
    record.refresh_from_db()
    assert record.revision == entry["revision"] and record.locked_by
    assert all(check.ok for check in signing.verify(signature))


@pytest.mark.django_db(transaction=True)
def test_reply_can_commit_during_a_new_target_revision(world: World) -> None:
    editor = Api(world.browser("editor"))
    entry = make(world, title="During review")
    path, _ = open_thread(editor, entry)
    viewer = Api(world.browser("viewer"))

    def reply() -> dict[str, Any]:
        try:
            return response(viewer.post(path + "/messages", {"body": "About revision one"}), 201)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=1) as executor, transaction.atomic():
        revised = response(
            editor.patch(
                f"/entities/{entry['id']}",
                {"values": {"title": "Revision two"}},
                headers=seen(1),
            )
        )
        assert revised["revision"] == 2
        assert executor.submit(reply).result(timeout=15)["body"] == "About revision one"
    thread = response(editor.get(path))
    assert thread["revision"] == 1 and thread["current_revision"] == 2


def test_comment_body_and_shared_write_budget(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Bounded comments")
    route = f"/entities/{entry['id']}/comment-threads"
    for body in ("   ", "a" * 4001, "x\x00y"):
        problem(editor.post(route, {"revision": 1, "body": body}), 422, "validation_failed")
    monkeypatch.setattr(comments, "WRITES_PER_MINUTE", 1)
    open_thread(editor, entry)
    limited = Api(world.browser("editor")).post(route, {"revision": 1, "body": "Another"})
    assert limited.status_code == 429 and int(limited["Retry-After"]) > 0


def test_search_audit_trail_and_export_share_the_target_visibility(world: World) -> None:
    editor = Api(world.browser("editor"))
    outsider = Api(world.browser("outsider"))
    entry = make(world, title="Searchable discussion")
    path, thread = open_thread(editor, entry, body="Sentinel phrase")
    root = f"/entities/{entry['id']}"
    match = editor.every("/comment-messages/search", q="sentinel")
    assert [(row["thread"], row["record"], row["revision"]) for row in match] == [
        (thread["id"], entry["id"], 1)
    ]
    assert outsider.every("/comment-messages/search", q="sentinel") == []
    problem(outsider.get(root + "/comment-audit"), 404, "not_found")
    problem(outsider.get(root + "/revisions.csv"), 404, "not_found")
    event = editor.every(root + "/comment-audit")[0]
    assert event["action"] == "comment.opened" and event["body"] == "Sentinel phrase"
    assert b"Sentinel phrase" in editor.get(root + "/revisions.csv").getvalue()

    first = editor.every(path + "/messages")[0]
    message = f"{path}/messages/{first['id']}"
    response(editor.patch(message, {"body": "Updated phrase"}, headers=seen(1)))
    assert editor.every("/comment-messages/search", q="sentinel") == []
    assert len(editor.every("/comment-messages/search", q="updated")) == 1
    response(editor.delete(message, headers=seen(2)))
    assert editor.every("/comment-messages/search", q="updated") == []
    changes = editor.every(root + "/comment-audit")
    assert [change["body"] for change in changes] == [None, "Updated phrase", "Sentinel phrase"]


def test_discussion_reads_stop_when_access_is_revoked(world: World) -> None:
    editor = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    entry = make(world, title="Revoked discussion")
    path, thread = open_thread(editor, entry, body="Calibration drift question")
    root = f"/entities/{entry['id']}"
    assert [row["thread"] for row in reader.every("/comment-messages/search", q="drift")] == [
        thread["id"]
    ]
    (event,) = reader.every(root + "/comment-audit")
    assert event["actor_id"] == str(world.users["editor"].pk)
    assert event["actor_name"] == world.users["editor"].name and event["agent"] is None

    ProjectMembership.objects.filter(project=world.project, user=world.users["viewer"]).delete()
    assert reader.every("/comment-messages/search", q="drift") == []
    for route in (root + "/comment-audit", root + "/revisions.csv", path, path + "/messages"):
        problem(reader.get(route), 404, "not_found")


def test_threads_say_who_resolved_them_how_long_and_what_the_reader_may_do(world: World) -> None:
    editor = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    admin = Api(world.browser("admin"))
    entry = make(world, title="Western blot of ABL1 lysates")
    path, thread = open_thread(editor, entry, body="Is lane 4 overexposed?")
    assert thread["message_count"] == 1 and thread["resolved_by"] is None
    response(reader.post(path + "/messages", {"body": "Yes: re-image at 30 s."}), 201)
    threads = f"/entities/{entry['id']}/comment-threads"
    (listed,) = reader.every(threads)
    assert listed["message_count"] == 2 and listed["can"] == {"resolve": False}
    # A project manager resolves anyone's thread; the latest resolution names who.
    assert response(admin.get(path))["can"] == {"resolve": True}
    response(editor.patch(path, {"resolved": True}, headers=seen(1)))
    response(editor.patch(path, {"resolved": False}, headers=seen(2)))
    resolved = response(admin.patch(path, {"resolved": True}, headers=seen(3)))
    assert resolved["resolved_by"] == {"id": str(world.users["admin"].pk), "name": "Admin"}
    (listed,) = reader.every(threads)
    assert listed["resolved_by"]["name"] == "Admin"
    reopened = response(admin.patch(path, {"resolved": False}, headers=seen(4)))
    assert reopened["resolved_by"] is None


def test_messages_name_the_people_they_mention(world: World) -> None:
    editor = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    entry = make(world, title="Plasmid prep yields")
    viewer, outsider = (str(world.users[name].pk) for name in ("viewer", "outsider"))
    path, _ = open_thread(editor, entry, body="@Viewer can you check the A260/280?")
    reply = response(
        reader.post(path + "/messages", {"body": "@Editor @Outsider done", "mentions": [outsider]}),
        201,
    )
    assert reply["mentions"] == [] and reply["unavailable_mentions"] == [outsider]
    first = reader.every(path + "/messages")[0]
    edited = response(
        editor.patch(
            f"{path}/messages/{first['id']}",
            {"body": "@Viewer can you check the A260/280 ratio?", "mentions": [viewer]},
            headers=seen(1),
        )
    )
    assert edited["mentions"] == [{"id": viewer, "name": "Viewer"}]
    assert [m["mentions"] for m in reader.every(path + "/messages")] == [
        [{"id": viewer, "name": "Viewer"}],
        [],
    ]


def test_mentions_suggest_only_people_who_read_the_record_in_projects_you_read(
    world: World,
) -> None:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Kinase panel follow-up")
    people = f"/entities/{entry['id']}/comment-people"
    named = {p["name"] for p in editor.every(people)}
    # Its project's readers, by their own grant or a team's; not the caller, the
    # deactivated, or anyone outside it.
    assert named == {"Viewer", "Runner", "Admin", "Mixed", "Via Team"}
    assert [p["name"] for p in editor.every(people, q="ad")] == ["Admin"]
    assert [p["name"] for p in editor.every(people, q="example.com")][:2] == ["Admin", "Mixed"]
    problem(Api(world.browser("outsider")).get(people), 404, "not_found")
