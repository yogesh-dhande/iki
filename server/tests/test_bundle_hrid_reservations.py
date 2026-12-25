"""An earlier allocation cannot take an HRID the reviewed plan keeps for a later member."""

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.db import connection, transaction
from django.db.utils import DataError
from org_world import World
from test_bundle_imports import applied, bundle_of, entities_of, protein, ran, upload, world
from test_hrid_prefix_moves import building

from iki_server.bundles import reading
from iki_server.entities import hrids, registry, services
from iki_server.entities.models import Entity
from iki_server.plugins import deploy, sync
from iki_server.runs import services as run_services
from iki_server.runs.models import ActionRun

PROTEIN = "acme/protein.Protein"
SAMPLE = "acme/protein.Sample"

pytestmark = pytest.mark.django_db
__all__ = ["world"]


@pytest.mark.parametrize("registered", [True, False], ids=["new-registration", "standalone-record"])
def test_the_next_entity_number_belongs_to_the_record_keeping_it(
    world: World, tmp_path: Path, registered: bool
) -> None:
    type_name = "acme/protein.Protein" if registered else "acme/protein.Sample"

    def record(value: str) -> Entity:
        values = {"sequence": value} if registered else {"label": value}
        made = services.create(world.users["admin"], type_name, world.project, values)
        return Entity.objects.get(pk=made.entity.pk)

    def give(record: Entity, hrid: str) -> None:
        Entity.objects.filter(pk__in=[record.pk, record.entry_id]).update(hrid=hrid)
        record.hrid = hrid

    taken = record("MKPALA")

    def elsewhere() -> list[Entity]:
        first, later = sorted([record("MKTAGA"), record("MKAATA")], key=lambda r: r.pk)
        last = hrids.next_hrid(registry.types()[type_name])
        prefix, _, number = last.rpartition("-")
        give(later, hrids.format_hrid(prefix, len(number), int(number) + 1))
        return [first, later]

    path = bundle_of(world, tmp_path, elsewhere)
    api = Api(world.browser("admin"))
    # Take the first source HRID without drawing another number before the apply.
    source = reading.read(path, {}, limit=1024**3)
    first, later = source.records("entities.ndjson")
    give(taken, first["hrid"])
    made = upload(api, world.project, path)
    rows = {r["id"]: r for r in entities_of(api, made)}
    assert rows[first["id"]]["hrid_here"] == ""
    assert rows[later["id"]]["hrid_here"] == later["hrid"]
    done = applied(api, made)
    assert done["state"] == "applied", done
    assert Entity.objects.get(pk=later["id"]).hrid == later["hrid"]
    assert Entity.objects.get(pk=first["id"]).hrid not in {first["hrid"], later["hrid"]}


def test_the_next_run_number_belongs_to_the_run_keeping_it(world: World, tmp_path: Path) -> None:
    first_hrid = run_services._next_hrid()
    _, _, n = first_hrid.rpartition("-")
    later_hrid = hrids.format_hrid("RUN", len(n), int(n) + 1)

    def elsewhere() -> list[Entity]:
        first = protein(world, "MKDLGG")
        later = protein(world, "MKALGA")
        ran(world, first, first, hrid=first_hrid)
        ran(world, later, later, hrid=later_hrid)
        return [first, later]

    path = bundle_of(world, tmp_path, elsewhere)
    local = protein(world, "MKGLAD")
    ran(world, local, local, hrid=first_hrid)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    count = made["plan"]["counts"]
    assert count["runs"] == 2 and count["runs_renumbered"] == 1
    done = applied(api, made)
    assert done["state"] == "applied", done
    imported = {r.imported["hrid"]: r.hrid for r in ActionRun.objects.exclude(imported={})}
    assert imported[later_hrid] == later_hrid
    assert imported[first_hrid] not in {first_hrid, later_hrid}


