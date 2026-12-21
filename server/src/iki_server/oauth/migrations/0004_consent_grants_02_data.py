"""Apply the data operations of 0004_consent_grants."""

from importlib import import_module

from django.db import migrations

_original = import_module(".0004_consent_grants", __package__)


class Migration(migrations.Migration):
    dependencies = [("iki_oauth", "0004_consent_grants_01_schema")]

    operations = [
        migrations.RunPython(_original.fill, migrations.RunPython.noop),
    ]
