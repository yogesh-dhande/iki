"""HRIDs are in byte order (ADR 0103): the C collation, the same on every machine and through
every operating system update, with each prefix's IDs together."""

from typing import Any

import pytest
from conftest import allow_test_flush
from django.core import signing
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from org_world import World, build_world

from iki_server.api import pagination
from iki_server.api.pagination import PageParams
from iki_server.api.problems import Problem
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.plugins import sync

PROTEIN = "acme/protein.Protein"
#: The indexes of HRIDs a migration leaves, each with its operator class.
INDEXES = {
    "iki_entity_hrid_id": "text_ops",
    "iki_entity_hrid_once": "text_ops",
    "iki_entity_hrid_sorted": "text_ops",
    "iki_entity_hrid_trgm": "gin_trgm_ops",
}


def _rows(sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return list(cursor.fetchall())


def _column_collation() -> str:
    [(name,)] = _rows(
        "SELECT c.collname FROM pg_attribute a JOIN pg_collation c ON c.oid = a.attcollation "
        "WHERE a.attrelid = 'iki_entity'::regclass AND a.attname = 'hrid'"
    )
    return str(name)


def _hrid_indexes() -> dict[str, tuple[bool, str, str]]:
    """Each index with an HRID key: whether it's valid, the key's collation and its class."""
    rows = _rows(
        """SELECT i.indexrelid::regclass::text, i.indisvalid AND i.indisready, coll.collname,
                  opc.opcname
           FROM pg_index i
           CROSS JOIN LATERAL unnest(i.indkey::int2[], i.indcollation::oid[], i.indclass::oid[])
               AS k(attnum, coll_oid, class_oid)
           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
           LEFT JOIN pg_collation coll ON coll.oid = k.coll_oid
           JOIN pg_opclass opc ON opc.oid = k.class_oid
           WHERE i.indrelid = 'iki_entity'::regclass AND a.attname = 'hrid'"""
    )
    return {name: (valid, collation, opclass) for name, valid, collation, opclass in rows}


def _numbered(world: World, hrids: list[str]) -> None:
    """Proteins with these HRIDs, as an import keeps them from where they were made."""
    for residue, hrid in zip("ACDEFGHIK", hrids, strict=False):
        made = services.create(
            world.users["admin"], PROTEIN, world.project, {"sequence": f"MKY{residue}"}
        ).entity
        entity = Entity.objects.get(pk=made.pk)
        Entity.objects.filter(pk__in=[entity.pk, entity.entry_id]).update(hrid=hrid)


def _in_order(hrids: list[str]) -> list[str]:
    return list(
        Entity.objects.filter(hrid__in=hrids, entry__isnull=True)
        .order_by("hrid")
        .values_list("hrid", flat=True)
    )


@pytest.mark.django_db
def test_hrids_are_in_byte_order_in_the_column_and_every_index() -> None:
    assert _column_collation() == "C"
    assert _hrid_indexes() == {name: (True, "C", opclass) for name, opclass in INDEXES.items()}
    # Still checked against the ASCII rule, so byte order is the order of these characters.
    assert _rows(
        "SELECT convalidated FROM pg_constraint "
        "WHERE conrelid = 'iki_entity'::regclass AND conname = 'iki_entity_hrid'"
    ) == [(True,)]


@pytest.mark.django_db
def test_a_default_collation_column_compares_with_hrids_in_byte_order() -> None:
    """A staging table's text, in the database's collation, meets HRIDs in theirs: the
    column's own collation wins over the default, so the comparison is in bytes, not an
    error, and a join on HRIDs still finds each."""
    world = build_world()
    _numbered(world, ["AA-100", "AA1-000", "AA-200"])
    with connection.cursor() as cursor:
        cursor.execute("CREATE TEMPORARY TABLE staged (hrid text) ON COMMIT DROP")
        cursor.execute("INSERT INTO staged VALUES ('AA-100'), ('AA1-000'), ('AA-200'), ('AA-150')")
    found = _rows(
        "SELECT s.hrid FROM staged s JOIN iki_entity e ON e.hrid = s.hrid AND e.entry_id IS NULL "
        "ORDER BY e.hrid"
    )
    assert found == [("AA-100",), ("AA-200",), ("AA1-000",)]
    before = _rows(
        "SELECT s.hrid FROM staged s WHERE EXISTS (SELECT FROM iki_entity e "
        "WHERE e.hrid > s.hrid AND e.hrid LIKE 'AA1-%') ORDER BY s.hrid COLLATE \"C\""
    )
    assert before == [("AA-100",), ("AA-150",), ("AA-200",)]


@pytest.mark.django_db
def test_a_list_cursor_in_hrid_order_from_before_byte_order_starts_again() -> None:
    world = build_world()
    _numbered(world, ["AA-100", "AA-200", "AA-300"])
    records = Entity.objects.filter(hrid__startswith="AA-", entry__isnull=True)
    first = pagination.page_by(records, PageParams(cursor=None, limit=1), by=("hrid", "pk"))
    cursor = first["next_cursor"]
    after = pagination.page_by(records, PageParams(cursor=cursor, limit=1), by=("hrid", "pk"))
    assert [e.hrid for e in after["items"]] == ["AA-200"]
    payload = signing.Signer(salt=pagination._HRID_SALT).unsign_object(cursor)
    before = signing.Signer(salt="iki.api.cursor").sign_object(payload, compress=True)
    with pytest.raises(Problem) as refused:
        pagination.page_by(records, PageParams(cursor=before, limit=1), by=("hrid", "pk"))
    assert refused.value.status == 422
    # A list in another order goes on with the cursors it signed before.
    by_time = pagination.page_by(records, PageParams(cursor=None, limit=1), by=("created_at", "pk"))
    signing.Signer(salt="iki.api.cursor").unsign_object(by_time["next_cursor"])


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("release_migration_memory")
def test_the_migration_reorders_existing_hrids_both_ways() -> None:
    """An upgraded database's HRIDs change order in place: forwards into bytes, with the
    pattern index gone and the others rebuilt, and back into the database's collation."""
    world = build_world()
    hrids = ["AA-100", "AA1-000", "AA-200"]
    _numbered(world, hrids)
    count = Entity.objects.count()
    [(database,)] = _rows("SELECT datcollate FROM pg_database WHERE datname = current_database()")
    with connection.cursor() as cursor:
        # As `migrate` does before it runs: the analysts' views hold on to the column.
        sync.drop_views(cursor)
    executor = MigrationExecutor(connection)
    try:
        executor.migrate([("iki_entities", "0063_recorded_names")])
        assert _column_collation() == "default"
        before = _hrid_indexes()
        assert before["iki_entity_hrid_prefix"] == (True, "default", "varchar_pattern_ops")
        if database.startswith("en_US"):
            # The database's own order puts AA1- inside the AA- block.
            assert _in_order(hrids) == ["AA-100", "AA1-000", "AA-200"]
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        allow_test_flush()
        sync.sync()
    assert Entity.objects.count() == count
    assert _column_collation() == "C"
    assert _hrid_indexes() == {name: (True, "C", opclass) for name, opclass in INDEXES.items()}
    assert _in_order(hrids) == ["AA-100", "AA-200", "AA1-000"]
