"""Creating, editing and archiving entities: revisions, history and provenance (ADR 0035).

Every change to an entity is planned here, or by another operation of
:mod:`iki_server.entities` (entries, lists, states), and checked and written by
:mod:`iki_server.entities.pipeline` (ADR 0280), so its rules hold for the web, the API,
MCP and runs alike:

- **Revisions.** Each change is a numbered :class:`Revision`: who, how
  (``via``), when, why, and which fields. The new values of every table it
  touched go to that table's history, so any revision can be read back
  exactly.
- **Edit rules.** ``computed`` fields are set only by actions. ``immutable``
  fields can't change once set. Removed fields can't be set.
- **No lost updates.** An edit names the revision it was made against. If
  someone else changed the entity since, it's refused (:class:`Stale`)
  rather than silently overwriting their change.
- **Registries** (ADR 0115). An entity of a type with an identity is a
  project's record of a registry entry, which holds its identity and what's
  derived from it or curated about it, with its ID. Creating one registers
  the identity in the project's registry: a new entry, or the one there is,
  of which the project gets a record (or keeps the one it has: one record
  per identity per project). Whether an entry existed is all it tells: who
  registered it, when, and which projects hold it, it never does.
- **Registry values.** Derived values and facts are set while they're empty,
  by whoever holds the entry. After that a fact changes only by its
  registry's registrars (:mod:`iki_server.entities.entries`), and a derived
  value not at all: it's its identity's.
- **Plugins' rules** (ADR 0127). Every save is checked against its type's rules
  (:mod:`iki_server.entities.checking`): one that breaks a rule is refused, or for a
  rule that holds, kept only with a reason and held for review
  (:mod:`iki_server.entities.holds`). The database holds ``unique`` and ``no_overlap``
  rules itself (:mod:`iki_server.entities.constraints`).
- **Archiving, not deleting** (ADR 0008). Archived entities keep their
  history, and can't change until restored.

Callers check permissions first (:mod:`iki_server.entities.access`).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.db import IntegrityError, connection, transaction
from django.db.models import Model, Q

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.core.ids import uuid7, uuid_array
from iki_server.entities import (
    access,
    breaches,
    checking,
    computing,
    constraints,
    holding,
    identity,
    pipeline,
    registry,
    requests,
    rules,
    states,
    unique,
)
from iki_server.entities.history import FieldNames
from iki_server.entities.models import Entity, NotebookEdit, ProjectLink, Revision, RevisionKind
from iki_server.entities.people import Namer
from iki_server.entities.values import (
    FOREIGN_KEYS,
    Invalid,
    Part,
    Refs,
    RowProblems,
    Shape,
    entered_units,
    from_history,
    history_value,
    problems_of,
    read_rows,
    read_value,
    set_with,
    shape,
    subtypes,
    to_json,
)
from iki_server.org.models import Project, registry_of
from iki_server.org.services import Archived, Locked, Refused
from iki_server.reviews import pins
from iki_spec.model import (
    ENTERED_UNIT,
    LIST_LABEL,
    PINNED_FIELDS,
    EntityType,
    Field,
    entered_unit_field,
    names_people,
    stored_in_list_table,
)

if TYPE_CHECKING:
    from iki_server.entities import notebook_amendments, notebooks, protocols

__all__ = [
    "Invalid",
    "Rows",
    "Saved",
    "Stale",
    "changes",
    "create",
    "current_values",
    "current_values_of",
    "entry_at",
    "identity_lock",
    "link",
    "lock_identity",
    "prepare",
    "provenance",
    "register_entry",
    "registered",
    "set_archived",
    "unlink",
    "update",
    "values_at",
]


#: Why a state field isn't set with a record's other values.
PINNED_BY_SERVER = (
    "is set by Iki when the record is created, from the review procedure its project chose "
    "(ADR 0302), and never changes."
)
STATE_SET_ALONE = (
    "is a state field: it's set on its own, by someone with one of its states' lab roles "
    "(ADR 0125). New records start in its initial state."
)


class Stale(Exception):  # noqa: N818 - reads as "the edit was stale"
    """The entity changed since the revision the edit was made against."""

    def __init__(self, current: int) -> None:
        super().__init__(f"The entity changed since: it's at revision {current} now.")
        self.current = current


class ClearReasonRequired(Invalid):
    """An edit clearing a marked Boolean needs a reason."""


@dataclass
class Saved:
    entity: Model
    #: The revision the change made to the entity, or None when nothing of its own changed
    #: (or the project's record was returned as it was).
    revision: Revision | None = None
    #: The project had a record of this identity already, and it was returned as it was.
    reused: bool = False
    #: A new registry entry was made for it (ADR 0115); otherwise it had one already.
    registered: bool = False
    #: The revision the change made to its registry entry, if it made one.
    entry_revision: Revision | None = None
    #: The rules it broke that hold it for review, with the reason it was saved anyway
    #: (ADR 0127).
    held: list[str] | None = None


def specific(entity: Entity) -> Model:
    """The entity as its type's model: a record's, or a registry entry's."""
    if entity.registry_id is not None:
        model = registry.entry_model(entity.type)
        assert model is not None  # noqa: S101 - only types with an identity have entries
        return model._default_manager.get(pk=entity.pk)
    return registry.model(entity.type)._default_manager.get(pk=entity.pk)


_specific = specific


def owner_of(entity: Entity) -> Project:
    """A record's project. Raises for a registry entry, which has none (ADR 0115)."""
    if entity.owner_project_id is None:
        raise Refused(f"{entity.hrid} is a registry entry: it belongs to no project.")
    return Project.objects.select_related("team", "registry").get(pk=entity.owner_project_id)


# --- Where values live ---------------------------------------------------------------------------


class Rows:
    """Where each of an entity's tables keeps its values: the record (its own type's
    tables), its registry entry (ADR 0115), and their extension rows."""

    def __init__(self, form: Shape, record: Model | None, entry: Model | None) -> None:
        self.form = form
        self.record = record
        self.entry = entry
        self.extensions: dict[type[Model], Model] = {}
        for part in form.parts:
            owner = self.owner(part)
            if part.extension and owner is not None:
                row = part.model._default_manager.filter(entity_id=owner.pk).first()
                if row is not None:
                    self.extensions[part.model] = row

    @classmethod
    def of(cls, entity: Model) -> Rows:
        """The rows of a record, with its entry's, or of an entry alone."""
        form = shape(entity.type)  # type: ignore[attr-defined]
        if entity.registry_id is not None:  # type: ignore[attr-defined]
            return cls(form, None, entity)
        entry_id = entity.entry_id  # type: ignore[attr-defined]
        entry = None
        if entry_id is not None and form.entry_model is not None:
            entry = form.entry_model._default_manager.get(pk=entry_id)
        return cls(form, entity, entry)

    def owner(self, part: Part) -> Model | None:
        return self.entry if part.entry else self.record

    def holder(self, part: Part) -> Model | None:
        if part.extension:
            return self.extensions.get(part.model)
        return self.owner(part)

    def value(self, part: Part, f: Field) -> Any:  # noqa: ANN401 - a model value
        holder = self.holder(part)
        if holder is None:
            return [] if stored_in_list_table(f) else None
        return read_value(holder, f, part)

    def get(self, name: str) -> Any:  # noqa: ANN401 - a model value
        part = self.form.part_of(name)
        return self.value(part, part.fields[name])

    def ensure(self, part: Part) -> Model:
        """The row to write the part's values to, an extension's made if there's none."""
        if not part.extension:
            owner = self.owner(part)
            assert owner is not None  # noqa: S101 - callers write only parts they have
            return owner
        row = self.extensions.get(part.model)
        if row is None:
            owner = self.owner(part)
            assert owner is not None  # noqa: S101
            row = part.model(entity_id=owner.pk)
            self.extensions[part.model] = row
        return row


# --- Creating -----------------------------------------------------------------------------------


def create(
    user: User,
    type_name: str,
    project: Project,
    values: Mapping[str, Any],
    *,
    reason: str = "",
    by_run: bool = False,
    hold_reason: str = "",
    amount: Any = None,  # noqa: ANN401 - JSON: a quantity
    amount_reason: str | None = None,
    fills: frozenset[str] = frozenset(),
    keeping: frozenset[Any] = frozenset(),
    _notebook_origin: notebooks.Origin | None = None,
    _notebook_amendment: notebook_amendments.Start | None = None,
    _protocol_run: protocols.RunStart | None = None,
) -> Saved:
    """A new entity of ``type_name`` in ``project``. For a type with an identity, the
    project's record of its registry entry: a new one, or the one the project has, as it is.

    ``by_run``: an action run is writing its results (ADR 0044), for ``user``. It may set
    computed fields, and its revision is marked ``via="run"``. ``hold_reason``: why to save
    it though it breaks rules that hold records for review (ADR 0127). Without one, such a
    save is refused with :class:`checking.Held`. ``amount``: how much there is of it, for a
    type with one (ADR 0139). A receipt's ``amount_reason`` explains its ledger movement.
    ``fills``: fields of ``values`` that only fill an
    existing entry's empty ones: where it has a value, it keeps it and this isn't refused,
    as a fact that differs otherwise is (ADR 0140). ``keeping``: entities ``values`` may
    name though they couldn't be named anew, as a record they come from named them: a lab
    list's archived options (ADR 0270), as a move to an entry of another type carries them
    (ADR 0165).
    """
    from iki_server.amounts import services as amounts
    from iki_server.files.models import File

    if amount is not None and amounts.spec(type_name) is None:
        raise amounts.Wrong({"amount": [f"{type_name} has no amount."]})
    given_amount = amounts.Given.of(amount) if amount is not None else None
    refs = access.refs_for(user, project)
    if _protocol_run is not None and _protocol_run.files:
        refs.files |= File.objects.filter(pk__in=_protocol_run.files)
    with refs.keeping(keeping):
        form, given, checked = prepare(
            user,
            type_name,
            project,
            values,
            refs,
            by_run=by_run,
            hold_reason=hold_reason,
            defer_result_check=True,
            _protocol_run=_protocol_run,
            _notebook_amendment=_notebook_amendment,
        )
    if _notebook_origin is not None:
        given[_notebook_origin.field] = [
            {"record_id": _notebook_origin.record, "record_revision": _notebook_origin.revision}
        ]
    from iki_server.runs import calculations

    # Its calculations run once it's in its project, and its entry's registered.
    with transaction.atomic(), _unique_values(), calculations.holding():
        if errors := requests.check_result(project, type_name, given, lock=True):
            raise Invalid(errors)
        saved = _create(
            user, form, project, values, given, reason, by_run, fills, checked, hold_reason
        )
        if given_amount is not None and not saved.reused:
            record = Entity.objects.get(pk=saved.entity.pk)
            amounts.record(
                user,
                record,
                given_amount,
                reason=reason if amount_reason is None else amount_reason,
            )
        return saved


