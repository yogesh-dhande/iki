from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_core", "0001_rate_limit")]

    operations = [
        migrations.CreateModel(
            name="BackupHealth",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(default=1, primary_key=True, serialize=False),
                ),
                ("source", models.CharField(max_length=64)),
                ("configuration", models.CharField(max_length=64)),
                ("observed_at", models.DateTimeField()),
                ("pitr", models.CharField(max_length=16)),
                ("latest_restorable_at", models.DateTimeField(null=True)),
                ("failed_backups", models.PositiveIntegerField(null=True)),
                ("file_replication_lag_seconds", models.PositiveIntegerField(null=True)),
                ("file_replication", models.CharField(max_length=16)),
            ],
            options={"db_table": "iki_backup_health"},
        ),
    ]
