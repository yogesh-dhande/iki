"""Apply the schema operations of 0066_worker_keys."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_org", "0009_team_membership_role"),
        ("iki_runs", "0065_worker_fleet"),
    ]

    operations = [
        migrations.CreateModel(
            name="WorkerProof",
            fields=[
                ("id", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("expires_at", models.DateTimeField(db_index=True)),
            ],
            options={
                "db_table": "iki_worker_proof",
            },
        ),
        migrations.AlterModelTableComment(
            name="worker",
            table_comment="Every worker registration and its public key.",
        ),
        migrations.RemoveField(
            model_name="worker",
            name="hint",
        ),
        migrations.RemoveField(
            model_name="worker",
            name="token_hash",
        ),
        migrations.AddField(
            model_name="registrationtoken",
            name="auto_approve",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="worker",
            name="admission",
            field=models.CharField(
                choices=[
                    ("pending", "Pending"),
                    ("approved", "Approved"),
                    ("rejected", "Rejected"),
                    ("quarantined", "Quarantined"),
                ],
                default="approved",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="worker",
            name="certificate_fingerprint",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="worker",
            name="duplicate_key_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="worker",
            name="host_contact",
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name="worker",
            name="hostname",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="worker",
            name="key_created_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="worker",
            name="key_fingerprint",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="worker",
            name="operating_system",
            field=models.CharField(blank=True, default="", max_length=30),
        ),
        migrations.AddField(
            model_name="worker",
            name="public_key",
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name="worker",
            name="source_ip",
            field=models.GenericIPAddressField(null=True),
        ),
        migrations.AddConstraint(
            model_name="worker",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    models.Q(("key_fingerprint", ""), _negated=True), ("revoked_at__isnull", True)
                ),
                fields=("key_fingerprint",),
                name="iki_worker_live_key",
            ),
        ),
    ]
