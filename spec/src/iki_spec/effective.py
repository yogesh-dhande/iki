"""A type as its records have it: its effective declaration (ADR 0282).

A type declares only what it adds to its parent's. What its records have is its own
declaration and every ancestor's, merged block by block, each block by one rule, its
*policy*, which :data:`POLICIES` gives for every key an ``EntityType`` manifest has:

=============  ===================================================================
``own``        not inherited: each type's own (its name, HRID prefix, whether it's
               abstract).
``nearest``    the type's own, else its nearest ancestor's: a subtype's replaces it.
``once``       declared by one type of a lineage at most, and its subtypes have it.
``accumulate`` every ancestor's and its own, from the top down, none of its own
               named as an ancestor's is.
``narrow``     its ancestors', and a subtype may only narrow it: its records take
               less than its parent's, never more, so each is one of its parent's.
``merge``      its nearest ancestor's, with the parts a subtype may add merged in.
=============  ===================================================================

:func:`resolve` gives every type's :class:`Effective` declaration. ``iki plugin build``
and ``iki deploy build`` write each plugin's into its ``manifest.json``, beside the
declarations it was read from, and the server, codegen and preflight read only it: so
what a reviewer reads in the manifest is what Iki does (ADR 0032).

Extensions (another plugin's fields on a type) aren't part of it: they're the extending
plugin's, added where it's installed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from iki_spec import naming
from iki_spec.model import (
    Amount,
    AnyExport,
    Draws,
    EntityType,
    Field,
    HoldsSpec,
    ReferredBy,
    Refinement,
    RequestSpec,
    ReviewSpec,
    Rule,
    Service,
    StockCatalogue,
    Storage,
    TypeNotification,
    Viewer,
    _amount,
    _draws,
    _export,
    _field,
    _holds,
    _notification,
    _referred_by,
    _rule,
    _service,
    _stock_catalogue,
    _storage,
    _to_json,
    _viewer,
    row_identity,
    with_entered_units,
)

__all__ = [
    "GROUPED",
    "POLICIES",
    "POLICY_TEXT",
    "RESIDUE_ALPHABETS",
    "SEQUENCE",
    "Effective",
    "Policy",
    "ancestors",
    "carried",
    "effective_from_dict",
    "effective_to_dict",
    "is_a",
    "lineage",
    "narrowed",
    "resolve",
    "resolve_one",
    "review_of",
]


class Policy(StrEnum):
    """How a block of a type's declaration is inherited (ADR 0282)."""

    OWN = "own"
    NEAREST = "nearest"
    ONCE = "once"
    ACCUMULATE = "accumulate"
    NARROW = "narrow"
    MERGE = "merge"


#: Each policy, in the words the manifest's schema and the docs give it.
POLICY_TEXT: Mapping[Policy, str] = {
    Policy.OWN: "Not inherited: each type's own.",
    Policy.NEAREST: "Inherited: a subtype has its nearest ancestor's, unless it declares its "
    "own, which replaces it.",
    Policy.ONCE: "Inherited, and declared once in a lineage: a subtype has its ancestor's, "
    "and can't declare another.",
    Policy.ACCUMULATE: "Inherited and added to: a subtype has every ancestor's and its own, "
    "none named as an ancestor's is.",
    Policy.NARROW: "Inherited, and a subtype may only narrow it: its records take what its "
    "parent's do or less, never more, so each of them is one of its parent's too.",
    Policy.MERGE: "Inherited, and a subtype may add to it: it has its nearest ancestor's, with "
    "what each type below adds.",
}

#: The abstract type of everything with a sequence of residues (ADR 0285).
SEQUENCE = "iki/core.Sequence"
#: A residues field's format, and the alphabet a run's input names it by (ADR 0284).
RESIDUE_ALPHABETS: Mapping[str, str] = {
    "dna_sequence": "dna",
    "rna_sequence": "rna",
    "protein_sequence": "protein",
    "helm": "helm",
}
#: The roles a cell of a type's rows plays (ADR 0325), as ``<list>.<cell>``: the atoms each
#: copy of a complex's part loses as it's joined, and a part standing for a distribution
#: of chain lengths, such as a PEG's grade. Each a string cell.
CELL_ROLES = ("atom_loss", "polydisperse")

