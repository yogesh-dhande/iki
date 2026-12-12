"""The ID of the deployment another deployment's signing key signs for (ADR 0380)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_signatures", "0008_personal_passkey"),
    ]

    operations = [
        migrations.AddField(
            model_name="foreignsigningkey",
            name="deployment_id",
            field=models.CharField(blank=True, default="", max_length=36),
        ),
    ]
