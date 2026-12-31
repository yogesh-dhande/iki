"""Resolve readable entities and files, with project-aware record titles."""

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Annotated, Any
from uuid import UUID

from django.db.models import Exists, F, OuterRef, Q
from pydantic import Field

from iki_server.accounts.models import User
from iki_server.api.problems import Problem
from iki_server.entities import access, lists, registry, services
from iki_server.entities.models import HRID_PATTERN, Entity, ProjectLink
from iki_server.entities.values import shape
from iki_server.org.services import Refused
from iki_spec import titles

RecordRef = (
    UUID
    | Annotated[
        str,
        Field(
            pattern=HRID_PATTERN.replace("A-Z", "a-zA-Z"), max_length=64, description="Record HRID."
        ),
    ]
)


def is_hrid(ref: str) -> bool:
    return bool(re.fullmatch(HRID_PATTERN, ref.upper()))


def _key(ref: RecordRef) -> UUID | str:
    if isinstance(ref, UUID):
        return ref
    try:
        return UUID(ref)
    except ValueError:
        return ref.upper()


def _matches(
    user: User,
    refs: Iterable[RecordRef],
    *,
    linked_in: UUID | None = None,
    entries: bool = False,
) -> Iterator[tuple[RecordRef, list[Entity]]]:
    """Read a selection and its permissions in one statement, then replay input order.

    A single visible query pays for planning the permission joins once, even under
    the join limits used for table searches. Keep every readable match until the
    caller's project can disambiguate a name.
    """
    keys = {ref: _key(ref) for ref in refs}
    if not keys:
        return
    ids = {key for key in keys.values() if isinstance(key, UUID)}
    names = {key for key in keys.values() if isinstance(key, str)}
    wanted = Q(pk__in=ids) | Q(hrid__in=names)
    if entries:
        wanted |= Q(entry_id__in=ids)
    query = access.visible(user).filter(wanted).order_by("created_at", "pk")
    if linked_in is not None and names:
        query = query.annotate(
            in_project=Exists(
                ProjectLink.objects.filter(entity_id=OuterRef("pk"), project_id=linked_in)
            )
        )
    matches: dict[UUID | str, list[Entity]] = defaultdict(list)
    for record in query:
        if record.pk in ids:
            matches[record.pk].append(record)
        if record.hrid in names:
            matches[record.hrid].append(record)
        if entries and record.entry_id in ids:
            matches[record.entry_id].append(record)
    for ref, key in keys.items():
        records = matches[key]
        if linked_in is not None and isinstance(key, str):
            records = [r for r in records if getattr(r, "in_project", False)] or records
        yield ref, records


def record_ids(
    user: User,
    refs: Iterable[RecordRef],
    project_id: UUID | None = None,
) -> dict[RecordRef, UUID]:
    """Resolve readable records in first-seen order. Prefer the target project's
    own record, then a linked record, when a name has several matches."""
    return {
        ref: _one(user, str(ref), records, project_id).pk
        for ref, records in _matches(user, refs, linked_in=project_id)
    }


def input_ids(
    user: User, refs: Iterable[RecordRef], project_id: UUID | None = None
) -> dict[RecordRef, UUID]:
    """Translate names for services that check exact IDs and report per-input errors.

    Keep submitted UUIDs for the service to check alongside the other fields of
    each run, assignment or spreadsheet row.
    """
    given = dict.fromkeys(refs)
    names = record_ids(user, (ref for ref in given if isinstance(ref, str)), project_id)
    return {ref: ref if isinstance(ref, UUID) else names[ref] for ref in given}


def find_many(user: User, refs: Sequence[str]) -> list[Entity]:
    """Like find without a project, keeping every position, including repeats."""
    found = {
        ref: _one(user, str(ref), records, None)
        for ref, records in _matches(user, refs, entries=True)
    }
    return [found[ref] for ref in refs]


class NotReadable(Refused):
    """An export can only include records its requester can read."""


def export_records(
    user: User, refs: Iterable[str], project_id: UUID | None, *, field: str = "entities"
) -> Iterator[Entity]:
    """Pick records once each. A project disambiguates an HRID by ownership."""
    seen: set[UUID] = set()
    for ref, matches in _matches(user, (ref.strip() for ref in refs)):
        if not matches:
            raise NotReadable(f"There's no entity {ref} you can read.", field=field)
        record = _preferred(matches, project_id)
        if record is None:
            raise Refused(
                f"{matches[0].hrid} names a record in each of several projects: pick it by "
                "its UUID, or say which project's.",
                field=field,
            )
        if record.pk not in seen:
            seen.add(record.pk)
            yield record


