from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_bundles", "0019_bundle_keys"),
    ]

    operations = [
        migrations.AddField(
            model_name="bundleexport",
            name="archive_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="bundleexport",
            name="task_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="bundleimport",
            name="task_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="move",
            name="task_id",
            field=models.UUIDField(editable=False, null=True),
        ),
    ]
