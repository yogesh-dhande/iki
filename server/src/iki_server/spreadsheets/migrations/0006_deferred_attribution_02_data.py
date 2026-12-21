"""Return in-flight plans to review so their next confirmation binds the person and grant."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_spreadsheets", "0006_deferred_attribution_01_schema")]

    operations = [
        migrations.RunSQL(
            "UPDATE iki_spreadsheet_import SET state = 'previewed', creates_id = NULL"
            " WHERE state = 'committing'",
            reverse_sql=migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
