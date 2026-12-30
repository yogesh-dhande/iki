"""Page revision activity in commit history order (ADR 0025)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0061_grid_hrid")]
    operations = [
        migrations.AddIndex(
            model_name="revision",
            index=models.Index(fields=["-created_at", "-id"], name="iki_revision_time"),
        ),
        migrations.AddIndex(
            model_name="revision",
            index=models.Index(
                fields=["project", "-created_at", "-id"], name="iki_revision_project_time"
            ),
        ),
    ]
