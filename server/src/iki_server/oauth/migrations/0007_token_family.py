from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_oauth", "0006_grant_restriction")]

    operations = [
        migrations.CreateModel(
            name="TokenFamily",
            fields=[
                ("family", models.UUIDField(primary_key=True, serialize=False)),
                ("started_at", models.DateTimeField()),
            ],
            options={
                "db_table": "iki_oauth_token_family",
                "indexes": [
                    models.Index(fields=["started_at"], name="iki_oauth_token_family_start")
                ],
            },
        ),
    ]
