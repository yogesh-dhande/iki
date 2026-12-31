"""Purging a detached plugin's data (ADR 0092): a dry run, a confirmed request, a wait.

An Org Admin asks for a purge of a detached plugin. :func:`report` says what would go:
each type's entities, the projects they're in (and any on legal hold), and what else in
Iki refers to them. :func:`request` records the request once they give a reason and type
the plugin's name, if the report they were shown (its :func:`digest`) still holds. It runs
after ``IKI_PURGE_WAIT``; :func:`cancel` withdraws it. The purge itself is the deploy's,
once the wait is over and the lockfile says ``purged``.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, ForeignObjectRel, Q, QuerySet
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.entities import holds as rule_holds
from iki_server.entities import registry, services, standing
from iki_server.entities.models import (
    Entity,
    NotebookFileBlock,
    NotebookLastEdit,
    NotebookSearchDocument,
    NotebookSearchValue,
    ProjectLink,
    Revision,
    Tombstone,
)
from iki_server.entities.values import shape, to_json
from iki_server.graph.models import Edge
from iki_server.org import holds, permissions
from iki_server.org.models import Project
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.plugins.models import PluginPurge, PluginState

MAX_REASON = 2000
CHANGED = (
    "What this deletes has changed since you opened the page. Check the report above, then "
    "confirm again."
)
#: Entities tombstoned in one transaction.
BATCH = 500


def entities_of(plugin: str) -> QuerySet[Entity]:
    """Every entity of the plugin's types, archived ones included."""
    return Entity.objects.filter(type__in=list(registry.plugins()[plugin].types))


def report(plugin: str) -> dict[str, Any]:
    """What purging ``plugin`` would delete, and what would then refer to tombstones."""
    entities = entities_of(plugin)
    found = entities.values("pk")
    types = registry.plugins()[plugin].types
    # Projects' records, by type; their registry entries (ADR 0115) go with them.
    records = entities.filter(registry__isnull=True)
    counts = dict(records.values_list("type").annotate(n=Count("pk")).values_list("type", "n"))
    in_projects = Project.objects.filter(
        Q(pk__in=entities.values("owner_project"))
        | Q(pk__in=ProjectLink.objects.filter(entity__in=found).values("project"))
    ).select_related("team")
    held = set(holds.held_projects().values_list("pk", flat=True))
    return {
        "plugin": plugin,
        "entities": sum(counts.values()),
        "signed_records": records.filter(signatures__isnull=False).distinct().count(),
        "locked_records": records.exclude(locked_by=[]).count(),
        "entries": entities.filter(registry__isnull=False).count(),
        "types": [
            {
                "type": name,
                "label": t.label_plural or f"{t.label or t.name}s",
                "count": counts[name],
            }
            for name, t in sorted(types.items())
            if counts.get(name)
        ],
        "projects": [
            {"id": str(p.pk), "name": p.name, "team": p.team.name, "held": p.pk in held}
            for p in in_projects.order_by("team__name", "name", "pk")
        ],
        "references": _references(plugin, found),
    }


def digest(found: dict[str, Any]) -> str:
    """SHA-256 of a :func:`report`: which one a person was shown. A report has only counts
    and names, no times, so it's the same until what a purge would delete changes."""
    return hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()


def _references(plugin: str, found: QuerySet[Entity, Any]) -> list[dict[str, Any]]:
    """Rows elsewhere in Iki that refer to the plugin's entities: runs' inputs and results,
    other plugins' fields, collections and the like. Each will refer to a tombstone."""
    out = []
    relations = [
        f
        for f in Entity._meta.get_fields(include_hidden=True)
        if isinstance(f, ForeignObjectRel) and (f.one_to_many or f.one_to_one)
    ]
    for relation in relations:
        model = relation.related_model
        field = relation.field
        if (
            getattr(field.remote_field, "parent_link", False)
            # The graph's edges (ADR 0123) are kept from the rows counted here.
            or model in (ProjectLink, Revision, Edge)
            # The notebook's ordering, search and file indexes go with its entries.
            or model
            in (
                NotebookFileBlock,
                NotebookLastEdit,
                NotebookSearchDocument,
                NotebookSearchValue,
            )
            or model._meta.app_label == plugin
            # A record's entry, and the entry that superseded another, are the plugin's own.
            or (model is Entity and field.name in ("entry", "superseded_by"))
        ):
            continue
        count = model._default_manager.filter(**{f"{field.name}__in": found}).count()
        if count:
            out.append(
                {"what": f"{model._meta.verbose_name_plural} ({field.name})", "count": count}
            )
    return sorted(out, key=lambda r: (-r["count"], r["what"]))


