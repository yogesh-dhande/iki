from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_core", "0002_backup_health")]

    operations = [
        migrations.CreateModel(
            name="DeploymentMode",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("reason", models.CharField(blank=True, default="", max_length=1000)),
            ],
            options={
                "db_table": "iki_deployment_mode",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(id=1), name="iki_deployment_mode_singleton"
                    )
                ],
            },
        ),
    ]
