"""Order HRIDs by bytes (the C collation, ADR 0103), the same on every machine.

The ordinary B-tree indexes of HRIDs serve prefix searches in byte order, so the pattern
index goes first, before the column's indexes are rebuilt in its new order.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0063_recorded_names")]

    operations = [
        migrations.RemoveIndex(model_name="entity", name="iki_entity_hrid_prefix"),
        migrations.AlterField(
            model_name="entity",
            name="hrid",
            field=models.CharField(
                db_collation="C",
                db_comment=(
                    "Human-readable ID, such as PRT-000123. A record of an entry has the entry's."
                ),
                max_length=32,
            ),
        ),
    ]
