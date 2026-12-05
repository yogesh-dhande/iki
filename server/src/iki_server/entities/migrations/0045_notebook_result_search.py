"""Index captured result values at their pins beside notebook passages (ADR 0363)."""

import django.contrib.postgres.indexes
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0044_comment_search"),
    ]

    operations = [
        migrations.CreateModel(
            name="NotebookSearchValue",
            fields=[
                (
                    "pk",
                    models.CompositePrimaryKey(
                        "document",
                        "capture",
                        "row_id",
                        "field",
                        blank=True,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "document",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        to="iki_entities.notebooksearchdocument",
                    ),
                ),
                (
                    "capture",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="iki_entities.notebookcapture",
                    ),
                ),
                ("row_id", models.UUIDField()),
                ("field", models.CharField(max_length=255)),
                ("block_id", models.UUIDField()),
                ("block_order", models.PositiveIntegerField()),
                ("row_order", models.PositiveIntegerField()),
                ("field_order", models.PositiveIntegerField()),
                ("revision", models.PositiveIntegerField()),
                ("entry_revision", models.PositiveIntegerField(null=True)),
                ("scalar", models.BooleanField()),
                ("value", models.TextField()),
                ("term", models.TextField(null=True)),
                ("unit", models.TextField(null=True)),
                (
                    "entry",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="iki_entities.entity",
                    ),
                ),
                (
                    "record",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="iki_entities.entity",
                    ),
                ),
            ],
            options={
                "db_table": "iki_notebook_search_value",
                "indexes": [
                    django.contrib.postgres.indexes.GinIndex(
                        condition=models.Q(("scalar", False)),
                        fields=["value"],
                        name="iki_notebook_value_trgm",
                        opclasses=["gin_trgm_ops"],
                    ),
                    models.Index(
                        condition=models.Q(("term__isnull", False)),
                        fields=["scalar", "term"],
                        name="iki_notebook_value_term",
                    ),
                    models.Index(fields=["record"], name="iki_notebook_value_record"),
                    models.Index(
                        condition=models.Q(("entry__isnull", False)),
                        fields=["entry"],
                        name="iki_notebook_value_entry",
                    ),
                ],
            },
        ),
    ]