def _create(
    user: User,
    form: Shape,
    project: Project,
    values: Mapping[str, Any],
    given: Mapping[str, Any],
    reason: str,
    by_run: bool,
    fills: frozenset[str],
    checked: pipeline.Checked,
    hold_reason: str,
) -> Saved:
    """``checked``: what :func:`prepare` found of it, which its new record is held by."""
    if not form.has_entries:
        return _new_record(user, form, project, given, reason, by_run, checked, hold_reason)
    entry = _find_entry(form, project, given)
    if entry is not None:
        # What's given for the entry fills what it hasn't got, and a fact that differs is
        # refused, whether or not the project has a record of it already: a second
        # registration never drops what it says about the identity unnoticed. Its identity
        # is the entry's, however it's spelled (ADR 0138): what it gives along a sequence
        # spelled otherwise is placed along the entry's.
        own = identity.identity_of(form.entity_type)
        stored = Rows(form, None, _specific(entry))
        kept = {n for n in fills if stored.get(n) is not None and stored.get(n) != []}
        given = {n: v for n, v in given.items() if n not in kept}
        named = {
            n: given[n]
            for n in values
            if n in form.entry_fields() and n not in own and n not in kept
        }
        entry_revision = fill_entry(
            user, form, entry, named, project=project, reason=reason, by_run=by_run
        )
        existing = Entity.objects.filter(owner_project=project, entry=entry).first()
        if existing is not None:
            return Saved(_specific(existing), reused=True, entry_revision=entry_revision)
        stored = Rows(form, None, _specific(entry))
        spelled = identity.spelled(form.entity_type, given, {n: stored.get(n) for n in own})
        given = identity.placed(form.entity_type, given, spelled, stored.get)
        saved = _new_record(
            user,
            form,
            project,
            given,
            reason,
            by_run,
            checked,
            hold_reason,
            entry=entry,
            submitted=spelled or None,
        )
        saved.entry_revision = entry_revision
        return saved
    entry, entry_revision = _new_entry(user, form, project, given, reason, by_run)
    saved = _new_record(
        user,
        form,
        project,
        given,
        reason,
        by_run,
        checked,
        hold_reason,
        entry=entry,
        registered=entry_revision,
    )
    saved.registered = True
    saved.entry_revision = entry_revision
    return saved


def _new_record(
    user: User,
    form: Shape,
    project: Project,
    given: Mapping[str, Any],
    reason: str,
    by_run: bool,
    checked: pipeline.Checked,
    hold_reason: str,
    *,
    entry: Entity | None = None,
    registered: Revision | None = None,
    submitted: dict[str, Any] | None = None,
) -> Saved:
    """The project's record: its own fields' values, and for an identity, its entry, held
    by the rules ``checked`` found it breaks that hold. ``submitted``: its identity's values
    as given, where they're spelled other than the entry's (ADR 0138)."""
    instance = form.model(owner_project=project, created_by=user)
    if entry is not None:
        instance.entry_id = entry.pk
        instance.hrid = entry.hrid
    for part in form.parts:
        if not part.entry and not part.extension:
            for name, f in part.fields.items():
                if name in given and not stored_in_list_table(f):
                    pipeline.set_value(instance, f, given[name])
    # Its `unique` rules, a unique field's among them, are checked with its others.
    own = {n: v for n, v in given.items() if not form.part_of(n).entry}
    plan = pipeline.Plan(
        user=user,
        form=form,
        kind=RevisionKind.CREATED,
        entity=instance,
        rows=Rows(form, instance, None),
        values=own,
        reason=reason,
        via="run" if by_run else None,
        project=project,
        hold_reason=hold_reason,
        registered=registered,
        submitted=submitted,
        entry_revision=registered.number if registered is not None else None,
    )
    revision = pipeline.commit(plan, checked).revision
    saved = Saved(_specific(instance), revision)
    if checked.holding:
        saved.held = [b.rule.key for b in checked.holding]
    return saved


def _find_entry(form: Shape, project: Project, given: Mapping[str, Any]) -> Entity | None:
    """The entry in the project's registry with this identity, if there's one, holding the
    identity's lock until the transaction ends: two people registering the same identity at
    once make one entry, the second waiting, then finding it."""
    digest = identity_digest(form, given)
    lock_identity(form.entity_type, registry_of(project), digest)
    entry = Entity.objects.filter(registry_id=registry_of(project), identity_hash=digest).first()
    if entry is None:
        return None
    if entry.superseded_by_id is not None:
        raise Refused(superseded(entry))
    if entry.type != form.entity_type.qualified_name:
        raise Invalid(
            {
                "type": [
                    f"This is registered already, as a {entry.type} ({entry.hrid}): register it "
                    "as one."
                ]
            }
        )
    return entry


def registered(user: User, project: Project, type_name: str, values: Mapping[str, Any]) -> Entity:
    """The entry of ``type_name``, or of one of its subtypes, whose identity is ``values``,
    in the project's registry: as registering it would find it (ADR 0324). A run's output
    refers to it as ``{"$entry": …}``. Raises :class:`Invalid` saying why there's none, or
    :class:`Refused` if it was superseded."""
    if type_name not in registry.types():
        raise Invalid({"type": [f"There's no entity type {type_name}."]})
    form = shape(type_name)
    if not form.has_entries:
        raise Invalid({"type": [f"{type_name} has no identity, so it has no registry entries."]})
    fields = form.fields()
    refs = access.refs_for(user, project)
    given: dict[str, Any] = {}
    errors: dict[str, list[str]] = {}
    for name, value in values.items():
        f = fields.get(name)
        if f is None:
            errors[name] = [f"{type_name} has no field `{name}`."]
            continue
        try:
            given[name] = _row_ids(f, form.field_value(f, value, refs))
        except ValueError as error:
            errors.update(problems_of(name, error))
    if errors:
        raise Invalid(errors)
    digest = identity_digest(form, given)
    entry = Entity.objects.filter(registry_id=registry_of(project), identity_hash=digest).first()
    said = ", ".join(f"{name.replace('_', ' ')} {_said(v)}" for name, v in values.items())
    if entry is None:
        raise Invalid(
            {
                "type": [
                    f"It refers to the {type_name} with {said}, which isn't registered: "
                    "register it first."
                ]
            }
        )
    if entry.superseded_by_id is not None:
        raise Refused(superseded(entry))
    if entry.type not in subtypes(type_name):
        raise Invalid(
            {
                "type": [
                    f"The {type_name} with {said} is registered as a {entry.type} "
                    f"({entry.hrid}), which isn't one."
                ]
            }
        )
    return entry


def _said(value: Any) -> str:  # noqa: ANN401 - an identity's value as a run gave it
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def lock_identity(entity_type: EntityType, registry_id: Any, digest: str) -> None:  # noqa: ANN401 - a UUID
    """Holds one identity's lock in a registry until the transaction ends, as registering
    it does (and a bulk import's registering its type's): whoever registers it next, or
    supersedes its entry, waits, then finds what this transaction left."""
    identity_lock(entity_type, registry_id, shared=True)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"iki_entry:{registry_id}:{digest}"],
        )


def superseded(entry: Entity) -> str:
    """Why a superseded entry can't be registered again, naming what replaced it."""
    from iki_server.entities.entries import supersession

    found = supersession(entry)
    replacement = found.replacement.hrid if found is not None else "another entry"
    why = f" ({found.reason})" if found is not None and found.reason else ""
    return (
        f"{entry.hrid} was superseded by {replacement}{why}: register that instead, or ask "
        "the registry's registrars."
    )


def identity_digest(form: Shape, given: Mapping[str, Any]) -> str:
    """The identity hash of an entity with these values, as the database stores them."""
    instance = _entry_instance(form, given)
    digest = identity.hash_for(instance, form.entity_type, _lists(form, given))
    assert digest is not None  # noqa: S101 - only types with an identity have entries
    return digest


def _lists(form: Shape, given: Mapping[str, Any]) -> dict[str, Any]:
    """The entry's lists' values, which its identity may read (ADR 0138)."""
    return {
        name: given.get(name) or []
        for part in form.parts
        if part.entry and not part.extension
        for name, f in part.fields.items()
        if stored_in_list_table(f)
    }


def _entry_instance(form: Shape, given: Mapping[str, Any]) -> Model:
    model = form.entry_model
    assert model is not None  # noqa: S101
    instance = model(type=form.entity_type.qualified_name)
    for part in form.parts:
        if part.entry and not part.extension:
            for name, f in part.fields.items():
                if name in given and not stored_in_list_table(f):
                    pipeline.set_value(instance, f, given[name])
    return instance


