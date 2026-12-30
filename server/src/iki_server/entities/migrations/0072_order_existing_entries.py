"""Give existing notebook entries their position in their project's list."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0071_notebook_last_edit")]

    operations = [
        migrations.RunSQL(
            """
            INSERT INTO iki_notebook_last_edit (entity_id, project_id, archived, edited_at)
            SELECT e.id, e.owner_project_id, e.archived_at IS NOT NULL,
                   greatest(e.updated_at, (SELECT created_at FROM iki_notebook_edit
                                           WHERE entity_id = e.id ORDER BY sequence DESC LIMIT 1))
            FROM iki__core_notebookentry n JOIN iki_entity e ON e.id = n.entity_id
            WHERE e.purged_at IS NULL
            ON CONFLICT (entity_id) DO NOTHING
            """,
            migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
