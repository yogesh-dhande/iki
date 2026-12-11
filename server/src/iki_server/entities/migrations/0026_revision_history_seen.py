from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0026_revision_history_seen_02_data")]
    operations = [
        migrations.AlterField(
            model_name="revision",
            name="history_seen",
            field=models.PositiveBigIntegerField(
                db_default=models.Func(function="iki_history_seen")
            ),
        ),
    ]
