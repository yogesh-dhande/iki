"""Record the file blocks of the notebook edits already written."""

from django.db import migrations

BACKFILL = """
INSERT INTO iki_notebook_file_block (entity_id, block_id, file_id, revision, edit, draft)
SELECT e.entity_id, (b->>'block_id')::uuid, (b->>'file')::uuid,
       (array_agg(e.revision ORDER BY e.sequence DESC)
            FILTER (WHERE e.revision IS NOT NULL))[1],
       max(e.sequence) FILTER (WHERE e.revision IS NOT NULL),
       max(e.sequence) FILTER (WHERE e.revision IS NULL)
FROM iki_notebook_edit e
CROSS JOIN LATERAL jsonb_array_elements(
    CASE jsonb_typeof(e.body) WHEN 'array' THEN e.body ELSE '[]'::jsonb END
) b
WHERE b->>'kind' = 'file' AND b->>'file' IS NOT NULL AND b->>'block_id' IS NOT NULL
GROUP BY 1, 2, 3
ON CONFLICT DO NOTHING;
"""


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0069_notebook_file_block")]

    operations = [
        migrations.RunSQL(
            BACKFILL,
            reverse_sql=migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