def _new_entry(
    user: User,
    form: Shape,
    project: Project,
    given: Mapping[str, Any],
    reason: str,
    by_run: bool,
    *,
    pk: Any = None,  # noqa: ANN401 - a UUID
    hrid: str = "",
) -> tuple[Entity, Revision]:
    """A new registry entry in the project's registry, with its values from ``given``. An
    import keeps the ID and HRID it had where it's from, when they're free here."""
    fields = form.entry_fields()
    mine = {n: v for n, v in given.items() if n in fields}
    clashes = unique.taken(registry_of(project), form, mine, holder=project)
    if clashes:
        raise Invalid(clashes)
    return register_entry(
        user, form, registry_of(project), given, reason, by_run, project=project, pk=pk, hrid=hrid
    )


def register_entry(
    user: User,
    form: Shape,
    registry_id: Any,  # noqa: ANN401 - a UUID
    given: Mapping[str, Any],
    reason: str,
    by_run: bool = False,
    *,
    project: Project | None = None,
    pk: Any = None,  # noqa: ANN401 - a UUID
    hrid: str = "",
    moved_from: Any = None,  # noqa: ANN401 - a UUID
) -> tuple[Entity, Revision]:
    """A new registry entry in the registry, with its values from ``given``, whose unique
    facts the caller has checked are free. ``project``: the one it's registered through,
    or None for a registrar's; ``moved_from``: the entry a registrar registered it in
    place of (ADR 0165)."""
    instance = _entry_instance(form, given)
    if pk is not None:
        # Its root table's ID: each table below takes it from there.
        instance.id = pk  # type: ignore[attr-defined]
    if hrid:
        instance.hrid = hrid  # type: ignore[attr-defined]
    instance.registry_id = registry_id  # type: ignore[attr-defined]
    instance.created_by = user  # type: ignore[attr-defined]
    instance.identity_hash = identity.hash_for(  # type: ignore[attr-defined]
        instance, form.entity_type, _lists(form, given)
    )
    fields = form.entry_fields()
    plan = pipeline.Plan(
        user=user,
        form=form,
        kind=RevisionKind.CREATED,
        entity=instance,
        rows=Rows(form, None, instance),
        values={n: v for n, v in given.items() if n in fields},
        reason=reason,
        via="run" if by_run else None,
        through=project,
        moved_from=moved_from,
    )
    # Its records' rules are checked as they're made, by its values (ADR 0115).
    revision = pipeline.commit(plan, None).revision
    assert revision is not None  # noqa: S101 - a new entry's first
    return Entity.objects.get(pk=instance.pk), revision


def fill_entry(
    user: User,
    form: Shape,
    entry: Entity,
    values: Mapping[str, Any],
    *,
    project: Project,
    reason: str = "",
    by_run: bool = False,
    explicit: bool = False,
    besides: frozenset[Any] = frozenset(),
) -> Revision | None:
    """Sets those of an entry's values that are empty from ``values`` (as the database
    stores them), as a holder of it may. One it has already is kept: a fact with another
    value is refused, without saying what it has, as only its registrars change it; a
    derived value is its identity's, so another is ignored, unless ``explicit`` (a person
    changing it, not registering it again), when it's refused too.

    Its commit reaches the entry's other records (ADR 0281), but ``besides``, which the
    save itself checks."""
    if not values:
        return None
    locked = pipeline.lock_entry(entry.pk, values)
    rows = Rows(form, None, _specific(locked))
    current = {name: rows.get(name) for name in values}
    new, refused = entry_changes(form, current, values, explicit=explicit)
    errors = {
        name: [refusal(locked, why, form.part_of(name).fields[name])]
        for name, why in refused.items()
    }
    if not errors and new:
        # The entry's `within: registry` rules read its other fields as they are.
        whole = {
            **{
                n: rows.get(n)
                for n, f in form.entry_fields().items()
                if not stored_in_list_table(f)
            },
            **new,
        }
        errors = unique.taken(
            registry_of(project), form, whole, entry=locked.pk, changed=new, holder=project
        )
    if errors:
        raise Invalid(errors)
    if not new:
        return None
    plan = pipeline.Plan(
        user=user,
        form=form,
        kind=RevisionKind.EDITED,
        entity=locked,
        rows=rows,
        values=new,
        reason=reason,
        via="run" if by_run else None,
        through=project,
        # Who gave it is told only to their own project (ADR 0115): its other holders'
        # changes are by no one.
        holders=pipeline.Holders(None, entry_filled(locked, form, new), besides),
    )
    # Its records' rules are checked by what it fills: the saving one's by its save, the
    # others' as its commit reaches them.
    revision = pipeline.commit(plan, None).revision
    assert revision is not None  # noqa: S101 - it fills something
    return revision


def recheck_holders(
    records: Sequence[Entity],
    values: Mapping[Any, dict[str, Any]],
    changed: frozenset[str],
    *,
    user: User | None,
    reason: str,
) -> dict[Any, frozenset[str]]:
    """Records of one type, holding a registry entry whose values ``changed`` (ADR 0115),
    locked: the results of their rechecks reading what changed are cleared, as an edit of it
    clears them (ADR 0310), each record's in a revision by ``user`` for ``reason``, in a
    few queries for them all, and each is flagged as needing its check again. They're run
    as the entry's change says (:func:`calculations.entry_changed`): where whoever made it
    may run them; elsewhere the note says it needs re-verification. A record that can't
    change now (its state locks it, it's archived, or its plugin is detached) keeps its
    result, flagged. Each project was told of the entry's change
    (:func:`entries.announce`), so the revisions tell no webhook and fire no trigger of
    their own. ``values``, each record's current values, are updated with what it clears.
    Returns what each record cleared."""
    from iki_server.runs import calculations
    from iki_server.runs.models import Recalculation

    if not records:
        return {}
    type_name = records[0].type
    found = calculations.rechecks(type_name, set(changed))
    if not found:
        return {}
    form = shape(type_name)
    fields = form.fields()
    clearing: dict[str, Any] = {}
    for calc in found:
        for name in calc.writes:
            if name in fields and not form.part_of(name).entry:
                empty: list[Any] | None = [] if stored_in_list_table(fields[name]) else None
                clearing[name] = pipeline.RECHECK_NOTE if name == calc.keeps.recheck else empty
    detached = frozen(form) is not None
    groups: dict[frozenset[str], list[Entity]] = defaultdict(list)
    kept: dict[str, list[Any]] = defaultdict(list)
    for record in records:
        now = values[record.pk]
        names = frozenset(n for n, v in clearing.items() if now.get(n) != v)
        why = (
            "Its plugin is detached, so it keeps its result until someone checks it again."
            if detached
            else "Its state locks it, so it keeps its result until someone checks it again."
            if record.locked
            else "It's archived, so it keeps its result until it's restored and checked again."
            if record.archived_at is not None
            else ""
        )
        if why:
            kept[why].append(record.pk)
        elif names:
            groups[names].append(record)
    # Re-enabling a calculation holds its setting while it queues waiting records.
    projects = {r.owner_project_id for r in records if r.owner_project_id is not None}
    list(calculations.lock_disabled(projects, [c.name for c in found]))
    Recalculation.objects.bulk_create(
        [Recalculation(entity_id=r.pk, action=c.name) for r in records for c in found],
        ignore_conflicts=True,
    )
    for why, ids in kept.items():
        # No run is working out what it read now: whichever was, read what it was.
        Recalculation.objects.filter(entity_id__in=ids, action__in=[c.name for c in found]).update(
            run=None, why=why, blocked_by_setting=False
        )
    cleared: dict[Any, frozenset[str]] = {}
    for names, group in groups.items():
        new = {n: clearing[n] for n in names}
        # Who changed the entry isn't told to its other holders (ADR 0115): with no
        # user, by no one, through the system.
        pipeline.commit_alike(
            group, new, user=user, reason=reason, changed={r.pk: sorted(names) for r in group}
        )
        for record in group:
            values[record.pk].update(new)
            cleared[record.pk] = names
    return cleared


def entry_filled(entry: Entity, form: Shape, new: Mapping[str, Any]) -> str:
    """Why a record is held, or its check results cleared, by its entry's change, as its
    other holders are told it."""
    fields = form.fields()
    names = ", ".join(fields[n].label or n for n in sorted(new) if n in fields)
    return f"Its registry entry {entry.hrid} was given {names}."


