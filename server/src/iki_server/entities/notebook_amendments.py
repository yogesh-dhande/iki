"""Signed addenda to released notebook entries (ADR 0361)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import Http404

from iki_plugin_iki__core.models import NotebookEntry_amendment
from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.entities import access, notebooks, services
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid
from iki_server.org import permissions
from iki_server.org.models import ProjectRole
from iki_server.org.services import Refused
from iki_server.realtime import events
from iki_server.reviews import pins
from iki_server.signatures.models import Signature

if TYPE_CHECKING:
    from iki_spec.model import State


class AmendmentExists(Refused):
    code = "amendment_exists"


@dataclass(frozen=True)
class Start:
    source: UUID
    revision: int
    reason: str
    pin: pins.Pin

    def values(self) -> dict[str, Any]:
        return {"record_id": self.source, "record_revision": self.revision, "reason": self.reason}


@dataclass(frozen=True)
class Version:
    id: UUID
    revision: int


@dataclass(frozen=True)
class Chain:
    amends: Version | None
    amended_by: Version | None
    pending: Version | None
    current: Version | None
    reason: str | None


def release(entity: Entity) -> Revision | None:
    """The final state change carrying the release signatures, if still in force."""
    pinned = pins.pin_of(entity)
    found = pins.review_of(entity.type)
    if pinned is None or found is None:
        return None
    field = found[1].field
    if field not in entity.locked_by:
        return None
    final = pins.installed(pinned.procedure).flows[pinned.flow].final
    carried = (
        Revision.objects.filter(entity=entity, state_field=field, number__lte=entity.revision)
        .order_by("-number")
        .first()
    )
    if carried is None or carried.state_to != final or not carried.signatures:
        return None
    count = Signature.objects.filter(
        pk__in=carried.signatures,
        entity=entity,
        revision=carried.number - 1,
        field=field,
        state=final,
    ).count()
    return carried if count == len(carried.signatures) else None


@transaction.atomic
def start(
    user: User, source: Entity, expected_revision: int, reason: str, values: Mapping[str, Any]
) -> services.Saved:
    if not notebooks.is_entry(source.type):
        raise Http404
    locked = (
        Entity.objects.select_for_update(of=("self",), no_key=True)
        .select_related("owner_project")
        .get(pk=source.pk)
    )
    if not access.can_read(user, locked) or locked.owner_project is None:
        raise Http404
    if not user.is_active:
        raise PermissionDenied
    project = locked.owner_project
    permissions.require(user, access.edit_action(locked.type), project)
    if locked.revision != expected_revision:
        raise services.Stale(locked.revision)
    reason = reason.strip()
    if not reason or len(reason) > 2000 or "\x00" in reason:
        raise Invalid({"reason": ["Give a reason of 1 to 2,000 characters for the amendment."]})
    if locked.archived_at is not None or locked.purged_at is not None:
        raise Refused("Choose an active released notebook entry.")
    if NotebookEntry_amendment.objects.filter(record_id=locked.pk).exists():
        raise AmendmentExists("This version already has an amendment.")
    carried = release(locked)
    pinned = pins.pin_of(locked)
    if carried is None or pinned is None:
        raise Refused("Only a signed, released notebook entry can be amended.")

    source_values = services.current_values(services.specific(locked))
    amendment = Start(locked.pk, carried.number, reason, pinned)
    saved = services.create(
        user,
        locked.type,
        project,
        {notebooks.ENTRY_KIND: source_values[notebooks.ENTRY_KIND], **values},
        reason=reason,
        _notebook_amendment=amendment,
    )
    _record(
        "started",
        user,
        cast("Entity", saved.entity),
        amendment.source,
        amendment.revision,
        1,
        reason,
    )
    return saved


def chain(user: User, entry: Entity) -> Chain:
    """Follow only links the caller can read, retaining each release's exact revision."""
    visible = access.visible(user)
    row = NotebookEntry_amendment.objects.filter(entity_id=entry.pk).first()
    predecessor = (
        Version(row.record_id_id, row.record_revision)
        if row is not None and visible.filter(pk=row.record_id_id).exists()
        else None
    )
    released = release(entry)
    current = Version(entry.pk, released.number) if released is not None else predecessor
    first, pending = None, None
    cursor = entry
    while successor := visible.filter(
        pk__in=NotebookEntry_amendment.objects.filter(record_id=cursor.pk).values("entity_id")
    ).first():
        signed = release(successor)
        if signed is None:
            if cursor.pk == entry.pk:
                pending = Version(successor.pk, successor.revision)
            break
        current = Version(successor.pk, signed.number)
        if cursor.pk == entry.pk:
            first = current
        cursor = successor
    reason = row.reason if row is not None and predecessor is not None else None
    return Chain(predecessor, first, pending, current, reason)


