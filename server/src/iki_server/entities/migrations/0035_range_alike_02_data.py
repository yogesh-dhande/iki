"""Apply the data operations of 0035_range_alike."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0035_range_alike_01_schema")]

    operations = [
        migrations.RunSQL(
            "UPDATE iki_range_value SET alike = entity_id::text",
            migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
