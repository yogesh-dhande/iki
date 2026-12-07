from django.db import migrations, models


class Migration(migrations.Migration):
    """AWS's replicated automated backups, read beside a read replica (ADR 0368)."""

    dependencies = [
        ("iki_core", "0010_installer_backup"),
    ]

    operations = [
        migrations.AddField(
            model_name="backuphealth",
            name="backup_copy",
            field=models.CharField(default="unknown", max_length=16),
        ),
        migrations.AddField(
            model_name="backuphealth",
            name="backup_copy_restorable_at",
            field=models.DateTimeField(null=True),
        ),
    ]
