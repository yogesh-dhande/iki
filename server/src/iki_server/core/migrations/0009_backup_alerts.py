from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_core", "0008_locked_backup_health"),
    ]

    operations = [
        migrations.AddField(
            model_name="backuphealth",
            name="replica",
            field=models.CharField(default="unknown", max_length=16),
        ),
        migrations.AddField(
            model_name="backuphealth",
            name="replica_restorable_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.CreateModel(
            name="BackupAlert",
            fields=[
                ("code", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("severity", models.CharField(max_length=16)),
                ("raised_at", models.DateTimeField()),
                ("told_at", models.DateTimeField(null=True)),
            ],
            options={
                "db_table": "iki_backup_alert",
            },
        ),
    ]
