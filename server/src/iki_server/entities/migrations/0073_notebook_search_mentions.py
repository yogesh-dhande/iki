"""A mention in a notebook's text is searched and shown as a record mention, never as the
"@" its span holds (ADR 0363). Projections an older layout built keep serving until they're
rebuilt."""

from django.db import migrations

# As 0048's, with each mention span an object replacement character (U+FFFC): a passage
# stands for the record it mentions without naming it, as each reader is shown the record
# as they can open it.
PASSAGES = """CREATE OR REPLACE FUNCTION iki_notebook_search_passages(body jsonb)
RETURNS TABLE (block_id uuid, block_order integer, part integer, passage text, file_id uuid)
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT (block->>'block_id')::uuid, block_order::integer, segment.part::integer,
           segment.passage, segment.file_id
    FROM jsonb_array_elements(body) WITH ORDINALITY AS blocks(block, block_order)
    CROSS JOIN LATERAL (
        SELECT part, btrim(regexp_replace(text, '[[:space:]]+', ' ', 'g')) AS passage,
               NULL::uuid AS file_id
        FROM unnest(ARRAY[
            block->>'heading', block->>'caption', block->>'instruction',
            block->>'prompt_label', block->>'prompt_hint', block->>'prompt_answer',
            (SELECT string_agg(
                 CASE WHEN COALESCE(span->>'mention', '') <> '' THEN chr(65532)
                      ELSE span->>'text' END, '' ORDER BY n)
             FROM jsonb_array_elements(
                 COALESCE(NULLIF(block->'prose', 'null'::jsonb), '[]'::jsonb)
             ) WITH ORDINALITY AS spans(span, n))
        ]) WITH ORDINALITY AS fields(text, part)
        UNION ALL
        SELECT 7 + n, btrim(regexp_replace(step->>'text', '[[:space:]]+', ' ', 'g')), NULL::uuid
        FROM jsonb_array_elements(
            COALESCE(NULLIF(block->'steps', 'null'::jsonb), '[]'::jsonb)
        ) WITH ORDINALITY AS steps(step, n)
        UNION ALL
        SELECT 7 + row_number() OVER (ORDER BY r, c),
               btrim(regexp_replace(cell #>> '{}', '[[:space:]]+', ' ', 'g')), NULL::uuid
        FROM jsonb_array_elements(
            COALESCE(NULLIF(block->'working_table'->'rows', 'null'::jsonb), '[]'::jsonb)
        ) WITH ORDINALITY AS working_rows(working_row, r)
        CROSS JOIN LATERAL jsonb_array_elements(
            COALESCE(NULLIF(block->'working_table'->'columns', 'null'::jsonb), '[]'::jsonb)
        ) WITH ORDINALITY AS working_columns(working_column, c)
        CROSS JOIN LATERAL (
            SELECT working_row->'cells'->(working_column->>'name') AS cell
        ) AS cells
        WHERE jsonb_typeof(cell) = 'string'
        UNION ALL
        SELECT 0, '', COALESCE(block->>'file', block->>'image')::uuid
        WHERE COALESCE(block->>'file', block->>'image') IS NOT NULL
    ) AS segment
    WHERE block->>'block_id' IS NOT NULL AND (segment.passage <> '' OR segment.file_id IS NOT NULL)
$$;
"""

PREVIOUS = """CREATE OR REPLACE FUNCTION iki_notebook_search_passages(body jsonb)
RETURNS TABLE (block_id uuid, block_order integer, part integer, passage text, file_id uuid)
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT (block->>'block_id')::uuid, block_order::integer, segment.part::integer,
           segment.passage, segment.file_id
    FROM jsonb_array_elements(body) WITH ORDINALITY AS blocks(block, block_order)
    CROSS JOIN LATERAL (
        SELECT part, btrim(regexp_replace(text, '[[:space:]]+', ' ', 'g')) AS passage,
               NULL::uuid AS file_id
        FROM unnest(ARRAY[
            block->>'heading', block->>'caption', block->>'instruction',
            block->>'prompt_label', block->>'prompt_hint', block->>'prompt_answer',
            (SELECT string_agg(span->>'text', '' ORDER BY n)
             FROM jsonb_array_elements(
                 COALESCE(NULLIF(block->'prose', 'null'::jsonb), '[]'::jsonb)
             ) WITH ORDINALITY AS spans(span, n))
        ]) WITH ORDINALITY AS fields(text, part)
        UNION ALL
        SELECT 7 + n, btrim(regexp_replace(step->>'text', '[[:space:]]+', ' ', 'g')), NULL::uuid
        FROM jsonb_array_elements(
            COALESCE(NULLIF(block->'steps', 'null'::jsonb), '[]'::jsonb)
        ) WITH ORDINALITY AS steps(step, n)
        UNION ALL
        SELECT 7 + row_number() OVER (ORDER BY r, c),
               btrim(regexp_replace(cell #>> '{}', '[[:space:]]+', ' ', 'g')), NULL::uuid
        FROM jsonb_array_elements(
            COALESCE(NULLIF(block->'working_table'->'rows', 'null'::jsonb), '[]'::jsonb)
        ) WITH ORDINALITY AS working_rows(working_row, r)
        CROSS JOIN LATERAL jsonb_array_elements(
            COALESCE(NULLIF(block->'working_table'->'columns', 'null'::jsonb), '[]'::jsonb)
        ) WITH ORDINALITY AS working_columns(working_column, c)
        CROSS JOIN LATERAL (
            SELECT working_row->'cells'->(working_column->>'name') AS cell
        ) AS cells
        WHERE jsonb_typeof(cell) = 'string'
        UNION ALL
        SELECT 0, '', COALESCE(block->>'file', block->>'image')::uuid
        WHERE COALESCE(block->>'file', block->>'image') IS NOT NULL
    ) AS segment
    WHERE block->>'block_id' IS NOT NULL AND (segment.passage <> '' OR segment.file_id IS NOT NULL)
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0072_order_existing_entries")]

    operations = [migrations.RunSQL(PASSAGES, PREVIOUS, hints={"iki_migration_kind": "schema"})]
