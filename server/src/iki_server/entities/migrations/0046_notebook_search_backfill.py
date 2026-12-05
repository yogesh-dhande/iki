"""Track the notebook search backfill and the layout that built each projection (ADR 0363).

The state row says the backfill is done when no unpurged entry with a numbered edit lacks
its projection, as on a new deployment. Otherwise searches keep reading such entries
through the rollout fallback until ``iki-server index_notebook_search`` finishes a pass."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0045_notebook_result_search"),
    ]

    operations = [
        migrations.AddField(
            model_name="notebooksearchdocument",
            name="version",
            field=models.PositiveSmallIntegerField(db_default=1),
        ),
        migrations.CreateModel(
            name="NotebookSearchState",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(default=1, primary_key=True, serialize=False),
                ),
                ("backfilled_at", models.DateTimeField(null=True)),
                ("rebuild_after", models.UUIDField(null=True)),
            ],
            options={
                "db_table": "iki_notebook_search_state",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("id", 1)), name="iki_notebook_search_state_one"
                    )
                ],
            },
        ),
        migrations.RunSQL(
            """
            INSERT INTO iki_notebook_search_state (id, backfilled_at, rebuild_after)
            SELECT 1, CASE WHEN EXISTS (
                SELECT 1 FROM iki_notebook_edit n
                JOIN iki_entity e ON e.id = n.entity_id AND e.purged_at IS NULL
                WHERE n.revision IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM iki_notebook_search_document d WHERE d.entity_id = n.entity_id
                )
            ) THEN NULL ELSE now() END, NULL
            """,
            migrations.RunSQL.noop,
        ),
    ]
