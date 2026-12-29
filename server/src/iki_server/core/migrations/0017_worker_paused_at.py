from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_core", "0016_unreadable_receipts"),
    ]

    operations = [
        migrations.AddField(
            model_name="deploymentmode",
            name="worker_paused_at",
            field=models.DateTimeField(null=True),
        ),
    ]
