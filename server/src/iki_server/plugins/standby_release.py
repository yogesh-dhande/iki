"""Apply migration segments without asking pgoutput to decode incompatible row layouts."""

from collections.abc import Callable, Sequence
from itertools import groupby
from typing import Protocol
from uuid import UUID, uuid4

from django.apps.registry import Apps
from django.db import DEFAULT_DB_ALIAS, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.migration import Migration

from iki_server.core import fence, standby_drain, standby_seed, standby_subscription
from iki_server.core.standby_verify import wait_for_marker
from iki_server.plugins import deploy, physical, sync
from iki_server.plugins.migration_effects import migration_kind
from iki_server.plugins.physical_history import release_owns_word_indexes
from iki_server.plugins.standby_executor import replay_schema_segment

Step = tuple[Migration, bool]
Plan = list[Step]


class UpdatePublication(Protocol):
    def __call__(self, *, registry: Apps) -> object: ...


def apply(
    *,
    standby: str,
    subscription: str,
    plan: Sequence[Step],
    update_publication: UpdatePublication,
    preserve: Callable[[UUID], None],
    apply_timeout: int,
    finalize: Callable[[], object] | None = None,
) -> UUID:
    """Replay a checked source plan while the journal retains its pre-migration point.

    The caller has independently verified the old backup and keeps maintenance enabled
    until the candidate source build is ready. A failed step leaves that point in charge.
    """
    if standby == DEFAULT_DB_ALIAS:
        raise ValueError("The release needs independent source and recovery databases.")
    source = connections[DEFAULT_DB_ALIAS]
    if not source.get_autocommit() or not connections[standby].get_autocommit():
        raise ValueError("Run a standby release outside a transaction.")
    batches: list[tuple[bool, Plan]] = [
        (schema, list(steps))
        for schema, steps in groupby(
            plan, lambda step: migration_kind(step[0].operations) != "data"
        )
    ]
    with fence.background(standby_drain.LOCK, exclusive=True):
        if standby_drain.current() is None:
            raise ValueError("The publisher's database write guard must stay armed during release.")
        marker = _barrier(standby, apply_timeout)
        preserve(marker)
        if batches:
            with source.cursor() as cursor:
                sync.drop_views(cursor)
        for schema, group in batches:
            if not standby_subscription.pause(subscription, using=standby):
                raise ValueError("The release subscription is missing.")
            executor = MigrationExecutor(source)
            if schema:
                with transaction.atomic():
                    physical.apply(physical.legacy_adoptions())
                deploy.unguard(executor, group)
            with release_owns_word_indexes():
                state = executor.migrate([], plan=group)
            if schema:
                update_publication(registry=state.apps)
            replay_schema_segment(
                connections[standby],
                subscription=subscription,
                steps=[
                    (migration.app_label, migration.name, backwards)
                    for migration, backwards in group
                ],
            )
            # PostgreSQL requires an enabled subscription to refresh its table
            # list. Do so before the first data migration touches any new member.
            standby_subscription.resume(subscription, using=standby, refresh=schema)
            marker = _barrier(standby, apply_timeout)
        if finalize is not None:
            finalize()
            # Source sync can write metadata that the standby's new constraints refer to.
            # Let native apply deliver it before installing those constraints.
            _barrier(standby, apply_timeout)
            sync.sync(using=standby, schema_only=True)
            marker = _barrier(standby, apply_timeout)
        return marker


def _barrier(standby: str, apply_timeout: int) -> UUID:
    marker = uuid4()
    standby_seed.write_marker(marker)
    wait_for_marker(marker, using=standby, timeout=apply_timeout)
    return marker
