"""Apply the schema operations of 0062_usage_attempts."""

from importlib import import_module

import django.db.models.deletion
from django.db import migrations, models

_original = import_module(".0062_usage_attempts", __package__)


class Migration(migrations.Migration):
    dependencies = [
        ("iki_runs", "0061_file_trigger_firing"),
    ]

    operations = [
        migrations.AddField(
            model_name="job",
            name="usage_ended_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="job",
            name="usage_exit_code",
            field=models.IntegerField(null=True),
        ),
        migrations.AddField(
            model_name="job",
            name="usage_started_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="launch",
            name="usage_allocation",
            field=models.JSONField(null=True),
        ),
        migrations.CreateModel(
            name="UsagePendingAttempt",
            fields=[
                (
                    "job",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        related_name="+",
                        serialize=False,
                        to="iki_runs.job",
                    ),
                ),
                ("checked_at", models.DateTimeField(null=True)),
            ],
            options={
                "db_table": "iki_usage_pending_attempt",
                "indexes": [
                    models.Index(
                        models.OrderBy(models.F("checked_at"), nulls_first=True),
                        models.F("job"),
                        name="iki_usage_pending_order",
                    )
                ],
            },
        ),
        migrations.RunSQL(
            _original._GATHER, _original._REMOVE, hints={"iki_migration_kind": "schema"}
        ),
    ]
