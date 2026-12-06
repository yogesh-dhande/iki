import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import iki_server.core.ids
import iki_server.plugins.operations


class Migration(migrations.Migration):
    """Review procedure versions composed in the app (ADR 0370), kept as records: triggers
    refuse to change or delete them, for every role (ADR 0025)."""

    dependencies = [
        ("iki_org", "0009_team_membership_role"),
        ("iki_reviews", "0002_review_assignments"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Composition",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=iki_server.core.ids.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("entity_type", models.CharField(max_length=200)),
                ("version", models.PositiveIntegerField()),
                ("flow", models.CharField(max_length=63)),
                ("based_on_flow", models.CharField(max_length=63)),
                ("binding", models.JSONField(default=dict)),
                ("changes", models.JSONField(default=list)),
                ("reason", models.TextField()),
                ("composed_at", models.DateTimeField(auto_now_add=True)),
                (
                    "based_on",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_reviews.procedure",
                    ),
                ),
                (
                    "composed_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "procedure",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_reviews.procedure",
                    ),
                ),
                (
                    "project",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_org.project",
                    ),
                ),
            ],
            options={
                "db_table": "iki_review_composition",
                "db_table_comment": (
                    "Review procedure versions admins composed in the app, with who, when, why "
                    "and what changed (ADR 0370). Never changed."
                ),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("project", "entity_type", "version"),
                        nulls_distinct=False,
                        name="iki_review_composition_version",
                    )
                ],
            },
        ),
        iki_server.plugins.operations.AppendOnly("Composition"),
    ]
