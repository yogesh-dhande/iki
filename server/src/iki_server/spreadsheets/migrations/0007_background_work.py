import django.db.models.deletion
from django.db import migrations, models

import iki_server.core.ids


class Migration(migrations.Migration):
    dependencies = [
        ("iki_spreadsheets", "0006_deferred_attribution_02_data"),
    ]

    operations = [
        migrations.AddField(
            model_name="spreadsheetimport",
            name="task_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.CreateModel(
            name="PreviewCleanup",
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
                ("round", models.PositiveIntegerField()),
                ("task_id", models.UUIDField(editable=False, null=True)),
                (
                    "spreadsheet_import",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="cleanups",
                        to="iki_spreadsheets.spreadsheetimport",
                    ),
                ),
            ],
            options={
                "db_table": "iki_spreadsheet_cleanup",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("spreadsheet_import", "round"), name="iki_sheet_cleanup_round"
                    )
                ],
            },
        ),
    ]
