from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0065_retire_notebook_search_marker"),
    ]

    operations = [
        migrations.AddField(
            model_name="notebookedit",
            name="supplied_reason",
            field=models.TextField(blank=True, db_default="", default=""),
        ),
    ]
