from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_core", "0009_backup_alerts"),
    ]

    operations = [
        migrations.CreateModel(
            name="InstallerBackup",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("configuration", models.JSONField()),
                ("latest_point", models.JSONField(null=True)),
                ("last_run_at", models.DateTimeField()),
                ("last_result", models.CharField(max_length=16)),
                ("last_stage", models.CharField(blank=True, default="", max_length=32)),
                ("last_message", models.CharField(blank=True, default="", max_length=1000)),
                ("runs", models.JSONField(default=list)),
                ("points", models.PositiveIntegerField(default=0)),
                ("oldest_point_at", models.DateTimeField(null=True)),
            ],
            options={
                "db_table": "iki_installer_backup",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(id=1), name="iki_installer_backup_singleton"
                    )
                ],
            },
        ),
    ]
