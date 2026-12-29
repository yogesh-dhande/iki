from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_webhooks", "0004_payload_version")]

    operations = [
        migrations.AddField(
            model_name="delivery",
            name="task_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="delivery",
            name="last_activity_at",
            field=models.DateTimeField(null=True, editable=False),
        ),
        migrations.RemoveIndex(model_name="delivery", name="iki_delivery_age"),
        migrations.AddIndex(
            model_name="delivery",
            index=models.Index(fields=["finished_at", "last_activity_at"], name="iki_delivery_age"),
        ),
    ]
