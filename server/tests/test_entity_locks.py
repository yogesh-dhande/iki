"""Entity row locks (ADR 0334): a change locks the entities it changes ``FOR NO KEY UPDATE``,
records before their entries, each in ID order.

A record's references are foreign keys to ``iki_entity``, checked as its transaction
commits: each check takes ``FOR KEY SHARE`` on the row it names. ``FOR UPDATE`` waits for
those, and they for it; ``FOR NO KEY UPDATE`` neither, as nothing changes an entity's
key, its ID. So a record made while a calculation writes what it refers to used to
deadlock: the new record's commit held its entry and waited for its record, which
writing the results held while it waited for the entry (ADR 0310).
"""

import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from django.db import connection, connections
from entity_lock_guard import locks_entities_for_update
from org_world import World
from test_api_entities import api_as
from test_calculations import SAMPLE, _keeping, _measuring
from test_runs import COMPUTE, protein
from test_workers import keep_connection, worker, world

from iki_server.entities import pipeline
from iki_server.entities import services as entity_services
from iki_server.entities.models import Entity
from iki_server.runs import catalog
from iki_server.runs.models import ActionRun, RunInclusion
from iki_spec.model import Keeps

__all__ = ["keep_connection", "world"]  # fixtures, from test_workers

#: How long a step waits for another, at most: far more than a lock wait needs.
PATIENCE = 20


def _registering_residues(monkeypatch: pytest.MonkeyPatch, *more: dict[str, Any]) -> None:
    """Proteins' residues, which their entries hold, worked out from their sequence, as a
    sequence's length is (iki/dna.compute_composition)."""
    compute = catalog.actions()[COMPUTE]
    _keeping(
        monkeypatch,
        **{
            COMPUTE: {
                "keeps": Keeps(input="protein", reads=("sequence",)),
                "updates": tuple(replace(u, fields=("residues",)) for u in compute.updates),
            }
        },
        **{k: v for m in more for k, v in m.items()},
    )


def _results(entity_id: str, residues: int) -> dict[str, Any]:
    return {
        "apiVersion": "iki/v1",
        "kind": "RunOutput",
        "updates": {"protein": [{"entity": entity_id, "values": {"residues": residues}}]},
    }


def _blocked_or(done: threading.Event) -> None:
    """Waits until another connection to this database waits for a lock, or ``done``."""
    deadline = time.monotonic() + PATIENCE
    while time.monotonic() < deadline and not done.is_set():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND wait_event_type = 'Lock'"
            )
            if cursor.fetchone()[0]:
                return
        time.sleep(0.02)


class _Side(threading.Thread):
    """One transaction's side of the race, on a connection of its own."""

    def __init__(self, work: Callable[[], Any]) -> None:
        super().__init__(daemon=True)
        self.work = work
        self.done = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.result = self.work()
        except BaseException as error:
            self.error = error
        finally:
            connections.close_all()
            self.done.set()


def _pause_at_entry(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event]:
    """Pauses the first thread to lock an entry for a change it gives it, there: it has
    locked its record. Returns (paused, go)."""
    paused, go = threading.Event(), threading.Event()
    lock_entry = pipeline.lock_entry
    first: list[threading.Thread] = []

    def pausing(entry_id: Any, changing: Any) -> Entity:
        if not first:
            first.append(threading.current_thread())
            paused.set()
            go.wait(PATIENCE)
        return lock_entry(entry_id, changing)

    monkeypatch.setattr(pipeline, "lock_entry", pausing)
    return paused, go


