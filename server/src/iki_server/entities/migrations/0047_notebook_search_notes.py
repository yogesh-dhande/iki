"""Index what an entry says about its work beside its document (ADR 0363): protocol step
deviations and skips, amendment reasons and the reasons a review returned it for correction.

Schema and index only. Projections built by an earlier layout have no notes until
``iki-server index_notebook_search`` rebuilds them, which it does for every projection an
older layout built."""

import django.contrib.postgres.indexes
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0046_notebook_search_backfill"),
    ]

    operations = [
        migrations.CreateModel(
            name="NotebookSearchNote",
            fields=[
                (
                    "pk",
                    models.CompositePrimaryKey(
                        "document",
                        "kind",
                        "number",
                        "part",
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
                ("kind", models.CharField(max_length=16)),
                ("number", models.PositiveIntegerField()),
                ("part", models.PositiveSmallIntegerField()),
                ("block_id", models.UUIDField(null=True)),
                ("block_order", models.PositiveIntegerField()),
                ("revision", models.PositiveIntegerField(null=True)),
                ("source_id", models.UUIDField(null=True)),
                ("text", models.TextField()),
            ],
            options={
                "db_table": "iki_notebook_search_note",
                "indexes": [
                    django.contrib.postgres.indexes.GinIndex(
                        fields=["text"],
                        name="iki_notebook_note_trgm",
                        opclasses=["gin_trgm_ops"],
                    ),
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("kind__in", ("deviation", "skip", "amendment", "return"))
                        ),
                        name="iki_notebook_note_kind",
                    ),
                ],
            },
        ),
    ]
