"""Records that break rules they were saved before (ADR 0127), found at deploy.

A plugin's upgrade can add a rule, tighten one, or migrate values: records saved before
may break it. Edits ratchet (:mod:`iki_server.entities.checking`), so they can still be
changed in other ways, but they mustn't be left to fail silently later. So
``sync_plugins`` checks again every record of each type whose checks, computed fields'
expressions or plugins' versions changed since it last did (:class:`RulesChecked` keeps a
digest), once it's worked their computed values out again (ADR 0297):

- a record breaking a rule that holds is held, by the deploy, as a save would have held
  it, and the rule's reviewers are told;
- a record breaking any other rule is reported: a :class:`RuleBreach` on it, shown on
  its page and in the API, that the next save checking the rule clears when it's kept;
- a record that keeps a rule it was reported for is cleared.

A change to a registry entry's values is checked so against the other records of it
(:func:`check_holders`): it's their identity's, not their project's change, so it isn't
refused for them, and their projects aren't named to whoever made it (ADR 0115).

Each type with records checked is audited (``plugin.rules_checked``) with its counts,
and Org Admins are told when records break rules. A type without records has nothing to
check: its digest is kept, and nothing's audited. ``unique`` and ``no_overlap`` rules aren't checked
here: the database holds them, and the sync stops when records already break one.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from typing import Any

import structlog
from django.db.models.functions import Now

from iki_server.audit import log as audit
from iki_server.entities import checking, computing, holds, registry
from iki_server.entities.models import Entity, RuleBreach, RuleHold, RulesChecked
from iki_server.notifications import kinds
from iki_spec.model import EntityType

__all__ = [
    "BROKEN",
    "Checked",
    "check_brought",
    "check_holders",
    "lock_holders",
    "recheck",
    "rechecked",
]

log = structlog.get_logger(__name__)

#: Records checked at a time.
CHUNK = 500

BROKEN = kinds.register(
    kinds.Kind(
        "rules.broken",
        "Records break a plugin's rules",
        "A deploy finds records saved before a plugin's rules, or their change, that "
        "break them (ADR 0127).",
        group="Plugins",
        audience=kinds.Audience.ORG_ADMINS,
    )
)


@dataclass
class Checked:
    """What a deploy found of one type's records."""

    type: str
    records: int = 0
    #: Records it reported, and held, by rule.
    broken: dict[str, int] = field(default_factory=dict)
    held: dict[str, int] = field(default_factory=dict)
    cleared: int = 0


def _reason(type_name: str) -> str:
    plugin = registry.types()[type_name].plugin
    version = registry.plugins()[plugin].version if plugin in registry.plugins() else ""
    return (
        f"Found by the deploy of {plugin} {version}".rstrip()
        + ": it was saved before this rule, or before it changed."
    )


def recheck() -> list[Checked]:
    """Checks each type's records whose checks changed since a deploy last did, and says
    what it found of each type with records. Call it in the sync's transaction."""
    holds.lock_rule_deploy(shared=False)
    out = []
    for type_name in sorted(registry.types()):
        entity_type = registry.types()[type_name]
        if entity_type.abstract or type_name == "iki/core.Entity":
            continue
        checks = checking.checks_of(type_name)
        digest = checking.digest_of(type_name)
        known = RulesChecked.objects.filter(type=type_name).first()
        if known is not None and known.digest == digest:
            continue
        # Its computed values first (ADR 0297): its rules read them as they'll be.
        _rework(type_name)
        if not checks:
            # Its rules are gone: what was reported of them goes too. Holds stay, to review.
            RuleBreach.objects.filter(entity__type=type_name).delete()
        elif (done := _check(type_name)).records:
            out.append(done)
        RulesChecked.objects.update_or_create(
            type=type_name, defaults={"digest": digest, "checked_at": Now()}
        )
    _tell(out)
    return out


def _rework(type_name: str) -> None:
    """Works a type's records' computed values out again, by its expressions as they are
    now: they, or what evaluating them means, may be new or changed since they were worked
    out (ADR 0297)."""
    if not computing.fields_of(type_name):
        return
    done = computing.rework(
        type_name,
        None,
        computing.reason(
            type_name,
            "its expressions, or what evaluating them means, are new or changed since it was "
            "saved.",
        ),
    )
    if not done.records:
        return
    audit.record(
        "plugin.computed_worked_out",
        data={
            "type": type_name,
            "entities": done.records,
            "changed": done.changed,
            "locked": done.locked,
        },
    )
    if done.locked:
        log.warning("plugins.computed_kept_locked", type=type_name, locked=done.locked)


