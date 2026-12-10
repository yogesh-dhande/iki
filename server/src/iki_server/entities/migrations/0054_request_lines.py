"""Each sample a request sends, on a line of its own, with its state's history and the
results released for it (ADR 0335).

Schema only: new tables.
"""

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

import iki_server.core.ids


class Migration(migrations.Migration):
    dependencies = [
        ("iki_audit", "0006_via_calculation"),
        ("iki_entities", "0053_notebook_step_work"),
        ("iki_storage", "0007_receipt_and_movement_privacy"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RequestLine",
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
                ("number", models.PositiveIntegerField()),
                ("container_revision", models.PositiveIntegerField(blank=True, null=True)),
                ("row", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("column", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("position", models.CharField(blank=True, default="", max_length=16)),
                ("by_receipt", models.BooleanField()),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("expected", "Expected"),
                            ("received", "Received"),
                            ("rejected", "Rejected"),
                            ("in_progress", "In progress"),
                            ("failed", "Failed"),
                            ("released", "Released"),
                            ("withdrawn", "Withdrawn"),
                        ],
                        default="expected",
                        max_length=16,
                    ),
                ),
                ("reason", models.TextField(blank=True, default="")),
                ("line_revision", models.PositiveIntegerField(default=1)),
                (
                    "updated_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "container",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_entities.entity",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_entities.entity",
                    ),
                ),
                (
                    "request",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="iki_entities.request",
                    ),
                ),
                (
                    "sample",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_entities.entity",
                    ),
                ),
            ],
            options={
                "db_table": "iki_request_line",
                "db_table_comment": "Each sample a request sent, and where it is (ADR 0335).",
            },
        ),
        migrations.CreateModel(
            name="RequestLineEvent",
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
                ("line_revision", models.PositiveIntegerField()),
                (
                    "before",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("expected", "Expected"),
                            ("received", "Received"),
                            ("rejected", "Rejected"),
                            ("in_progress", "In progress"),
                            ("failed", "Failed"),
                            ("released", "Released"),
                            ("withdrawn", "Withdrawn"),
                        ],
                        max_length=16,
                        null=True,
                    ),
                ),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("expected", "Expected"),
                            ("received", "Received"),
                            ("rejected", "Rejected"),
                            ("in_progress", "In progress"),
                            ("failed", "Failed"),
                            ("released", "Released"),
                            ("withdrawn", "Withdrawn"),
                        ],
                        max_length=16,
                    ),
                ),
                ("reason", models.TextField(blank=True, default="")),
                ("via", models.CharField(blank=True, default="", max_length=16)),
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
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="iki_entities.requestline",
                    ),
                ),
                (
                    "receipt",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_storage.receipt",
                    ),
                ),
                (
                    "result",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_entities.entity",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "iki_request_line_event",
                "db_table_comment": "Each change to a request line's state, attributed (ADR 0335).",
            },
        ),
        migrations.CreateModel(
            name="RequestLineResult",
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
                ("revision", models.PositiveIntegerField()),
                (
                    "created_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="results",
                        to="iki_entities.requestline",
                    ),
                ),
                (
                    "result",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_entities.entity",
                    ),
                ),
            ],
            options={
                "db_table": "iki_request_line_result",
                "db_table_comment": "The released results covering each request line (ADR 0335).",
            },
        ),
        migrations.AddIndex(
            model_name="requestline",
            index=models.Index(fields=["sample"], name="iki_request_line_sample"),
        ),
        migrations.AddIndex(
            model_name="requestline",
            index=models.Index(fields=["request", "item"], name="iki_request_line_item"),
        ),
        migrations.AddConstraint(
            model_name="requestline",
            constraint=models.UniqueConstraint(
                fields=("request", "sample"), name="iki_request_line_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="requestline",
            constraint=models.UniqueConstraint(
                fields=("request", "number"), name="iki_request_line_number"
            ),
        ),
        migrations.AddConstraint(
            model_name="requestline",
            constraint=models.CheckConstraint(
                condition=models.Q(("line_revision__gt", 0), ("number__gt", 0)),
                name="iki_request_line_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="requestline",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("container__isnull", True),
                        ("container_revision__isnull", True),
                        ("position", ""),
                    ),
                    models.Q(("container__isnull", False), ("container_revision__isnull", False)),
                    _connector="OR",
                ),
                name="iki_request_line_container",
            ),
        ),
        migrations.AddConstraint(
            model_name="requestline",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("state__in", ["rejected", "failed", "withdrawn"]), _negated=True),
                    models.Q(("reason", ""), _negated=True),
                    _connector="OR",
                ),
                name="iki_request_line_reason",
            ),
        ),
        migrations.AddConstraint(
            model_name="requestlineevent",
            constraint=models.UniqueConstraint(
                fields=("line", "line_revision"), name="iki_request_line_event_once"
            ),
        ),
        migrations.AddIndex(
            model_name="requestlineresult",
            index=models.Index(fields=["result"], name="iki_request_line_by_result"),
        ),
        migrations.AddConstraint(
            model_name="requestlineresult",
            constraint=models.UniqueConstraint(
                fields=("line", "result"), name="iki_request_line_result_once"
            ),
        ),
    ]
