from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_accounts", "0009_service_account_email_constraint"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="time_zone",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
    ]
