"""Least privilege in Postgres: the migrator changes the schema, the app only uses it.

Two roles (ADR 0025):

- The **migrator** owns every table. Only the Helm migrate Job connects as
  it, to run ``migrate_deployment``, which grants the app role its privileges
  in the transaction that migrates the plugins (ADR 0134).
- The **app** role (web pods, maintenance jobs) can read and write rows, but
  can't create, alter or drop anything. On append-only tables (the audit log)
  it can only INSERT and SELECT. It can only read Django's migration history,
  and a detached plugin's tables (ADR 0091).

:func:`problems` reports what is wrong with the current connection's role,
so a web pod connected with too much power never turns ready.
"""

from collections.abc import Iterable

from django.apps import apps
from django.db import connection
from django.db.backends.utils import CursorWrapper
from psycopg import sql

LOCK_COLUMNS = ("locked_by", "has_been_locked")
LOCK_TRANSITION = "public.iki_transition_record_lock(uuid, varchar[], varchar[], boolean)"

#: Tables the app may only read, whatever is installed. The graph's edges are written only
#: by their triggers, which are the migrator's (ADR 0123); what migrations did to kept
#: history, only by migrations (ADR 0148); the evaluator builds, only by the deploys that
#: recorded them (ADR 0416).
READ_ONLY_TABLES = (
    "django_migrations",
    "iki_evaluator",
    "iki_graph_edge",
    "iki_history_change",
    "iki_plugin_baseline",
    "iki_plugin_migration",
    "iki_plugin_state",
)


def read_only_tables() -> list[str]:
    """Tables the app may only read: Django's and plugins' migration history, the plugins'
    states, and every table of a detached plugin (ADR 0091)."""
    from iki_server.entities import registry

    return sorted({*READ_ONLY_TABLES, *registry.detached_tables()})


def append_only_tables() -> list[str]:
    """Tables of models that declare ``APPEND_ONLY = True``."""
    return sorted(
        model._meta.db_table for model in apps.get_models() if getattr(model, "APPEND_ONLY", False)
    )


def _existing(cursor: CursorWrapper, tables: Iterable[str]) -> list[str]:
    cursor.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() "
        "AND tablename = ANY(%s)",
        [list(tables)],
    )
    return sorted(row[0] for row in cursor.fetchall())


def grant(app_role: str) -> list[str]:
    """Gives ``app_role`` exactly the privileges the app needs. Idempotent.

    Runs as the migrator (the owner of every table). Returns the statements
    it ran, for the command's output.
    """
    from iki_server.entities.models import Entity

    role = sql.Identifier(app_role)
    writable = sql.SQL(", ").join(
        sql.Identifier(field.column)
        for field in Entity._meta.local_concrete_fields
        if field.column is not None and field.column not in LOCK_COLUMNS
    )
    statements: list[sql.Composable] = [
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            sql.Identifier(connection.settings_dict["NAME"]), role
        ),
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier("public"), role),
        sql.SQL("REVOKE CREATE ON SCHEMA {} FROM {}").format(sql.Identifier("public"), role),
        sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
            role
        ),
        sql.SQL(
            "REVOKE TRUNCATE, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA public FROM {}"
        ).format(role),
        sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(role),
        sql.SQL("REVOKE UPDATE ON public.iki_entity FROM {}").format(role),
        sql.SQL("REVOKE UPDATE (locked_by, has_been_locked) ON public.iki_entity FROM {}").format(
            role
        ),
        sql.SQL("GRANT UPDATE ({}) ON public.iki_entity TO {}").format(writable, role),
        sql.SQL("GRANT EXECUTE ON FUNCTION {} TO {}").format(sql.SQL(LOCK_TRANSITION), role),
        sql.SQL("GRANT EXECUTE ON FUNCTION public.iki_analyze_import(regclass) TO {}").format(role),
        # Moves an HRID sequence forward past one an import kept, and nothing else.
        sql.SQL("GRANT EXECUTE ON FUNCTION iki_hrid_advance(text, bigint) TO {}").format(role),
        # Fills in a movement's link to a record an import found here later (ADR 0378), and
        # nothing else.
        sql.SQL(
            "GRANT EXECUTE ON FUNCTION iki_amount_movement_link_arrived(uuid, text, uuid) TO {}"
        ).format(role),
    ]
    with connection.cursor() as cursor:
        statements += [
            sql.SQL("REVOKE UPDATE, DELETE ON {} FROM {}").format(sql.Identifier(table), role)
            for table in _existing(cursor, append_only_tables())
        ]
        statements += [
            sql.SQL("REVOKE INSERT, UPDATE, DELETE ON {} FROM {}").format(
                sql.Identifier(table), role
            )
            for table in _existing(cursor, read_only_tables())
        ]
        rendered = []
        for statement in statements:
            cursor.execute(statement)
            rendered.append(statement.as_string(cursor.connection))
    return rendered


def problems() -> list[str]:
    """Why the current role fails readiness. Empty if its privileges are appropriate."""
    found = []
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls "
            "FROM pg_roles WHERE rolname = current_user"
        )
        superuser, createrole, createdb, bypassrls = cursor.fetchone()
        if superuser:
            found.append("is a superuser")
        if createrole:
            found.append("can create roles")
        if createdb:
            found.append("can create databases")
        if bypassrls:
            found.append("bypasses row-level security")
        cursor.execute("SELECT has_schema_privilege(current_user, current_schema(), 'CREATE')")
        if cursor.fetchone()[0]:
            found.append("can create objects in the schema")
        cursor.execute(
            "SELECT has_parameter_privilege(current_user, 'session_replication_role', 'SET')"
        )
        if cursor.fetchone()[0]:
            found.append("can bypass application triggers")
        cursor.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname = current_schema() "
            "AND pg_has_role(current_user, tableowner, 'MEMBER')"
        )
        if cursor.fetchone()[0]:
            found.append("owns tables (or is a member of their owner)")
        for column in LOCK_COLUMNS:
            cursor.execute(
                "SELECT has_column_privilege(current_user, 'public.iki_entity', %s, 'UPDATE')",
                [column],
            )
            if cursor.fetchone()[0]:
                found.append(f"can UPDATE iki_entity.{column}")
        # The cutover preview uses a SELECT-only role. Record writers can have
        # column-level grants, so a table-level UPDATE check alone would miss them.
        cursor.execute(
            "SELECT has_any_column_privilege(current_user, 'public.iki_entity', 'INSERT, UPDATE') "
            "OR has_table_privilege(current_user, 'public.iki_entity', 'DELETE'), "
            "has_function_privilege(current_user, to_regprocedure(%s), 'EXECUTE')",
            [LOCK_TRANSITION],
        )
        writes_records, can_transition = cursor.fetchone()
        if writes_records and not can_transition:
            found.append("cannot execute the record lock transition")
        for table in _existing(cursor, append_only_tables()):
            for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
                cursor.execute(
                    "SELECT has_table_privilege(current_user, %s, %s)", [table, privilege]
                )
                if cursor.fetchone()[0]:
                    found.append(f"can {privilege} {table}")
        for table in _existing(cursor, read_only_tables()):
            for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                cursor.execute(
                    "SELECT has_table_privilege(current_user, %s, %s)", [table, privilege]
                )
                if cursor.fetchone()[0]:
                    found.append(f"can {privilege} {table}")
    return found