def test_kept_hrids_take_their_place_in_byte_order(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An import keeps the HRIDs it can (ADR 0096), whatever their prefixes, and HRIDs are in
    byte order (ADR 0103): each prefix's IDs stay together however types share prefixes, a
    taken one is renumbered, numbering goes on past those kept, and a prefix a type takes
    later starts past them too."""

    def give(record: Any, hrid: str) -> None:
        entity = Entity.objects.get(pk=record.pk)
        Entity.objects.filter(pk__in=[entity.pk, entity.entry_id]).update(hrid=hrid)

    def elsewhere() -> list[Entity]:
        # A prefix no type has here, which in the database's order would sit inside PRT-'s.
        foreign = protein(world, "MKFRGN")
        give(foreign, "PRT0-000005")
        # Another type's record numbered with Protein's prefix there.
        shared = services.create(world.users["admin"], SAMPLE, world.project, {"label": "S"})
        give(shared.entity, "PRT-000900")
        # One whose HRID a record here has.
        taken = protein(world, "MKCLSH")
        give(taken, "PRT-000777")
        return [foreign, shared.entity, taken]

    path = bundle_of(world, tmp_path, elsewhere)
    give(protein(world, "MKLOCA"), "PRT-000777")
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    done = applied(api, made)
    assert done["state"] == "applied", done
    kept = {e.hrid for e in Entity.objects.filter(hrid__in=["PRT0-000005", "PRT-000900"])}
    assert kept == {"PRT0-000005", "PRT-000900"}
    assert Entity.objects.filter(hrid="PRT-000777", entry__isnull=True).count() == 1
    # Numbering goes on past every number kept with the prefix, whichever type kept it.
    after = Entity.objects.get(pk=protein(world, "MKNEXT").pk).hrid
    assert after.startswith("PRT-") and int(after.removeprefix("PRT-")) > 900

    for descending in (False, True):
        sort = {"field": "hrid", "descending": descending}
        listed = _hrids(api, {"q": "PRT", "sort": sort})
        assert listed == sorted(listed, reverse=descending)
        assert {"PRT0-000005", "PRT-000900", "PRT-000777", after} <= set(listed)
        # Protein's prefix is one block, the other type's record in it, the foreign one past.
        block = _hrids(api, {"q": "PRT-", "sort": sort})
        assert block == [h for h in listed if h.startswith("PRT-")]
        assert "PRT-000900" in block
        assert listed.index("PRT0-000005") == (0 if descending else len(listed) - 1)
    assert _hrids(api, {"q": "prt0-", "sort": {"field": "hrid"}}) == ["PRT0-000005"]

    # Moving Protein's prefix is refused, naming its first record in byte order.
    deployed = registry.plugins()
    building(monkeypatch, {PROTEIN: "PRX"})
    first = min(
        Entity.objects.filter(type=PROTEIN, hrid__startswith="PRT-").values_list("hrid", flat=True)
    )
    (refused,) = deploy.moved_prefixes(deployed)
    assert f"such as {first}," in refused
    # A type given the foreign prefix later numbers past what was kept with it.
    with connection.cursor() as cursor:
        name = hrids.sequence_name("PRT0")
        cursor.execute(f"CREATE SEQUENCE {name} AS bigint MINVALUE 1")
        sync._start_past_records(cursor, "PRT0", name)
        cursor.execute("SELECT nextval(%s)", [name])
        assert cursor.fetchone() == (6,)


def _hrids(api: Api, body: dict[str, Any]) -> list[str]:
    """The HRIDs a search finds, in order, across its pages."""
    found: list[str] = []
    cursor = None
    while True:
        page = api.post("/entities/search", body | {"limit": 2, "cursor": cursor}).json()
        found += [row["hrid"] for row in page["items"]]
        if not (cursor := page["next_cursor"]):
            return found


@pytest.fixture
def sequence() -> Iterator[str]:
    """An HRID sequence of the test's own, so moving it on far moves no type's."""
    name = "iki_hrid_zzcounter"
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE SEQUENCE {name}")
    yield name
    with connection.cursor() as cursor:
        cursor.execute(f"DROP SEQUENCE {name}")


def _counter(sequence: str) -> list[int]:
    """The sequence's counter lock's key, as pg_locks shows it: its two halves."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT hashtextextended(%s, %s)", [sequence, hrids.COUNTER])
        (key,) = cursor.fetchone()
    return [(key >> 32) & 0xFFFFFFFF, key & 0xFFFFFFFF]


