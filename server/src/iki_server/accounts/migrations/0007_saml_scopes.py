from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_accounts", "0006_signing_assurance")]

    operations = [
        migrations.AddField(
            model_name="identityprovider",
            name="saml_scopes",
            field=models.JSONField(blank=True, default=list),
        )
    ]
