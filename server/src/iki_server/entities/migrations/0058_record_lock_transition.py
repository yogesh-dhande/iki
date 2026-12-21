"""Keep record locks under the migrator's authority (ADR 0025)."""

from django.db import migrations

TRANSITION = """
CREATE FUNCTION iki_transition_record_lock(
    target uuid, before_fields varchar[], after_fields varchar[], remember boolean
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE public.iki_entity SET locked_by = after_fields,
        has_been_locked = has_been_locked OR remember
    WHERE id = target AND locked_by = before_fields;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'The record lock changed during the transition.'
            USING ERRCODE = 'check_violation';
    END IF;
END
$$;
REVOKE ALL ON FUNCTION iki_transition_record_lock(uuid, varchar[], varchar[], boolean) FROM PUBLIC;

-- A lock may open inside a transition. By commit the record must carry the
-- revision for that change. Holds and review pins restore the original locks.
CREATE FUNCTION iki_check_record_transition() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    final public.iki_entity%ROWTYPE;
BEGIN
    -- PostgreSQL fires this as the definer of the transition. Only the
    -- migrator's own session may change lock declarations during a migration.
    IF session_user = pg_get_userbyid((SELECT relowner FROM pg_class WHERE oid = TG_RELID))
       AND current_setting('role') = 'none' THEN
        RETURN NULL;
    END IF;
    SELECT * INTO STRICT final FROM public.iki_entity WHERE id = OLD.id;
    IF NOT EXISTS (
        SELECT FROM public.iki_revision r WHERE r.entity_id = OLD.id
        AND r.number > OLD.revision AND r.number <= final.revision
        AND r.kind IN ('state_changed', 'held', 'hold_lifted', 'sent')
    ) OR EXISTS (
        SELECT FROM unnest(OLD.locked_by) AS field
        WHERE NOT field = ANY(final.locked_by) AND NOT EXISTS (
            SELECT FROM public.iki_revision r WHERE r.entity_id = OLD.id
            AND r.number > OLD.revision AND r.number <= final.revision
            AND r.kind = 'state_changed' AND r.state_field = field
        )
    ) THEN
        RAISE EXCEPTION 'Opening a record lock requires a recorded transition.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END
$$;
CREATE CONSTRAINT TRIGGER iki_record_transition
AFTER UPDATE OF locked_by ON iki_entity DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW WHEN (NOT OLD.locked_by <@ NEW.locked_by)
EXECUTE FUNCTION iki_check_record_transition();
"""

REVERSE = """
DROP TRIGGER iki_record_transition ON iki_entity;
DROP FUNCTION iki_check_record_transition();
DROP FUNCTION iki_transition_record_lock(uuid, varchar[], varchar[], boolean);
"""


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0057_imported_step_work")]
    operations = [
        migrations.RunSQL(TRANSITION, REVERSE, hints={"iki_migration_kind": "schema"}),
    ]
