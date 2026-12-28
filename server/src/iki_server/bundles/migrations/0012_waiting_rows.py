"""Keep the rows an import leaves waiting for another project, until what they join is here
(ADR 0378), and let an import fill in a movement's link to a record once it arrives."""

import django.contrib.postgres.fields
import django.db.models.deletion
import django.db.models.functions.datetime
from django.db import migrations, models

# A waiting row is never deleted, and only its end changes it: from waiting to completed or
# abandoned, by an import, at a time, or why it still waits. Every role, its owner included.
ENDS_ONLY = """
CREATE FUNCTION iki_bundle_waiting_row_ends_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.state = 'waiting' AND (
        NEW.id, NEW.bundle_import_id, NEW.member, NEW.key, NEW.label, NEW.project,
        NEW.entity_hrids, NEW.line, NEW.decision, NEW.projects, NEW.entities, NEW.runs,
        NEW.files, NEW.who, NEW.created_at
    ) IS NOT DISTINCT FROM (
        OLD.id, OLD.bundle_import_id, OLD.member, OLD.key, OLD.label, OLD.project,
        OLD.entity_hrids, OLD.line, OLD.decision, OLD.projects, OLD.entities, OLD.runs,
        OLD.files, OLD.who, OLD.created_at
    ) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'iki_bundle_waiting_row is append-only: a waiting row only ends'
        USING ERRCODE = 'insufficient_privilege';
END
$$;
CREATE TRIGGER iki_bundle_waiting_row_ends_only BEFORE UPDATE OR DELETE
    ON iki_bundle_waiting_row FOR EACH ROW EXECUTE FUNCTION iki_bundle_waiting_row_ends_only();
CREATE TRIGGER iki_history_no_truncate BEFORE TRUNCATE ON iki_bundle_waiting_row
    FOR EACH STATEMENT EXECUTE FUNCTION iki_refuse_history_change();
"""
NO_ENDS_ONLY = """
DROP TRIGGER iki_history_no_truncate ON iki_bundle_waiting_row;
DROP TRIGGER iki_bundle_waiting_row_ends_only ON iki_bundle_waiting_row;
DROP FUNCTION iki_bundle_waiting_row_ends_only();
"""

# A movement an import wrote while what it names was another project's, not here yet, has
# that link empty (ADR 0378). Movements stay append-only to every role, the owner included,
# but for that: an empty link to a record may be filled in, once, and nothing else of the
# row changes. What it was used in, or moved from, is then an edge of the graph as if it had
# been there from the start.
ONLY_LINKS_ARRIVE = """
CREATE FUNCTION iki_amount_movement_only_links_arrive() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_OP = 'UPDATE'
        AND (to_jsonb(NEW) - ARRAY['counterpart_id', 'used_in_id', 'source_id'])
            = (to_jsonb(OLD) - ARRAY['counterpart_id', 'used_in_id', 'source_id'])
        AND (OLD.counterpart_id IS NULL OR NEW.counterpart_id = OLD.counterpart_id)
        AND (OLD.used_in_id IS NULL OR NEW.used_in_id = OLD.used_in_id)
        AND (OLD.source_id IS NULL OR NEW.source_id = OLD.source_id)
    THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'history is append-only: % on % is not allowed', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END
$$;
DROP TRIGGER iki_history_no_change ON iki_amount_movement;
CREATE TRIGGER iki_history_no_change BEFORE UPDATE OR DELETE ON iki_amount_movement
    FOR EACH ROW EXECUTE FUNCTION iki_amount_movement_only_links_arrive();
CREATE TRIGGER iki_graph_movements_linked AFTER UPDATE ON iki_amount_movement
    REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION iki_graph_movements();
"""
NO_ONLY_LINKS_ARRIVE = """
DROP TRIGGER iki_graph_movements_linked ON iki_amount_movement;
DROP TRIGGER iki_history_no_change ON iki_amount_movement;
CREATE TRIGGER iki_history_no_change BEFORE UPDATE OR DELETE ON iki_amount_movement
    FOR EACH ROW EXECUTE FUNCTION iki_refuse_history_change();
DROP FUNCTION iki_amount_movement_only_links_arrive();
"""

