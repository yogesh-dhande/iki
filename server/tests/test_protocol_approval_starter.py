"""A project's protocols, approved as its Admin chose from a starter (ADRs 0302, 0303, 0335):
the starter is how a project gets to write protocols at all; a protocol and its first
version are made together, or neither is; and every kind of reviewed record a project can
make has a starter that offers its review, so no kind is left that no one can choose for."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from api_client import Api, problem, seen
from first_party_dependencies import FIRST_PARTY
from org_world import World, build_world
from test_notebook_entries import AUTHOR, response
from test_signatures import begin, evidence, ready, second_factor_provider, signed

from iki_server.entities import protocols
from iki_server.entities.models import Entity, Revision
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant, ProjectMembership
from iki_server.org.services import Refused
from iki_server.signatures import services as signing
from iki_server.signatures.models import Status
from iki_spec.builtin import core_plugin
from iki_spec.effective import resolve_one, review_of
from iki_spec.procedures import misfits
from iki_spec.validate import load_plugin

pytestmark = pytest.mark.django_db

STARTER = "iki/core.notebook_protocol_review"
APPROVER = "iki/core.protocol_approver"
PUBLISHER = "iki/core.protocol_publisher"
NI_NTA = "Ni-NTA purification of His6-PRKACA from E. coli BL21(DE3)"
METHOD = [
    {"kind": "section", "date": "2026-12-06", "heading": "Lysis"},
    {
        "kind": "step",
        "instruction": "Resuspend the pellet in 40 mL lysis buffer (50 mM Tris pH 8.0, "
        "300 mM NaCl, 10 mM imidazole) and sonicate on ice, 10 × 10 s.",
        "required": True,
    },
    {
        "kind": "step",
        "instruction": "Clarify at 20,000 × g for 30 min at 4 °C.",
        "required": True,
    },
    {"kind": "section", "date": "2026-12-06", "heading": "Purification"},
    {
        "kind": "step",
        "instruction": "Load onto 2 mL Ni-NTA resin; wash with 20 column volumes of 25 mM "
        "imidazole, then elute in 250 mM imidazole.",
        "required": True,
    },
]


@pytest.fixture
def world() -> World:
    world = build_world()
    ready(world, second_factor_provider())
    return world


def api(world: World, who: str = "editor") -> Api:
    return Api(world.browser(who))


def membership(world: World, who: str) -> str:
    return str(ProjectMembership.objects.get(project=world.project, user=world.users[who]).pk)


def apply_starter(world: World, flow: str, **people: tuple[str, ...]) -> dict[str, Any]:
    """As the project's Admin does in Project settings → Starters: preview, then apply."""
    admin = api(world, "admin")
    body = {
        "version": "1.0.0",
        "flow": flow,
        "project": str(world.project.pk),
        "role_assignments": {
            role: [membership(world, w) for w in who] for role, who in people.items()
        },
    }
    plan = response(admin.post(f"/starters/{STARTER}/preview", body))
    return response(
        admin.post(
            f"/starters/{STARTER}/apply", {**body, "reason": "QC scope", "plan": plan["plan"]}
        )
    )


def new_protocol(world: World, **first: Any) -> Any:
    return api(world).post(
        "/notebook-protocols",
        {
            "project": str(world.project.pk),
            "title": NI_NTA,
            "first_version": {
                "version": "1",
                "effective_from": datetime.now(UTC).date().isoformat(),
                "body": [],
                **first,
            },
        },
    )


def write_method(world: World, made: dict[str, Any]) -> dict[str, Any]:
    """The author writes the method into the draft the protocol was made with."""
    path = f"/notebook-protocol-versions/{made['first_version']['id']}"
    return response(
        api(world).patch(path, {"body": METHOD}, headers=seen(made["first_version"]["revision"]))
    )


def current(world: World, ref: str, who: str = "editor") -> dict[str, Any]:
    return response(api(world, who).get(f"/notebook-protocol-versions/{ref}"))