#: The policy of each key of an ``EntityType`` manifest: the contract of ``extends``. A
#: block whose parts are each inherited on their own (``draws``, ``service``) has a policy
#: for each part, by ``block.part``. The entity-type schema gives each one's in its
#: description, and a test holds them equal.
POLICIES: Mapping[str, Policy] = {
    "name": Policy.OWN,
    "label": Policy.OWN,
    "label_plural": Policy.OWN,
    "description": Policy.OWN,
    "schema_version": Policy.OWN,
    "extends": Policy.OWN,
    "abstract": Policy.OWN,
    "hrid": Policy.OWN,
    # A lab's metadata describes the type it's on, not its subtypes (ADR 0293).
    "annotations": Policy.OWN,
    # Once a sample type, its subtypes' records are samples too (ADR 0177).
    "sample": Policy.ACCUMULATE,
    "identity": Policy.ONCE,
    "fields": Policy.ACCUMULATE,
    # A subtype's records have the groups its ancestors include, and its own (ADR 0313).
    "includes": Policy.ACCUMULATE,
    "refines": Policy.NARROW,
    "rules": Policy.ACCUMULATE,
    "roles": Policy.ACCUMULATE,
    # A record's draws are one block, each part inherited on its own (ADR 0294).
    "draws.guards": Policy.ACCUMULATE,
    "draws.purposes": Policy.NARROW,
    "draws.target": Policy.NEAREST,
    "draws.received": Policy.NEAREST,
    "due": Policy.NEAREST,
    "notifications": Policy.ACCUMULATE,
    # Its part in a service request is one block too (ADR 0294). A subtype adds service
    # fields of its own to a request (ADR 0232); the rest is its ancestor's.
    "service.request": Policy.MERGE,
    "service.result": Policy.NEAREST,
    "service.work_item": Policy.NEAREST,
    # Its title and its viewers, each on its own.
    "display": Policy.NEAREST,
    "exports": Policy.NEAREST,
    "storage": Policy.NEAREST,
    "stock_catalogue": Policy.NEAREST,
    "amount": Policy.ONCE,
    # Reviewed once in a lineage (ADR 0301): the fields it adds are its subtypes' fields.
    "review": Policy.ONCE,
    # A subtype's holds are its parent's or narrower (ADR 0321): set by fewer roles, lifted
    # by fewer, stopping more. The fields it makes are its ancestor's.
    "holds": Policy.NARROW,
    # A subtype's records are referred to as its ancestors' are, and its guards read the
    # same sets (ADR 0320).
    "referred_by": Policy.ACCUMULATE,
}
#: The blocks whose parts each have a policy of their own (ADR 0294).
GROUPED = ("draws", "service")


