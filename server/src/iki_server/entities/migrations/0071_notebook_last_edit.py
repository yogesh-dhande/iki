import django.db.models.deletion
from django.db import migrations, models

# Every subtype has a NotebookEntry row. Start even an empty entry there.
# Saves serialize on the record, including saves in bulk imports.
ORDER = """
CREATE FUNCTION iki_order_notebook_entry() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    records text;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        DELETE FROM public.iki_notebook_last_edit k USING changed e
        WHERE e.purged_at IS NOT NULL AND k.entity_id = e.id;
        records := $records$
            SELECT e.id, e.owner_project_id, e.archived_at, e.updated_at
            FROM changed e WHERE e.purged_at IS NULL
            AND EXISTS (SELECT FROM public.iki__core_notebookentry WHERE entity_id = e.id)
        $records$;
    ELSE
        -- One insert can save several edits of the same entry.
        records := $records$
            SELECT e.* FROM (SELECT DISTINCT entity_id FROM changed) keys
            CROSS JOIN LATERAL (
                SELECT id, owner_project_id, archived_at, updated_at
                FROM public.iki_entity WHERE id = keys.entity_id AND purged_at IS NULL LIMIT 1
            ) e
        $records$;
    END IF;
    -- Plan once for this statement's keys. A cached scan chosen for the
    -- first few records can otherwise run for every key in a large import.
    EXECUTE format($order$
        INSERT INTO public.iki_notebook_last_edit AS stored
            (entity_id, project_id, archived, edited_at)
        SELECT e.id, e.owner_project_id, e.archived_at IS NOT NULL,
               greatest(e.updated_at, (SELECT created_at FROM public.iki_notebook_edit
                                       WHERE entity_id = e.id ORDER BY sequence DESC LIMIT 1))
        FROM (%s) e
        ON CONFLICT (entity_id) DO UPDATE SET
            project_id = excluded.project_id, archived = excluded.archived,
            edited_at = excluded.edited_at
        WHERE (stored.project_id, stored.archived, stored.edited_at)
           IS DISTINCT FROM (excluded.project_id, excluded.archived, excluded.edited_at)
    $order$, records);
    RETURN NULL;
END
$$;

CREATE TRIGGER iki_order_entry AFTER INSERT ON iki__core_notebookentry
REFERENCING NEW TABLE AS changed FOR EACH STATEMENT EXECUTE FUNCTION iki_order_notebook_entry();
CREATE TRIGGER iki_order_edit AFTER INSERT ON iki_notebook_edit
REFERENCING NEW TABLE AS changed FOR EACH STATEMENT EXECUTE FUNCTION iki_order_notebook_entry();
CREATE TRIGGER iki_order_record AFTER UPDATE ON iki_entity
REFERENCING NEW TABLE AS changed FOR EACH STATEMENT EXECUTE FUNCTION iki_order_notebook_entry();
"""

REVERSE = """
DROP TRIGGER iki_order_record ON iki_entity;
DROP TRIGGER iki_order_edit ON iki_notebook_edit;
DROP TRIGGER iki_order_entry ON iki__core_notebookentry;
DROP FUNCTION iki_order_notebook_entry();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("iki__core", "0019_remove_view_iki__core_view__viewers__item_values_and_more"),
        ("iki_entities", "0070_notebook_file_block_backfill"),
        ("iki_org", "0012_regulated_projects"),
    ]

    operations = [
        migrations.CreateModel(
            name="NotebookLastEdit",
            fields=[
                (
                    "entity",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        serialize=False,
                        to="iki_entities.entity",
                    ),
                ),
                ("archived", models.BooleanField()),
                ("edited_at", models.DateTimeField()),
                (
                    "project",
                    models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.CASCADE,
                        to="iki_org.project",
                    ),
                ),
            ],
            options={
                "db_table": "iki_notebook_last_edit",
                "indexes": [
                    models.Index(
                        models.F("project"),
                        models.F("archived"),
                        models.F("edited_at"),
                        models.Func(
                            models.F("entity_id"),
                            function="uuid_send",
                            output_field=models.BinaryField(),
                        ),
                        include=("entity",),
                        name="iki_notebook_recent",
                    )
                ],
            },
        ),
        migrations.RunSQL(ORDER, REVERSE, hints={"iki_migration_kind": "schema"}),
    ]
