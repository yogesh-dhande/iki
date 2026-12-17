"""Apply the data operations of 0003_revisions_and_projects."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0003_revisions_and_projects_01_schema")]

    operations = [
        migrations.RunSQL(
            "UPDATE iki_entity SET updated_at = statement_timestamp() WHERE updated_at IS NULL",
            migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