def entry_changes(
    form: Shape,
    current: Mapping[str, Any],
    values: Mapping[str, Any],
    *,
    explicit: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """What ``values`` change of an entry whose values are ``current``, both as the database
    stores them (see :func:`fill_entry`): the values it sets, where the entry's are empty,
    and those it can't, by why: ``settled`` (a fact the entry has another value for) or
    ``identity`` (a value its identity gives it)."""
    new: dict[str, Any] = {}
    refused: dict[str, str] = {}
    for name, value in values.items():
        f = form.part_of(name).fields[name]
        has = current.get(name)
        empty = has is None or has == []
        if value == has or (empty and (value is None or value == [])):
            continue
        if empty:
            new[name] = value
        elif value is None or value == []:
            if explicit:
                refused[name] = "settled"
        elif f.registry == "fact":
            refused[name] = "settled"
        elif explicit or f.registry is None:
            refused[name] = "identity"
    return new, refused


def refusal(entry: Entity, why: str, f: Field | None = None) -> str:
    """Why a holder can't set an entry's value, as :func:`entry_changes` says."""
    if why == "settled":
        return settled(entry, f)
    return f"is {entry.hrid}'s registry entry's, as its identity gives it: it can't change."


def settled(entry: Entity, f: Field | None = None) -> str:
    """Why a holder can't change a fact the entry has."""
    if f is not None and f.immutable:
        return fixed(entry)
    return (
        f"is a registry fact {entry.hrid} has already: only its registry's registrars change "
        "it once it's set."
    )


def fixed(entry: Entity) -> str:
    """Why no one changes a fixed fact (ADR 0143): what's registered against it means it."""
    return (
        f"is fixed in {entry.hrid}'s registry entry, as what's registered against it reads "
        "it: no one changes it. If it's wrong, a registrar supersedes the entry with the "
        "right one."
    )


@contextmanager
def _unique_values() -> Iterator[None]:
    """Two people writing the same unique value at once: the second is told, as if it had
    been there all along (ADR 0082)."""
    try:
        yield
    except IntegrityError as error:
        found, is_rule = constraints.clash(error)
        if unique.is_label_clash(error):
            raise Invalid(
                {LIST_LABEL: ["Another option of the list has just been given this label."]}
            ) from None
        if not is_rule:
            raise
        # A plugin's `unique` or `no_overlap` rule (ADR 0127), a unique field's among them
        # (ADR 0082), as two saves at once broke it.
        label = found.rule.label if found is not None else "a rule"
        names = found.rule.fields or found.rule.reads if found is not None else ()
        message = f"Another record has just been saved that this one would break “{label}” with."
        raise Invalid({n: [message] for n in names or ("",)}) from None


def _row_ids(
    f: Field,
    rows: Any,  # noqa: ANN401 - stored field value
    current: Sequence[dict[str, Any]] | None = None,
) -> Any:  # noqa: ANN401 - stored values
    """Give each new row of a list whose rows have an ID (``row_id``) one, and keep the
    IDs of the rows kept: an edit names a kept row by its ID, never one the record's rows
    don't have, nor one twice."""
    if rows is None or f.items is None or f.items.row_id is None:
        return rows
    name = f.items.row_id
    existing = {row[name]: row for row in current or ()}
    used: set[str] = set()
    for index, row in enumerate(rows):
        row_id = row[name]
        if row_id is None:
            continue
        if row_id in used:
            raise RowProblems({f"{index}/{name}": ["names the same row twice."]})
        if current is not None and row_id not in existing:
            raise RowProblems({f"{index}/{name}": ["isn't one of this record's rows."]})
        used.add(row_id)

    others = [c for c in f.items.fields if c != name]

    def content(row: dict[str, Any]) -> tuple[Any, ...]:
        return tuple(
            json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v
            for v in (row.get(c) for c in others)
        )

    # Older clients can keep an unchanged list as it is. For a changed list, incomplete
    # requests can preserve a unique content match, but cannot identify identical rows.
    if not used and current is not None and list(map(content, rows)) == list(map(content, current)):
        return list(current)
    matches: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    if not used:
        for row_id, row in existing.items():
            matches[content(row)].append(row_id)
    for index, row in enumerate(rows):
        if row[name] is not None:
            continue
        candidates = matches[content(row)]
        if len(candidates) > 1:
            raise RowProblems({f"{index}/{name}": ["is required to identify this duplicate."]})
        row[name] = candidates.pop() if candidates else str(uuid7())
    return rows


def prepare(
    user: User,
    type_name: str,
    project: Project,
    values: Mapping[str, Any],
    refs: Refs,
    *,
    by_run: bool = False,
    hold_reason: str = "",
    check_rules: bool = True,
    defer_result_check: bool = False,
    _protocol_run: protocols.RunStart | None = None,
    _notebook_amendment: notebook_amendments.Start | None = None,
) -> tuple[Shape, dict[str, Any], pipeline.Checked]:
    """A new entity's values as the database stores them, defaults filled in, checked
    against its type's fields and rules (:func:`pipeline.evaluate`), with the plugins'
    rules it breaks that hold it for review (ADR 0127), saved anyway for ``hold_reason``.
    Raises :class:`Invalid` with what's wrong, or :class:`checking.Held` when it breaks
    rules that hold and there's no reason.

    Bulk imports (ADR 0056) check each record with this, as :func:`create` does, but
    without the plugins' rules (``check_rules=False``): they work a chunk's computed values
    out (ADR 0297) and check its rules at once.
    """
    from iki_server.entities import (
        notebook_capture,
        notebook_files,
        notebook_references,
        notebook_templates,
        notebook_working,
        notebooks,
        protocols,
    )

    if type_name not in registry.types() or type_name == "iki/core.Entity":
        raise Invalid({"type": [f"There's no entity type {type_name}."]})
    form = shape(type_name)
    entity_type = form.entity_type
    if entity_type.abstract:
        raise Invalid({"type": [f"{type_name} is abstract: create one of its subtypes."]})
    if entity_type.is_lab_list:
        raise Invalid({"type": [not_a_record(entity_type)]})
    why = frozen(form)
    if why:
        raise Invalid({"type": [why]})
    template = registry.is_a(type_name, notebook_templates.TYPE)
    if template:
        notebook_templates.require_manager(user, project)
    fields = form.current_fields
    kept = _kept(form)
    errors: dict[str, list[str]] = {}
    given: dict[str, Any] = {}
    if _notebook_amendment is not None:
        given[notebooks.AMENDMENT] = [_notebook_amendment.values()]
    if _protocol_run is not None:
        # A subtype's computed values and rules read the run as it will be recorded.
        given[protocols.SOURCE] = [
            {
                "record_id": _protocol_run.version,
                "record_revision": _protocol_run.revision,
                "selection": "current_effective",
            }
        ]
        given[protocols.STEPS] = _protocol_run.steps
    ledger_field = registry.effective(type_name).draws.received
    for name, value in values.items():
        f = fields.get(name)
        if f is None:
            errors[name] = [f"{type_name} has no field `{name}`."]
        elif name in kept:
            errors[name] = [kept[name]]
        elif name == ledger_field:
            errors[name] = ["is recorded by the amounts ledger when material is drawn into it."]
        elif f.made_by == ENTERED_UNIT:
            errors[name] = [set_with(f)]
        elif f.cel is not None:
            errors[name] = [computing.REFUSED]
        elif name in PINNED_FIELDS and pins.review_of(type_name) is not None:
            errors[name] = [PINNED_BY_SERVER]
        elif f.made_by == "holds":
            errors[name] = [holding.SET_AS_A_HOLD]
        elif name == notebooks.AMENDMENT and notebooks.is_entry(type_name):
            errors[name] = ["is set when starting an amendment of a signed release."]
        elif name in (notebooks.ORIGIN, notebooks.TEMPLATE_ORIGIN) and notebooks.is_entry(
            type_name
        ):
            errors[name] = ["is recorded when starting from an existing revision."]
        elif protocols.run_field(type_name, name):
            errors[name] = [protocols.SET_BY_RUN]
        elif f.computed and not by_run:
            errors[name] = ["is computed: only actions set it."]
        elif f.type == "state":
            errors[name] = [STATE_SET_ALONE]
        elif requests.is_service_field(type_name, name):
            errors[name] = [
                "is the service's: the project the request is sent to sets it, once it's submitted."
            ]
        else:
            try:
                is_body = name == notebooks.BODY and protocols.has_notebook_body(type_name)
                if is_body:
                    notebook_references.resolve_body(user, project.pk, value)
                converted = form.field_value(f, value, refs)
                if is_body:
                    converted = converted or []
                    notebooks.validate_body(converted)
                    if template:
                        notebook_templates.validate_body(converted)
                    if _protocol_run is None:
                        protocols.protect_body(converted, [])
                    given[name] = _row_ids(f, converted, [])
                    notebook_references.prepare(user, type_name, given[name])
                    if project is not None:
                        notebook_working.prepare(user, project, type_name, given[name])
                        notebook_files.prepare(user, project, type_name, given[name])
                    notebook_capture.validate_document(type_name, to_json(f, given[name]))
                else:
                    given[name] = _row_ids(f, converted)
            except ValueError as error:
                errors.update(problems_of(name, error))
                continue
            # The unit it was entered in, kept beside it (ADR 0316).
            given.update(entered_units(fields, {name: value}))
    for name, f in fields.items():
        if name in kept:
            continue
        if f.type == "state" and not f.removed:
            given[name] = f.initial  # Where new records start (ADR 0125).
        elif name not in values and f.has_default and not f.computed:
            try:
                given[name] = form.field_value(f, f.default, refs)
            except ValueError as error:
                errors.update(problems_of(name, error))
                continue
            given.update(entered_units(fields, {name: f.default}))
        if f.required and given.get(name) is None and not _wrong(errors, name):
            errors[name] = ["is required."]
    if errors:
        raise Invalid(errors)

    def checks(values: dict[str, Any]) -> Mapping[str, list[str]]:
        """What its stock and its request need (ADR 0132), of its values once computed;
        then the procedure its project chose, stamped on them for the record's life (ADR
        0302): after the request checks, so a result for a request not sent here says so
        first, and before its rules, which read it."""
        from iki_server.amounts import stock

        errors = stock.check_item(type_name, project, values)
        if not errors:
            errors = requests.check_work_item(project, type_name, values)
        if not errors and not defer_result_check:
            errors = requests.check_result(project, type_name, values)
        if not errors:
            inherited = _notebook_amendment.pin if _notebook_amendment is not None else None
            values.update(pins.stamp(project, type_name, values, inherited=inherited))
        return errors

    if not check_rules:
        # A bulk import works a chunk's computed values out, and checks their rules, at
        # once (``imports.breaking``).
        errors = dict(checks(given)) or rules.check(user, entity_type, project, given.get)
        if errors:
            raise Invalid(errors)
        return form, given, pipeline.Checked(changed=None)
    plan = pipeline.Plan(
        user=user,
        form=form,
        kind=RevisionKind.CREATED,
        values=given,
        project=project,
        hold_reason=hold_reason,
    )
    if _protocol_run is not None:
        plan.evaluation = _protocol_run.evaluation
    return form, given, pipeline.evaluate(plan, checks=checks)


def not_a_record(entity_type: EntityType) -> str:
    """Why nobody creates a record of a lab list (ADR 0270)."""
    return (
        f"{entity_type.label_plural} are a lab list: its options are its registry's, which its "
        "curators add to, and projects pick from."
    )


def _wrong(errors: Mapping[str, list[str]], name: str) -> bool:
    """Whether ``errors`` say what's wrong with a field, or with one of its rows' (ADR 0137)."""
    return name in errors or any(k.startswith(f"{name}/") for k in errors)


def identity_lock(entity_type: EntityType, registry_id: Any, *, shared: bool) -> None:  # noqa: ANN401 - a UUID
    """Serializes registering a type's identities in a registry with a bulk import
    registering them (ADR 0056): each create shares the lock, and an import holds it alone
    while it writes. Locks the type its identity belongs to, as subtypes share entries."""
    owner = registry.identity_owner(entity_type)
    if owner is None:
        return
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {function}(hashtextextended(%s, 0))",
            [f"iki_identity:{registry_id}:{owner.qualified_name}"],
        )


