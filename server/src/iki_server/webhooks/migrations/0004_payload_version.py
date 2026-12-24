"""Pin the subscription and identify a storage event in both audiences (ADR 0031)."""

from importlib import import_module

from django.db import migrations, models

# Keep the scope boundary in the database during rolling deployments. Preserve
# the existing shape when an earlier writer does not supply a location ID.
_previous = import_module(".0003_organization_movement_notifications", __package__)
_RESTORE = _previous.SCOPE_MOVEMENTS.split("CREATE TRIGGER")[0].replace(
    "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"
)
_SCOPE = """
CREATE OR REPLACE FUNCTION iki_webhook_movement_scope() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    project uuid;
    data jsonb := NEW.payload -> 'data';
BEGIN
    EXECUTE format('SELECT project_id FROM %I.iki_webhook WHERE id = $1', TG_TABLE_SCHEMA)
        INTO project USING NEW.webhook_id;
    IF project IS NULL THEN
        NEW.payload := jsonb_set(NEW.payload, '{data}', jsonb_build_object(
            'entity', data -> 'entity',
            'kind',   data -> 'kind',
            'actor',  data -> 'actor',
            'agent',  data -> 'agent'
        ) || CASE WHEN NEW.event = 'storage.moved' AND data ? 'location_event'
            THEN jsonb_build_object('location_event', data -> 'location_event')
            ELSE '{}'::jsonb END);
    END IF;
    RETURN NEW;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("iki_webhooks", "0003_organization_movement_notifications")]

    operations = [
        migrations.AddField(
            model_name="webhook",
            name="payload_version",
            field=models.PositiveSmallIntegerField(default=1, db_default=1),
        ),
        migrations.RunSQL(_SCOPE, reverse_sql=_RESTORE, hints={"iki_migration_kind": "schema"}),
    ]
