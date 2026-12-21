"""Order records across types by HRID, building the replacement before dropping the old index."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0060_revision_bundle_import")]

    operations = [
        migrations.AddIndex(
            model_name="entity",
            index=models.Index(fields=["hrid", "id"], name="iki_entity_hrid_id"),
        ),
        migrations.RemoveIndex(model_name="entity", name="iki_entity_record_hrid"),
    ]
