"""A record's amount moves with it in its bundle (ADR 0378): every movement of its ledger, as
it was, with whoever made it, and what it named going too.

An antibody received as 100 µL, 10 µL of it used in a Western blot: the blot comes with it,
since the movement names it. A ledger that changed here since the import it came from, or
that names a record nowhere to be found, is a problem the plan names.
"""

import contextlib
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from org_world import World
from test_bundle_imports import applied, bundle_of, upload, world

from iki_server.accounts.models import User
from iki_server.amounts import services as amounts
from iki_server.amounts.models import Amount, LowStockAlert, Movement
from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.bundles import members
from iki_server.core import identity
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.graph.models import Edge
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db
__all__ = ["world"]

SAMPLE = "acme/protein.Sample"
PREP = "acme/protein.Prep"
#: The bench assistant a technician records through, as an agent (ADR 0072).
ASSISTANT = audit.AgentInfo(client_id="bench-assistant", client_name="Bench assistant")


def technician(world: World, email: str, name: str, project: Project | None = None) -> User:
    person = User.objects.create_user(email, name)
    ProjectMembership.objects.create(
        project=project or world.project, user=person, role=ProjectRole.EDITOR
    )
    return person


def antibody(world: World, by: User, label: str = "Anti-GFP, lot 4471") -> Entity:
    """An antibody received as 100 µL."""
    made = services.create(
        by,
        SAMPLE,
        world.project,
        {"label": label},
        amount={"value": 100, "unit": "uL"},
        amount_reason="Received from the vendor",
    ).entity
    return Entity.objects.get(pk=made.pk)


def blot(
    by: User, project: Project, name: str = "Western blot, GFP-tagged HEK293 lysates"
) -> Entity:
    return Entity.objects.get(pk=services.create(by, PREP, project, {"name": name}).entity.pk)


def drawn(
    by: User, record: Entity, ul: int, *, used_in: Entity | None = None, why: str
) -> Movement:
    """``ul`` µL drawn from ``record`` through the bench assistant, as on a tablet at the bench."""
    with audit.using(audit.Context(via="mcp", oauth_client="Bench assistant", agent=ASSISTANT)):
        return amounts.draw(
            by, record, amounts.Given.of({"value": ul, "unit": "uL"}), reason=why, used_in=used_in
        )


def ledger(entity: Any) -> list[dict[str, Any]]:
    return [dict(m) for m in Movement.objects.filter(entity_id=entity).order_by("id").values()]


def amount(entity: Any) -> dict[str, Any]:
    return dict(Amount.objects.filter(entity_id=entity).values().get())


@contextlib.contextmanager
def before_ledgers() -> Iterator[None]:
    """Bundles made inside are as Iki made them before bundles had optional members."""
    registered = members.registered
    members.registered = list
    try:
        yield
    finally:
        members.registered = registered


def test_an_amount_arrives_with_its_ledger_as_it_was(world: World, tmp_path: Path) -> None:
    source: dict[str, Any] = {}

    def at_the_bench() -> list[Any]:
        priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
        anti_gfp = antibody(world, priya)
        run = blot(priya, world.project)
        drawn(priya, anti_gfp, 10, used_in=run, why="Primary for the GFP Western blot, 1:1000")
        source.update(
            antibody=anti_gfp.pk,
            blot=run.pk,
            ledger=ledger(anti_gfp.pk),
            amount=amount(anti_gfp.pk),
        )
        # Only the antibody is picked: the blot goes because its draw names it.
        return [anti_gfp]

    path = bundle_of(world, tmp_path, at_the_bench)
    bundle = reading.read(path, {}, limit=1024**3)
    assert bundle.manifest["counts"]["amounts"] == 1
    assert {e["id"] for e in bundle.records("entities.ndjson")} == {
        str(source["antibody"]),
        str(source["blot"]),
    }
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    assert made["plan"]["sections"]["amounts"] == {
        "ledgers": 1,
        "movements": 2,
        "here": 0,
        "conflicts": 0,
        "left": 0,
    }
    done = applied(api, made, reason="Moving the antibody stocks to the institute's Iki")
    assert done["state"] == "applied", done

    # Each movement as it was: its ID, its time, what it names, how and why, and by whom.
    here = ledger(source["antibody"])
    priya = User.objects.get(imported_identity__email="priya.raman@lab-a.example")
    assert priya.imported_from == identity.label() and not priya.is_active
    mapped = {"user_id": priya.pk}
    assert [{**m, "agent_id": None} for m in here] == [
        {**m, **mapped, "agent_id": None} for m in source["ledger"]
    ]
    received, used = here
    assert (received["kind"], received["balance"], received["agent_id"]) == (
        "recorded",
        Decimal(100),
        None,
    )
    assert received["reason"] == "Received from the vendor"
    assert (used["kind"], used["change"], used["balance"]) == ("drawn", Decimal(-10), Decimal(90))
    assert used["used_in_id"] == source["blot"] and used["via"] == "mcp"
    assert used["client"] == "Bench assistant"
    agent = Movement.objects.get(pk=used["id"]).agent
    assert agent is not None and agent.client_name == "Bench assistant"
    # Its amount is where its ledger left it, at the same revision.
    assert amount(source["antibody"]) == source["amount"]
    assert source["amount"]["value"] == Decimal(90) and source["amount"]["revision"] == 2
    # The blot depends on the antibody drawn into it, as the graph says here too.
    assert Edge.objects.filter(
        node_id=source["blot"], on_id=source["antibody"], kind="used"
    ).exists()
    # Whom this deployment told about low stock is its own: nothing is carried.
    assert not LowStockAlert.objects.exists()
    event = AuditEvent.objects.get(action="bundle.imported")
    assert event.data["amounts"] == {"ledgers": 1, "movements": 2}


