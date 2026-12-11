import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_accounts", "0011_people_across_providers"),
        ("iki_bundles", "0011_imported_events"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="bundleimport",
            name="people_mapping",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="importperson",
            name="identity",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="importperson",
            name="matched_by",
            field=models.CharField(blank=True, default="", max_length=16),
        ),
        migrations.AddField(
            model_name="importperson",
            name="why",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="importperson",
            name="suggested",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="importperson",
            name="claimable_by",
            field=models.CharField(blank=True, default="", max_length=254),
        ),
    ]
