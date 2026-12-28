"""Every signing key is kept for as long as the deployment is (ADR 0425): a trigger refuses
to delete one, for every role, the tables' owner included, and lets an update change only
what rotating keys changes. A key's retirement is set once, and its encrypted half may be
encrypted again under new ``IKI_ENCRYPTION_KEYS``; its public half, deployment and dates
never change."""

from django.db import migrations

# TG_ARGV names the columns encrypting again rewrites, if any. ``retired_at``, where a
# table has it, goes from empty to a time once.
KEPT = """
CREATE FUNCTION iki_key_kept() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    rewritten text[] := coalesce(TG_ARGV, ARRAY[]::text[]) || ARRAY['retired_at'];
BEGIN
    IF TG_OP = 'UPDATE'
        AND (to_jsonb(NEW) - rewritten) = (to_jsonb(OLD) - rewritten)
        AND coalesce(to_jsonb(OLD) -> 'retired_at', 'null'::jsonb) IN (
            'null'::jsonb, coalesce(to_jsonb(NEW) -> 'retired_at', 'null'::jsonb)
        )
    THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'signing keys are kept: % on % is not allowed', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END
$$;
CREATE TRIGGER iki_key_kept BEFORE UPDATE OR DELETE ON iki_signing_key
    FOR EACH ROW EXECUTE FUNCTION iki_key_kept('private_encrypted');
CREATE TRIGGER iki_history_no_truncate BEFORE TRUNCATE ON iki_signing_key
    FOR EACH STATEMENT EXECUTE FUNCTION iki_refuse_history_change();
CREATE TRIGGER iki_key_kept BEFORE UPDATE OR DELETE ON iki_signing_key_foreign
    FOR EACH ROW EXECUTE FUNCTION iki_key_kept('sealed');
CREATE TRIGGER iki_history_no_truncate BEFORE TRUNCATE ON iki_signing_key_foreign
    FOR EACH STATEMENT EXECUTE FUNCTION iki_refuse_history_change();
"""
NOT_KEPT = """
DROP TRIGGER iki_history_no_truncate ON iki_signing_key_foreign;
DROP TRIGGER iki_key_kept ON iki_signing_key_foreign;
DROP TRIGGER iki_history_no_truncate ON iki_signing_key;
DROP TRIGGER iki_key_kept ON iki_signing_key;
DROP FUNCTION iki_key_kept();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0002_history_append_only"),
        ("iki_signatures", "0009_key_deployment_id"),
    ]

    operations = [
        migrations.RunSQL(KEPT, NOT_KEPT, hints={"iki_migration_kind": "schema"}),
    ]