# --- Editing ------------------------------------------------------------------------------------


def update(
    user: User,
    entity: Entity,
    values: Mapping[str, Any],
    *,
    expected_revision: int,
    reason: str = "",
    by_run: bool = False,
    group: str = "",
    hold_reason: str = "",
    acting_in: Project | None = None,
    taking: bool = False,
    allow_correction: bool = False,
    _recording_draw: bool = False,
    _repointing: frozenset[str] = frozenset(),
    _entry_moved: frozenset[str] = frozenset(),
    _notebook_checkpoint: str = "",
    _checkpoint_reason: str = "",
    _notebook_draft: NotebookEdit | None = None,
    _protocol_steps: list[dict[str, Any]] | None = None,
    appends: tuple[str, ...] = (),
) -> Saved:
    """Changes some of an entity's fields. Fields not named keep their values. Its registry
    entry's are set only while they're empty (see :func:`fill_entry`).

    ``by_run`` and ``hold_reason``: as for :func:`create`. ``group``: a bulk change it's
    part of, which the audit records of its assignments name (ADR 0122). The plugins'
    rules checked are those reading a field it changes (ADR 0127). A request sent to a
    service (ADR 0132) is changed by two sides, each only in its own fields: ``user``
    writes as the sides they're an Editor of, or as ``acting_in``'s alone (a run in that
    project). ``taking``: someone takes the record in an assignment field (ADR 0122), as
    its lab role lets them. A direct edit can opt into a declared reasoned return
    with ``allow_correction``. Other operations keep every state lock.

    ``_repointing``: the references a move to a superseded entry's or option's replacement
    rewrites (ADR 0115, ADR 0270). They change though they're computed or fixed, as what they
    named was a mistake. The rest of the save is as for any other: its rules and holds,
    rechecks, request sides and notifications.

    ``_entry_moved``: its entry's values that changed as the record moved to another entry
    (ADR 0115). The checks reading them have their results cleared and run again, as an
    edit of them would.
    """
    from iki_server.entities import (
        corrections,
        notebook_capture,
        notebook_files,
        notebook_references,
        notebook_templates,
        notebook_working,
        notebooks,
        protocols,
    )
    from iki_server.runs import calculations

    # Its entry's change is worked out once its own revision is saved, with what it cleared.
    with transaction.atomic(), _unique_values(), calculations.holding():
        if entity.entry_id is not None:
            # What it gives its entry may clear its other records' check results: they're
            # locked with it, in order, before the entry (see breaches.lock_holders).
            given = set(values) & set(shape(entity.type).entry_fields())
            if given and breaches.rechecked(entity.type, given):
                breaches.lock_holders([entity.entry_id])
        locked = Entity.objects.select_for_update(no_key=True).get(pk=entity.pk)
        if locked.registry_id is not None:
            raise Refused(
                f"{locked.hrid} is a registry entry: change a project's record of it, or ask "
                "its registrars to change its facts."
            )
        if locked.revision != expected_revision:
            raise Stale(locked.revision)
        if locked.purged_at is not None:
            raise Refused(purged(locked))
        if locked.archived_at is not None:
            raise Archived("The entity is archived: restore it before changing it.")
        returns: dict[str, str] = {}
        if (
            allow_correction
            and not by_run
            and locked.locked_by
            and locked.released_review_revision is None
        ):
            returns = states.on_edit(states.state_fields_of(locked), states.values_of(locked))
        if not returns or set(locked.locked_by) != returns.keys():
            why = states.locked_why(locked)
            if why:
                raise Locked(why)
        form = shape(locked.type)
        why = frozen(form)
        if why:
            raise Refused(why)
        kept = _kept(form)
        fields = form.fields()
        owner = registry.identity_owner(registry.types()[locked.type])
        identifying = set(owner.identity) if owner is not None else set()
        checked_entry_revision = None
        if locked.entry_id is not None and any(
            rule.hold for rule in checking.checks_of(locked.type)
        ):
            # A held observation names the entry revision read when the rule was checked.
            checked_entry_revision = (
                Entity.objects.select_for_update(no_key=True)
                .values_list("revision", flat=True)
                .get(pk=locked.entry_id)
            )
        instance = _specific(locked)
        rows = Rows.of(instance)
        project = owner_of(locked)
        template = registry.is_a(locked.type, notebook_templates.TYPE)
        if template:
            notebook_templates.require_manager(user, project)
        refs = access.refs_for(user, project)
        asked = requests.spec_of(locked.type) is not None
        request = requests.of(locked) if asked else None
        allowed = (
            None
            if not asked
            else frozenset(requests.side_of(locked.type, n) for n in values)
            if taking
            else requests.sides(user, locked, request, acting_in=acting_in)
        )
        errors: dict[str, list[str]] = (
            requests.refused_fields(locked, [n for n in values if n in fields], allowed, request)
            if allowed is not None
            else {}
        )
        # The service's fields name its people, in its project (ADR 0132, 0122).
        service_refs = (
            Refs(Entity.objects.none(), project=request.service.name, namer=Namer(request.service))
            if request is not None
            else refs
        )
        new: dict[str, Any] = {} if _protocol_steps is None else {protocols.STEPS: _protocol_steps}
        for_entry: dict[str, Any] = {}
        ledger_field = registry.effective(locked.type).draws.received
        for name, value in values.items():
            f = fields.get(name)
            if f is None:
                errors[name] = [f"{locked.type} has no field `{name}`."]
                continue
            if name in errors:
                continue
            if name in kept:
                errors[name] = [kept[name]]
                continue
            if name == ledger_field and not _recording_draw:
                errors[name] = ["is recorded by the amounts ledger when material is drawn into it."]
                continue
            if f.made_by == ENTERED_UNIT:
                errors[name] = [set_with(f)]
                continue
            if f.cel is not None:
                errors[name] = [computing.REFUSED]
                continue
            if f.made_by == "holds":
                errors[name] = [holding.SET_AS_A_HOLD]
                continue
            if name == notebooks.AMENDMENT and notebooks.is_entry(locked.type):
                errors[name] = ["is set when starting an amendment of a signed release."]
                continue
            if name in (notebooks.ORIGIN, notebooks.TEMPLATE_ORIGIN) and notebooks.is_entry(
                locked.type
            ):
                errors[name] = ["is recorded when starting from an existing revision."]
                continue
            if protocols.run_field(locked.type, name):
                errors[name] = [protocols.SET_BY_RUN]
                continue
            if f.computed and not by_run and name != ledger_field and name not in _repointing:
                errors[name] = ["is computed: only actions set it."]
                continue
            if f.type == "state":
                errors[name] = [STATE_SET_ALONE]
                continue
            part = form.part_of(name)
            current = rows.value(part, f)
            if name in identifying:
                try:
                    converted = form.field_value(f, value, refs)
                except ValueError as error:
                    errors.update(problems_of(name, error))
                    continue
                if converted == current:
                    continue
                errors[name] = (
                    [
                        "is part of what makes it this one, so it can't be added later: "
                        "register another with it instead."
                    ]
                    if current is None
                    else ["can't change once it's set."]
                )
                continue
            using = service_refs if requests.is_service_field(locked.type, name) else refs
            is_body = name == notebooks.BODY and protocols.has_notebook_body(locked.type)
            if is_body:
                notebook_references.resolve_body(user, locked.owner_project_id, value)
            try:
                # Whoever it names already may stay named, though they couldn't be named
                # anew (ADR 0122): an edit of something else keeps them.
                # ...and an archived option it names may stay named (ADR 0270).
                with (
                    using.namer.keeping(_named_in(f, current)),
                    using.keeping(_referred_in(f, current)),
                ):
                    converted = form.field_value(
                        f, value, using, current_rows=(current or ()) if f.is_rows else ()
                    )
                    existing = current
                    if is_body:
                        converted = converted or []
                        notebooks.validate_body(converted)
                        if template:
                            notebook_templates.validate_body(converted)
                        if _notebook_draft is not None:
                            existing = from_history(f, _notebook_draft.body)
                        elif notebooks.is_entry(locked.type) and locked.pk in notebooks.pending_ids(
                            [locked]
                        ):
                            raise Refused(notebooks.CHECKPOINT_NEEDED)
                        protected = protocols.protected_steps(
                            locked,
                            rows.get(protocols.SOURCE) if notebooks.is_entry(locked.type) else None,
                        )
                        existing = protocols.restore_ids(existing or [], protected)
                    converted = _row_ids(f, converted, existing)
                    if is_body:
                        protocols.protect_body(converted, protected)
                        signing_checkpoint = (
                            _notebook_checkpoint in notebook_references.SIGNING_CHECKPOINTS
                        )
                        notebook_references.prepare(
                            user,
                            locked.type,
                            converted,
                            existing or [],
                            pin=signing_checkpoint,
                            entry=locked,
                        )
                        if project is not None:
                            notebook_working.prepare(
                                user,
                                project,
                                locked.type,
                                converted,
                                existing or [],
                                checkpoint=signing_checkpoint,
                            )
                            notebook_files.prepare(
                                user, project, locked.type, converted, pin=signing_checkpoint
                            )
                            if signing_checkpoint:
                                notebooks.validate_body(converted)
                        before = to_json(f, existing or [])
                        after = to_json(f, converted)
                        notebook_capture.validate_document(locked.type, after, before)
                        notebook_capture.protect_submitted(locked, before, after)
            except ValueError as error:
                errors.update(problems_of(name, error))
                continue
            # A list stored as item rows reads back as [] when cleared, including
            # when the client sends null. Compare what will actually be stored.
            if converted is None and not f.required and stored_in_list_table(f):
                converted = []
            if name in appends and (
                f.type != "list" or not corrections.preserves_items(current, converted)
            ):
                errors[name] = [
                    "This action may only add items. Keep saved items unchanged and in order."
                ]
                continue
            # The unit it's entered in is the record's too (ADR 0316): 2500 nM is what the
            # record says once it's re-entered so, though it's the 2.5 μM it was.
            for made, unit in entered_units(fields, {name: value}).items():
                if unit == rows.value(form.part_of(made), fields[made]):
                    continue
                if f.immutable and current is not None and name not in _repointing:
                    errors[name] = ["can't change once it's set."]
                elif form.part_of(made).entry:
                    for_entry[made] = unit
                else:
                    new[made] = unit
            if name in errors:
                continue
            equal = (
                notebooks.same_document(to_json(f, current or []), to_json(f, converted))
                if is_body
                else converted == current
            )
            if equal:
                continue
            if part.entry:
                for_entry[name] = converted
            elif f.immutable and current is not None and name not in _repointing:
                errors[name] = ["can't change once it's set."]
            elif f.required and converted is None:
                errors[name] = ["is required."]
            else:
                new[name] = converted
        if errors:
            raise Invalid(errors)
        if not reason.strip() and any(
            fields[name].reason_on_clear and rows.get(name) is True for name in new
        ):
            raise ClearReasonRequired({"reason": ["Give a reason for clearing this flag."]})
        if (
            not new
            and _notebook_draft is None
            and _notebook_checkpoint in notebook_references.SIGNING_CHECKPOINTS
            and locked.pk in notebook_references.current_checkpoints([locked])
        ):
            return Saved(instance, None)
        if not (new or for_entry or _entry_moved):
            # Nothing changes: nothing is returned for a correction either.
            returns = {}
        # What it gives its entry changes the entry's facts, which its checks may read too.
        filling, _ = entry_changes(
            form, {n: rows.get(n) for n in for_entry}, for_entry, explicit=not by_run
        )
        plan = pipeline.Plan(
            user=user,
            form=form,
            kind=RevisionKind.EDITED,
            entity=locked,
            rows=rows,
            values=new,
            reason=reason,
            via="run" if by_run else None,
            project=project,
            also={**for_entry, **returns},
            edited=frozenset(filling) | _entry_moved,
            hold_reason=hold_reason,
            group=group,
            entry_revision=checked_entry_revision,
            sides=allowed or frozenset(),
            notebook_checkpoint=_notebook_checkpoint,
            checkpoint_reason=_checkpoint_reason,
            notebook_pin_only=_notebook_draft is None
            and _notebook_checkpoint in notebook_references.SIGNING_CHECKPOINTS,
        )
        checked = pipeline.evaluate(plan)
        if returns:
            states.return_for_edit(user, locked, returns, reason)
            # Its write saves the typed row, including its state and entity revision: the
            # row it writes has the returns recorded above.
            locked.refresh_from_db()
            plan.rows = Rows.of(_specific(locked))
        entry_revision = None
        if for_entry:
            assert rows.entry is not None  # noqa: S101 - entry fields are an entry's
            entry_revision = fill_entry(
                user,
                form,
                Entity.objects.get(pk=rows.entry.pk),
                for_entry,
                project=project,
                reason=reason,
                by_run=by_run,
                explicit=not by_run,
                besides=frozenset({locked.pk}),
            )
            if entry_revision is not None:
                # A held observation names the entry revision it read (ADR 0127).
                plan.entry_revision = entry_revision.number
        done = pipeline.commit(plan, checked)
        if done.revision is not None and request is not None:
            # What it sends now goes to the service with it.
            requests.send(user, locked, current_values(_specific(locked)))
        saved = Saved(_specific(locked), done.revision, entry_revision=entry_revision)
        if checked.holding:
            saved.held = [b.rule.key for b in checked.holding]
    return saved


