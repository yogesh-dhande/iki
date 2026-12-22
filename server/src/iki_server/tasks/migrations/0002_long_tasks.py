from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_tasks", "0001_task_queue")]

    operations = [
        migrations.AddField(
            model_name="taskrecord",
            name="long_running",
            field=models.BooleanField(default=False),
        ),
        migrations.AddIndex(
            model_name="taskrecord",
            index=models.Index(
                models.F("queue_name"),
                models.OrderBy(models.F("priority"), descending=True),
                models.F("run_after"),
                condition=models.Q(("long_running", False), ("status", "READY")),
                name="iki_task_ready_short",
            ),
        ),
    ]
