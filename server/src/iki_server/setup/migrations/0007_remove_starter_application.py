# A project's starter choices are review choices (ADR 0302), kept by iki_reviews.

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("iki_setup", "0006_separate_starter_configuration"),
    ]

    operations = [
        migrations.DeleteModel(name="StarterApplication"),
    ]