def reworked(entity: Entity, values: Mapping[str, Any], reason: str) -> Revision:
    """Writes computed values worked out again (ADR 0297), as a deploy or a bundle's
    import does: a ``migrated`` revision by no one, via the system, for ``reason``, as a
    plugin migration's values are (:class:`iki_server.plugins.operations.MigrateValues`).
    Only an unlocked record's: the database refuses a locked one's. Like a migration's,
    it tells no webhook and fires no trigger: the deploy's audit event counts them."""
    locked = Entity.objects.select_for_update(no_key=True).get(pk=entity.pk)
    form = shape(locked.type)
    plan = pipeline.Plan(
        user=None,
        form=form,
        kind=RevisionKind.MIGRATED,
        entity=locked,
        rows=Rows.of(_specific(locked)),
        values=dict(values),
        reason=reason,
        via="system",
    )
    changed = sorted(values)
    with pipeline.quietly():
        # The deploy checks its records' rules once their values are worked out again,
        # as it does a migration's (:func:`breaches.recheck`).
        revision = pipeline.commit(plan, None).revision
    assert revision is not None  # noqa: S101 - a migrated revision
    log.record(
        "entity.migrated",
        target=locked,
        project=locked.owner_project,
        data={"revision": revision.number, "changed_fields": changed, "reason": reason},
    )
    return revision


def _referred_in(f: Field, current: Any) -> set[Any]:  # noqa: ANN401 - a model value
    """What a reference, a list of them or a list of rows' references names now: an
    option archived since may stay named (ADR 0270)."""
    if current is None or current == []:
        return set()
    if f.is_rows:
        assert f.items is not None  # noqa: S101 - lists have items
        cells = [n for n, cell in f.items.fields.items() if cell.type == "ref"]
        return {row[n] for row in current for n in cells if row.get(n) is not None}
    if f.type == "ref":
        return {current}
    if f.type == "list" and f.items is not None and f.items.type == "ref":
        return set(current)
    return set()


def _named_in(f: Field, current: Any) -> set[Any]:  # noqa: ANN401 - a model value
    """Whom a field naming people names now, or a list of rows' people (ADR 0137): they
    may stay named."""
    if f.is_rows and current:
        assert f.items is not None  # noqa: S101 - lists have items
        people = [n for n, cell in f.items.fields.items() if cell.type == "person"]
        return {row[n] for row in current for n in people if row.get(n) is not None}
    if not names_people(f) or current is None:
        return set()
    return set(current) if isinstance(current, list) else {current}


def set_archived(
    user: User,
    entity: Entity,
    archived: bool,
    *,
    reason: str = "",
    expected_revision: int | None = None,
) -> Saved:
    """Archives or restores an entity. Archived entities keep their history and can't change.
    A registry entry isn't archived: its registrars supersede it (ADR 0115)."""
    from iki_server.entities import notebook_templates

    with transaction.atomic():
        locked = Entity.objects.select_for_update(no_key=True).get(pk=entity.pk)
        if locked.registry_id is not None:
            raise Refused(f"{locked.hrid} is a registry entry: archive a project's record of it.")
        if expected_revision is not None and locked.revision != expected_revision:
            raise Stale(locked.revision)
        if locked.purged_at is not None:
            raise Refused(purged(locked))
        if registry.is_a(locked.type, notebook_templates.TYPE):
            notebook_templates.require_manager(user, owner_of(locked))
        if (locked.archived_at is not None) == archived:
            return Saved(_specific(locked))
        why = states.locked_why(locked, doing="be archived or restored")
        if why:
            raise Locked(why)
        why = frozen(shape(locked.type))
        if why:
            raise Refused(why)
        if not archived:
            _reclaim_unique(locked)
        locked.archived_at = dt.datetime.now(dt.UTC) if archived else None
        locked.save(update_fields=["archived_at"])
        kind = RevisionKind.ARCHIVED if archived else RevisionKind.RESTORED
        # It changes none of its values, which its rules read.
        plan = pipeline.Plan(
            user=user, form=shape(locked.type), kind=kind, entity=locked, reason=reason
        )
        revision = pipeline.commit(plan, None).revision
    return Saved(_specific(locked), revision)


def _reclaim_unique(record: Entity) -> None:
    """A record being restored holds its unique values again (ADR 0082), those it gave the
    record its move to an entry of another type made (ADR 0165) included. Refused if one is
    another record's now."""
    if record.owner_project_id is None:
        return
    found = constraints.reclaim(record)
    if found is None:
        return
    c, hrid = found
    if c.rule.from_field:
        name = c.rule.unique[0]
        what, it = f"Its {c.fields[name].label or name} is", "it"
    else:
        what, it = f"Its values of “{c.rule.label}” are", "them"
    raise Refused(
        f"{what} {hrid}'s now, as a move gave {it} there: "
        f"{record.hrid} can't have {it} again, so it stays archived."
    )


def check_link(user: User, entity: Entity, project: Project) -> None:
    """Check whether this user may add the entity to this project."""
    if entity.purged_at is not None:
        raise Refused(purged(entity))
    if entity.registry_id is not None:
        raise Refused(
            f"{entity.hrid} is a registry entry: share a project's record of it, or register "
            "it in the project."
        )
    why = frozen(shape(entity.type))
    if why:
        raise Refused(why)
    if not access.shareable_into(user, project).filter(pk=entity.pk).exists():
        raise Refused(unshareable(user, entity, project))


