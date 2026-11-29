"""A record is put on hold, and its hold lifted, by revisions of their own (ADR 0321)."""

from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_audit", "0006_via_calculation"),
        ("iki_entities", "0031_one_uniqueness"),
        ("iki_org", "0008_registry_roles"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="revision",
            name="iki_revision_kind",
        ),
        migrations.AlterField(
            model_name="revision",
            name="kind",
            field=models.CharField(
                choices=[
                    ("created", "Created"),
                    ("edited", "Edited"),
                    ("migrated", "Migrated"),
                    ("archived", "Archived"),
                    ("restored", "Restored"),
                    ("state_changed", "State changed"),
                    ("curated", "Curated"),
                    ("superseded", "Superseded"),
                    ("moved", "Moved"),
                    ("held", "Put on hold"),
                    ("hold_lifted", "Hold lifted"),
                ],
                max_length=16,
            ),
        ),
        migrations.AddConstraint(
            model_name="revision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "kind__in",
                        [
                            "created",
                            "edited",
                            "migrated",
                            "archived",
                            "restored",
                            "state_changed",
                            "curated",
                            "superseded",
                            "moved",
                            "held",
                            "hold_lifted",
                        ],
                    )
                ),
                name="iki_revision_kind",
            ),
        ),
    ]
