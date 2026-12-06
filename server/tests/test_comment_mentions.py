"""Mentions follow target permissions at write, in the inbox, and at delivery."""

from uuid import uuid4

import pytest
from api_client import Api, problem, seen
from django.core import mail
from org_world import World
from test_comments import open_thread
from test_notebook_entries import make, response
from test_notebook_entries import world as world
from test_notifications import email_on as email_on
from test_notifications import send_emails

from iki_server.notifications import kinds
from iki_server.notifications.models import Notification
from iki_server.org.models import ProjectMembership

pytestmark = pytest.mark.django_db
MENTION = kinds.COMMENT_MENTION.key


def test_mentions_warn_without_granting_and_the_recipient_can_reply(world: World) -> None:
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    outsider = Api(world.browser("outsider"))
    entry = make(world, title="Private discussion")
    wanted = str(world.users["viewer"].pk)
    hidden = str(world.users["outsider"].pk)
    unknown = str(uuid4())
    path, thread = open_thread(editor, entry, mentions=[wanted, hidden, unknown, wanted])
    assert thread["unavailable_mentions"] == [hidden, unknown]
    assert not outsider.every("/notifications")
    problem(outsider.get(path), 404, "not_found")
    note = viewer.every("/notifications")[0]
    assert note["kind"] == MENTION and note["comment_thread"] == thread["id"]
    # It quotes the comment as it reads now (ADR 0362, amended 2026-12-06).
    assert note["body"] == "“Review question”"
    target = f"/notifications/{note['id']}/reply"
    problem(outsider.post(target, {"body": "Not mine"}), 404, "not_found")
    replied = response(viewer.post(target, {"body": "A reply from the inbox"}), 201)
    assert replied["thread"] == thread["id"]
    assert editor.every(path + "/messages")[-1]["body"] == "A reply from the inbox"


@pytest.mark.usefixtures("email_on")
def test_recipient_preferences_and_repeated_edit_mentions(world: World) -> None:
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    runner = Api(world.browser("runner"))
    response(viewer.patch("/me/notification-settings", {"kinds": {MENTION: "in_app"}}))
    response(runner.patch("/me/notification-settings", {"kinds": {MENTION: "off"}}))
    entry = make(world, title="Notification preferences")
    path, _ = open_thread(
        editor,
        entry,
        mentions=[str(world.users[name].pk) for name in ("viewer", "runner", "admin")],
    )
    assert {n.recipient_id for n in Notification.objects.filter(kind=MENTION)} == {
        world.users["viewer"].pk,
        world.users["admin"].pk,
    }
    send_emails()
    (mailed,) = Notification.objects.filter(kind=MENTION, emailed_at__isnull=False)
    assert mailed.recipient_id == world.users["admin"].pk
    (email,) = [
        email
        for email in mail.outbox
        if email.extra_headers["Message-ID"].startswith(f"<iki-{mailed.pk}@")
    ]
    assert email.to == [world.users["admin"].email]
    assert "“Review question”" in email.body
    messages = path + "/messages"
    first = editor.every(messages)[0]
    response(
        editor.patch(
            f"{messages}/{first['id']}",
            {"body": "Updated", "mentions": [str(world.users["admin"].pk)]},
            headers=seen(1),
        )
    )
    assert Notification.objects.filter(kind=MENTION).count() == 2
    assert send_emails() == 0


@pytest.mark.usefixtures("email_on")
def test_access_loss_hides_the_inbox_and_stops_queued_email_and_reply(world: World) -> None:
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    entry = make(world, title="Access may change")
    open_thread(editor, entry, mentions=[str(world.users["viewer"].pk)])
    note = viewer.every("/notifications")[0]
    assert note["kind"] == MENTION
    ProjectMembership.objects.get(project=world.project, user=world.users["viewer"]).delete()
    assert viewer.every("/notifications") == []
    assert response(viewer.get("/notifications/summary")) == {"unread": 0}
    problem(viewer.patch(f"/notifications/{note['id']}", {"read": True}), 404, "not_found")
    problem(
        viewer.post(f"/notifications/{note['id']}/reply", {"body": "Late reply"}), 404, "not_found"
    )
    send_emails()
    assert Notification.objects.get(pk=note["id"]).emailed_at is None
    assert all(
        not email.extra_headers["Message-ID"].startswith(f"<iki-{note['id']}@")
        for email in mail.outbox
    )


def test_mentions_are_bounded(world: World) -> None:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Bounded recipients")
    problem(
        editor.post(
            f"/entities/{entry['id']}/comment-threads",
            {"revision": 1, "body": "Hello", "mentions": [str(uuid4()) for _ in range(21)]},
        ),
        422,
        "validation_failed",
    )
