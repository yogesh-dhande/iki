"""Apply the schema operations of 0060_recalculation_setting."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0059_cost_precision")]

    operations = [
        migrations.AddField(
            model_name="recalculation",
            name="blocked_by_setting",
            field=models.BooleanField(default=False),
        ),
    ]