def _check(type_name: str) -> Checked:
    done = Checked(type_name)
    records = (
        Entity.objects.filter(type=type_name, registry_id__isnull=True, purged_at__isnull=True)
        .select_related("owner_project")
        .order_by("pk")
    )
    found = _Found(done, _reason(type_name), None)
    last = None
    while True:
        chunk = list((records.filter(pk__gt=last) if last is not None else records)[:CHUNK])
        if not chunk:
            break
        last = chunk[-1].pk
        found.check(type_name, chunk)
    if not done.records:
        return done
    found.tell(
        lambda n: f"A deploy found {n:,} {_plural(type_name)} that need review",
        "They were saved before a rule that holds records, or before it changed, and break it.",
    )
    audit.record(
        "plugin.rules_checked",
        data={
            "type": type_name,
            "entities": done.records,
            "broken": done.broken,
            "held": done.held,
            "cleared": done.cleared,
        },
    )
    if done.broken or done.held:
        log.warning("plugins.rules_broken", type=type_name, broken=done.broken, held=done.held)
    return done


def check_brought(entity_ids: list[Any], *, user: Any, reason: str) -> Checked:  # noqa: ANN401 - UUIDs, a User
    """Checks records a bundle brought from another deployment (ADR 0096) against this
    one's rules: they're kept as they were made there, and reported or held here, by
    ``user``, the import's applier, for ``reason``."""
    done = Checked("")
    found = _Found(done, reason, user)
    records = Entity.objects.filter(
        pk__in=entity_ids, registry_id__isnull=True, purged_at__isnull=True
    ).select_related("owner_project")
    by_type: dict[str, list[Entity]] = defaultdict(list)
    for entity in records:
        by_type[entity.type].append(entity)
    for type_name, entities in sorted(by_type.items()):
        if type_name not in registry.types() or not checking.checks_of(type_name):
            continue
        for start in range(0, len(entities), CHUNK):
            found.check(type_name, entities[start : start + CHUNK])
    found.tell(
        lambda n: f"An import brought {n:,} records that need review",
        "They came from another deployment, and break rules that ask for review here.",
    )
    return done


def check_holders(
    entry: Entity,
    changed: frozenset[str],
    *,
    user: Any,  # noqa: ANN401 - a User, or None
    reason: str,
    entry_revision: int,
    besides: frozenset[Any] = frozenset(),
    standing_checked: bool = False,
) -> None:
    """After a change to a registry entry's values (ADR 0115), the records of it, but
    ``besides`` (those the change's own save checked and cleared). The change isn't their
    project's, and it mustn't learn of them, so it isn't refused for them:

    - the results of their checks reading what changed are cleared, as an edit of it
      clears them (ADR 0080), by ``user`` for ``reason`` (:func:`services.recheck_holders`);
    - they're checked against the rules reading what changed, or what that cleared (ADR
      0127): as a deploy finds records breaking a rule, one breaking a rule that holds is
      held, by ``user`` for ``reason``, and one breaking any other is reported. A rule it
      keeps again is cleared.

    A few queries for a page of them, a type at a time. Their standing guards, and those of
    the records they refer to, are checked again, as the values they read changed (ADR
    0320), unless ``standing_checked``: a change to many entries at once checks theirs
    for them all together."""
    if not changed:
        return
    if not standing_checked:
        from iki_server.entities import standing

        standing.changed(
            Entity.objects.filter(
                entry_id=entry.pk, registry_id__isnull=True, purged_at__isnull=True
            )
            .exclude(pk__in=besides)
            .values_list("pk", flat=True)
        )
    read = _read_by_holders(entry.type, changed)
    cleared_by = rechecked(entry.type, changed)
    if not read and not cleared_by:
        return
    from iki_server.entities import services

    records = (
        Entity.objects.filter(entry_id=entry.pk, registry_id__isnull=True, purged_at__isnull=True)
        .exclude(pk__in=besides)
        .select_related("owner_project")
        .order_by("pk")
    )
    if cleared_by:
        # Locked already, before the entry, by the change (lock_holders): kept so.
        records = records.select_for_update(of=("self",), no_key=True)
    by_type: dict[str, list[Entity]] = defaultdict(list)
    for record in records:
        if record.type in registry.types():
            by_type[record.type].append(record)
    for type_name, chunk in sorted(by_type.items()):
        values = services.current_values_of(chunk)
        cleared = (
            services.recheck_holders(chunk, values, changed, user=user, reason=reason)
            if cleared_by
            else {}
        )
        if not read and not cleared:
            continue
        edits = {e.pk: changed | cleared.get(e.pk, frozenset()) for e in chunk}
        savings = [
            checking.Saving(
                values.get(e.pk, {}).get, edits[e.pk], id=e.pk, hrid=e.hrid, project=e.owner_project
            )
            for e in chunk
        ]
        broken = checking.broken(type_name, savings)
        for record, found in zip(chunk, broken, strict=True):
            for b in found:
                if not b.held:
                    RuleBreach.objects.update_or_create(
                        entity=record,
                        rule=b.rule.key,
                        defaults={"label": b.rule.label[:100], "message": b.message},
                    )
            holding = [b for b in found if b.held]
            if holding:
                holds.hold(
                    record,
                    holding,
                    user=user,
                    reason=reason,
                    revision=record.revision,
                    entry_revision=entry_revision,
                )
        checking.kept_each(
            [(r, edits[r.pk], found) for r, found in zip(chunk, broken, strict=True)]
        )