@dataclass(frozen=True)
class Effective:
    """A type's effective declaration: every block as its records have it, under
    :data:`POLICIES`. Built by :func:`resolve`; JSON by :func:`effective_to_dict`."""

    #: The type's qualified name.
    name: str
    #: The type, then its ancestors, nearest first, ending with ``iki/core.Entity``.
    lineage: tuple[str, ...]
    #: Every field its records have, its ancestors' first (from the top down), then its own,
    #: each as the nearest refinement narrows it (ADR 0283). Removed fields too: history
    #: keeps them.
    fields: dict[str, Field] = field(default_factory=dict)
    #: The type of ``lineage`` whose identity its entities have (ADR 0115), and it.
    identity_owner: str | None = None
    identity: tuple[str, ...] = ()
    sample: bool = False
    display_title: str | None = None
    viewers: tuple[Viewer, ...] = ()
    exports: tuple[AnyExport, ...] = ()
    due: str | None = None
    rules: dict[str, Rule] = field(default_factory=dict)
    notifications: dict[str, TypeNotification] = field(default_factory=dict)
    #: Its part in a request: the request, a result or work for one, each part its own or
    #: its nearest ancestor's, a request with the service fields each type below adds.
    service: Service = field(default_factory=Service)
    amount: Amount | None = None
    stock_catalogue: StockCatalogue | None = None
    #: Its draws: every ancestor's guards and its own, each purpose as the nearest type
    #: narrows it, and the target and received field, its own or its nearest ancestor's.
    draws: Draws = field(default_factory=Draws)
    storage: Storage | None = None
    #: Who holds its records, who lifts a hold and what it stops (ADR 0321): the nearest
    #: type's that declares it, which narrows its ancestors'.
    holds: HoldsSpec | None = None
    #: The field playing each role (ADR 0284), its own or an ancestor's.
    roles: dict[str, str] = field(default_factory=dict)
    #: Every field group its records' fields come from (ADR 0313), by qualified name, with the
    #: schema version they were taken from: its ancestors' and its own. Each field says which
    #: group declares it (``Field.group``).
    includes: dict[str, int] = field(default_factory=dict)
    #: The sets of records referring to its records (ADR 0320): its ancestors' and its own.
    referred_by: dict[str, ReferredBy] = field(default_factory=dict)
    #: Whose declaration each inherited part is, by the type of ``lineage`` declaring it:
    #: a block by its key (``storage``, ``display.title``, ``draws.target``), and a named
    #: part of one by ``key.name`` (``fields.material``, ``rules.expiry_after_made``,
    #: ``draws.purposes.routine``). A field's ``refines.name`` is the nearest type
    #: narrowing it.
    sources: dict[str, str] = field(default_factory=dict)

    def run_roles(self) -> dict[str, Any]:
        """What a run's input says of the field playing each of its roles (ADR 0284):
        ``material`` from its amount, ``residues`` with their alphabet, ``formula``."""
        out: dict[str, Any] = {}
        if self.amount is not None and self.amount.material is not None:
            out["material"] = self.amount.material
        if (name := self.roles.get("residues")) is not None:
            alphabet = RESIDUE_ALPHABETS.get(self.fields[name].format or "")
            if alphabet is not None:
                out["residues"] = {"field": name, "alphabet": alphabet}
        if (name := self.roles.get("formula")) is not None:
            out["formula"] = name
        # A cell of its rows (ADR 0325): the list, and the cell in each of its rows.
        for role in CELL_ROLES:
            if (name := self.roles.get(role)) is not None:
                rows, _, cell = name.partition(".")
                out[role] = {"field": rows, "cell": cell}
        return out

    @property
    def ancestors(self) -> tuple[str, ...]:
        """Its ancestors, nearest first, ``iki/core.Entity`` last."""
        return self.lineage[1:]

    @property
    def chain(self) -> tuple[str, ...]:
        """The type and its ancestors, nearest first, without ``iki/core.Entity``, which
        declares nothing: the types whose tables its records have rows in."""
        return tuple(n for n in self.lineage if n != naming.ENTITY)

    def is_a(self, wanted: str) -> bool:
        """Whether its records are ``wanted``'s: it's that type, or a subtype of it."""
        return wanted in self.lineage

    def declared_by(self, name: str) -> str:
        """The type declaring field ``name``, whose table holds its column."""
        return self.sources[f"fields.{name}"]

    def own_fields(self, type_name: str) -> dict[str, Field]:
        """The fields ``type_name``, one of its lineage, declares, as this type's records have
        them: the columns of that type's table."""
        return {n: f for n, f in self.fields.items() if self.sources[f"fields.{n}"] == type_name}

    @property
    def current_fields(self) -> dict[str, Field]:
        """Its records' fields now, without removed ones."""
        return {n: f for n, f in self.fields.items() if not f.removed}


def lineage(types: Mapping[str, EntityType], name: str) -> tuple[str, ...]:
    """``name``, then its ancestors, nearest first, then ``iki/core.Entity``. For types the
    validator hasn't passed it stops at a type that isn't there, or one already in it."""
    out = [name]
    current = types.get(name)
    while (
        current is not None
        and current.extends
        and current.extends != naming.ENTITY
        and current.extends not in out
    ):
        out.append(current.extends)
        current = types.get(current.extends)
    if name != naming.ENTITY:
        out.append(naming.ENTITY)
    return tuple(out)