def inputs(
    user: User,
    project_id: UUID,
    given: Mapping[str, RecordRef | list[RecordRef]],
    each: Iterable[RecordRef] = (),
) -> tuple[dict[str, list[UUID]], list[UUID]]:
    """The named inputs and a batch's varying input, in submission order."""
    groups = {k: v if isinstance(v, list) else [v] for k, v in given.items()}
    batch = list(each)
    ids = input_ids(user, [*batch, *(v for group in groups.values() for v in group)], project_id)
    return {k: [ids[v] for v in group] for k, group in groups.items()}, [ids[v] for v in batch]


def find(user: User, ref: str, project_id: UUID | None = None) -> Entity:
    """The entity, by ID or HRID, if the user can read it. Otherwise 404.

    A registry entry's ID or HRID (ADR 0115) names a project's record of it: the one the
    user can read, or ``project_id``'s. When they can read several, it answers 409."""
    readable = access.visible(user).select_related("created_by")
    key = _key(ref)
    if isinstance(key, UUID):
        found = readable.filter(pk=key).first()
        if found is not None:
            return found
        candidates = readable.filter(entry_id=key)
    else:
        candidates = readable.filter(hrid=key)
    if project_id is not None:
        candidates = candidates.filter(links__project_id=project_id)
    records = list(candidates.select_related("owner_project").order_by("created_at", "pk")[:21])
    return _one(user, ref, records, project_id)


def _preferred(records: list[Entity], project_id: UUID | None) -> Entity | None:
    if len(records) == 1:
        return records[0]
    if project_id is not None:
        own = [r for r in records if r.owner_project_id == project_id]
        if len(own) == 1:
            return own[0]
    return None


def _one(user: User, ref: str, records: list[Entity], project_id: UUID | None) -> Entity:
    if record := _preferred(records, project_id):
        return record
    if not records:
        _gone(user, ref)
        raise Problem(404, "No such entity, or you can’t read it.")
    raise _choose_project(user, ref, records[:21])


def _choose_project(user: User, ref: str, records: list[Entity]) -> Problem:
    """Several of the user's projects have a record of the entry: which is meant."""
    readable = {p.pk: p for p in access.readable_projects(user)}
    choices = []
    for record in records:
        owner = readable.get(record.owner_project_id) if record.owner_project_id else None
        if owner is not None:
            choices.append(
                {
                    "entity": str(record.pk),
                    "project": {"id": str(owner.pk), "name": owner.name, "slug": owner.slug},
                }
            )
    return Problem(
        409,
        f"{records[0].hrid} is in several projects you can read: say which, with ?project=, "
        "or name the record by its ID.",
        code="choose_project",
        extensions={"entities": choices},
    )


def _gone(user: User, ref: str) -> None:
    """Answers 410 for a purged entity the user could read (ADR 0092): its tombstone."""
    gone = access.tombstones(user).select_related("tombstone__purge")
    try:
        found = gone.filter(pk=UUID(ref)).first()
    except ValueError:
        found = gone.filter(hrid=ref.upper()).first()
    if found is None:
        return
    stone = getattr(found, "tombstone", None)
    plugin = stone.purge.plugin if stone is not None else found.type.partition(".")[0]
    assert found.purged_at is not None  # noqa: S101 - a tombstone has it
    raise Problem(
        410,
        f"{found.hrid} was purged on {found.purged_at:%Y-%m-%d}, with the rest of the "
        f"{plugin} plugin’s data. Its ID, HRID and type are kept, so what refers to it "
        "still does.",
        code="purged",
        extensions={
            "entity": {
                "id": str(found.pk),
                "hrid": found.hrid,
                "type": found.type,
                "purged_at": found.purged_at.isoformat(),
                "content_sha256": stone.content_sha256 if stone is not None else None,
            }
        },
    )


