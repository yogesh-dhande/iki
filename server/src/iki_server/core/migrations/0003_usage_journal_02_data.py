"""Apply the data operations of 0003_usage_journal."""

from importlib import import_module

from django.db import migrations

_original = import_module(".0003_usage_journal", __package__)


class Migration(migrations.Migration):
    dependencies = [("iki_core", "0003_usage_journal_01_schema")]

    operations = [
        migrations.RunPython(_original.open_journal, migrations.RunPython.noop),
    ]