def ancestors(types: Mapping[str, EntityType], entity_type: EntityType) -> list[EntityType]:
    """``entity_type``'s ancestors that ``types`` has, nearest first, without
    ``iki/core.Entity``."""
    return [
        types[n]
        for n in lineage(types, entity_type.qualified_name)[1:]
        if n != naming.ENTITY and n in types
    ]


def review_of(
    types: Mapping[str, EntityType], entity_type: EntityType
) -> tuple[str, ReviewSpec] | None:
    """The owner of a lineage's review field and the review with its subtype refinements."""
    found = None
    for owner in [*reversed(ancestors(types, entity_type)), entity_type]:
        if (review := owner.review) is None:
            continue
        if found is not None and review.inherited:
            found = (found[0], found[1].refined_by(review))
        else:
            found = (owner.qualified_name, review)
    return found


def is_a(types: Mapping[str, EntityType], name: str, wanted: str) -> bool:
    """Whether ``name``'s records are ``wanted``'s: it's that type, or a subtype of it."""
    return name in types and wanted in lineage(types, name)


def narrowed(f: Field, r: Refinement, by: str = "") -> Field:
    """Field ``f`` as a subtype's refinement ``r`` presents and narrows it (ADR 0283): for a list of
    rows, with the cells ``by``, the refining type, adds to them and to their identity, and
    the inherited cells it narrows (ADR 0325)."""
    changes: dict[str, Any] = {}
    items = f.items
    if r.label is not None:
        changes["label"] = r.label
    if r.description is not None:
        changes["description"] = r.description
    if r.required:
        changes["required"] = True
    if r.values:
        if f.type == "list" and items is not None:
            items = replace(items, values=r.values)
        else:
            changes["values"] = r.values
    if r.min is not None:
        changes["min"] = r.min
    if r.max is not None:
        changes["max"] = r.max
    if r.has_default:
        changes["has_default"] = True
        changes["default"] = r.default
    if r.to:
        if f.type == "list" and items is not None:
            items = replace(items, to=r.to)
        else:
            changes["to"] = r.to
    if r.roles and items is not None:
        # Its roles are every role its rows may have (ADR 0164).
        items = replace(items, roles=dict(r.roles), closed=True)
    if items is not None and items.type == "row" and (r.fields or r.identity or r.cells):
        cells = {
            n: narrowed(c, r.cells[n], by) if n in r.cells else c for n, c in items.fields.items()
        }
        added = dict(items.added)
        # With the cell Iki adds beside a quantity with `units` (ADR 0316).
        for n, c in with_entered_units(r.fields).items():
            if n not in cells:
                cells[n] = c
                added[n] = by
        identity = items.identity
        if r.fields or r.identity:
            # Its parent's cells, named: an identity left out reads every cell its parent's
            # rows have, not those this one adds, unless it says so.
            base = row_identity(items)
            identity = base + tuple(n for n in r.identity if n not in base)
        items = replace(items, fields=cells, added=added, identity=identity)
    if items is not f.items:
        changes["items"] = items
    return replace(f, **changes) if changes else f


def _narrowest(chain: Sequence[EntityType], name: str) -> tuple[Field, dict[str, str]]:
    """Field ``name`` as the first of ``chain`` (a type, then its ancestors, nearest first)
    has it, and the nearest type narrowing it."""
    at = next(i for i, t in enumerate(chain) if name in t.fields)
    f = chain[at].fields[name]
    sources: dict[str, str] = {}
    # From just below the declaring type down: each refinement within the one above it.
    for t in reversed(chain[:at]):
        r = t.refines.get(name)
        if r is not None:
            f = narrowed(f, r, t.qualified_name)
            sources[f"refines.{name}"] = t.qualified_name
    return f, sources


