from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_accounts", "0012_whole_deployment_labels")]

    operations = [
        migrations.AddField(
            model_name="identityprovider",
            name="cilogon_allowed",
            field=models.JSONField(blank=True, default=list),
        )
    ]
