"""Find the notebook entries whose text mentions a record, run or file (ADR 0335)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("iki__core", "0014_notebookentry_eln_id_notebookentry_eln_revision_and_more"),
    ]

    operations = [
        migrations.RunSQL(
            "CREATE INDEX iki_notebook_prose_mentions ON iki__core_notebookentry__body "
            "USING gin (prose jsonb_path_ops) WHERE kind = 'prose'",
            "DROP INDEX iki_notebook_prose_mentions",
        ),
    ]