def link(user: User, entity: Entity, project: Project) -> bool:
    """Adds the entity to another project, so its members can read it. True if it's new there.

    It changes who can read the entity, so it's audited. Raises :class:`Refused` if the
    entity's own project doesn't allow sharing it (ADR 0067), or is in another registry
    (ADR 0115); if the user reads it only through a request, or it's a request's result
    its service hasn't released (ADR 0132). Released, a result reaches the project that
    asked by its release alone."""
    with transaction.atomic():
        check_link(user, entity, project)
        _, created = ProjectLink.objects.get_or_create(
            entity=entity, project=project, defaults={"linked_by": user}
        )
        if created:
            log.record("entity.linked", actor=user, target=entity, project=project)
    return created


def purged(entity: Entity) -> str:
    return f"{entity.hrid} was purged: only its ID, HRID and type are left (ADR 0092)."


def frozen(form: Shape) -> str | None:
    """Why entities of ``form``'s type can't change, if they can't: their plugin is
    detached (ADR 0091). Taking one out of a project still can."""
    detached = registry.detached()
    plugin = next((p.plugin for p in form.parts if not p.extension and p.plugin in detached), None)
    if plugin is None:
        return None
    return (
        f"{form.entity_type.qualified_name} is from the {plugin} plugin, which is detached: "
        "its entities can be read but not changed."
    )


def _kept(form: Shape) -> dict[str, str]:
    """The fields an extension from a detached plugin adds, which keep their values, with why."""
    detached = registry.detached()
    return {
        name: f"is from the {part.plugin} plugin, which is detached: it can't change."
        for part in form.parts
        if part.extension and part.plugin in detached
        for name in part.fields
    }


def not_shared(entity: Entity, owner: Project) -> str:
    return (
        f"{entity.hrid} can't be shared outside {owner.name}: its project doesn't allow "
        "sharing its entities with other projects."
    )


def unshareable(user: User, entity: Entity, project: Project) -> str:
    """Why ``project`` may not use an entity the user reads (:func:`access.why_held`)."""
    owner = owner_of(entity)
    match access.why_held(user, entity, project):
        case "work_item":
            return f"{entity.hrid} stays in {owner.name}: it's an internal work item."
        case "unreleased":
            return not_released(entity, project)
        case "registry":
            return other_registry(entity, owner, project)
        case "request":
            return came_with_a_request(entity, project)
        case _:
            return not_shared(entity, owner)


def not_released(entity: Entity, project: Project) -> str:
    return (
        f"{entity.hrid} can't be shared with {project.name}: it's a request's result its "
        "service hasn't released, and it's the service's alone until then. Releasing it "
        "shares it with the project that asked (ADR 0132)."
    )


def came_with_a_request(entity: Entity, project: Project) -> str:
    return (
        f"{entity.hrid} can't be shared with {project.name}: you read it through a request "
        "between projects, which shares it with that project alone (ADR 0132)."
    )


def other_registry(entity: Entity, owner: Project, project: Project) -> str:
    return (
        f"{entity.hrid} can't be shared with {project.name}: it's in another registry from "
        f"{owner.name}, and registries share nothing (ADR 0115)."
    )


def unlink(user: User, entity: Entity, project: Project) -> bool:
    """Takes the entity out of a project. True if it was there. What a request linked there
    stays while the request needs it (ADR 0132)."""
    from iki_server.entities import folders

    if project.pk == entity.owner_project_id:
        raise Refused("An entity always belongs to its owner project.")
    with transaction.atomic():
        project = folders.lock_project(project)
        found = ProjectLink.objects.filter(entity=entity, project=project).first()
        if found is None:
            return False
        why = requests.why_kept(found)
        if why:
            raise Refused(why)
        folders.remove_for_unlink(user, found)
        removed, _ = found.delete()
        if removed:
            log.record("entity.unlinked", actor=user, target=entity, project=project)
    return bool(removed)


# --- Reading ------------------------------------------------------------------------------------


def current_values(entity: Model) -> dict[str, Any]:
    """Every current field's value, as the database has it (see ``values.to_json``): a
    record's own and its entry's; an entry's own alone."""
    rows = Rows.of(entity)
    form = rows.form
    return {
        name: rows.value(form.part_of(name), f)
        for name, f in form.fields().items()
        if entity.registry_id is None or form.part_of(name).entry  # type: ignore[attr-defined]
    }


def titles_of(entities: Sequence[Entity]) -> dict[Any, str]:
    """Each record's display title by ID, reading only the fields its type names."""
    from iki_spec import titles

    templates = {e.type: registry.effective(e.type).display_title for e in entities}
    only = {}
    for name, template in templates.items():
        fields = shape(name).current_fields
        named = titles.fields_in(template) & fields.keys()
        only[name] = named | {
            unit for field in named if (unit := entered_unit_field(fields[field])) is not None
        }
    values = current_values_of(entities, only=only)
    out = {}
    for e in entities:
        fields = shape(e.type).current_fields
        shown = {n: to_json(fields[n], v) for n, v in values[e.pk].items()}
        out[e.pk] = titles.render(templates[e.type], shown, e.hrid, fields)
    return out


def named(entity: Entity) -> str:
    """How a message names a record: its ID and, where it has one, its title."""
    title = titles_of([entity]).get(entity.pk) or entity.hrid
    return entity.hrid if title == entity.hrid else f"{entity.hrid} · {title}"


def current_values_of(
    entities: Sequence[Entity], *, only: Mapping[str, set[str]] | None = None
) -> dict[Any, dict[str, Any]]:
    """Read current values in batches by type. With ``only``, read the named fields per type."""
    by_type: dict[str, list[Entity]] = defaultdict(list)
    for entity in entities:
        by_type[entity.type].append(entity)
    out: dict[Any, dict[str, Any]] = {}
    for type_name, of_type in by_type.items():
        form = shape(type_name)
        wanted = form.fields()
        if only is not None:
            wanted = {name: f for name, f in wanted.items() if name in only[type_name]}
        records = [e.pk for e in of_type if e.registry_id is None]
        entries = {e.pk for e in of_type if e.registry_id is not None}
        entries |= {e.entry_id for e in of_type if e.entry_id is not None}
        holders: dict[str, dict[Any, Model]] = {}
        lists: dict[str, dict[Any, list[Any]]] = {}
        for part in form.parts:
            ids = entries if part.entry else records
            if not ids:
                continue
            fields = [
                name
                for name, field in part.fields.items()
                if name in wanted and not field.removed and not stored_in_list_table(field)
            ]
            if fields:
                # Read only the part's columns. Joining each concrete record to all
                # its ancestors can scan a large parent table to find a page of keys.
                lookup = "entity__in" if part.extension else "pk__in"
                rows = part.model._default_manager.filter(**{lookup: ids})
                if part.extension:
                    fields.append("entity")
                holders[part.name] = {
                    row.entity_id if part.extension else row.pk: row  # type: ignore[attr-defined]
                    for row in rows.only(*fields)
                }
            for name, f in part.fields.items():
                if name in wanted and stored_in_list_table(f) and not f.removed:
                    items: dict[Any, list[Any]] = defaultdict(list)
                    if f.is_rows:
                        items.update(read_rows(part, f, ids))
                    else:
                        rows = part.list_model(name)._default_manager.filter(entity_id__in=ids)
                        rows = rows.order_by("entity_id", "position")
                        for entity_id, item in rows.values_list("entity_id", "item_id"):
                            items[entity_id].append(item)
                    lists[name] = items
        for entity in of_type:
            values: dict[str, Any] = {}
            is_entry = entity.registry_id is not None
            for name, f in wanted.items():
                part = form.part_of(name)
                if is_entry and not part.entry:
                    continue
                key = (entity.pk if is_entry else entity.entry_id) if part.entry else entity.pk
                if name in lists:
                    values[name] = lists[name].get(key, [])
                    continue
                holder = holders.get(part.name, {}).get(key)
                if holder is None:
                    values[name] = None
                elif f.type in FOREIGN_KEYS:
                    values[name] = getattr(holder, f"{name}_id")
                else:
                    values[name] = getattr(holder, name)
            out[entity.pk] = values
    return out


def entry_at(
    entity: Entity,
    number: int,
    entry_revision: int | None = None,
) -> tuple[Any, int] | None:
    """For a record of a registry entry, at its revision ``number``: the entry it named
    then (one it moved from, ADR 0115), and the entry's revision: ``entry_revision``, as a
    run pins it, or else the entry's latest while that revision of the record was its
    latest (now, for its latest), as the entry changes without the record changing."""
    return entries_at([(entity, number, entry_revision)])[0]