def pending(plugin: str) -> PluginPurge | None:
    return (
        PluginPurge.objects.filter(plugin=plugin, cancelled_at__isnull=True, done_at__isnull=True)
        .select_related("requested_by")
        .first()
    )


def why_not(plugin: str) -> str | None:
    """Why ``plugin`` can't be purged now, or None if it can."""
    if plugin not in registry.plugins():
        return f"There’s no plugin {plugin} installed."
    if plugin not in registry.detached():
        return (
            f"{plugin} isn’t detached. Detach it in the deployment’s lockfile first: its data "
            "is then kept and frozen, and can be purged later."
        )
    held = [p["name"] for p in report(plugin)["projects"] if p["held"]]
    if held:
        return (
            f"Some of its data is in {', '.join(held)}, which "
            f"{'is' if len(held) == 1 else 'are'} on legal hold. It can be purged once the "
            f"{'hold is' if len(held) == 1 else 'holds are'} released."
        )
    return None


def request(
    by: User, plugin: str, reason: str, confirm: str, *, shown: str, acknowledge: bool = False
) -> PluginPurge:
    """Schedules the purge, once ``by`` has given a reason and typed the plugin's name.
    ``shown`` is the :func:`digest` of the report they confirmed: it's refused if a purge
    would delete anything else now."""
    permissions.require(by, Action.ORG_MANAGE)
    try:
        with transaction.atomic():
            # The deploy takes this exclusively before changing plugin tables or state.
            # A web pod can still be serving the previous lockfile during a rollout.
            rule_holds.lock_rule_deploy(shared=True)
            why = why_not(plugin)
            if why:
                raise Refused(why)
            if not PluginState.objects.filter(
                name=plugin, state=PluginState.State.DETACHED
            ).exists():
                raise Refused(CHANGED)
            snapshot = report(plugin)
            report_sha256 = digest(snapshot)
            if shown != report_sha256:
                raise Refused(CHANGED)
            reason = reason.strip()
            if not reason:
                raise Refused(
                    "Say why its data is being purged, for the audit log.", field="reason"
                )
            if len(reason) > MAX_REASON:
                raise Refused(f"Keep it to {MAX_REASON:,} characters.", field="reason")
            if confirm.strip() != plugin:
                raise Refused(f"Type {plugin} to confirm.", field="confirm")
            if (snapshot["signed_records"] or snapshot["locked_records"]) and not acknowledge:
                raise Refused(
                    "Tick the box to confirm that this deletes signed or locked records.",
                    field="acknowledge",
                )
            snapshot["acknowledged"] = acknowledge
            purge = PluginPurge.objects.create(
                plugin=plugin,
                reason=reason,
                report=snapshot,
                requested_by=by,
                run_after=timezone.now() + dt.timedelta(seconds=settings.IKI_PURGE_WAIT),
            )
            audit.record(
                "plugin.purge_requested",
                actor=by,
                target=purge,
                data={
                    "plugin": plugin,
                    "reason": reason,
                    "entities": snapshot["entities"],
                    "signed_records": snapshot["signed_records"],
                    "locked_records": snapshot["locked_records"],
                    "report_sha256": report_sha256,
                    "acknowledged": acknowledge,
                    "run_after": purge.run_after.isoformat(),
                },
            )
    except IntegrityError:
        raise Refused(f"A purge of {plugin} is already scheduled.") from None
    return purge


def started(purge: PluginPurge) -> bool:
    """The first tombstone commits the purge, even between batches."""
    return Tombstone.objects.filter(purge=purge).exists()


def _cancel(purge: PluginPurge, by: User | None = None) -> None:
    """The caller holds the purge row lock and has checked for tombstones."""
    purge.cancelled_at = timezone.now()
    purge.cancelled_by = by
    purge.save(update_fields=["cancelled_at", "cancelled_by"])
    data = {"plugin": purge.plugin}
    if by is None:
        data["reason"] = "Its plugin was attached again"
    audit.record("plugin.purge_cancelled", actor=by, target=purge, data=data)


def cancel(by: User, purge: PluginPurge) -> PluginPurge:
    """Withdraws a purge that hasn't run. Nothing was deleted."""
    permissions.require(by, Action.ORG_MANAGE)
    with transaction.atomic():
        purge = PluginPurge.objects.select_for_update().get(pk=purge.pk)
        if started(purge):
            raise Refused(
                f"Iki has started deleting {purge.plugin}’s records, "
                "so this purge can’t be cancelled."
            )
        if purge.pending:
            _cancel(purge, by)
    return purge


