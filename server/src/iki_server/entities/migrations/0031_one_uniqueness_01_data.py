"""Apply the data operations of 0031_one_uniqueness."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0030_record_export_limits")]

    operations = [
        migrations.RunSQL(
            "DELETE FROM iki_unique_value;",
            migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