def entries_at(
    wanted: Sequence[tuple[Entity, int, int | None]],
) -> list[tuple[Any, int] | None]:
    """:func:`entry_at` for each (entity, revision, entry revision) of ``wanted``, reading
    their records' moves and any unpinned entry revisions in batches."""
    records = {entity.pk for entity, _, _ in wanted if entity.registry_id is None}
    moves: dict[Any, list[tuple[int, Any]]] = defaultdict(list)
    if records:
        for owner, number, moved_from in (
            Revision.objects.filter(entity_id__in=records, kind=RevisionKind.MOVED)
            .order_by("entity_id", "number")
            .values_list("entity_id", "number", "moved_from_id")
        ):
            moves[owner].append((number, moved_from))
    out: list[tuple[Any, int] | None] = []
    missing: list[tuple[int, uuid.UUID, int, uuid.UUID]] = []
    for entity, number, entry_revision in wanted:
        if entity.registry_id is not None:
            out.append((entity.pk, number))
            continue
        moved = next((source for at, source in moves[entity.pk] if at > number), None)
        entry_id = moved or entity.entry_id
        if entry_id is not None and entry_revision is None:
            missing.append((len(out), entity.pk, number, entry_id))
        out.append((entry_id, entry_revision) if entry_id and entry_revision is not None else None)
    if missing:
        positions, records_at, numbers, entries = zip(*missing, strict=True)
        # The entry's latest revision before the record changed again, or the
        # latest now if this is still the record's current revision.
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT p.position, p.entry_id, coalesce((
                    SELECT e.number FROM iki_revision e
                    WHERE e.entity_id = p.entry_id
                      AND (following.id IS NULL OR e.created_at < following.created_at)
                    ORDER BY e.number DESC LIMIT 1
                ), 0)
                FROM unnest(%s::integer[], %s::uuid[], %s::integer[], %s::uuid[])
                    AS p(position, record_id, revision, entry_id)
                LEFT JOIN iki_revision following ON following.entity_id = p.record_id
                    AND following.number = p.revision + 1
                """,
                [list(positions), uuid_array(records_at), list(numbers), uuid_array(entries)],
            )
            for index, entry_id, revision in cursor.fetchall():
                out[index] = (entry_id, revision)
    return out


def entry_revision(entity: Entity) -> int | None:
    """A record's entry's latest revision, as a run pins it with the record's; None for an
    entity with no entry."""
    if entity.entry_id is None:
        return None
    found: int | None = (
        Entity.objects.filter(pk=entity.entry_id).values_list("revision", flat=True).first()
    )
    return found


def values_at(
    entity: Entity, number: int, entry_revision: int | None = None, *, removed: bool = False
) -> dict[str, Any]:
    """Every field's value as it was at revision ``number``, from the history tables: a
    record's own as of its revision, and its entry's as :func:`entry_at` says. With
    ``removed``, fields since removed too, as history kept them: null in revisions after."""
    values, _ = values_and_entry_at(entity, number, entry_revision, removed=removed)
    return values


def values_and_entry_at(
    entity: Entity, number: int, entry_revision: int | None = None, *, removed: bool = False
) -> tuple[dict[str, Any], tuple[uuid.UUID, int] | None]:
    """Read both the record values and the historical entry they were composed from."""
    return values_and_entries_at([(entity, number, entry_revision)], removed=removed)[0]


def values_and_entries_at(
    wanted: Sequence[tuple[Entity, int, int | None]], *, removed: bool = False
) -> list[tuple[dict[str, Any], tuple[uuid.UUID, int] | None]]:
    """:func:`values_and_entry_at` for each (entity, revision, entry revision) of
    ``wanted``, in order. Each table's history is read once for all of them, so a lease
    reads a pack's documents in as many queries however many there are (ADR 0055)."""
    having = [i for i, (entity, _, _) in enumerate(wanted) if shape(entity.type).has_entries]
    entries: list[tuple[Any, int] | None] = [None] * len(wanted)
    for i, entry in zip(having, entries_at([wanted[i] for i in having]), strict=True):
        entries[i] = entry
    reads: dict[type[Model], set[tuple[Any, int]]] = defaultdict(set)
    plans: list[list[tuple[Part, Any, int]]] = []
    for (entity, number, _), entry in zip(wanted, entries, strict=True):
        is_entry = entity.registry_id is not None
        plan = []
        for part in shape(entity.type).parts:
            if is_entry and not part.entry:
                continue
            if part.entry and not is_entry:
                if entry is None:
                    continue
                key, at = entry
            else:
                key, at = entity.pk, number
            reads[part.history].add((key, at))
            plan.append((part, key, at))
        plans.append(plan)
    rows = {history: _history_rows(history, pairs) for history, pairs in reads.items()}
    out = []
    for plan, entry in zip(plans, entries, strict=True):
        values: dict[str, Any] = {}
        for part, key, at in plan:
            row = rows[part.history].get((key, at))
            for name, f in part.fields.items():
                if removed or not f.removed:
                    values[name] = history_value(row, f) if row is not None else None
        out.append((values, entry))
    return out


def _history_rows(history: type[Model], wanted: set[tuple[Any, int]]) -> dict[Any, Model]:
    """Of a history table, the row each (entity, revision) of ``wanted`` reads: its latest
    at or before that revision, by the table's key. One lookup each, however long its
    history."""
    keys, revisions = zip(*sorted(wanted, key=lambda w: (str(w[0]), w[1])), strict=True)
    quote = connection.ops.quote_name
    columns = {f.name: quote(str(f.column)) for f in history._meta.concrete_fields}
    table, entity, revision = (
        quote(history._meta.db_table),
        columns["entity_id"],
        columns["revision"],
    )
    # What's interpolated is the table's and its columns' quoted names; every value is a
    # parameter.
    found = history._default_manager.raw(
        "SELECT kept.*, wanted.at AS iki_wanted_at"  # noqa: S608 - see above
        " FROM unnest(%s::uuid[], %s::integer[]) AS wanted(entity_id, at)"
        f" CROSS JOIN LATERAL (SELECT * FROM {table} AS h WHERE h.{entity} = wanted.entity_id"
        f" AND h.{revision} <= wanted.at ORDER BY h.{revision} DESC LIMIT 1) AS kept",
        [uuid_array(keys), list(revisions)],
    )
    return {(row.entity_id, row.iki_wanted_at): row for row in found}  # type: ignore[attr-defined]


def revision_values(
    entity: Entity, number: int, fields: Mapping[str, Field], entry_revision: int | None = None
) -> dict[str, Any]:
    """Revision ``number``'s values of ``fields``, as reading it back gives them: every field
    the type has now, and each field since removed that held a value then (ADR 0035). A
    pin's ``entry_revision`` reads its registry fields as that entry revision held them."""
    found = {}
    for name, value in values_at(entity, number, entry_revision, removed=True).items():
        field = fields.get(name)
        if field is None or (value is None and field.removed):
            continue
        # Older snapshots can hold null for an empty related table. A current record
        # reads that same table as an empty list, so history reads it that way too.
        if value is None and stored_in_list_table(field):
            value = []
        found[name] = value
    return found


type Changes = dict[str, tuple[Any, Any]]


def changes(entity: Entity, revision: Revision) -> Changes:
    """What a revision changed: field → (before, after), fields since removed included."""
    return next(changes_over(entity, [revision]))[1]


def changes_over(
    entity: Entity, revisions: Iterable[Revision]
) -> Iterator[tuple[Revision, Changes]]:
    """Read adjacent snapshots once, mapping each revision's fields to their current names."""
    names = None
    at = 0
    snapshot: dict[str, Any] = {}
    for revision in revisions:
        if not revision.changed_fields:
            yield revision, {}
            continue
        if names is None:
            names = FieldNames.for_type(entity.type, entry=entity.registry_id is not None)
        if revision.number == 1:
            before = {}
        elif at == revision.number - 1:
            before = snapshot
        else:
            before = values_at(entity, revision.number - 1, removed=True)
        at = revision.number
        snapshot = values_at(entity, at, removed=True)
        changed = {
            name: (before.get(name), snapshot[name])
            for name in names.changed(revision)
            if name in snapshot
        }
        yield revision, changed


#: The kinds of revision that set values.
SETTING = (
    RevisionKind.CREATED,
    RevisionKind.EDITED,
    RevisionKind.MIGRATED,
    RevisionKind.CURATED,
    RevisionKind.STATE_CHANGED,
    RevisionKind.HELD,
    RevisionKind.HOLD_LIFTED,
    RevisionKind.SENT,
)


def provenance(entity: Entity) -> dict[str, Revision]:
    """For each field with a value, the revision that set it: who or what, how, when. A
    record's entry's values come from the entry's revisions: see :func:`discloses` for
    what a reader is told of them."""
    out: dict[str, Revision] = {}
    sources: list[Iterable[Revision]] = [
        entity.revisions.filter(kind__in=SETTING).select_related("user").order_by("-number")
    ]
    if entity.entry_id is not None:
        sources.append(
            Revision.objects.filter(entity_id=entity.entry_id, kind__in=SETTING)
            .select_related("user")
            .order_by("-number")
        )
    for i, revisions in enumerate(sources):
        names = FieldNames.for_type(entity.type, entry=i == 1 or entity.registry_id is not None)
        for revision in revisions:
            for name in names.changed(revision):
                out.setdefault(name, revision)
    return out


def discloses(revision: Revision, projects: Iterable[Any]) -> bool:
    """Whether a reader of ``projects`` is told who made a revision and when. A registry
    entry's revisions are told in full only to the project they were made through, and a
    registrar's to every holder (ADR 0115): others learn only that a value was set."""
    if revision.kind in (RevisionKind.CURATED, RevisionKind.SUPERSEDED, RevisionKind.MIGRATED):
        return True
    entity = Entity.objects.filter(pk=revision.entity_id).values_list("registry_id", flat=True)
    if entity.first() is None:
        return True
    return revision.project_id in set(projects)


def disclosing(projects: Iterable[Any]) -> Q:
    """Which of a registry entry's revisions a reader of ``projects`` is told who made, as
    :func:`discloses` says of one: for filtering by who made them."""
    return Q(kind__in=(RevisionKind.CURATED, RevisionKind.SUPERSEDED, RevisionKind.MIGRATED)) | Q(
        project_id__in=list(projects)
    )


# --- Writing ------------------------------------------------------------------------------------


def state_change(
    entity: Entity,
    revision: Revision,
    names: FieldNames | None = None,
    *,
    pinned: Mapping[Any, pins.Pin | None] | None = None,
) -> dict[str, Any]:
    """A state change's field and states, with labels from the record's pinned procedure."""
    field = (names or FieldNames.for_type(entity.type)).current(
        revision.state_field, revision.history_seen
    )
    found = shape(entity.type).fields().get(field) if entity.type in registry.types() else None
    if found is not None and found.procedure:
        pin = pins.pin_of(entity) if pinned is None else pinned.get(entity.pk)
        if pin is not None:
            found = pins.flow_field(entity.type, pin)

    def state(name: str) -> dict[str, Any] | None:
        if not name:
            return None
        known = found.states.get(name) if found is not None else None
        return {"name": name, "label": known.label if known else name}

    return {
        "field": {
            "name": field,
            "label": found.label if found is not None else field,
        },
        "from": state(revision.state_from),
        "to": state(revision.state_to),
    }