def reattaching(plugin: str) -> None:
    """Called in the deploy transaction that makes the plugin writable again."""
    from iki_server.plugins.deploy import DeployError

    purge = (
        PluginPurge.objects.select_for_update()
        .filter(plugin=plugin, cancelled_at__isnull=True, done_at__isnull=True)
        .first()
    )
    if purge is None:
        return
    if started(purge):
        raise DeployError(
            f"{plugin} can’t be attached again: Iki has started deleting its records."
        )
    _cancel(purge)


# --- Once the wait is over ---------------------------------------------------------------


def fingerprint(entity: Entity, values: dict[str, Any]) -> str:
    """SHA-256 of an entity's last values, as canonical JSON: its ID, HRID, type, revision
    and each value as the API gives it, keys sorted. Anyone with an export of the entity
    can check it against its tombstone."""
    fields = shape(entity.type).fields()
    document = {
        "id": str(entity.pk),
        "hrid": entity.hrid,
        "type": entity.type,
        "revision": entity.revision,
        "values": {n: to_json(fields[n], v) for n, v in values.items() if n in fields},
    }
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def tombstone_due(limit: int = 20 * BATCH) -> int:
    """For ``maintain``: tombstones the entities of each purge whose wait is over, while
    their plugin is still detached and none of its data is on legal hold. Their values stay
    until the deploy drops the plugin's tables. Returns how many it tombstoned."""
    done = 0
    for scheduled in PluginPurge.objects.filter(
        cancelled_at__isnull=True,
        done_at__isnull=True,
        tombstoned_at__isnull=True,
        run_after__lte=timezone.now(),
    ).order_by("run_after"):
        while done < limit:
            made = _tombstone_batch(scheduled)
            if made == 0:
                break
            done += made
    return done


def on_hold(entities: QuerySet[Entity]) -> bool:
    """A hold in any project owning or sharing these entities pauses the whole purge."""
    in_projects = Q(pk__in=entities.values("owner_project")) | Q(
        pk__in=ProjectLink.objects.filter(entity__in=entities.values("pk")).values("project")
    )
    return holds.held_projects().filter(in_projects).exists()


def _tombstone_batch(scheduled: PluginPurge) -> int:
    with transaction.atomic():
        # Take the shared deploy lock before any row locks or reads of plugin tables.
        # Only the migrator can lock PluginState. The purge row orders us against
        # manual cancellation and other maintenance jobs.
        rule_holds.lock_rule_deploy(shared=True)
        scheduled = PluginPurge.objects.select_for_update().get(pk=scheduled.pk)
        if not scheduled.pending or scheduled.tombstoned_at is not None:
            return 0
        if not PluginState.objects.filter(
            name=scheduled.plugin,
            state=PluginState.State.DETACHED,
            changed_at__lte=scheduled.requested_at,
        ).exists():
            if not started(scheduled):
                _cancel(scheduled)
            return 0
        if scheduled.plugin not in registry.detached():
            return 0
        entities = entities_of(scheduled.plugin)
        if on_hold(entities):
            return 0
        remaining = entities.filter(purged_at__isnull=True)
        batch = list(
            remaining.select_for_update(skip_locked=True, no_key=True).order_by("pk")[:BATCH]
        )
        if not batch:
            # A skipped row still needs a tombstone. Finish under the same purge lock.
            if not remaining.exists():
                _finish_tombstones(scheduled)
            return 0
        values = services.current_values_of(batch)
        now = timezone.now()
        Tombstone.objects.bulk_create(
            Tombstone(
                entity=e,
                purge=scheduled,
                content_sha256=fingerprint(e, values.get(e.pk, {})),
                revision=e.revision,
                purged_at=now,
            )
            for e in batch
        )
        ids = [e.pk for e in batch]
        Entity.objects.filter(pk__in=ids).update(purged_at=now)
        NotebookSearchDocument.objects.filter(entity_id__in=ids).delete()
        NotebookFileBlock.objects.filter(entity_id__in=ids).delete()
        # Captured values read from the purged results and entries (ADR 0363).
        NotebookSearchValue.objects.filter(Q(entity_id__in=ids) | Q(entry_id__in=ids)).delete()
        # The standing guards of the records they referred to (ADR 0320): their sets no
        # longer hold them.
        standing.changed(ids)
    return len(batch)


def _finish_tombstones(scheduled: PluginPurge) -> None:
    scheduled.tombstoned_at = timezone.now()
    scheduled.save(update_fields=["tombstoned_at"])
    audit.record(
        "plugin.purge_tombstoned",
        target=scheduled,
        data={
            "plugin": scheduled.plugin,
            "entities": Tombstone.objects.filter(purge=scheduled).count(),
        },
    )