def nothing_made() -> None:
    assert not Entity.objects.filter(type__in=[protocols.PROTOCOL, protocols.VERSION]).exists()
    assert not Revision.objects.filter(
        entity__type__in=[protocols.PROTOCOL, protocols.VERSION]
    ).exists()


def test_the_starter_offers_research_and_regulated_qc_protocol_approval(world: World) -> None:
    listed = response(api(world, "admin").get("/starters", project=str(world.project.pk)))
    found = next(s for s in listed["items"] if s["id"] == STARTER)
    assert found["label"] == "Notebook protocol approval"
    assert found["procedure"] == protocols.REVIEW_PROCEDURE
    assert found["types"] == [protocols.VERSION]
    assert found["suggested"] == "research"
    research, regulated = found["flows"]
    assert (research["id"], research["states"]) == ("research", ["recorded", "signed"])
    assert research["required_roles"] == [AUTHOR]
    assert (regulated["id"], regulated["states"]) == (
        "regulated_qc",
        ["recorded", "submitted", "approved"],
    )
    assert regulated["required_roles"] == sorted([AUTHOR, APPROVER])
    # The approver signs independently of the author.
    assert regulated["independent_roles"] == sorted([AUTHOR, APPROVER])
    assert "Protocol publisher" in regulated["summary"]
    # Admin → Review procedures lists the same starters, for the deployment's default.
    defaults = response(api(world, "org_admin").get("/starters"))
    assert STARTER in [s["id"] for s in defaults["items"]]


def test_an_admin_applies_regulated_qc_and_a_protocol_is_written_and_approved(
    world: World,
) -> None:
    applied = apply_starter(world, "regulated_qc", **{AUTHOR: ("editor",), APPROVER: ("admin",)})
    assert applied["grants_to_add"] == {
        AUTHOR: [membership(world, "editor")],
        APPROVER: [membership(world, "admin")],
    }
    made = response(new_protocol(world), 201)
    assert made["protocol"]["title"] == NI_NTA
    first = made["first_version"]
    assert (first["version"], first["review"], first["publication"]) == (
        "1",
        "recorded",
        "unpublished",
    )
    written = write_method(world, made)
    assert written["review_procedure"] == protocols.REVIEW_PROCEDURE
    assert written["review_flow"] == "regulated_qc"
    ref = first["id"]

    signed(world, "editor", ref, "submitted", field="review")
    # The author can't approve their own method, even holding the approver role.
    LabRoleGrant.objects.create(
        membership=ProjectMembership.objects.get(project=world.project, user=world.users["editor"]),
        role=APPROVER,
        granted_by=world.users["admin"],
    )
    permissions.forget(world.users["editor"])
    with pytest.raises(Refused):
        begin(world, "editor", ref, "approved", field="review")
    # A regulated approval needs a second factor.
    once = signing.finish(
        begin(world, "admin", ref, "approved", field="review"),
        evidence(world, "admin", methods=("pwd",)),
    )
    assert once.status != Status.SIGNED
    assert current(world, ref)["review"] == "submitted"
    signed(world, "admin", ref, "approved", field="review")
    approved = current(world, ref)
    assert approved["review"] == "approved"
    assert approved["approval_revision"] == approved["revision"]

    # A Protocol publisher publishes it, and entries can run it from today.
    LabRoleGrant.objects.create(
        membership=ProjectMembership.objects.get(project=world.project, user=world.users["admin"]),
        role=PUBLISHER,
        granted_by=world.users["admin"],
    )
    permissions.forget(world.users["admin"])
    published = response(
        api(world, "admin").post(
            f"/notebook-protocol-versions/{ref}/publication",
            {"state": "published"},
            headers=seen(approved["revision"]),
        )
    )
    assert published["publication"] == "published" and published["startable"]


