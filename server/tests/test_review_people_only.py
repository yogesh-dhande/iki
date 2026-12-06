"""Changing how records are reviewed is a person's act (ADRs 0302, 0303, 0370).

A service account's own credential, even one made a project's Admin, can't choose, clear
or compose a review procedure, or apply a starter: each endpoint answers 403 and says why,
and nothing changes. An app or agent a person lets act for them still can, as that person,
named beside them (ADRs 0072, 0073); the web app doesn't offer a service account editing.
"""

from typing import Any

import pytest
from api_client import problem
from org_world import World, build_world
from test_api_access import review_choice, review_composition
from test_oauth import basic, bearer, form_post, signed_in_token

from iki_server.accounts import service_accounts
from iki_server.audit.models import AuditEvent
from iki_server.oauth import services as oauth
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.reviews import compose
from iki_server.reviews.choices import PEOPLE_ONLY
from iki_server.reviews.models import Choice, Composition

pytestmark = pytest.mark.django_db

PURITY = "acme/protein.PurityCheck"


@pytest.fixture
def world() -> World:
    return build_world()


def robot(world: World) -> tuple[Any, str]:
    """A LIMS bridge's service account, an Admin of Kinase Atlas, and its own token."""
    admin = world.users["org_admin"]
    account = service_accounts.create("LIMS bridge", "Posts instrument results.", by=admin)
    ProjectMembership.objects.create(project=world.project, user=account, role=ProjectRole.ADMIN)
    credential = oauth.create_credential(account, "LIMS server", ["read", "write"], by=admin)
    tokens = form_post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "read write"},
        Authorization=basic(credential.client.client_id, credential.secret),
    ).json()
    return account, tokens["access_token"]


def starter_apply(world: World) -> tuple[str, Any]:
    return "/starters/acme/protein.purity_review/apply", {
        "project": str(world.project.pk),
        "version": "1.0.0",
        "flow": "two_person",
        "role_assignments": {},
        "plan": "0" * 64,
    }


#: Each operation that changes how a project's records are reviewed.
CHANGES = [
    ("PUT", "/review-choices/{name}", review_choice("PUT", project=True)),
    ("POST", "/review-choices/{name}/clear", review_choice("clear", project=True)),
    ("POST", "/review-compositions/{name}/check", review_composition("check", project=True)),
    ("PUT", "/review-compositions/{name}", review_composition("PUT", project=True)),
    ("POST", "/starters/{name}/apply", starter_apply),
]


@pytest.mark.parametrize(("method", "template", "build"), CHANGES, ids=[c[1] for c in CHANGES])
def test_a_service_account_cant_change_how_records_are_reviewed(
    world: World, method: str, template: str, build: Any
) -> None:
    path, body = build(world)
    _, token = robot(world)
    reviews = AuditEvent.objects.filter(action__startswith="review.")
    choices, events = Choice.objects.count(), reviews.count()
    refused = problem(bearer(token, method, path, body), 403, "forbidden")
    assert refused["detail"] == PEOPLE_ONLY
    assert Choice.objects.count() == choices
    assert not Composition.objects.exists()
    assert reviews.count() == events


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        (
            "POST",
            "/starters/acme/protein.purity_review/default",
            {"version": "1.0.0", "flow": "two_person", "reason": "SOP-QC-007"},
        ),
        ("POST", "/starters/acme/protein.purity_review/default/clear", {"reason": "Retired"}),
        ("PUT", f"/review-choices/{PURITY}", None),
        ("POST", f"/review-choices/{PURITY}/clear", {"reason": "SOP-QA-014 retired"}),
    ],
    ids=["starter default", "starter default clear", "choice default", "choice default clear"],
)
def test_a_service_account_cant_set_the_deployments_default(
    world: World, method: str, path: str, body: Any
) -> None:
    """A deployment's default is an Org Admin's, which a service account can't be."""
    if body is None:
        body = review_choice("PUT")(world)[1]
    _, token = robot(world)
    problem(bearer(token, method, path, body), 403, "forbidden")
    assert not Choice.objects.filter(project__isnull=True).exists()


def test_a_service_account_reads_the_stages_but_isnt_offered_editing(world: World) -> None:
    path, _ = review_composition("GET", project=True)(world)
    account, token = robot(world)
    read = bearer(token, "GET", path)
    assert read.status_code == 200, read.content
    assert read.json()["can_edit"] is False
    assert not compose.can_edit(account, world.project)


def test_an_app_acting_for_the_projects_admin_still_chooses_as_them(world: World) -> None:
    """A person's consent or delegation makes an app's change theirs, with the app named
    beside them (ADRs 0072, 0073): it isn't a service account's."""
    path, body = review_choice("PUT", project=True)(world)
    _, tokens = signed_in_token(world, "admin")
    made = bearer(tokens["access_token"], "PUT", path, body)
    assert made.status_code == 200, made.content
    event = AuditEvent.objects.get(action="review.procedure_chosen")
    assert event.actor == world.users["admin"]
    assert event.agent is not None
