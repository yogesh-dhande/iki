"""Index HRID prefixes across records and registry entries."""

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [("iki_entities", "0049_sent_revisions")]

    operations = [
        AddIndexConcurrently(
            model_name="entity",
            index=models.Index(
                fields=["hrid"], opclasses=["varchar_pattern_ops"], name="iki_entity_hrid_prefix"
            ),
        ),
    ]
