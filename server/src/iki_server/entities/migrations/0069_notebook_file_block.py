"""Record where notebook entries' edits hold each file, as each edit is written."""

from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0068_evaluator")]

    operations = [
        migrations.CreateModel(
            name="NotebookFileBlock",
            fields=[
                (
                    "pk",
                    models.CompositePrimaryKey(
                        "entity",
                        "block_id",
                        "file_id",
                        blank=True,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("block_id", models.UUIDField()),
                ("file_id", models.UUIDField()),
                ("revision", models.PositiveIntegerField(null=True)),
                ("edit", models.PositiveIntegerField(null=True)),
                ("draft", models.PositiveIntegerField(null=True)),
                (
                    "entity",
                    models.ForeignKey(
                        on_delete=models.CASCADE, related_name="+", to="iki_entities.entity"
                    ),
                ),
            ],
            options={
                "db_table": "iki_notebook_file_block",
                "db_table_comment": "Where notebook entries' edits hold each file, for its "
                "backlinks.",
                "indexes": [
                    models.Index(fields=["file_id"], name="iki_notebook_file_block_file"),
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=Q(revision__isnull=True, edit__isnull=True)
                        | Q(revision__isnull=False, edit__isnull=False),
                        name="iki_notebook_file_block_numbered",
                    ),
                    models.CheckConstraint(
                        condition=Q(edit__isnull=False) | Q(draft__isnull=False),
                        name="iki_notebook_file_block_held",
                    ),
                ],
            },
        ),
    ]
