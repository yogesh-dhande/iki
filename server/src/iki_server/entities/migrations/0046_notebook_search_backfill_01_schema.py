"""Apply the schema operations of 0046_notebook_search_backfill."""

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
    ]
