"""Apply the schema operations of 0031_one_uniqueness."""

from importlib import import_module

from django.db import migrations

_original = import_module(".0031_one_uniqueness", __package__)


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0031_one_uniqueness_01_data")]

    operations = [
        migrations.RunSQL(
            _original.KEEP, _original.PREVIOUS, hints={"iki_migration_kind": "schema"}
        ),
    ]
