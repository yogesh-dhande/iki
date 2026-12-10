"""Apply the schema operations of 0023_ruleholdoccurrence."""

import django.db.models.deletion
import django.db.models.functions.comparison
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

import iki_server.core.ids
import iki_server.plugins.operations


class Migration(migrations.Migration):
    dependencies = [
        ("iki_audit", "0005_via_trigger"),
        ("iki_entities", "0022_reserved_vendor_barcode"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RuleHoldOccurrence",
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
                ("revision", models.PositiveIntegerField()),
                ("entry_revision", models.PositiveIntegerField(null=True)),
                ("label", models.CharField(max_length=100)),
                ("message", models.TextField(null=True)),
                ("reason", models.TextField(null=True)),
                (
                    "held_at",
                    models.DateTimeField(
                        db_default=django.db.models.functions.datetime.Now(), null=True
                    ),
                ),
                ("legacy_gap_ended_at", models.DateTimeField(null=True)),
                (
                    "entry",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_entities.entity",
                    ),
                ),
                (
                    "held_agent",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_audit.agent",
                    ),
                ),
                (
                    "held_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "hold",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="occurrences",
                        to="iki_entities.rulehold",
                    ),
                ),
            ],
            options={
                "db_table": "iki_rule_hold_occurrence",
                "db_table_comment": "Each failing observation that a rule held, and why it was kept.",
                "ordering": (
                    "revision",
                    django.db.models.functions.comparison.Coalesce(
                        "held_at", "legacy_gap_ended_at"
                    ),
                    "id",
                ),
            },
        ),
        iki_server.plugins.operations.AppendOnly("RuleHoldOccurrence"),
    ]
