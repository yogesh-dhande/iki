"""Apply the schema operations of 0003_usage_journal."""

import uuid

import django.db.models.deletion
import django.db.models.functions.datetime
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_core", "0002_backup_health"),
        ("iki_entities", "0002_history_append_only"),
    ]

    operations = [
        migrations.CreateModel(
            name="UsagePage",
            fields=[
                ("cursor", models.CharField(max_length=32, primary_key=True, serialize=False)),
                ("previous", models.CharField(blank=True, max_length=32, unique=True)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
            ],
            options={
                "db_table": "iki_usage_page",
            },
        ),
        migrations.CreateModel(
            name="UsageJournal",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("deployment_id", models.UUIDField(default=uuid.uuid4, editable=False)),
                ("opened_on", models.DateField(default=django.utils.timezone.localdate)),
                ("tail", models.CharField(blank=True, default="", max_length=32)),
            ],
            options={
                "db_table": "iki_usage_journal",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("id", 1)), name="iki_usage_journal_singleton"
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="UsageRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("source_id", models.CharField(max_length=128)),
                ("revision", models.PositiveIntegerField()),
                ("position", models.PositiveSmallIntegerField()),
                ("fact", models.JSONField()),
                (
                    "page",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="iki_core.usagepage",
                    ),
                ),
            ],
            options={
                "db_table": "iki_usage_revision",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("source_id", "revision"), name="iki_usage_fact_version"
                    ),
                    models.UniqueConstraint(
                        fields=("page", "position"), name="iki_usage_fact_position"
                    ),
                ],
            },
        ),
    ]
