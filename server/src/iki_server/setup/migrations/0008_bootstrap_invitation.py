import django.db.models.deletion
from django.db import migrations, models

import iki_server.core.ids


class Migration(migrations.Migration):
    dependencies = [
        ("iki_accounts", "0006_signing_assurance"),
        ("iki_setup", "0007_remove_starter_application"),
    ]

    operations = [
        migrations.CreateModel(
            name="BootstrapInvitation",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=iki_server.core.ids.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("subject_hash", models.CharField(max_length=64)),
                ("expires_at", models.DateTimeField()),
                (
                    "installation",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE, to="iki_setup.installation"
                    ),
                ),
                (
                    "provider",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        to="iki_accounts.identityprovider",
                    ),
                ),
            ],
            options={"db_table": "iki_bootstrap_invitation"},
        ),
    ]
