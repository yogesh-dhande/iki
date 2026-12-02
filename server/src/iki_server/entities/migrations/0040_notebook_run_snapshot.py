from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0039_notebook_edit_reason")]

    operations = [
        migrations.CreateModel(
            name="NotebookRunSnapshot",
            fields=[
                ("sha256", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("content", models.JSONField()),
            ],
            options={"db_table": "iki_notebook_run_snapshot"},
        ),
    ]
