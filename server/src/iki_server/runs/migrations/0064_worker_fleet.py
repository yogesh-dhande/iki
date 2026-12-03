from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0063_collection_worker_capability")]

    operations = [
        migrations.CreateModel(
            name="WorkerFleet",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("max_self_hosted", models.PositiveIntegerField(default=None, null=True)),
            ],
            options={
                "db_table": "iki_worker_fleet",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(id=1), name="iki_worker_fleet_singleton"
                    ),
                ],
            },
        ),
    ]