def _counter_locks(sequence: str, *, granted: bool, here: bool = False) -> int:
    """How many sessions, other than this one or only this one, hold or wait for it."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"  # noqa: S608 - ours
            " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            " AND classid::bigint = %s AND objid::bigint = %s AND objsubid = 1"
            f" AND granted = %s AND pid {'=' if here else '<>'} pg_backend_pid()",
            [*_counter(sequence), granted],
        )
        (count,) = cursor.fetchone()
    return int(count)


def _waits_for(sequence: str, other: threading.Thread) -> bool:
    """Whether another session comes to wait for the sequence's counter lock."""
    for _ in range(3000):
        if _counter_locks(sequence, granted=False):
            return True
        other.join(0.01)
    return False


def _holding(sequence: str, function: str, held: threading.Event, done: threading.Event) -> None:
    """Holds the sequence's counter lock in a session of its own, until ``done``."""
    try:
        with connection.cursor() as cursor:
            key: list[str | int] = [sequence, hrids.COUNTER]
            cursor.execute(f"SELECT {function}(hashtextextended(%s, %s))", key)
            held.set()
            done.wait(30)
            unlock = function.replace("_lock", "_unlock")
            cursor.execute(f"SELECT {unlock}(hashtextextended(%s, %s))", key)
    finally:
        connection.close()


@pytest.mark.django_db(transaction=True)
def test_nothing_draws_from_a_sequence_while_it_is_moved_on(sequence: str) -> None:
    """Moving a sequence on is a draw, then a set past the bundle's number. A number drawn
    between the two could be handed out again once the set moves the sequence back to it,
    so a draw waits while the sequence is being moved on: here, while another session holds
    the counter lock, as ``iki_hrid_advance`` does between its two steps."""
    held, done = threading.Event(), threading.Event()
    advancing = threading.Thread(target=_holding, args=(sequence, "pg_advisory_lock", held, done))
    advancing.start()
    assert held.wait(30)
    drew: dict[str, int] = {}

    def draw() -> None:
        try:
            with transaction.atomic():
                drew["number"] = hrids.draw(sequence)
        finally:
            connection.close()

    drawing = threading.Thread(target=draw)
    drawing.start()
    try:
        assert _waits_for(sequence, drawing), "The draw didn't wait for the move on."
        assert "number" not in drew
    finally:
        done.set()
        advancing.join(30)
        drawing.join(30)
    assert drew == {"number": 1}


@pytest.mark.django_db(transaction=True)
def test_a_sequence_is_moved_on_only_between_draws(sequence: str) -> None:
    """A draw holds the counter lock, shared, while it takes its number: moving the sequence
    on waits for it, so the set can't pass back over a number it drew."""
    held, done = threading.Event(), threading.Event()
    drawer = threading.Thread(
        target=_holding, args=(sequence, "pg_advisory_lock_shared", held, done)
    )
    drawer.start()
    assert held.wait(30)
    moved: list[bool] = []

    def advance() -> None:
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT iki_hrid_advance(%s, %s)", [sequence, 100])
                moved.append(True)
        finally:
            connection.close()

    advancing = threading.Thread(target=advance)
    advancing.start()
    try:
        assert _waits_for(sequence, advancing), "Moving on didn't wait for the draw."
        assert not moved
    finally:
        done.set()
        drawer.join(30)
        advancing.join(30)
    assert moved
    with transaction.atomic():
        assert hrids.draw(sequence) == 101


@pytest.mark.django_db(transaction=True)
def test_the_counter_lock_is_let_go_however_a_draw_or_a_move_on_ends(sequence: str) -> None:
    """The counter lock is the session's, not the transaction's, so that it's held only
    while a number is taken: a draw or a move on that fails lets it go all the same, or
    every later move on of that sequence would wait for this session to end."""
    with connection.cursor() as cursor:
        cursor.execute(f"ALTER SEQUENCE {sequence} MAXVALUE 2")
    with transaction.atomic():
        assert [hrids.draw(sequence), hrids.draw(sequence)] == [1, 2]
    # Past its maximum, each fails drawing, while it holds the lock.
    with pytest.raises(DataError, match="maximum value"), transaction.atomic():
        hrids.draw(sequence)
    assert _counter_locks(sequence, granted=True, here=True) == 0
    with (
        pytest.raises(DataError, match="maximum value"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("SELECT iki_hrid_advance(%s, %s)", [sequence, 2])
    assert _counter_locks(sequence, granted=True, here=True) == 0
