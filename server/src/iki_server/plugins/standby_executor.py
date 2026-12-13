"""Replay the source's checked migration plan without writing the replicated ledger."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, ClassVar

from django.apps.registry import Apps
from django.db import models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder

from iki_server.plugins import deploy, physical, sync
from iki_server.plugins.migration_effects import migration_kind
from iki_server.plugins.physical_history import release_owns_word_indexes

if TYPE_CHECKING:
    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.migrations.migration import Migration
    from django.db.migrations.state import ProjectState

LOCK = 0x494B495354424D47
MigrationStep = tuple[str, str, bool]


class StandbyMigration(models.Model):
    """A local execution receipt, distinct from the streamed Django migration rows."""

    app = models.CharField(max_length=255)
    name = models.CharField(max_length=255)

    class Meta:
        apps = Apps()
        app_label = "recovery_migrations"
        db_table = "iki_standby_migration"
        unique_together = (("app", "name"),)


class StandbyRecorder(MigrationRecorder):
    Migration: ClassVar[type[models.Model]] = StandbyMigration  # type: ignore[assignment]


class StandbyExecutor(MigrationExecutor):
    """Apply schema operations with Django and record data operations as already executed."""

    def apply_migration(
        self,
        state: ProjectState,
        migration: Migration,
        fake: bool = False,
        fake_initial: bool = False,
    ) -> ProjectState:
        if migration_kind(migration.operations) == "data":
            fake = True
        return super().apply_migration(state, migration, fake=fake, fake_initial=fake_initial)

    def unapply_migration(
        self, state: ProjectState, migration: Migration, fake: bool = False
    ) -> ProjectState:
        if migration_kind(migration.operations) == "data":
            fake = True
        return super().unapply_migration(state, migration, fake=fake)


def _recording(connection: BaseDatabaseWrapper) -> StandbyRecorder:
    recorder = StandbyRecorder(connection)
    if not recorder.has_table():
        with transaction.atomic(using=connection.alias):
            recorder.ensure_schema()
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO iki_standby_migration (app, name) "
                    "SELECT DISTINCT app, name FROM django_migrations"
                )
    return recorder


def replay_schema_segment(
    connection: BaseDatabaseWrapper, *, subscription: str, steps: Sequence[MigrationStep]
) -> None:
    """Replay a segment with a paused subscription and an independent execution ledger."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [LOCK])
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT subenabled FROM pg_subscription "
                "WHERE subdbid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                "AND subname = %s",
                [subscription],
            )
            status = cursor.fetchone()
            if status != (False,):
                raise ValueError(
                    "Pause the named standby subscription before replaying migrations."
                )
        executor = StandbyExecutor(connection)
        recorder = _recording(connection)
        executor.recorder = recorder
        applied = recorder.applied_migrations()
        executor.loader.applied_migrations = applied  # type: ignore[assignment]  # Recorder rows, as in Django.
        plan: list[tuple[Migration, bool]] = []
        for app, name, backwards in steps:
            key = (app, name)
            if (key in applied) != backwards:
                continue
            migration = executor.loader.graph.nodes.get(key)
            if migration is None:
                raise ValueError(f"The approved recovery build has no migration {app}.{name}.")
            migration_kind(migration.operations)
            plan.append((migration, backwards))
        if plan:
            using = connection.alias
            if any(migration_kind(migration.operations) == "schema" for migration, _ in plan):
                with transaction.atomic(using=using):
                    physical.apply(physical.legacy_adoptions(using=using), using=using)
            with connection.cursor() as cursor:
                sync.drop_views(cursor)
            deploy.unguard(executor, plan)
            with release_owns_word_indexes(using=using):
                executor.migrate([], plan=plan)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK])