def resolve_one(types: Mapping[str, EntityType], name: str) -> Effective:
    """``name``'s effective declaration, from ``types``, which hold its ancestors."""
    names = lineage(types, name)
    chain = [types[n] for n in names if n in types]
    top_down = list(reversed(chain))
    sources: dict[str, str] = {}
    fields: dict[str, Field] = {}
    for t in top_down:
        for n in t.fields:
            if n in fields:
                continue  # the validator refuses a field named as an ancestor's
            f, narrowing = _narrowest(chain, n)
            fields[n] = f
            sources[f"fields.{n}"] = t.qualified_name
            sources.update(narrowing)

    def accumulated(key: str, of: Any) -> dict[str, Any]:  # noqa: ANN401 - each block's own
        out: dict[str, Any] = {}
        for t in top_down:
            for n, value in of(t).items():
                if n not in out:
                    out[n] = value
                    sources[f"{key}.{n}"] = t.qualified_name
        return out

    owner = next((t for t in chain if t.identity), None)
    if owner is not None:
        sources["identity"] = owner.qualified_name

    request: RequestSpec | None = None
    for t in top_down:
        if (own := t.service.request) is None:
            continue
        if request is None:
            request = own
            sources["service.request"] = t.qualified_name
        else:
            # A subtype adds service fields of its own (ADR 0232).
            added = tuple(n for n in own.service_fields if n not in request.service_fields)
            request = replace(request, service_fields=(*request.service_fields, *added))
            for n in added:
                sources[f"service.request.service_fields.{n}"] = t.qualified_name

    purposes: dict[str, tuple[str, ...]] = {}
    for t in top_down:
        for purpose, roles in t.draws.purposes.items():
            purposes[purpose] = roles
            sources[f"draws.purposes.{purpose}"] = t.qualified_name

    sample = next((t for t in chain if t.sample), None)
    if sample is not None:
        sources["sample"] = sample.qualified_name

    return Effective(
        name=name,
        lineage=names,
        fields=fields,
        identity_owner=owner.qualified_name if owner is not None else None,
        identity=owner.identity if owner is not None else (),
        sample=sample is not None,
        display_title=_nearest(chain, "display.title", sources),
        viewers=_nearest(chain, "display.viewers", sources) or (),
        exports=_nearest(chain, "exports", sources) or (),
        due=_nearest(chain, "due", sources),
        rules=accumulated("rules", lambda t: t.rules),
        notifications=accumulated("notifications", lambda t: t.notifications),
        service=Service(
            request=request,
            result=_nearest(chain, "service.result", sources),
            work_item=_nearest(chain, "service.work_item", sources),
        ),
        amount=_nearest(chain, "amount", sources),
        stock_catalogue=_nearest(chain, "stock_catalogue", sources),
        draws=Draws(
            guards=accumulated("draws.guards", lambda t: t.draws.guards),
            purposes=purposes,
            target=_nearest(chain, "draws.target", sources),
            received=_nearest(chain, "draws.received", sources),
        ),
        storage=_nearest(chain, "storage", sources),
        holds=_nearest(chain, "holds", sources),
        roles=accumulated("roles", lambda t: t.roles),
        includes=accumulated("includes", lambda t: t.includes),
        referred_by=accumulated("referred_by", lambda t: t.referred_by),
        sources=sources,
    )


#: Where each block :func:`_nearest` resolves is on an ``EntityType``, by its key.
_AT: Mapping[str, Any] = {
    "display.title": lambda t: t.display_title,
    "display.viewers": lambda t: t.viewers,
    "exports": lambda t: t.exports,
    "due": lambda t: t.due,
    "service.result": lambda t: t.service.result,
    "service.work_item": lambda t: t.service.work_item,
    "amount": lambda t: t.amount,
    "stock_catalogue": lambda t: t.stock_catalogue,
    "draws.target": lambda t: t.draws.target,
    "draws.received": lambda t: t.draws.received,
    "storage": lambda t: t.storage,
    "holds": lambda t: t.holds,
}


def _nearest(chain: Sequence[EntityType], key: str, sources: dict[str, str]) -> Any:  # noqa: ANN401 - each block's own type
    """The first of ``chain`` (nearest first) that declares block ``key``: its value, or
    None."""
    for t in chain:
        value = _AT[key](t)
        if value:
            sources[key] = t.qualified_name
            return value
    return None


