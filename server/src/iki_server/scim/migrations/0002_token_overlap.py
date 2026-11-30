from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_scim", "0001_initial")]

    operations = [
        migrations.RemoveConstraint(
            model_name="scimtoken",
            name="iki_one_live_scim_token",
        ),
        migrations.AddField(
            model_name="scimtoken",
            name="expires_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
