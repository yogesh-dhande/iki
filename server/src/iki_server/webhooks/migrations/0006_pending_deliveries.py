"""Give queued deliveries their task identity and the long task reservation."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("iki_webhooks", "0005_delivery_task"), ("iki_tasks", "0002_long_tasks")]

    operations = [
        migrations.RunSQL(
            """
            UPDATE iki_webhook_delivery AS d
            SET task_id = t.id,
                last_activity_at = greatest(t.run_after, t.last_attempted_at,
                    (d.attempts -> -1 ->> 'at')::timestamptz)
            FROM iki_task AS t
            WHERE d.status = 'pending' AND d.task_id IS NULL
              AND t.task_path = 'iki_server.webhooks.tasks.deliver'
              AND t.args ->> 0 = d.id::text;

            UPDATE iki_webhook_delivery
            SET last_activity_at = coalesce((attempts -> -1 ->> 'at')::timestamptz,
                                            statement_timestamp())
            WHERE status = 'pending' AND last_activity_at IS NULL;

            UPDATE iki_task SET long_running = TRUE
            WHERE task_path = 'iki_server.webhooks.tasks.deliver'
              AND status IN ('READY', 'RUNNING') AND NOT long_running;
            """,
            reverse_sql=migrations.RunSQL.noop,
            hints={"iki_migration_kind": "data"},
        ),
    ]
