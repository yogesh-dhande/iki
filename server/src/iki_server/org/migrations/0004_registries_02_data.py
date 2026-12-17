"""Apply the data operations of 0004_registries."""

from importlib import import_module

from django.db import migrations

_original = import_module(".0004_registries", __package__)


class Migration(migrations.Migration):
    dependencies = [("iki_org", "0004_registries_01_schema")]

    operations = [
        migrations.RunPython(_original.default_registry, migrations.RunPython.noop),
    ]
