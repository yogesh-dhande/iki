"""Bench work done from a notebook entry's step, recorded once per idempotency key (ADR 0335).

Schema only: a new table, no data to move."""

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

import iki_server.core.ids


class Migration(migrations.Migration):
    dependencies = [
        ("iki_amounts", "0006_project_calendar"),
        ("iki_audit", "0006_via_calculation"),
        ("iki_entities", "0052_project_calendar"),
        ("iki_runs", "0069_project_calendar"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="NotebookStepWork",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=iki_server.core.ids.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("block_id", models.UUIDField()),
                ("key", models.UUIDField()),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("draw", "Stock drawn"),
                            ("run", "Analysis launched"),
                            ("batch", "Analyses launched"),
                        ],
                        max_length=8,
                    ),
                ),
                ("via", models.CharField(max_length=16)),
                ("client", models.CharField(blank=True, default="", max_length=255)),
                (
                    "created_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "agent",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_audit.agent",
                    ),
                ),
                (
                    "batch",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_runs.runbatch",
                    ),
                ),
                (
                    "entity",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_entities.entity",
                    ),
                ),
                (
                    "movement",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_amounts.movement",
                    ),
                ),
                (
                    "run",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_runs.actionrun",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "iki_notebook_step_work",
                "db_table_comment": "Bench work done from a notebook entry's step, once per idempotency key (ADR 0335).",
                "indexes": [models.Index(fields=["entity", "block_id"], name="iki_step_work_step")],
                "constraints": [
                    models.UniqueConstraint(fields=("entity", "key"), name="iki_step_work_key"),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("batch__isnull", True),
                                ("kind", "draw"),
                                ("movement__isnull", False),
                                ("run__isnull", True),
                            ),
                            models.Q(
                                ("batch__isnull", True),
                                ("kind", "run"),
                                ("movement__isnull", True),
                                ("run__isnull", False),
                            ),
                            models.Q(
                                ("batch__isnull", False),
                                ("kind", "batch"),
                                ("movement__isnull", True),
                                ("run__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="iki_step_work_one_target",
                    ),
                ],
            },
        ),
    ]
