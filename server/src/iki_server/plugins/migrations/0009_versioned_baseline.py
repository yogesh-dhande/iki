"""Version the deployed baseline alongside its JSON payload."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_plugins", "0008_sql_uuidv7")]

    operations = [
        migrations.AddField(
            model_name="pluginbaseline",
            name="format_version",
            field=models.PositiveSmallIntegerField(default=1, null=True),
        ),
        migrations.AddConstraint(
            model_name="pluginbaseline",
            constraint=models.CheckConstraint(
                condition=models.Q(format_version__isnull=True) | models.Q(format_version=1),
                name="iki_plugin_baseline_format",
            ),
        ),
    ]
