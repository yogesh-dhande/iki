import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0042_comment_mentions"),
        ("iki_notifications", "0003_comment_mentions"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="comment_message",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to="iki_entities.commentmessage",
            ),
        ),
    ]
