"""Write the notebook reference indexes' entries with each save (ADR 0443)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("iki__core", "0020_notebook_working_table_records"),
    ]

    operations = [
        migrations.RunSQL(
            [
                "ALTER INDEX iki_notebook_prose_mentions SET (fastupdate = off)",
                "ALTER INDEX iki_notebook_working_table_records SET (fastupdate = off)",
            ],
            [
                "ALTER INDEX iki_notebook_prose_mentions RESET (fastupdate)",
                "ALTER INDEX iki_notebook_working_table_records RESET (fastupdate)",
            ],
            hints={"iki_migration_kind": "schema"},
        ),
    ]
