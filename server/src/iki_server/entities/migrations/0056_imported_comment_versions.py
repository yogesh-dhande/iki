"""A comment version an import brings names the source's event, as the import keeps it,
in place of an audit event here: one of the two is required (ADR 0378)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_audit", "0006_via_calculation"),
        ("iki_bundles", "0011_imported_events"),
        ("iki_entities", "0055_step_work_requests"),
    ]

    operations = [
        migrations.AddField(
            model_name="commentversion",
            name="imported_event",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="iki_bundles.importedevent",
            ),
        ),
        migrations.AlterField(
            model_name="commentversion",
            name="event",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="iki_audit.auditevent",
            ),
        ),
        migrations.AddConstraint(
            model_name="commentversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("event__isnull", False), ("imported_event__isnull", True)),
                    models.Q(("event__isnull", True), ("imported_event__isnull", False)),
                    _connector="OR",
                ),
                name="iki_comment_version_one_event",
            ),
        ),
    ]
