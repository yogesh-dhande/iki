"""Step work an import brings (ADR 0378) keeps, as facts, the run or batch it launched where
it was done when that didn't come with it: a batch, or a run that hadn't finished.

Schema only: a new column, empty for work done here, and its kinds' check.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0056_imported_comment_versions"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="notebookstepwork",
            name="iki_step_work_one_target",
        ),
        migrations.AddField(
            model_name="notebookstepwork",
            name="imported",
            field=models.JSONField(blank=True, default=dict),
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
                        models.Q(
                            ("run__isnull", False),
                            models.Q(("imported__has_key", "run"), ("run__isnull", True)),
                            _connector="OR",
                        ),
                    ),
                    models.Q(
                        ("kind", "batch"),
                        ("movement__isnull", True),
                        ("request__isnull", True),
                        ("run__isnull", True),
                        models.Q(
                            ("batch__isnull", False),
                            models.Q(("batch__isnull", True), ("imported__has_key", "batch")),
                            _connector="OR",
                        ),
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
