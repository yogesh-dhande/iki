"""Apply the data operations of 0057_calculations."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0057_calculations_01_schema")]

    operations = [
        migrations.RunSQL(
            "UPDATE iki_recalculation SET flagged_at = statement_timestamp() WHERE flagged_at IS NULL",
            migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