def test_under_research_the_author_signs_and_publishes_alone(world: World) -> None:
    apply_starter(world, "research", **{AUTHOR: ("editor",)})
    made = response(new_protocol(world), 201)
    written = write_method(world, made)
    assert written["review_flow"] == "research"
    ref = made["first_version"]["id"]
    signed(world, "editor", ref, "signed", field="review")
    published = response(
        api(world).post(
            f"/notebook-protocol-versions/{ref}/publication",
            {"state": "published"},
            headers=seen(current(world, ref)["revision"]),
        )
    )
    assert published["publication"] == "published" and published["startable"]


def test_without_a_choice_nothing_is_made_and_the_admin_is_told_where_to_choose(
    world: World,
) -> None:
    refused = problem(new_protocol(world), 409, "procedure_not_chosen")
    assert refused["detail"] == (
        f"Notebook protocol version has no review procedure in {world.project.name}. A "
        "project Admin chooses one in Project settings → Starters, from “Notebook protocol "
        "approval”."
    )
    nothing_made()
    choice = response(
        api(world).get(f"/review-choices/{protocols.VERSION}", project=str(world.project.pk))
    )
    assert choice["effective"] is None


def test_a_refused_first_version_leaves_no_protocol_behind(world: World) -> None:
    apply_starter(world, "research", **{AUTHOR: ("editor",)})
    # The method names a file the project doesn't have: the version is refused after the
    # protocol was written, in the same transaction.
    missing = {"kind": "image", "image": str(uuid4()), "caption": "Gel"}
    refused = new_protocol(world, body=[missing])
    assert refused.status_code == 422, refused.content
    nothing_made()
    # Then the same protocol is made, whole.
    made = response(new_protocol(world), 201)
    assert Entity.objects.filter(type=protocols.PROTOCOL).count() == 1
    assert Entity.objects.get(pk=made["first_version"]["id"]).type == protocols.VERSION


def test_a_protocol_is_never_made_without_its_first_version(world: World) -> None:
    apply_starter(world, "research", **{AUTHOR: ("editor",)})
    body = {
        "type": protocols.PROTOCOL,
        "project": str(world.project.pk),
        "values": {"title": NI_NTA},
    }
    refused = problem(api(world).post("/entities", body), 409, "refused")
    assert refused["detail"] == protocols.WITH_FIRST_VERSION
    nothing_made()
    # Nor without its version in the request.
    assert (
        api(world)
        .post("/notebook-protocols", {"project": str(world.project.pk), "title": NI_NTA})
        .status_code
        == 422
    )
    nothing_made()


def test_every_reviewed_kind_of_record_iki_ships_has_a_starter_for_its_review() -> None:
    """A type whose records are pinned to a project's choice (ADR 0302) can't be made until
    someone chooses, and a project's Admin chooses from a starter, as an Org Admin sets a
    default from one. So each such type in core and Iki's own plugins has a starter, in any
    of them, whose procedure fits it: otherwise nothing of that kind could be made through
    the app, as protocols couldn't before core had one."""
    loaded = [core_plugin()]
    for path, dependencies in FIRST_PARTY.items():
        found = load_plugin(path, dependencies=dependencies)
        assert found.plugin is not None, found.problems
        loaded.append(found.plugin)
    types = {name: t for plugin in loaded for name, t in plugin.types.items()}
    offered = {name: q for plugin in loaded for name, q in plugin.procedures.items()}
    declared = [s for plugin in loaded for s in plugin.starters.values()]
    missing = []
    reviewed = []
    for name, entity_type in sorted(types.items()):
        review = review_of(types, entity_type)
        if entity_type.abstract or review is None or review[1].by is not None:
            continue
        reviewed.append(name)
        effective = resolve_one(types, name)
        if not any(
            s.governs in effective.chain
            and s.procedure in offered
            and not misfits(
                review[1], entity_type.label, offered[s.procedure], s.flows, fields=effective.fields
            )
            for s in declared
        ):
            missing.append(name)
    assert protocols.VERSION in reviewed
    assert missing == []
