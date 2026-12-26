from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_accounts", "0013_cilogon_allowed")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="scim_token",
            field=models.UUIDField(blank=True, null=True),
        ),
    ]
