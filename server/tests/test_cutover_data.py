import pytest
from django.db import connection

from iki_server.core import cutover_data, cutover_schema
from iki_server.core.models import UsageJournal, UsagePage
from iki_server.usage import journal

pytestmark = pytest.mark.django_db


def test_same_count_change_and_sequence_state() -> None:
    UsageJournal.objects.get_or_create(pk=1)
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE cutover_example (id serial PRIMARY KEY, value text)")
        cursor.execute("INSERT INTO cutover_example VALUES (DEFAULT, NULL)")
    with cutover_data.read_snapshot(60):
        before = cutover_data.capture()
    with connection.cursor() as cursor:
        cursor.execute("UPDATE cutover_example SET value = ''")
        cursor.execute("SELECT setval('cutover_example_id_seq', 1, false)")
        cursor.execute("ALTER SEQUENCE cutover_example_id_seq OWNED BY NONE")
    with cutover_data.read_snapshot(60):
        after = cutover_data.capture()
    first, second = before.tables["cutover_example"], after.tables["cutover_example"]
    assert first.rows == second.rows == 1
    assert first.definition == second.definition
    assert first.sha256 != second.sha256
    assert before.sequences["cutover_example_id_seq"].is_called
    assert not after.sequences["cutover_example_id_seq"].is_called
    assert (
        before.sequences["cutover_example_id_seq"].definition
        != after.sequences["cutover_example_id_seq"].definition
    )


def test_missing_committed_cursor() -> None:
    stream, _ = UsageJournal.objects.get_or_create(pk=1)
    UsageJournal.objects.filter(pk=stream.pk).update(tail="missing")
    with pytest.raises(cutover_data.CutoverError) as caught:
        cutover_data.usage()
    assert caught.value.code == "usage_cursor_unavailable"


def test_saved_journal_has_no_disconnected_pages() -> None:
    UsageJournal.objects.get_or_create(pk=1)
    journal.append(
        [
            {
                "id": "storage:2020-01-01",
                "kind": "storage",
                "day": "2020-01-01",
                "bucket_bytes": 20,
                "database_bytes": 100,
            }
        ]
    )
    assert cutover_data.usage().pages >= 1
    UsagePage.objects.create(cursor="orphan", previous="missing")
    with pytest.raises(cutover_data.CutoverError) as caught:
        cutover_data.usage()
    assert caught.value.code == "usage_cursor_unavailable"


def test_postgres_deparsed_checks_and_predicates_survive_reparse() -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TABLE cutover_cast (status varchar(40) NOT NULL, "
            "CONSTRAINT cutover_status CHECK (status IN ('ready'::varchar, 'done'::varchar)))"
        )
        cursor.execute(
            "CREATE INDEX cutover_ready ON cutover_cast(status) "
            "WHERE status IN ('ready'::varchar, 'done'::varchar)"
        )
        cursor.execute("INSERT INTO cutover_cast VALUES ('ready'), ('done')")
        cursor.execute(
            "SELECT conrelid, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = 'cutover_status' AND conrelid = 'cutover_cast'::regclass"
        )
        oid, check = cursor.fetchone()
        cursor.execute("SELECT pg_get_indexdef('cutover_ready'::regclass)")
        (index,) = cursor.fetchone()
        before = cutover_data._definition(oid, binary_text_cast=True)
        cursor.execute("ALTER TABLE cutover_cast DROP CONSTRAINT cutover_status")
        cursor.execute("DROP INDEX cutover_ready")
        # PostgreSQL's dump uses these deparsed definitions. The full restore drill
        # exercises actual pg_dump and pg_restore across two database endpoints.
        cursor.execute("ALTER TABLE cutover_cast ADD CONSTRAINT cutover_status " + check)
        cursor.execute(index)
        cursor.execute("SELECT pg_get_indexdef('cutover_ready'::regclass)")
        (reparsed,) = cursor.fetchone()
        cursor.execute("SHOW server_version_num")
        (version,) = cursor.fetchone()
    if version == "180006":
        assert reparsed != index
    assert cutover_data._definition(oid, binary_text_cast=True) == before


