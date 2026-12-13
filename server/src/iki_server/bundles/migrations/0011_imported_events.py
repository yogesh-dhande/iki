"""Keep the source's audit events an import brings, append-only, and the signed bundle.json
they're checked against (ADR 0378)."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import iki_server.plugins.operations


class Migration(migrations.Migration):
    dependencies = [
        ("iki_audit", "0006_via_calculation"),
        ("iki_entities", "0002_history_append_only"),
        ("iki_bundles", "0010_export_whole_project"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="bundleimport",
            name="manifest",
            field=models.BinaryField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="bundleimport",
            name="signature",
            field=models.BinaryField(blank=True, null=True),
        ),
        migrations.CreateModel(
            name="ImportedEvent",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "number",
                    models.PositiveIntegerField(
                        db_comment="Its line's number in audit.ndjson, from 1."
                    ),
                ),
                ("line", models.BinaryField()),
                ("event_id", models.UUIDField(db_comment="The event's ID where it was recorded.")),
                ("occurred_at", models.DateTimeField()),
                ("action", models.CharField(max_length=64)),
                ("via", models.CharField(max_length=16)),
                ("target_type", models.CharField(blank=True, max_length=32)),
                ("target_id", models.CharField(blank=True, max_length=64)),
                ("target_label", models.CharField(blank=True, max_length=254)),
                ("data", models.JSONField(blank=True, default=dict)),
                ("request_id", models.CharField(blank=True, max_length=128)),
                ("origin", models.CharField(blank=True, max_length=100)),
                ("actor_label", models.CharField(blank=True, max_length=254)),
                (
                    "actor",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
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
                    "bundle_import",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_bundles.bundleimport",
                    ),
                ),
            ],
            options={
                "db_table": "iki_bundle_imported_event",
                "db_table_comment": "Audit events from other deployments, as imports brought them.",
                "indexes": [
                    models.Index(
                        fields=["target_id", "occurred_at"], name="iki_imported_event_target"
                    ),
                    models.Index(fields=["event_id", "id"], name="iki_imported_event_first"),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("bundle_import", "number"), name="iki_bundle_imported_event_line"
                    )
                ],
            },
        ),
        # As the audit log is: triggers refuse UPDATE, DELETE and TRUNCATE to every role.
        iki_server.plugins.operations.AppendOnly("ImportedEvent"),
    ]
