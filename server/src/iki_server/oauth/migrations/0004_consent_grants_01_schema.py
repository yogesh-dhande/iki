"""Apply the schema operations of 0004_consent_grants."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_oauth", "0003_iki_worker")]

    operations = [
        migrations.AddField(
            model_name="consent",
            name="grant",
            field=models.UUIDField(editable=False, null=True),
        ),
    ]
