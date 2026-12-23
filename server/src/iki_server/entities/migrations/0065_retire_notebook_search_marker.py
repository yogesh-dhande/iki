"""Retire the completion marker while earlier web pods can still read it (ADR 0363)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0064_hrid_byte_order")]

    operations = [
        migrations.AlterField(
            model_name="notebooksearchstate",
            name="backfilled_at",
            field=models.DateTimeField(
                null=True,
                db_comment="For earlier web pods. Remove in the next release (ADR 0363).",
            ),
        ),
    ]
