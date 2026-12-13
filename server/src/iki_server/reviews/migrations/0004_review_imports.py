"""A composition a bundle brought names its import, and keeps when it was composed where it's
from, as a choice keeps when it was chosen (ADR 0378)."""

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_bundles", "0010_export_whole_project"),
        ("iki_reviews", "0003_review_compositions"),
    ]

    operations = [
        migrations.AlterField(
            model_name="choice",
            name="chosen_at",
            field=models.DateTimeField(default=django.utils.timezone.now),
        ),
        migrations.AlterField(
            model_name="composition",
            name="composed_at",
            field=models.DateTimeField(default=django.utils.timezone.now),
        ),
        migrations.AddField(
            model_name="composition",
            name="bundle_import",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="iki_bundles.bundleimport",
            ),
        ),
    ]
