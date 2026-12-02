from django.contrib.postgres.fields import ArrayField
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_bundles", "0008_hrid_advance_counter")]

    operations = [
        migrations.AddField("bundleexport", "inspection", models.JSONField(null=True)),
        migrations.AddField(
            "bundleexport", "inspection_result", models.JSONField(blank=True, default=dict)
        ),
        migrations.AddField(
            "bundleexport", "inspection_files", ArrayField(models.UUIDField(), null=True)
        ),
    ]
