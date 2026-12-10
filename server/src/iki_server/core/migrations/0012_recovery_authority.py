import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_core", "0011_backup_copy_health")]

    operations = [
        migrations.AddField(
            model_name="deploymentmode",
            name="authority_generation",
            field=models.CharField(blank=True, default="", max_length=128),
        ),
        migrations.AddField(
            model_name="deploymentmode",
            name="authority_checked_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="deploymentmode",
            name="authority_readable",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="deploymentmode",
            name="authority_standby",
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name="deploymentmode",
            name="deposed_generation",
            field=models.CharField(blank=True, default="", max_length=128),
        ),
        migrations.CreateModel(
            name="RecoverySeedMarker",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("recorded_at", models.DateTimeField()),
                ("source_lsn", models.CharField(max_length=24)),
                ("source_xid", models.CharField(max_length=24)),
            ],
            options={"db_table": "iki_recovery_seed_marker"},
        ),
        migrations.CreateModel(
            name="RecoveryHeartbeat",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("recorded_at", models.DateTimeField()),
                ("sequences", models.JSONField(default=dict)),
            ],
            options={"db_table": "iki_recovery_heartbeat"},
        ),
    ]
