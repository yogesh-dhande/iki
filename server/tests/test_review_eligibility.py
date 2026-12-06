"""Who can be named to review a stage, and what they're told (ADRs 0335, 0340, 0362).

A notebook template's approver reads an edition only once it's submitted, so they're
named on the draft by their role, and it reaches their inbox when it's submitted. Someone
who holds the role but hasn't signed in yet is offered by email; once they've signed in
without a name, they can't sign, so they aren't. A review's notifications name the record
by its ID and title, and say when it's due as the reader's clock shows it, with the zone.
A mention's notification names the record and quotes the comment as it reads now.
"""

from datetime import datetime
from typing import Any

import pytest
from api_client import Api, seen
from django.contrib.auth.signals import user_logged_in
from django.contrib.sessions.middleware import SessionMiddleware
from django.core import mail
from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone
from org_world import World, build_world
from test_comments import open_thread
from test_notebook_entries import choose, make, prose, response
from test_notebook_templates import APPROVER, MANAGER, choose_template, prompt
from test_notifications import email_on as email_on
from test_notifications import send_emails
from test_review_assignments import assign, assignment, eligible, inbox, review_path
from test_signatures import ready, second_factor_provider, signed
from test_states import roles

from iki_server.accounts.models import User
from iki_server.entities.comments import EXCERPT, excerpt
from iki_server.notifications import kinds
from iki_server.notifications.models import Notification
from iki_server.org.models import LabRoleGrant, ProjectMembership, ProjectRole
from iki_server.web.timezones import moment_words, zone_named

pytestmark = pytest.mark.django_db

REVIEWER = "iki/core.notebook_reviewer"
TEMPLATE = "Kinase activity assay (ADP-Glo)"


@pytest.fixture
def world() -> World:
    return build_world()


def regulated_notebook(world: World) -> None:
    ready(world, second_factor_provider())
    roles(
        world,
        editor=("iki/core.notebook_author",),
        admin=(REVIEWER,),
        viewer=("iki/core.notebook_qa",),
    )
    choose(world, "regulated_qc")


def test_a_template_approver_is_named_on_the_draft_and_reviews_it_once_submitted(
    world: World,
) -> None:
    ready(world, second_factor_provider())
    choose(world, "author_signed")
    choose_template(world, "regulated_qc")
    roles(world, editor=(MANAGER,), admin=(APPROVER,), runner=(APPROVER,))
    author = Api(world.browser("editor"))
    approver = Api(world.browser("admin"))
    project = str(world.project.pk)
    draft = response(
        author.post(
            "/notebook-templates",
            {"project": project, "title": TEMPLATE, "entry_kind": "experiment"},
        ),
        201,
    )
    ref = draft["id"]
    # Only its managers read the draft.
    assert approver.get(f"/entities/{ref}").status_code == 404

    # Who holds the approver role can be named for it now, to approve it once submitted.
    assert eligible(world, ref, "approved") == {
        str(world.users[who].pk) for who in ("admin", "runner")
    }
    row = assign(world, ref, "approved", "admin")
    assert row["status"] == "planned"
    # Naming them doesn't let them read the draft, nor put it in their inbox.
    assert approver.get(f"/entities/{ref}").status_code == 404
    assert inbox(world, "admin") == []
    assert not Notification.objects.filter(recipient=world.users["admin"]).exists()

    # Editing the draft keeps them named.
    current = response(author.get(f"/notebook-templates/{ref}"))
    response(
        author.patch(
            f"/notebook-templates/{ref}",
            {"body": [prompt("ATP concentration (µM)")]},
            headers=seen(current["revision"]),
        )
    )
    assert assignment(world, ref, "approved")["status"] == "planned"

    signed(world, "editor", ref, "submitted", field="review")
    (pending,) = inbox(world, "admin")
    assert (pending["entity"], pending["status"], pending["title"]) == (ref, "pending", TEMPLATE)
    told = Notification.objects.get(
        recipient=world.users["admin"], kind=kinds.REVIEW_ASSIGNED.key, entity_id=ref
    )
    assert told.title == f"Review {draft['hrid']} · {TEMPLATE}"
    assert inbox(world, "runner") == []

    signed(world, "admin", ref, "approved", field="review")
    assert assignment(world, ref, "approved")["status"] == "completed"
    assert inbox(world, "admin") == []


