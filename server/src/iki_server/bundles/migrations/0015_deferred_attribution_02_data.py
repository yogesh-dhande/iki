"""Return in-flight plans to review so their next confirmation binds the person and grant."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_bundles", "0015_deferred_attribution_01_schema")]

    operations = [
        migrations.RunSQL(
            "UPDATE iki_bundle_import SET state = 'planned' WHERE state = 'applying'",
            reverse_sql=migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
