"""Fill names for collections and flags that already have a worker."""

from django.db import migrations

#: The name of the worker each collection and flag here was observed by.
NAMES = """
UPDATE iki_collection AS c SET worker_name = w.name FROM iki_worker AS w WHERE c.worker_id = w.id;
UPDATE iki_collection_flag AS f SET worker_name = w.name FROM iki_worker AS w
WHERE f.worker_id = w.id;
"""


class Migration(migrations.Migration):
    dependencies = [("iki_files", "0017_collection_imports")]

    operations = [
        migrations.RunSQL(NAMES, migrations.RunSQL.noop, hints={"iki_migration_kind": "data"}),
    ]