@pytest.mark.django_db(transaction=True)
def test_a_record_made_while_a_calculation_writes_what_it_refers_to_is_made(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sample of a protein made as the protein's calculation writes its entry's residues,
    as a plasmid was of a sequence (dev-ci): writing the results locks the protein's record,
    and then its entry. The sample's commit checks its reference to the entry, and then
    the record its own calculation read the protein's weight from."""
    _registering_residues(monkeypatch, _measuring())
    kit = protein(api_as(world), world.project, "kit")
    record = Entity.objects.get(pk=kit["id"])
    pod = worker(world)
    job = pod.lease().json()
    paused, go = _pause_at_entry(monkeypatch)
    writing = _Side(lambda: pod.report(job, "complete", output=_results(kit["id"], 6)))
    writing.start()
    assert paused.wait(PATIENCE)
    # The results hold the protein's record, and wait to lock its entry.
    making = _Side(
        lambda: entity_services.create(
            world.users["editor"],
            SAMPLE,
            world.project,
            {"label": "S-1", "protein": str(record.entry_id)},
        )
    )
    making.start()
    _blocked_or(making.done)
    go.set()
    for side in (making, writing):
        side.join(PATIENCE)
        assert side.done.is_set()
    assert making.error is None, making.error
    assert writing.result.status_code == 200, writing.result.content
    made = making.result.entity
    # The sample's calculation read the protein's record: its commit checked both.
    measured = ActionRun.objects.get(inputs__entity_id=made.pk)
    assert list(RunInclusion.objects.filter(run=measured).values_list("entity_id", flat=True)) == [
        record.pk
    ]
    shown = api_as(world, "viewer").get(f"/entities/{kit['id']}").json()
    assert shown["values"]["residues"] == 6


@pytest.mark.django_db(transaction=True)
def test_a_calculations_results_and_an_edit_of_its_entry_lock_in_one_order(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An edit of a record's entry locks the record, then the entry. Writing a calculation's
    results locks what it read the same way, though the entry's ID comes first."""
    _registering_residues(monkeypatch)
    kit = protein(api_as(world), world.project, "kit")
    record = Entity.objects.get(pk=kit["id"])
    assert record.entry_id is not None and record.entry_id < record.pk
    pod = worker(world)
    job = pod.lease().json()
    paused, go = _pause_at_entry(monkeypatch)
    editing = _Side(
        lambda: entity_services.update(
            world.users["editor"],
            record,
            {"ec_number": "3.4.21.4"},
            expected_revision=record.revision,
        )
    )
    editing.start()
    assert paused.wait(PATIENCE)
    # The edit holds the record and waits to lock the entry.
    writing = _Side(lambda: pod.report(job, "complete", output=_results(kit["id"], 6)))
    writing.start()
    _blocked_or(writing.done)
    go.set()
    for side in (editing, writing):
        side.join(PATIENCE)
        assert side.done.is_set()
    assert editing.error is None, editing.error
    assert writing.result.status_code == 200, writing.result.content
    shown = api_as(world, "viewer").get(f"/entities/{kit['id']}").json()
    assert (shown["values"]["ec_number"], shown["values"]["residues"]) == ("3.4.21.4", 6)


# --- The guard ----------------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_entitys_only_key_is_its_id() -> None:
    """``FOR NO KEY UPDATE`` holds a row against every change but its key's: the columns of
    a unique index without a condition or an expression, which a foreign key could name.
    An entity's other unique indexes each have a condition, so its key is its ID alone,
    which nothing changes."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT array_agg(a.attname ORDER BY a.attname) FROM pg_index i "
            "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
            "WHERE i.indrelid = 'iki_entity'::regclass AND i.indisunique "
            "AND i.indpred IS NULL AND i.indexprs IS NULL GROUP BY i.indexrelid"
        )
        keys = [row[0] for row in cursor.fetchall()]
    assert keys == [["id"]]


@pytest.mark.django_db
def test_the_guard_finds_entities_locked_for_update() -> None:
    from iki_server.amounts.models import Amount
    from iki_server.entities.models import Request
    from iki_server.entities.values import shape
    from iki_server.runs.models import Job

    def sql(queryset: Any) -> str:
        text, _ = queryset.query.get_compiler(using="default").as_sql()
        return str(text)

    def found(queryset: Any) -> bool:
        return locks_entities_for_update(sql(queryset))

    entities = Entity.objects.filter(type="acme/protein.Protein")
    proteins = shape("acme/protein.Protein").model.objects.all()
    requests = Request.objects.select_related("entity")
    assert found(entities.select_for_update())
    assert found(entities.select_for_update(of=("self",), skip_locked=True))
    assert found(proteins.select_for_update())
    assert found(requests.select_for_update(of=("entity",)))
    assert not found(entities.select_for_update(no_key=True))
    assert not found(entities.select_for_update(of=("self",), no_key=True))
    assert not found(proteins.select_for_update(no_key=True))
    assert not found(requests.select_for_update(of=("self",)))
    # Their rows, not the entities they name.
    assert not found(Amount.objects.select_for_update().filter(entity__in=entities))
    assert not found(Job.objects.select_for_update())