def lookup(
    user: User, wanted: dict[str, set[Any]], *, projects: Iterable[Any] = ()
) -> tuple[dict[Any, dict[str, Any]], dict[Any, dict[str, Any]]]:
    """The entities and files with these IDs that the user can read, as ``refs`` and
    ``files``. A reference to an identity names its registry entry (ADR 0115): it's titled
    by a record of it the user can read, the oldest; and for each of ``projects`` that has
    a record of it, by that one too, keyed by the entry's ID and the project's."""
    found: list[Entity] = []
    entries: list[Entity] = []
    if wanted["ref"]:
        visible = access.visible(user)
        found = list(visible.filter(pk__in=wanted["ref"]))
        remaining = wanted["ref"] - {e.pk for e in found}
        if remaining:
            entries = list(access.visible_entries(user).filter(pk__in=remaining))
    preferred = {p for p in projects if p is not None}
    record_of: dict[Any, Entity] = {}
    record_in: dict[tuple[Any, Any], Entity] = {}
    if entries:
        for record in visible.filter(entry__in=[e.pk for e in entries]).order_by(
            "-created_at", "-pk"
        ):
            record_of[record.entry_id] = record
            if record.owner_project_id in preferred:
                record_in[(record.entry_id, record.owner_project_id)] = record
    displayed = {r.pk: r for r in [*found, *record_of.values(), *record_in.values()]}
    titled = services.titles_of(list(displayed.values()))

    def ref(e: Entity, shown_by: Entity) -> dict[str, Any]:
        out = {
            "hrid": e.hrid,
            "title": titled[shown_by.pk] if shown_by.pk in titled else title(shown_by, {}),
            "type": e.type,
            # Archived as the record it's shown by is: itself, or an identity's record of it.
            "archived": shown_by.archived_at is not None,
            "purged": False,
        }
        if e.pk in named:
            # A lab list's option (ADR 0270): its code is what it is, whatever it's called
            # now, and it has no record to be titled by.
            out["code"], out["title"] = named[e.pk]
            out["superseded"] = e.superseded_by_id is not None
        return out

    listed = registry.lab_lists()
    named = lists.names_of([e.pk for e in entries if e.type in listed])

    refs: dict[Any, dict[str, Any]] = {}
    for e in [*found, *entries]:
        refs[e.pk] = ref(e, record_of.get(e.pk, e))
    by_pk = {e.pk: e for e in entries}
    for (entry, holder), record in record_in.items():
        if record is not record_of.get(entry):
            refs[(entry, holder)] = ref(by_pk[entry], record)
    formerly = _formerly({k for k in refs if not isinstance(k, tuple)})
    for key, r in refs.items():
        hrids = formerly.get(key[0] if isinstance(key, tuple) else key)
        if hrids:
            r["formerly"] = hrids
    missing = wanted["ref"] - set(refs)
    if missing:
        # What a purge left (ADR 0092): the reference still names it, as purged.
        for e in access.tombstones(user).filter(pk__in=missing):
            refs[e.pk] = {
                "hrid": e.hrid,
                "title": e.hrid,
                "type": e.type,
                "archived": e.archived_at is not None,
                "purged": True,
            }
    files = (
        {
            pk: {"name": name, "media_type": media_type, "size": size}
            for pk, name, media_type, size in access.readable_files(user)
            .filter(pk__in=wanted["file"])
            .values_list("pk", "name", "media_type", "blob__size")
        }
        if wanted["file"]
        else {}
    )
    return refs, files


def _formerly(ids: set[Any]) -> dict[Any, list[str]]:
    """The HRIDs each had where it was imported from, when it got a new one here."""
    if not ids:
        return {}
    from iki_server.bundles.models import ImportEntity, ImportState

    out: dict[Any, set[str]] = {}
    applied = ImportEntity.objects.filter(bundle_import__state=ImportState.APPLIED).exclude(
        hrid=F("hrid_here")
    )
    # A registry entry (ADR 0115) had the HRID its imported records had.
    matches = applied.filter(Q(entity_id__in=ids) | Q(entry_id__in=ids))
    for record, entry, hrid in matches.values_list("entity_id", "entry_id", "hrid"):
        for pk in {record, entry} & ids:
            out.setdefault(pk, set()).add(hrid)
    return {pk: sorted(hrids) for pk, hrids in out.items()}


def _template(type_name: str) -> str | None:
    entity_type = registry.types().get(type_name)
    return (
        registry.effective(entity_type.qualified_name).display_title
        if entity_type is not None
        else None
    )


def title(entity: Entity, values: dict[str, Any]) -> str:
    """Its display title, from its values as JSON."""
    return titles.render(
        _template(entity.type), values, entity.hrid, shape(entity.type).current_fields
    )
