"""Apply the data operations of 0024_remember_record_lock."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0024_remember_record_lock_01_schema")]

    operations = [
        migrations.RunSQL(
            "UPDATE iki_entity SET has_been_locked = true WHERE cardinality(locked_by) > 0;",
            migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
