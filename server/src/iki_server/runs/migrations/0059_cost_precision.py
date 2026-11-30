from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0058_trigger_firing_source")]

    operations = [
        migrations.AlterField(
            model_name="budgetalert",
            name="spent",
            field=models.DecimalField(decimal_places=12, max_digits=22),
        ),
        migrations.AlterField(
            model_name="costrecord",
            name="price_per_hour",
            field=models.DecimalField(blank=True, decimal_places=12, max_digits=20, null=True),
        ),
        migrations.AlterField(
            model_name="costrecord",
            name="amount",
            field=models.DecimalField(blank=True, decimal_places=12, max_digits=22, null=True),
        ),
    ]
