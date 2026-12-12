"""Version run specs alongside the JSON so older servers can read the same records."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0069_project_calendar")]

    operations = [
        migrations.AddField(
            model_name="actionrun",
            name="format_version",
            field=models.PositiveSmallIntegerField(default=1, null=True),
        ),
        migrations.AddField(
            model_name="workflowrun",
            name="format_version",
            field=models.PositiveSmallIntegerField(default=1, null=True),
        ),
        migrations.AddConstraint(
            model_name="actionrun",
            constraint=models.CheckConstraint(
                condition=models.Q(format_version__isnull=True) | models.Q(format_version=1),
                name="iki_action_run_spec_format",
            ),
        ),
        migrations.AddConstraint(
            model_name="workflowrun",
            constraint=models.CheckConstraint(
                condition=models.Q(format_version__isnull=True) | models.Q(format_version=1),
                name="iki_workflow_run_spec_format",
            ),
        ),
    ]