def test_a_template_draft_offers_no_one_without_the_approver_role(world: World) -> None:
    ready(world, second_factor_provider())
    choose(world, "author_signed")
    choose_template(world, "regulated_qc")
    roles(world, editor=(MANAGER,), runner=(MANAGER,))
    author = Api(world.browser("editor"))
    draft = response(
        author.post("/notebook-templates", {"project": str(world.project.pk), "title": TEMPLATE}),
        201,
    )
    # A manager reads the draft, but approving it needs the approver role.
    assert eligible(world, draft["id"], "approved") == set()


def newcomer(world: World, *, name: str = "", signed_in: bool = False) -> User:
    """Priya, provisioned by the identity provider into Kinase Atlas as a reviewer."""
    person = User.objects.create_user("priya.raman@example.org", name=name)
    if signed_in:
        person.last_login = timezone.now()
        person.save(update_fields=["last_login"])
    membership = ProjectMembership.objects.create(
        project=world.project, user=person, role=ProjectRole.VIEWER
    )
    LabRoleGrant.objects.create(
        membership=membership, role=REVIEWER, granted_by=world.users["org_admin"]
    )
    return person


def offered(world: World, ref: str, stage: str) -> dict[str, dict[str, Any]]:
    found = Api(world.browser("editor")).every(review_path(ref, stage) + "/eligible")
    return {person["id"]: person for person in found}


def test_a_reviewer_who_has_not_signed_in_yet_is_offered_by_email(world: World) -> None:
    regulated_notebook(world)
    person = newcomer(world)
    entry = make(
        world, title="Freezer B alarm test", body=[prose("Alarm sounded at -62 °C, as set.")]
    )
    found = offered(world, entry["id"], "reviewed")
    assert found[str(person.pk)] == {
        "id": str(person.pk),
        "name": "priya.raman@example.org",
        "email": "priya.raman@example.org",
        "signed_in": False,
    }
    assert found[str(world.users["admin"].pk)]["signed_in"] is True
    row = assign(world, entry["id"], "reviewed", "admin")
    assert row["assignee"]["name"] == world.users["admin"].name

    named = Api(world.browser("editor")).put(
        review_path(entry["id"], "reviewed"),
        {
            "assignee": str(person.pk),
            "due_at": "2027-01-15T18:00:00Z",
            "version": row["version"],
            "reason": "Priya covers reviews this month.",
        },
        headers=seen(entry["revision"]),
    )
    assert named.status_code == 200, named.content
    assert named.json()["assignee"]["name"] == "priya.raman@example.org"


def test_someone_signed_in_without_a_name_is_not_offered(world: World) -> None:
    regulated_notebook(world)
    nameless = newcomer(world, signed_in=True)
    entry = make(world, title="Freezer B alarm test", body=[prose("Alarm sounded at -62 °C.")])
    assert str(nameless.pk) not in offered(world, entry["id"], "reviewed")
    # Once their identity provider sends their name, they are.
    nameless.name = "Priya Raman"
    nameless.save(update_fields=["name"])
    assert offered(world, entry["id"], "reviewed")[str(nameless.pk)]["signed_in"] is True


