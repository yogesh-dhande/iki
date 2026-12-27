import django.db.models.deletion
import django.db.models.functions.datetime
from django.db import migrations, models

import iki_server.plugins.operations


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0067_entity_page_order"),
    ]

    operations = [
        migrations.CreateModel(
            name="Evaluator",
            fields=[
                ("id", models.SmallAutoField(primary_key=True, serialize=False)),
                ("module_sha256", models.CharField(max_length=64)),
                ("semantics", models.PositiveIntegerField()),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
            ],
            options={
                "db_table": "iki_evaluator",
                "db_table_comment": (
                    "Each build of iki-wasm and its evaluation semantics a deploy recorded "
                    "(ADR 0416)."
                ),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("module_sha256", "semantics"), name="iki_evaluator_once"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(module_sha256__regex="^[0-9a-f]{64}$"),
                        name="iki_evaluator_sha256",
                    ),
                ],
            },
        ),
        iki_server.plugins.operations.AppendOnly("Evaluator"),
        migrations.AddField(
            model_name="revision",
            name="evaluator",
            field=models.ForeignKey(
                blank=True,
                db_index=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="iki_entities.evaluator",
            ),
        ),
    ]
