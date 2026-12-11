"""Apply the schema operations of 0057_calculations."""

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_org", "0008_registry_roles"),
        ("iki_runs", "0056_trigger_firing_failures"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterModelTableComment(
            name="recalculation",
            table_comment="Records whose calculations need working out again, and why.",
        ),
        migrations.RemoveField(
            model_name="triggerfiring",
            name="editor",
        ),
        migrations.AddField(
            model_name="actionrun",
            name="follows",
            field=models.ForeignKey(
                blank=True,
                db_index=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="iki_runs.actionrun",
            ),
        ),
        migrations.AddField(
            model_name="recalculation",
            name="flagged_at",
            field=models.DateTimeField(null=True),
        ),
    ]
