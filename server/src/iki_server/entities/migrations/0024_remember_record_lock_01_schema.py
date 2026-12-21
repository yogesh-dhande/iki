"""Apply the schema operations of 0024_remember_record_lock."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0023_ruleholdoccurrence")]

    operations = [
        migrations.AddField(
            model_name="entity",
            name="has_been_locked",
            field=models.BooleanField(default=False, db_default=False),
        ),
    ]
