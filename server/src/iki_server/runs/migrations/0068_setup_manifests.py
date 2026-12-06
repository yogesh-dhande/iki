from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_runs", "0067_worker_federation"),
    ]

    operations = [
        migrations.AddField(
            model_name="setupbuild",
            name="manifests",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