def test_a_ledger_here_gets_the_movements_it_hasnt_yet(world: World, tmp_path: Path) -> None:
    marcus = technician(world, "marcus.webb@lab-a.example", "Marcus Webb")
    anti_gfp = antibody(world, marcus)
    added: list[str] = []

    def used_there() -> list[Any]:
        run = blot(marcus, world.project, "Western blot, GFP pull-down eluates")
        added.append(str(drawn(marcus, anti_gfp, 10, used_in=run, why="Pull-down blot").pk))
        return [anti_gfp]

    path = bundle_of(world, tmp_path, used_there)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    assert made["plan"]["sections"]["amounts"]["movements"] == 1
    assert applied(api, made)["state"] == "applied"
    ids = [str(m["id"]) for m in ledger(anti_gfp.pk)]
    assert ids[1:] == added and len(ids) == 2
    assert (amount(anti_gfp.pk)["value"], amount(anti_gfp.pk)["revision"]) == (Decimal(90), 2)


def test_a_ledger_that_changed_both_here_and_there_isnt_merged(
    world: World, tmp_path: Path
) -> None:
    marcus = technician(world, "marcus.webb@lab-a.example", "Marcus Webb")
    anti_gfp = antibody(world, marcus)

    def used_there() -> list[Any]:
        drawn(marcus, anti_gfp, 10, why="Western blot at Lab A")
        return [anti_gfp]

    path = bundle_of(world, tmp_path, used_there)
    drawn(marcus, anti_gfp, 25, why="Immunoprecipitation here")
    before = ledger(anti_gfp.pk)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert not made["plan"]["applicable"]
    assert any(
        p.startswith(f"{anti_gfp.hrid}'s amount has changed both here and where the bundle is from")
        for p in made["plan"]["problems"]
    ), made["plan"]["problems"]
    assert made["plan"]["sections"]["amounts"]["conflicts"] == 1
    assert ledger(anti_gfp.pk) == before


def test_a_movement_naming_another_projects_record_arrives_and_waits_for_it(
    world: World, tmp_path: Path
) -> None:
    named: dict[str, str] = {}

    def used_in_another_project() -> list[Any]:
        core = Project.objects.create(team=world.team, name="Protein core")
        ProjectMembership.objects.create(
            project=core, user=world.users["admin"], role=ProjectRole.ADMIN
        )
        priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
        ProjectMembership.objects.create(project=core, user=priya, role=ProjectRole.EDITOR)
        anti_gfp = antibody(world, priya)
        theirs = blot(priya, core, "Western blot for the core's GFP-nanobody screen")
        drawn(priya, anti_gfp, 10, used_in=theirs, why="Lent to the protein core")
        named.update(antibody=anti_gfp.hrid, blot=theirs.hrid, id=str(anti_gfp.pk))
        return [anti_gfp]

    # Made and exported at Lab A, whose protein core's records aren't here: only the ledger
    # names the blot, so it doesn't hold the import up (ADR 0378).
    path = bundle_of(world, tmp_path, used_in_another_project)
    outside = list(reading.read(path, {}, limit=1024**3).lines("outside.ndjson"))
    assert [(o["hrid"], o["why"]) for o in outside] == [(named["blot"], "ledger")]
    made = upload(Api(world.browser("admin")), world.project, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    (waits,) = made["plan"]["waiting"]["first"]
    assert waits["member"] == "amounts"
    assert waits["label"].startswith(f"{named['antibody']}'s draw on ")
    assert waits["label"].endswith(": what it was used in")
    assert waits["entities"] == [named["blot"]]
    assert applied(Api(world.browser("admin")), made)["state"] == "applied"
    # The whole ledger, in order, with the blot's link empty until the blot is here.
    assert [(m["change"], m["used_in_id"]) for m in ledger(named["id"])] == [
        (Decimal(100), None),
        (Decimal(-10), None),
    ]
    assert amount(named["id"])["value"] == Decimal(90)


def test_a_bundle_made_before_ledgers_went_still_applies(world: World, tmp_path: Path) -> None:
    made_there: list[Any] = []

    def received() -> list[Any]:
        anti_gfp = antibody(world, world.users["admin"])
        made_there.append(anti_gfp.pk)
        return [anti_gfp]

    with before_ledgers():
        path = bundle_of(world, tmp_path, received)
    bundle = reading.read(path, {}, limit=1024**3)
    assert "amounts" not in bundle.manifest["counts"]
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["sections"]["amounts"]["ledgers"] == 0
    assert applied(api, made)["state"] == "applied"
    # It has no amount, as a record made here without one hasn't.
    assert Entity.objects.filter(pk=made_there[0]).exists()
    assert not Amount.objects.filter(entity_id=made_there[0]).exists()