def rechecked(type_name: str, changed: Collection[str]) -> bool:
    """Whether a recheck (ADR 0310) of a type whose records an entry of ``type_name`` could
    have reads one of ``changed``, so a change to them clears its results on the entry's
    records (:func:`check_holders`): asks no query."""
    from iki_server.runs import calculations

    return any(calculations.rechecks(t.qualified_name, set(changed)) for t in _holding(type_name))


def lock_holders(entry_ids: Collection[Any]) -> None:
    """Locks the records of these registry entries, in order. A change to an entry that
    clears their check results (:func:`rechecked`) locks them before the entry, as an
    edit of a record locks it before its entry: the two never deadlock."""
    list(
        Entity.objects.select_for_update(no_key=True)
        .filter(entry_id__in=entry_ids, registry_id__isnull=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _read_by_holders(type_name: str, changed: frozenset[str]) -> bool:
    """Whether a rule of a type whose records an entry of ``type_name`` could have reads
    one of ``changed``: so an entry no rule reads costs no query."""
    return any(
        not r.reads or set(r.reads) & changed
        for t in _holding(type_name)
        for r in checking.checks_of(t.qualified_name)
    )


def _holding(type_name: str) -> Iterator[EntityType]:
    """The types whose records an entry of ``type_name`` could have: its identity's."""
    owner = registry.identity_owner(registry.types()[type_name])
    if owner is None:
        return
    for t in registry.types().values():
        found = registry.identity_owner(t)
        if not t.abstract and found is not None and found.qualified_name == owner.qualified_name:
            yield t


@dataclass
class _Found:
    """What checking records finds, and whom to tell."""

    done: Checked
    reason: str
    user: Any
    reviewers: dict[Any, set[str]] = field(default_factory=lambda: defaultdict(set))
    held_in: dict[Any, int] = field(default_factory=lambda: defaultdict(int))

    def check(self, type_name: str, chunk: list[Entity]) -> None:
        from iki_server.entities import services

        done = self.done
        keys = {r.key for r in checking.checks_of(type_name)}
        done.records += len(chunk)
        values = services.current_values_of(chunk)
        savings = [
            checking.Saving(values.get(e.pk, {}).get, id=e.pk, hrid=e.hrid, project=e.owner_project)
            for e in chunk
        ]
        found = checking.broken(type_name, savings)
        ids = [e.pk for e in chunk]
        reported: dict[Any, set[str]] = defaultdict(set)
        for entity_id, rule in RuleBreach.objects.filter(entity_id__in=ids).values_list(
            "entity_id", "rule"
        ):
            reported[entity_id].add(rule)
        open_holds: dict[Any, set[str]] = defaultdict(set)
        for entity_id, rule in RuleHold.objects.filter(
            entity_id__in=ids, reviewed_at__isnull=True
        ).values_list("entity_id", "rule"):
            open_holds[entity_id].add(rule)
        for entity, broken in zip(chunk, found, strict=True):
            refusing = [b for b in broken if not b.held]
            holding = [b for b in broken if b.held and b.rule.key not in open_holds[entity.pk]]
            for b in refusing:
                RuleBreach.objects.update_or_create(
                    entity=entity,
                    rule=b.rule.key,
                    defaults={"label": b.rule.label[:100], "message": b.message},
                )
                done.broken[b.rule.key] = done.broken.get(b.rule.key, 0) + 1
            if holding and entity.owner_project is not None:
                holds.hold(
                    entity,
                    holding,
                    user=self.user,
                    reason=self.reason,
                    revision=entity.revision,
                    tell=False,
                )
                for b in holding:
                    done.held[b.rule.key] = done.held.get(b.rule.key, 0) + 1
                    self.reviewers[entity.owner_project].update(b.rule.hold)
                self.held_in[entity.owner_project] += 1
            kept = (reported[entity.pk] & keys) - {b.rule.key for b in refusing}
            stale = reported[entity.pk] - keys
            if kept or stale:
                RuleBreach.objects.filter(entity=entity, rule__in=kept | stale).delete()
                done.cleared += len(kept | stale)

    def tell(self, title: Any, body: str) -> None:  # noqa: ANN401 - a callable
        from iki_server.notifications import services as notifications

        for project, roles in self.reviewers.items():
            notifications.notify(
                list(holds.reviewers(project, roles)),
                holds.HELD,
                title=title(self.held_in[project]),
                body=body,
                path=f"/projects/{project.slug}/",
                project=project,
                actor=self.user,
            )


def _plural(type_name: str) -> str:
    t = registry.types()[type_name]
    return (t.label_plural or f"{t.label}s").lower()


def _tell(checked: list[Checked]) -> None:
    from iki_server.notifications import services as notifications

    broken = [c for c in checked if c.broken]
    if not broken:
        return
    total = sum(sum(c.broken.values()) for c in broken)
    names = ", ".join(_plural(c.type) for c in broken[:5])
    notifications.notify(
        notifications.org_admins(),
        BROKEN,
        title=f"{total:,} records break plugins' rules",
        body=f"A deploy checked records saved before their plugins' rules changed: {names}. "
        "Each says which rule on its page.",
        path="/admin/plugins/",
    )
