"""Find the notebook entries whose working tables name a record (ADR 0442)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("iki__core", "0019_remove_view_iki__core_view__viewers__item_values_and_more"),
    ]

    operations = [
        migrations.RunSQL(
            "CREATE INDEX iki_notebook_working_table_records ON iki__core_notebookentry__body "
            "USING gin ((jsonb_path_query_array(working_table, '$.rows[*].cells.*.record_id'))) "
            "WHERE kind = 'working_table'",
            "DROP INDEX iki_notebook_working_table_records",
            hints={"iki_migration_kind": "schema"},
        ),
    ]
