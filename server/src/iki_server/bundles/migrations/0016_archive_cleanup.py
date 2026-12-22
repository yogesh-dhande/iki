from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_bundles", "0015_deferred_attribution_02_data")]

    operations = [
        migrations.AddField(
            model_name="bundleimport",
            name="archive_pending_deletion",
            field=models.BooleanField(default=False),
        ),
    ]
