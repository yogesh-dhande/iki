from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0073_launch_authority")]

    operations = [
        migrations.RunSQL(
            """
            UPDATE iki_project_trigger t SET enablement_id = (
                SELECT id FROM iki_audit_event e WHERE e.action = 'trigger.enabled'
                AND e.target_id = t.id::text AND e.actor_id = t.enabled_by_id
                ORDER BY occurred_at DESC, id DESC LIMIT 1
            );
            UPDATE iki_trigger_firing f SET enablement_id = (
                SELECT id FROM iki_audit_event e WHERE e.action = 'trigger.enabled'
                AND e.target_id = f.trigger_id::text AND e.occurred_at <= f.fired_at
                ORDER BY occurred_at DESC, id DESC LIMIT 1
            ) WHERE f.run_id IS NOT NULL;
            UPDATE iki_run_approval a SET enablement_id = f.enablement_id
            FROM iki_trigger_firing f JOIN iki_action_run r ON f.run_id = r.id
            WHERE r.approval_id = a.id;
            """,
            reverse_sql=migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
