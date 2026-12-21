"""Apply the schema operations of 0003_organization_movement_notifications."""

from importlib import import_module

from django.db import migrations

_original = import_module(".0003_organization_movement_notifications", __package__)


class Migration(migrations.Migration):
    dependencies = [("iki_webhooks", "0002_app_grants")]

    operations = [
        migrations.RunSQL(
            _original.SCOPE_MOVEMENTS,
            reverse_sql="""
            DROP TRIGGER iki_webhook_movement_scope ON iki_webhook_delivery;
            DROP FUNCTION iki_webhook_movement_scope();
            """,
            hints={"iki_migration_kind": "schema"},
        ),
    ]
