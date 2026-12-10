"""An import's advance of an HRID sequence holds its counter lock (``iki_hrid_draw``).

Its draw and its set are then one step to everything drawing from the sequence: no
number is drawn between them, so the set never moves the sequence back past one handed
out. The lock is held only for those two statements, and released however they end.
"""

from django.db import migrations

ADVANCE = """
CREATE OR REPLACE FUNCTION iki_hrid_advance(sequence text, number bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    counter regclass;
    key bigint;
    drawn bigint;
BEGIN
    IF sequence !~ '^iki_hrid_[a-z0-9_]+$' THEN
        RAISE EXCEPTION '% is not an HRID sequence', sequence
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    counter := format('public.%I', sequence)::regclass;
    key := hashtextextended(sequence, 7803);
    BEGIN
        PERFORM pg_advisory_lock(key);
        drawn := nextval(counter);
        IF drawn < number THEN
            PERFORM setval(counter, number);
        END IF;
    EXCEPTION WHEN OTHERS OR query_canceled THEN
        PERFORM pg_advisory_unlock(key);
        RAISE;
    END;
    PERFORM pg_advisory_unlock(key);
END
$$;
"""

#: As 0004 made it.
UNLOCKED = """
CREATE OR REPLACE FUNCTION iki_hrid_advance(sequence text, number bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    drawn bigint;
BEGIN
    IF sequence !~ '^iki_hrid_[a-z0-9_]+$' THEN
        RAISE EXCEPTION '% is not an HRID sequence', sequence
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    drawn := nextval(format('public.%I', sequence)::regclass);
    IF drawn < number THEN
        PERFORM setval(format('public.%I', sequence)::regclass, number);
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("iki_bundles", "0007_export_scanned_blobs")]

    operations = [migrations.RunSQL(ADVANCE, UNLOCKED, hints={"iki_migration_kind": "schema"})]
