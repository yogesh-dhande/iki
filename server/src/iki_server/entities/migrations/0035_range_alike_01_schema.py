"""Apply the schema operations of 0035_range_alike."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0034_hrid_draw"),
    ]

    operations = [
        migrations.AddField(
            model_name="rangevalue",
            name="alike",
            field=models.CharField(default="", max_length=600),
            preserve_default=False,
        ),
    ]
