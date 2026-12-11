"""Apply the schema operations of 0004_registries."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import iki_server.core.ids
import iki_server.org.models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_org", "0003_legal_hold"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Registry",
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
                (
                    "name",
                    models.CharField(
                        db_collation="iki_case_insensitive", max_length=100, unique=True
                    ),
                ),
                ("slug", models.SlugField(editable=False, max_length=60, unique=True)),
                ("description", models.TextField(blank=True, max_length=2000)),
                ("is_default", models.BooleanField(default=False)),
                (
                    "all_teams",
                    models.BooleanField(
                        db_comment="Whether every team's projects may use it (ADR 0115).",
                        default=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "teams",
                    models.ManyToManyField(
                        blank=True,
                        db_table="iki_registry_team",
                        related_name="registries",
                        to="iki_org.team",
                    ),
                ),
            ],
            options={
                "verbose_name_plural": "registries",
                "db_table": "iki_registry",
                "db_table_comment": "Identity boundaries: one entry per identity in each (ADR 0115).",
                "ordering": ("-is_default", "name"),
            },
        ),
        migrations.AddField(
            model_name="project",
            name="registry",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="projects",
                to="iki_org.registry",
            ),
        ),
    ]
