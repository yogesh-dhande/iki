"""Remember that an export's selection is the whole project (ADR 0378)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_bundles", "0009_inspection_exports")]

    operations = [
        migrations.AddField(
            model_name="bundleexport",
            name="whole_project",
            field=models.BooleanField(db_default=False, default=False),
        ),
    ]
