from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_core", "0015_idempotency_receipt"),
    ]

    operations = [
        migrations.AlterField(
            model_name="recoveryitem",
            name="kind",
            field=models.CharField(
                choices=[
                    ("job", "Worker attempt"),
                    ("webhook", "Webhook delivery"),
                    ("email", "Notification email"),
                    ("outside_job", "Outside job"),
                    ("outside_write", "Outside write"),
                    ("setup", "Environment setup"),
                    ("workflow", "Workflow continuation"),
                    ("firing", "Queued trigger"),
                    ("schedule", "Missed schedule"),
                    ("receipt", "Unreadable acknowledgement"),
                ],
                max_length=20,
            ),
        ),
    ]