def carried(
    declared: Effective, reads: Sequence[str], include: Sequence[str] = ()
) -> frozenset[str] | None:
    """The fields a run's input carries of an entity whose type is ``declared``, for an
    input that ``reads`` some (ADR 0284): those, the fields its roles name, and the
    references the input includes. None, for an input that reads every field."""
    if not reads:
        return None
    roles = declared.run_roles()
    played = {
        roles.get("material"),
        (roles.get("residues") or {}).get("field"),
        roles.get("formula"),
        *((roles.get(role) or {}).get("field") for role in CELL_ROLES),
    }
    return frozenset(
        {*reads, *(n for n in played if n and n != "id"), *(n.split(".")[0] for n in include)}
    )


def identity_signature(declared: Effective) -> dict[str, Any] | None:
    """What a type's records' identity reads, as JSON (ADR 0325): the type declaring it, and
    each of its fields' kinds, a list of rows' with the cells its rows' identity reads, as
    the type's records have them. Two equal signatures hash a record's values alike; None
    for a type without an identity."""
    if declared.identity_owner is None:
        return None
    fields: dict[str, Any] = {}
    for name in declared.identity:
        f = declared.fields.get(name)
        if f is None:
            continue
        kind: dict[str, Any] = {"type": f.type, "format": f.format}
        if f.topology or f.strands:
            kind["read_by"] = [f.topology, f.strands]
        if f.is_rows:
            assert f.items is not None  # noqa: S101 - rows have items
            kind["cells"] = {
                n: [f.items.fields[n].type, f.items.fields[n].format]
                for n in row_identity(f.items)
                if n in f.items.fields
            }
        elif f.items is not None:
            kind["items"] = [f.items.type, f.items.format]
        fields[name] = kind
    return {"type": declared.identity_owner, "fields": fields}


def resolve(types: Mapping[str, EntityType]) -> dict[str, Effective]:
    """Every type's effective declaration, by its qualified name."""
    return {name: resolve_one(types, name) for name in types}


# --- JSON ---------------------------------------------------------------------------------------


def effective_to_dict(e: Effective) -> dict[str, Any]:
    """A JSON-ready dict, in which empty blocks are left out; :func:`effective_from_dict`
    reads it back to an equal :class:`Effective`."""
    out: dict[str, Any] = {"lineage": list(e.lineage)}
    for name in (
        "fields",
        "identity_owner",
        "identity",
        "sample",
        "display_title",
        "viewers",
        "exports",
        "due",
        "rules",
        "notifications",
        "service",
        "amount",
        "stock_catalogue",
        "draws",
        "storage",
        "holds",
        "roles",
        "includes",
        "referred_by",
        "sources",
    ):
        value = getattr(e, name)
        if (
            value is None
            or value is False
            or (isinstance(value, tuple | dict) and not value)
            or value in (Service(), Draws())
        ):
            continue
        out[name] = _to_json(value)
    return out


def effective_from_dict(name: str, data: Mapping[str, Any]) -> Effective:
    """An :class:`Effective` from the JSON :func:`effective_to_dict` gave."""
    catalogue = data.get("stock_catalogue")
    return Effective(
        name=name,
        lineage=tuple(data["lineage"]),
        fields={n: _field(f) for n, f in (data.get("fields") or {}).items()},
        identity_owner=data.get("identity_owner"),
        identity=tuple(data.get("identity") or ()),
        sample=bool(data.get("sample", False)),
        display_title=data.get("display_title"),
        viewers=tuple(_viewer(v) for v in data.get("viewers") or ()),
        exports=tuple(_export(x) for x in data.get("exports") or ()),
        due=data.get("due"),
        rules={n: _rule(r) for n, r in (data.get("rules") or {}).items()},
        notifications={n: _notification(x) for n, x in (data.get("notifications") or {}).items()},
        service=_service(data.get("service") or {}),
        amount=_amount(data["amount"]) if data.get("amount") else None,
        stock_catalogue=_stock_catalogue(catalogue) if catalogue else None,
        draws=_draws(data.get("draws") or {}),
        storage=_storage(data.get("storage")),
        holds=_holds(data["holds"]) if data.get("holds") else None,
        roles=dict(data.get("roles") or {}),
        includes=dict(data.get("includes") or {}),
        referred_by=_referred_by(data.get("referred_by") or {}),
        sources=dict(data.get("sources") or {}),
    )