def chains(user: User, entities: Iterable[Entity]) -> dict[UUID, Chain]:
    """Amendment metadata for a page, with no lookups per unrelated record."""
    entries = {entity.pk: entity for entity in entities if notebooks.is_entry(entity.type)}
    if not entries:
        return {}
    related = NotebookEntry_amendment.objects.filter(
        Q(entity_id__in=entries) | Q(record_id__in=entries)
    ).values_list("entity_id", "record_id_id")
    ids = {key for pair in related for key in pair if key in entries}
    out = {}
    for key in ids:
        links = chain(user, entries[key])
        if links.amends or links.amended_by or links.pending:
            out[key] = links
    return out


def state_problem(state: State, values: Mapping[str, Any]) -> str | None:
    if (
        values.get(notebooks.AMENDMENT)
        and state.locks
        and not any(
            span.get("text", "").strip() and not span.get("mention")
            for block in values.get(notebooks.BODY) or ()
            if block["kind"] == "prose"
            for span in block["prose"]
        )
    ):
        return "Write the corrected conclusion in the addendum before signing it."
    return None


def seals(entity: Entity) -> bool:
    """Keep a signed member of an amendment chain in its released state."""
    if not entity.locked_by or not notebooks.is_entry(entity.type):
        return False
    linked = NotebookEntry_amendment.objects.filter(record_id=entity.pk).exists()
    if linked:
        return True
    return (
        NotebookEntry_amendment.objects.filter(entity_id=entity.pk).exists()
        and release(entity) is not None
    )


def released(user: User | None, entity: Entity, revision: Revision) -> None:
    """Audit the transition that makes an amendment the current conclusion."""
    if not revision.signatures or not notebooks.is_entry(entity.type):
        return
    row = NotebookEntry_amendment.objects.filter(entity_id=entity.pk).first()
    if row is None:
        return
    pinned = pins.pin_of(entity)
    found = pins.review_of(entity.type)
    if (
        pinned is None
        or found is None
        or revision.state_field != found[1].field
        or revision.state_to != pins.installed(pinned.procedure).flows[pinned.flow].final
    ):
        return
    _record(
        "released", user, entity, row.record_id_id, row.record_revision, revision.number, row.reason
    )


def _record(
    action: str,
    user: User | None,
    amendment: Entity,
    source: UUID,
    source_revision: int,
    revision: int,
    reason: str,
) -> None:
    project = amendment.owner_project
    assert project is not None  # noqa: S101 - notebooks belong to a project
    log.record(
        f"notebook.amendment_{action}",
        actor=user,
        target=amendment,
        project=project,
        data={
            "source": str(source),
            "source_revision": source_revision,
            "amendment": str(amendment.pk),
            "revision": revision,
            "reason": reason,
        },
    )
    audience = permissions.members_with(project, ProjectRole.VIEWER)
    events.publish_each(
        (str(person.pk), "notebook_amendment", {"source": str(source), "id": str(amendment.pk)})
        for person in audience
    )
