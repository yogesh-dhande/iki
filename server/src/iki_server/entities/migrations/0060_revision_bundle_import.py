from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0059_append_only"),
        ("iki_bundles", "0014_moves"),
    ]

    operations = [
        migrations.AddField(
            model_name="revision",
            name="bundle_import",
            field=models.ForeignKey(
                null=True, on_delete=models.PROTECT, related_name="+", to="iki_bundles.bundleimport"
            ),
        ),
    ]
