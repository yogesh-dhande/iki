"""Durable receipts for creates and launches."""

import django.utils.timezone
from django.db import migrations, models

import iki_server.core.ids


class Migration(migrations.Migration):
    dependencies = [("iki_core", "0014_analyze_import")]

    operations = [
        migrations.CreateModel(
            name="IdempotencyReceipt",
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
                ("caller_id", models.UUIDField()),
                ("operation", models.CharField(max_length=100)),
                ("key", models.CharField(max_length=128)),
                ("digest", models.CharField(max_length=64)),
                ("status", models.PositiveSmallIntegerField()),
                ("resources", models.JSONField()),
                (
                    "created_at",
                    models.DateTimeField(db_index=True, default=django.utils.timezone.now),
                ),
            ],
            options={
                "db_table": "iki_idempotency_receipt",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("caller_id", "operation", "key"), name="iki_idempotency_key"
                    )
                ],
            },
        )
    ]
