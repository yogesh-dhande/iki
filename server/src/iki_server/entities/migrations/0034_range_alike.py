"""A ``no_overlap`` rule's ``unless_same`` fields (ADR 0327): records with the same values of
them may overlap, as two pulls of one tube from the same storage may. Each range's row
keeps what it's alike by, ``alike``, and the exclusion constraints refuse an overlap only
of rows that differ in it. A rule without such fields keeps each row alike only itself,
its record's ID, so it refuses every overlap as before.

The trigger function takes the rule's ``unless_same`` columns as a seventh argument; a
trigger installed before, without it, keeps each row alike only itself.
"""

import django.contrib.postgres.constraints
from django.db import migrations, models

KEEP = r"""
-- TG_ARGV: the rule's key, the columns ranges are per, what counts, the columns the range
-- starts and ends at, the kind of range (date, datetime or number), and the columns
-- records with the same values of may overlap (`unless_same`, ADR 0327).
CREATE OR REPLACE FUNCTION iki_rule_range_keep() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    new_scope text;
    old_scope text;
    new_during tstzrange;
    old_during tstzrange;
    new_span numrange;
    old_span numrange;
    new_alike text;
    old_alike text;
    alike_columns text := CASE WHEN TG_NARGS > 6 THEN TG_ARGV[6] ELSE '[]' END;
BEGIN
    EXECUTE format('SELECT %I.iki_rule_values($1, $2, $3)', TG_TABLE_SCHEMA)
        INTO new_scope USING to_jsonb(NEW), TG_ARGV[1], TG_ARGV[2];
    EXECUTE format('SELECT during, span FROM %I.iki_rule_range($1, $2, $3, $4)', TG_TABLE_SCHEMA)
        INTO new_during, new_span USING to_jsonb(NEW), TG_ARGV[3], TG_ARGV[4], TG_ARGV[5];
    IF alike_columns <> '[]' THEN
        EXECUTE format('SELECT %I.iki_rule_values($1, $2, $3)', TG_TABLE_SCHEMA)
            INTO new_alike USING to_jsonb(NEW), alike_columns, '{}';
    END IF;
    -- Alike only itself: no other record's ID is its.
    new_alike := COALESCE(new_alike, NEW.entity_id::text);
    IF TG_OP = 'UPDATE' THEN
        EXECUTE format('SELECT %I.iki_rule_values($1, $2, $3)', TG_TABLE_SCHEMA)
            INTO old_scope USING to_jsonb(OLD), TG_ARGV[1], TG_ARGV[2];
        EXECUTE format('SELECT during, span FROM %I.iki_rule_range($1, $2, $3, $4)',
                       TG_TABLE_SCHEMA)
            INTO old_during, old_span USING to_jsonb(OLD), TG_ARGV[3], TG_ARGV[4], TG_ARGV[5];
        IF alike_columns <> '[]' THEN
            EXECUTE format('SELECT %I.iki_rule_values($1, $2, $3)', TG_TABLE_SCHEMA)
                INTO old_alike USING to_jsonb(OLD), alike_columns, '{}';
        END IF;
        old_alike := COALESCE(old_alike, OLD.entity_id::text);
        IF new_scope IS NOT DISTINCT FROM old_scope AND new_during IS NOT DISTINCT FROM old_during
           AND new_span IS NOT DISTINCT FROM old_span AND new_alike = old_alike THEN
            RETURN NULL;
        END IF;
    END IF;
    EXECUTE format('DELETE FROM %I.iki_range_value WHERE entity_id = $1 AND key = $2',
                   TG_TABLE_SCHEMA)
        USING NEW.entity_id, TG_ARGV[0];
    IF new_scope IS NOT NULL AND (new_during IS NOT NULL OR new_span IS NOT NULL) THEN
        EXECUTE format(
            'INSERT INTO %1$I.iki_range_value '
            '(project_id, key, scope, during, span, alike, entity_id) '
            'SELECT owner_project_id, $2, $3, $4, $5, $6, id FROM %1$I.iki_entity '
            'WHERE id = $1 AND owner_project_id IS NOT NULL',
            TG_TABLE_SCHEMA)
            USING NEW.entity_id, TG_ARGV[0], new_scope, new_during, new_span, new_alike;
    END IF;
    RETURN NULL;
END
$$;
"""

