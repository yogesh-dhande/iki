from django.db import migrations

from iki_server.plugins.operations import AppendOnly


class Migration(migrations.Migration):
    dependencies = [("iki_plugins", "0009_versioned_baseline")]

    operations = [
        AppendOnly("PluginMigration"),
    ]
