"""Apply the data operations of 0031_one_uniqueness."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0031_one_uniqueness_02_schema")]

    operations = [
        migrations.RunSQL(
            migrations.RunSQL.noop,
            "DELETE FROM iki_unique_value;",
            hints={"iki_migration_kind": "data"},
        ),
    ]