# The app's role can't update a movement at all (ADR 0139): this function, owned by the
# migrator, is how an import fills in a link, only while it's empty, and only with a record
# that's here. It says whether it filled it.
LINK_ARRIVED = """
CREATE FUNCTION iki_amount_movement_link_arrived(movement uuid, link text, target uuid)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    filled integer;
BEGIN
    IF link NOT IN ('counterpart', 'used_in', 'source') THEN
        RAISE EXCEPTION '% is not a movement''s link to a record', link
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    EXECUTE format(
        'UPDATE public.iki_amount_movement SET %1$I = $2 WHERE id = $1 AND %1$I IS NULL '
        'AND EXISTS (SELECT 1 FROM public.iki_entity WHERE id = $2)',
        link || '_id'
    ) USING movement, target;
    GET DIAGNOSTICS filled = ROW_COUNT;
    RETURN filled = 1;
END
$$;
REVOKE ALL ON FUNCTION iki_amount_movement_link_arrived(uuid, text, uuid) FROM PUBLIC;
"""
NO_LINK_ARRIVED = "DROP FUNCTION iki_amount_movement_link_arrived(uuid, text, uuid);"


class Migration(migrations.Migration):
    dependencies = [
        ("iki_amounts", "0006_project_calendar"),
        ("iki_bundles", "0011_imported_events"),
        ("iki_entities", "0002_history_append_only"),
    ]

    operations = [
        migrations.CreateModel(
            name="WaitingRow",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "member",
                    models.CharField(
                        db_comment="The bundle member whose row it is.", max_length=64
                    ),
                ),
                (
                    "key",
                    models.CharField(
                        db_comment="Its source ID, among its member's rows.", max_length=200
                    ),
                ),
                ("label", models.TextField()),
                ("project", models.JSONField(blank=True, null=True)),
                ("entity_hrids", models.JSONField(blank=True, default=list)),
                ("line", models.JSONField()),
                ("decision", models.JSONField(blank=True, default=dict)),
                (
                    "projects",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.UUIDField(), blank=True, default=list
                    ),
                ),
                (
                    "entities",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.UUIDField(), blank=True, default=list
                    ),
                ),
                (
                    "runs",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.UUIDField(), blank=True, default=list
                    ),
                ),
                (
                    "files",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.UUIDField(), blank=True, default=list
                    ),
                ),
                ("who", models.JSONField(blank=True, default=dict)),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("waiting", "Waiting"),
                            ("completed", "Completed"),
                            ("abandoned", "Abandoned"),
                        ],
                        default="waiting",
                        max_length=16,
                    ),
                ),
                ("why", models.TextField(blank=True, default="")),
                (
                    "created_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("ended_at", models.DateTimeField(blank=True, null=True)),
                (
                    "bundle_import",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_bundles.bundleimport",
                    ),
                ),
                (
                    "ended_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="iki_bundles.bundleimport",
                    ),
                ),
            ],
            options={
                "db_table": "iki_bundle_waiting_row",
                "db_table_comment": "Rows imports left waiting for another project, until what they join is here.",
                "indexes": [
                    models.Index(fields=["bundle_import", "id"], name="iki_waiting_row_by_import"),
                    models.Index(
                        condition=models.Q(("state", "waiting")),
                        fields=["id"],
                        name="iki_waiting_row_waiting",
                    ),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("bundle_import", "member", "key"),
                        name="iki_bundle_waiting_row_once",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("state__in", ["waiting", "completed", "abandoned"])),
                        name="iki_bundle_waiting_row_state",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("ended_at__isnull", True),
                                ("ended_by__isnull", True),
                                ("state", "waiting"),
                            ),
                            models.Q(
                                models.Q(("state", "waiting"), _negated=True),
                                ("ended_at__isnull", False),
                                ("ended_by__isnull", False),
                            ),
                            _connector="OR",
                        ),
                        name="iki_bundle_waiting_row_ended",
                    ),
                ],
            },
        ),
        migrations.RunSQL(ENDS_ONLY, NO_ENDS_ONLY, hints={"iki_migration_kind": "schema"}),
        migrations.RunSQL(
            ONLY_LINKS_ARRIVE, NO_ONLY_LINKS_ARRIVE, hints={"iki_migration_kind": "schema"}
        ),
        migrations.RunSQL(LINK_ARRIVED, NO_LINK_ARRIVED, hints={"iki_migration_kind": "schema"}),
    ]
