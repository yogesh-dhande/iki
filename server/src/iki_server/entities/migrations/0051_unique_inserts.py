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


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0050_hrid_prefix")]

    # Keep the function on reverse so installed INSERT guards still enforce their rules
    # until sync_plugins replaces them with the older combined guards.
    operations = [migrations.RunSQL(KEEP, migrations.RunSQL.noop)]
