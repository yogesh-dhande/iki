"""Every shipped core migration can be replayed on the recovery standby."""

from django.db.migrations.loader import MigrationLoader

from iki_server.plugins.migration_effects import migration_kind


def test_all_core_migrations_have_one_effect() -> None:
    errors: list[str] = []
    # Load against no database to include old and already-applied migrations.
    for (app, name), migration in sorted(MigrationLoader(None).disk_migrations.items()):
        if not app.startswith("iki_"):
            continue
        try:
            migration_kind(migration.operations)
        except ValueError as error:
            errors.append(f"{app}.{name}: {error}")
    assert not errors, "\n".join(errors)
