from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_bundles", "0014_moves")]

    operations = [
        migrations.AddField(
            model_name="bundleimport",
            name="archive_pending_deletion",
            field=models.BooleanField(default=False),
        ),
    ]
