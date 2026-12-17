"""Index the readable text of numbered notebook documents (ADR 0363)."""

from django.contrib.postgres.indexes import GinIndex
from django.db import migrations, models
from django.db.models import Q

# The same extractor feeds both the index and searches of snapshots awaiting backfill.
# Each block contributes independent passages. Prose spans are parts of the same passage.
PASSAGES = """
CREATE FUNCTION iki_notebook_search_passages(body jsonb)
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
        SELECT 0, '', COALESCE(block->>'file', block->>'image')::uuid
        WHERE COALESCE(block->>'file', block->>'image') IS NOT NULL
    ) AS segment
    WHERE block->>'block_id' IS NOT NULL AND (segment.passage <> '' OR segment.file_id IS NOT NULL)
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0042_comment_mentions")]

    operations = [
        migrations.CreateModel(
            name="NotebookSearchDocument",
            fields=[
                (
                    "entity",
                    models.OneToOneField(
                        on_delete=models.CASCADE,
                        primary_key=True,
                        serialize=False,
                        to="iki_entities.entity",
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("revision", models.PositiveIntegerField()),
            ],
            options={"db_table": "iki_notebook_search_document"},
        ),
        migrations.CreateModel(
            name="NotebookSearchPassage",
            fields=[
                (
                    "pk",
                    models.CompositePrimaryKey(
                        "document",
                        "block_order",
                        "part",
                        blank=True,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("block_order", models.PositiveIntegerField()),
                ("part", models.PositiveIntegerField()),
                ("block_id", models.UUIDField()),
                ("passage", models.TextField()),
                ("file_id", models.UUIDField(null=True)),
                (
                    "document",
                    models.ForeignKey(
                        on_delete=models.CASCADE, to="iki_entities.notebooksearchdocument"
                    ),
                ),
            ],
            options={
                "db_table": "iki_notebook_search_passage",
                "indexes": [
                    GinIndex(
                        fields=["passage"],
                        opclasses=["gin_trgm_ops"],
                        condition=Q(file_id__isnull=True),
                        name="iki_notebook_passage_trgm",
                    ),
                    models.Index(
                        fields=["file_id"],
                        condition=Q(file_id__isnull=False),
                        name="iki_notebook_passage_file",
                    ),
                ],
            },
        ),
        migrations.AddIndex(
            model_name="notebookedit",
            index=models.Index(
                fields=["entity", "-sequence"],
                condition=Q(revision__isnull=False),
                name="iki_notebook_numbered_edit",
            ),
        ),
        migrations.RunSQL(
            PASSAGES,
            "DROP FUNCTION iki_notebook_search_passages(jsonb);",
            hints={"iki_migration_kind": "schema"},
        ),
    ]
