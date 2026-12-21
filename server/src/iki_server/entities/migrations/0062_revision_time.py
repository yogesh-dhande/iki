"""Page revision activity in commit history order (ADR 0025)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0060_revision_bundle_import")]
    operations = [
        migrations.AddIndex(
            model_name="revision",
            index=models.Index(fields=["-created_at", "-id"], name="iki_revision_time"),
        ),
    ]
