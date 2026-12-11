"""Samples sent to a service from a notebook step, as a request recorded against the step
(ADR 0335).

Schema only: a new kind of step work, and the request it sent.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_amounts", "0006_project_calendar"),
        ("iki_audit", "0006_via_calculation"),
        ("iki_entities", "0054_request_lines"),
        ("iki_runs", "0069_project_calendar"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="notebookstepwork",
            name="iki_step_work_one_target",
        ),
        migrations.AddField(
            model_name="notebookstepwork",
            name="request",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="iki_entities.entity",
            ),
        ),
        migrations.AlterField(
            model_name="notebookstepwork",
            name="kind",
            field=models.CharField(
                choices=[
                    ("draw", "Stock drawn"),
                    ("run", "Analysis launched"),
                    ("batch", "Analyses launched"),
                    ("request", "Samples sent to a service"),
                ],
                max_length=8,
            ),
        ),
        migrations.AddConstraint(
            model_name="notebookstepwork",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("batch__isnull", True),
                        ("kind", "draw"),
                        ("movement__isnull", False),
                        ("request__isnull", True),
                        ("run__isnull", True),
                    ),
                    models.Q(
                        ("batch__isnull", True),
                        ("kind", "run"),
                        ("movement__isnull", True),
                        ("request__isnull", True),
                        ("run__isnull", False),
                    ),
                    models.Q(
                        ("batch__isnull", False),
                        ("kind", "batch"),
                        ("movement__isnull", True),
                        ("request__isnull", True),
                        ("run__isnull", True),
                    ),
                    models.Q(
                        ("batch__isnull", True),
                        ("kind", "request"),
                        ("movement__isnull", True),
                        ("request__isnull", False),
                        ("run__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="iki_step_work_one_target",
            ),
        ),
    ]
