from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


def mark_waiting(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    recalculations = apps.get_model("iki_runs", "Recalculation")
    recalculations.objects.using(schema_editor.connection.alias).filter(
        run__isnull=True, why__startswith="It's turned off in "
    ).update(blocked_by_setting=True)


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0060_recalculation_setting_01_schema")]

    operations = [
        migrations.RunPython(mark_waiting, migrations.RunPython.noop),
    ]