def test_a_review_notification_names_the_record_and_its_due_time_in_the_readers_zone(
    world: World,
) -> None:
    regulated_notebook(world)
    User.objects.filter(pk=world.users["admin"].pk).update(time_zone="America/Los_Angeles")
    entry = make(
        world,
        title="Plate reader lamp hours check, Dec",
        body=[prose("Lamp at 1,812 hours; the vendor replaces it at 2,000.")],
    )
    hrid = entry["hrid"]
    assign(world, entry["id"], "reviewed", "admin", due="2027-01-16T07:59:00Z")
    assign(world, entry["id"], "released", "viewer", due="2027-01-20T18:00:00Z")
    signed(world, "editor", entry["id"], "submitted", field="review")
    reviewer = Notification.objects.get(
        recipient=world.users["admin"], kind=kinds.REVIEW_ASSIGNED.key
    )
    assert reviewer.title == f"Review {hrid} · Plate reader lamp hours check, Dec"
    # The end of the 15th, as their clock in California shows it.
    assert reviewer.body == "Independently reviewed is due 15 Jan 2027, 23:59 PST."

    signed(world, "admin", entry["id"], "reviewed", field="review")
    # Someone whose zone Iki doesn't know is told in UTC, and told so.
    qa = Notification.objects.get(recipient=world.users["viewer"], kind=kinds.REVIEW_ASSIGNED.key)
    assert qa.body == "QA released is due 20 Jan 2027, 18:00 UTC."
    done = Notification.objects.get(
        recipient=world.users["editor"], kind=kinds.REVIEW_COMPLETED.key
    )
    assert (
        done.title
        == f"Independently reviewed completed on {hrid} · Plate reader lamp hours check, Dec"
    )


def test_a_due_time_is_said_with_its_zone() -> None:
    moment = datetime.fromisoformat("2027-07-01T07:59:00+00:00")
    said = {
        name: moment_words(moment, zone)
        for name in ("America/Los_Angeles", "Europe/Berlin", "UTC")
        if (zone := zone_named(name)) is not None
    }
    assert said == {
        "America/Los_Angeles": "1 Jul 2027, 00:59 PDT",
        "Europe/Berlin": "1 Jul 2027, 09:59 CEST",
        "UTC": "1 Jul 2027, 07:59 UTC",
    }


def test_signing_in_remembers_the_browsers_time_zone(world: World) -> None:
    person = world.users["viewer"]

    def sign_in(cookie: str) -> None:
        request = RequestFactory().get("/", HTTP_COOKIE=cookie)
        SessionMiddleware(lambda _: HttpResponse()).process_request(request)
        user_logged_in.send(sender=User, request=request, user=person)

    sign_in("iki_time_zone=Europe/Berlin")
    assert User.objects.get(pk=person.pk).time_zone == "Europe/Berlin"
    # A cookie that isn't a zone changes nothing.
    for cookie in ("iki_time_zone=../../etc/passwd", "iki_time_zone=Mars/Olympus_Mons", ""):
        sign_in(cookie)
        assert User.objects.get(pk=person.pk).time_zone == "Europe/Berlin"


def test_a_long_comment_is_quoted_to_a_word_end() -> None:
    long = "Is the 340 nm read from the reference well or the blank? " * 8
    quoted = excerpt(long)
    assert quoted.startswith("“Is the 340 nm read") and quoted.endswith("…”")
    assert len(quoted) <= EXCERPT + 3
    assert not quoted[1:-2].endswith(" ")
    assert excerpt("  Two\n\nlines  ") == "“Two lines”"
    assert excerpt("   ") == ""


@pytest.mark.usefixtures("email_on")
def test_a_mention_names_the_record_and_quotes_the_comment_as_it_reads_now(world: World) -> None:
    ready(world)
    choose(world, "author_signed")
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    entry = make(world, title="ABL1 kinase assay, plate 3")
    body = f"@{world.users['viewer'].name} is the 340 nm read from the reference well?"
    path, thread = open_thread(
        editor, {**entry, "revision": 1}, body=body, mentions=[str(world.users["viewer"].pk)]
    )
    (note,) = viewer.every("/notifications")
    assert note["title"] == f"You were mentioned on {entry['hrid']} · ABL1 kinase assay, plate 3"
    assert note["body"] == f"“{body}”"
    # The quote isn't kept with the notification: it's read from the message.
    assert Notification.objects.get(pk=note["id"]).body == ""
    send_emails()
    (email,) = [m for m in mail.outbox if m.to == [world.users["viewer"].email]]
    assert f"“{body}”" in email.body
    assert entry["hrid"] in email.subject

    (message,) = editor.every(path + "/messages")
    response(editor.delete(f"{path}/messages/{message['id']}", headers=seen(1)))
    (note,) = viewer.every("/notifications")
    assert note["body"] == "The comment was deleted."
    assert thread["id"] == note["comment_thread"]
