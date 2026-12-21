"""Maintain claims for a multi-row insert in one statement per uniqueness rule."""

from django.db import migrations

KEEP = """
CREATE OR REPLACE FUNCTION iki_unique_keep_inserted() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $$
DECLARE
    scope text := CASE TG_ARGV[3] WHEN 'registry' THEN 'registry_id' ELSE 'owner_project_id' END;
    target text := CASE TG_ARGV[3] WHEN 'registry' THEN 'registry_id' ELSE 'project_id' END;
    populated text;
BEGIN
    -- Preserve the row trigger's cleanup if a row was replaced for an existing entity.
    EXECUTE format('DELETE FROM %I.iki_unique_value u USING added n'
                   ' WHERE u.entity_id = n.entity_id AND u.key = $1', TG_TABLE_SCHEMA)
        USING TG_ARGV[0];

    -- A blank compared field cannot make a claim. Only project populated rows to JSON.
    SELECT string_agg(format('n.%I IS NOT NULL', col), ' AND ')
        INTO populated FROM jsonb_array_elements_text(TG_ARGV[1]::jsonb) AS c(col);
    EXECUTE format(
        'INSERT INTO %1$I.iki_unique_value (%2$I, key, value, digest, entity_id) '
        'SELECT e.%3$I, $1, v.value, sha256(convert_to(v.value, ''UTF8'')), e.id '
        'FROM added n JOIN %1$I.iki_entity e ON e.id = n.entity_id '
        'CROSS JOIN LATERAL (SELECT %1$I.iki_rule_values(to_jsonb(n), $2, $3) AS value '
        'OFFSET 0) v WHERE e.%3$I IS NOT NULL AND (%4$s) AND v.value IS NOT NULL',
        TG_TABLE_SCHEMA, target, scope, COALESCE(populated, 'true'))
        USING TG_ARGV[0], TG_ARGV[1], TG_ARGV[2];
    RETURN NULL;
END
$$;
"""

PREVIOUS = """
DO $$
DECLARE
    guard record;
BEGIN
    FOR guard IN
        SELECT i.tgname AS insert_name, i.tgrelid::regclass AS relation,
               pg_get_triggerdef(u.oid) AS update_definition
        FROM pg_trigger i LEFT JOIN pg_trigger u
            ON u.tgrelid = i.tgrelid AND u.tgname = 'iki_rule__' || substr(i.tgname, 11)
            AND u.tgfoid = 'iki_unique_keep()'::regprocedure
        WHERE i.tgfoid = 'iki_unique_keep_inserted()'::regprocedure
        ORDER BY i.tgrelid, i.tgname
    LOOP
        IF guard.update_definition IS NULL THEN
            RAISE EXCEPTION 'The INSERT guard % on % has no matching UPDATE guard',
                guard.insert_name, guard.relation;
        END IF;
        EXECUTE regexp_replace(guard.update_definition,
            '^CREATE TRIGGER (.*?) AFTER UPDATE OF ',
            'CREATE OR REPLACE TRIGGER \\1 AFTER INSERT OR UPDATE OF ');
        EXECUTE format('DROP TRIGGER %I ON %s', guard.insert_name, guard.relation);
    END LOOP;
END $$;
DROP FUNCTION iki_unique_keep_inserted();
"""


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0050_hrid_prefix")]

    operations = [
        migrations.RunSQL(
            KEEP, PREVIOUS, hints={"iki_migration_kind": "schema", "iki_core_schema_block": True}
        )
    ]
