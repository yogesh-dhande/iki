"""Every HRID number is drawn by one function, under its sequence's counter lock.

An import moves a sequence past the numbers it keeps in two steps, a draw then a set
(``iki_hrid_advance``), which hold the counter lock exclusively. A draw holds it, shared,
only while it takes its number, so no number is drawn between those two steps and the
sequence never goes back past one handed out. The lock is held for the session, not the
transaction, so that a drawer's transaction never keeps an import waiting, nor an import
a drawer; it's released however the draw ends. The seed, 7803, is
``iki_server.entities.hrids.COUNTER``.
"""

from django.db import migrations

DRAW = """
CREATE FUNCTION iki_hrid_draw(sequence text) RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE
    counter regclass := sequence::regclass;
    key bigint := hashtextextended(sequence, 7803);
    drawn bigint;
BEGIN
    BEGIN
        PERFORM pg_advisory_lock_shared(key);
        drawn := nextval(counter);
    EXCEPTION WHEN OTHERS OR query_canceled THEN
        PERFORM pg_advisory_unlock_shared(key);
        RAISE;
    END;
    PERFORM pg_advisory_unlock_shared(key);
    RETURN drawn;
END
$$;
"""

REMOVE = "DROP FUNCTION iki_hrid_draw(text);"


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0033_guard_lapse")]

    operations = [migrations.RunSQL(DRAW, REMOVE, hints={"iki_migration_kind": "schema"})]