KEPT = r"""
CREATE OR REPLACE FUNCTION iki_rule_range_keep() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    new_scope text;
    old_scope text;
    new_during tstzrange;
    old_during tstzrange;
    new_span numrange;
    old_span numrange;
BEGIN
    EXECUTE format('SELECT %I.iki_rule_values($1, $2, $3)', TG_TABLE_SCHEMA)
        INTO new_scope USING to_jsonb(NEW), TG_ARGV[1], TG_ARGV[2];
    EXECUTE format('SELECT during, span FROM %I.iki_rule_range($1, $2, $3, $4)', TG_TABLE_SCHEMA)
        INTO new_during, new_span USING to_jsonb(NEW), TG_ARGV[3], TG_ARGV[4], TG_ARGV[5];
    IF TG_OP = 'UPDATE' THEN
        EXECUTE format('SELECT %I.iki_rule_values($1, $2, $3)', TG_TABLE_SCHEMA)
            INTO old_scope USING to_jsonb(OLD), TG_ARGV[1], TG_ARGV[2];
        EXECUTE format('SELECT during, span FROM %I.iki_rule_range($1, $2, $3, $4)',
                       TG_TABLE_SCHEMA)
            INTO old_during, old_span USING to_jsonb(OLD), TG_ARGV[3], TG_ARGV[4], TG_ARGV[5];
        IF new_scope IS NOT DISTINCT FROM old_scope AND new_during IS NOT DISTINCT FROM old_during
           AND new_span IS NOT DISTINCT FROM old_span THEN
            RETURN NULL;
        END IF;
    END IF;
    EXECUTE format('DELETE FROM %I.iki_range_value WHERE entity_id = $1 AND key = $2',
                   TG_TABLE_SCHEMA)
        USING NEW.entity_id, TG_ARGV[0];
    IF new_scope IS NOT NULL AND (new_during IS NOT NULL OR new_span IS NOT NULL) THEN
        EXECUTE format(
            'INSERT INTO %1$I.iki_range_value (project_id, key, scope, during, span, entity_id) '
            'SELECT owner_project_id, $2, $3, $4, $5, id FROM %1$I.iki_entity '
            'WHERE id = $1 AND owner_project_id IS NOT NULL',
            TG_TABLE_SCHEMA)
            USING NEW.entity_id, TG_ARGV[0], new_scope, new_during, new_span;
    END IF;
    RETURN NULL;
END
$$;
"""


def _apart(name: str, column: str) -> django.contrib.postgres.constraints.ExclusionConstraint:
    """Ranges of a rule's records per the same values that overlap, unless they're alike."""
    return django.contrib.postgres.constraints.ExclusionConstraint(
        condition=models.Q((f"{column}__isnull", False)),
        expressions=[
            ("project", "="),
            ("key", "="),
            ("scope", "="),
            (column, "&&"),
            ("alike", "<>"),
        ],
        name=name,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0033_guard_lapse"),
    ]

    operations = [
        migrations.AddField(
            model_name="rangevalue",
            name="alike",
            field=models.CharField(default="", max_length=600),
            preserve_default=False,
        ),
        # Each range kept before is alike only itself, as its rule had no `unless_same`.
        migrations.RunSQL(
            "UPDATE iki_range_value SET alike = entity_id::text", migrations.RunSQL.noop
        ),
        migrations.RemoveConstraint(model_name="rangevalue", name="iki_range_value_apart"),
        migrations.RemoveConstraint(model_name="rangevalue", name="iki_range_value_span_apart"),
        migrations.AddConstraint(
            model_name="rangevalue",
            constraint=_apart("iki_range_value_apart", "during"),
        ),
        migrations.AddConstraint(
            model_name="rangevalue",
            constraint=_apart("iki_range_value_span_apart", "span"),
        ),
        migrations.RunSQL(KEEP, KEPT),
    ]
