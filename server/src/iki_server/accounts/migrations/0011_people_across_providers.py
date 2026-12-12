import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_accounts", "0010_user_time_zone"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="email_verified_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="iki_accounts.identityprovider",
            ),
        ),
        migrations.AddField(
            model_name="user",
            name="imported_identity",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