@pytest.mark.parametrize(
    "change",
    [
        "ALTER TABLE cutover_cast DROP CONSTRAINT cutover_status",
        """ALTER TABLE cutover_cast DROP CONSTRAINT cutover_status,
           ADD CONSTRAINT cutover_status
           CHECK (status IN ('ready'::varchar, 'other'::varchar))""",
        """ALTER TABLE cutover_cast DROP CONSTRAINT cutover_status,
           ADD CONSTRAINT cutover_status
           CHECK (status IN ('ready'::varchar, 'done'::varchar)) NOT VALID""",
        """ALTER TABLE cutover_cast DROP CONSTRAINT cutover_status,
           ADD CONSTRAINT cutover_status
           CHECK (status IN ('ready'::varchar, NULL::varchar))""",
        """ALTER TABLE cutover_cast DROP CONSTRAINT cutover_status,
           ADD CONSTRAINT cutover_status
           CHECK (status IN ('ready'::varchar(4), 'done'::varchar))""",
        """ALTER TABLE cutover_cast DROP CONSTRAINT cutover_status,
           ADD CONSTRAINT cutover_status
           CHECK (status NOT IN ('ready'::varchar, 'done'::varchar))""",
        """ALTER TABLE cutover_cast DROP CONSTRAINT cutover_status,
           ADD CONSTRAINT cutover_status
           CHECK (status COLLATE "C" IN ('ready'::varchar, 'done'::varchar))""",
        """DROP INDEX cutover_ready;
           CREATE INDEX cutover_ready ON cutover_cast(status)
           WHERE status IN ('ready'::varchar, 'other'::varchar)""",
        "ALTER TABLE cutover_cast ALTER COLUMN status TYPE varchar(41)",
        "ALTER TABLE cutover_cast ALTER COLUMN status SET DEFAULT 'done'",
    ],
    ids=[
        "dropped-check",
        "allowed-values",
        "unvalidated-check",
        "null",
        "length-cast",
        "operator",
        "collation",
        "index-predicate",
        "column-type",
        "column-default",
    ],
)
def test_schema_change_affects_definition(change: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TABLE cutover_cast (status varchar(40) DEFAULT 'ready', "
            "CONSTRAINT cutover_status CHECK (status IN ('ready'::varchar, 'done'::varchar)))"
        )
        cursor.execute(
            "CREATE INDEX cutover_ready ON cutover_cast(status) "
            "WHERE status IN ('ready'::varchar, 'done'::varchar)"
        )
        cursor.execute("SELECT 'cutover_cast'::regclass::oid")
        (oid,) = cursor.fetchone()
        before = cutover_data._definition(oid, binary_text_cast=True)
        cursor.execute(change)
        assert cutover_data._definition(oid, binary_text_cast=True) != before


def test_array_cast_leaves_quoted_sql_and_strings_intact() -> None:
    cast = r"(ARRAY[E'a\\b'::character varying, 'it''s, done'::character varying])::text[]"
    normalized = (
        r"ARRAY[(E'a\\b'::character varying)::text, ('it''s, done'::character varying)::text]"
    )
    quoted = "'" + cast.replace("'", "''") + "'"
    identifier = '"' + cast + '"'
    assert cutover_schema.predicate(f"{identifier} = {quoted} OR status = ANY ({cast})") == (
        f"{identifier} = {quoted} OR status = ANY ({normalized})"
    )


def test_postgres_deparsed_trigger_condition_survives_reparse() -> None:
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE cutover_cast (status varchar(40))")
        cursor.execute(
            "CREATE FUNCTION cutover_passthrough() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$"
        )
        cursor.execute(
            "CREATE TRIGGER cutover_ready BEFORE INSERT ON cutover_cast FOR EACH ROW "
            "WHEN (NEW.status IN ('ready'::varchar, 'done'::varchar)) "
            "EXECUTE FUNCTION cutover_passthrough()"
        )
        cursor.execute(
            "SELECT tgrelid, pg_get_triggerdef(oid) FROM pg_trigger "
            "WHERE tgname = 'cutover_ready' AND tgrelid = 'cutover_cast'::regclass"
        )
        oid, trigger = cursor.fetchone()
        before = cutover_data._definition(oid, binary_text_cast=True)
        cursor.execute("DROP TRIGGER cutover_ready ON cutover_cast")
        cursor.execute(trigger)
        assert cutover_data._definition(oid, binary_text_cast=True) == before
