"""Let the runtime refresh planner statistics after an import (ADR 0056)."""

from django.db import migrations

ANALYZE = """
CREATE FUNCTION public.iki_analyze_import(target regclass)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    caller name := coalesce(nullif(current_setting('role'), 'none'), session_user);
    relation name;
BEGIN
    SELECT c.relname INTO relation
    FROM pg_class c
    WHERE c.oid = target AND c.relnamespace = 'public'::regnamespace
      AND c.relkind = 'r' AND c.relpersistence = 'p'
      AND c.relowner = current_user::regrole
      AND has_table_privilege(caller, c.oid, 'INSERT');
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Only writable import tables can be analyzed.'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    EXECUTE format('ANALYZE public.%I', relation);
END
$$;
REVOKE ALL ON FUNCTION public.iki_analyze_import(regclass) FROM PUBLIC;
"""


class Migration(migrations.Migration):
    dependencies = [("iki_core", "0013_retire_replica_observations")]
    operations = [
        migrations.RunSQL(
            ANALYZE,
            "DROP FUNCTION public.iki_analyze_import(regclass);",
            hints={"iki_migration_kind": "schema"},
        ),
    ]
