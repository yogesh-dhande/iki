"""Records whose standing guards no longer hold (ADR 0320): a lot released, and an
investigation of it opened since, until the guard holds again or it leaves the state; and
what each type's were last checked again against by a deploy."""

import django.contrib.postgres.fields
import django.db.models.deletion
import django.db.models.functions.datetime
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0032_holds"),
    ]

    operations = [
        migrations.CreateModel(
            name="StandingChecked",
            fields=[
                ("type", models.CharField(max_length=160, primary_key=True, serialize=False)),
                ("digest", models.CharField(max_length=64)),
                (
                    "checked_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
            ],
            options={
                "db_table": "iki_standing_checked",
                "db_table_comment": "What each type's standing guards were last checked again against (ADR 0320).",
            },
        ),
        migrations.CreateModel(
            name="GuardLapse",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("field", models.CharField(db_comment="The state field.", max_length=50)),
                (
                    "state",
                    models.CharField(
                        db_comment="The state it's in, which it was set to.", max_length=50
                    ),
                ),
                (
                    "guard",
                    models.CharField(
                        db_comment="The standing guard that doesn't hold.", max_length=63
                    ),
                ),
                ("added_by", models.CharField(blank=True, default="", max_length=112)),
                ("label", models.TextField()),
                ("message", models.TextField()),
                ("since", models.JSONField(default=list)),
                (
                    "unseen",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.UUIDField(), blank=True, default=list
                    ),
                ),
                (
                    "found_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "updated_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "entity",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="lapses",
                        to="iki_entities.entity",
                    ),
                ),
            ],
            options={
                "db_table": "iki_guard_lapse",
                "db_table_comment": "Records in a state whose standing guard no longer holds since they were set to it.",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("entity", "field", "guard"), name="iki_guard_lapse_once"
                    )
                ],
            },
        ),
    ]
