"""Keep the layout marker on writes to the existing JSON columns."""

from django.db import migrations

from iki_server.runs.stored_specs import RunSpecField


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0069_project_calendar")]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(model_name="actionrun", name="spec", field=RunSpecField()),
                migrations.AlterField(model_name="workflowrun", name="spec", field=RunSpecField()),
            ]
        ),
    ]
