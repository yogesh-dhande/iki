"""The graph's edges (ADR 0123), and the triggers that keep them: runs' from what runs
recorded, records' from their entries. Plugins' references get theirs from
``sync_plugins``, which fills them in too."""

from django.db import migrations

from iki_server.graph import sql

#: What runs and records said before the triggers were there.
BACKFILL = ";\n".join(
    [
        sql.backfill(sql.LINEAGE, "iki_lineage"),
        sql.backfill(sql.EFFECTS, "iki_run_effect"),
        sql.backfill(sql.RECORDS, "iki_entity"),
    ]
)


class Migration(migrations.Migration):
    initial = True

    dependencies = [("iki_graph", "0001_edges_01_schema")]

    operations = [
        migrations.RunSQL(BACKFILL, migrations.RunSQL.noop, hints={"iki_migration_kind": "data"}),
    ]
