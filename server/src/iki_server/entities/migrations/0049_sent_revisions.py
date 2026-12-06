"""A request's send is a revision of its own, ``sent``: its pin to its service's choice of
how its deliverables are reviewed, with who sent it and its history row (ADR 0305)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0048_notebook_search_working_text"),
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
                    ("sent", "Sent"),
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
                            "sent",
                        ],
                    )
                ),
                name="iki_revision_kind",
            ),
        ),
    ]
