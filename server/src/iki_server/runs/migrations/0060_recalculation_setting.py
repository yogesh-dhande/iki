from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


def mark_waiting(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    recalculations = apps.get_model("iki_runs", "Recalculation")
    recalculations.objects.using(schema_editor.connection.alias).filter(
        run__isnull=True, why__startswith="It's turned off in "
    ).update(blocked_by_setting=True)


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0059_cost_precision")]

    operations = [
        migrations.AddField(
            model_name="recalculation",
            name="blocked_by_setting",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(mark_waiting, migrations.RunPython.noop),
    ]
