"""Apply the data operations of 0026_revision_history_seen."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0026_revision_history_seen_01_schema")]

    operations = [
        migrations.RunSQL(
            "UPDATE iki_revision SET history_seen = iki_history_seen() WHERE history_seen IS NULL",
            migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
