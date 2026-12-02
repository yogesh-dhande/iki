from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_org", "0008_registry_roles")]

    operations = [
        migrations.AddField(
            model_name="teammembership",
            name="role",
            field=models.CharField(
                choices=[("member", "Member"), ("admin", "Team Admin")],
                db_default="member",
                default="member",
                max_length=6,
            ),
        ),
    ]
