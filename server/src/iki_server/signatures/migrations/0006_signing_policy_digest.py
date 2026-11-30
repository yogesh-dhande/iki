from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_accounts", "0006_signing_assurance"),
        ("iki_signatures", "0005_signing_terms"),
    ]

    operations = [
        migrations.AddField(
            model_name="signing",
            name="policy_digest",
            field=models.CharField(default="", max_length=64),
            preserve_default=False,
        ),
    ]
