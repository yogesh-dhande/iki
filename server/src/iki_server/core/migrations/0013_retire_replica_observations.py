from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_core", "0012_recovery_authority")]

    operations = [
        migrations.RemoveField("backuphealth", "replica"),
        migrations.RemoveField("backuphealth", "replica_restorable_at"),
        migrations.RemoveField("backuphealth", "backup_copy"),
        migrations.RemoveField("backuphealth", "backup_copy_restorable_at"),
        migrations.RemoveField("backuphealth", "locked_backup_at"),
    ]
