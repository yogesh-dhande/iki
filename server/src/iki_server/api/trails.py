"""A record's audit trail (ADR 0176): who changed it, as its page's Audit trail tab filters
by, and the whole trail as CSV, for inspection.

The trail is the record's revisions and, for a record of a registry entry (ADR 0115), its
entry's, each told as ``/entities/{ref}/revisions`` and ``/entries/{ref}/revisions`` tell
it: an entry's revision made through a project the reader can't read says what it set,
never who, how or when. 21 CFR 11.10(b) and (e) ask that the trail be available to review
and copy; the CSV is that copy. Its cells are written as every Iki CSV is (``csvs``), so
none runs as a formula in a spreadsheet.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from collections.abc import Iterable, Iterator, Mapping
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.http import HttpRequest
from ninja import Field, Query, Router, Schema

from iki_server.accounts.models import User
from iki_server.api import csvs
from iki_server.api.common import caller
from iki_server.api.entities import (
    _holds_opened,
    _imports_of,
    _people_out,
    _runs_of,
    _type_out,
    readable_owners,
    refs_in,
    revision_project_id,
)
from iki_server.api.folders import FolderCrumb
from iki_server.api.pagination import PageParams, page_by
from iki_server.api.schemas import AgentOut, Page, PersonRef, ProjectRef, UserOut, agent_out
from iki_server.audit import log as audit
from iki_server.audit import records
from iki_server.core.postgresql import cursors
from iki_server.entities import access, comments, folders, registry, resolve, services
from iki_server.entities.models import Entity, Revision, RevisionKind
from iki_server.entities.search_exports import text
from iki_server.entities.values import ids_in, shape, to_json
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_server.reviews import pins
from iki_server.signatures import models as signing_models
from iki_server.signatures import services as sig_services

router = Router(tags=["entities"])

#: What each kind of revision did, as the record's page says it.
KIND: dict[str, str] = {
    RevisionKind.CREATED: "Created",
    RevisionKind.MIGRATED: "Migrated",
    RevisionKind.EDITED: "Edited",
    RevisionKind.ARCHIVED: "Archived",
    RevisionKind.RESTORED: "Restored",
    RevisionKind.CURATED: "Facts changed",
    RevisionKind.SUPERSEDED: "Superseded",
    RevisionKind.MOVED: "Moved",
    RevisionKind.STATE_CHANGED: "State set",
    RevisionKind.HELD: "Put on hold",
    RevisionKind.HOLD_LIFTED: "Hold lifted",
    RevisionKind.SENT: "Sent",
}

#: How a revision was made, as the record's page says it.
VIA = {
    "web": "Web app",
    "api": "API",
    "mcp": "AI assistant (MCP)",
    "cli": "Command line",
    "scim": "Provisioning",
    "system": "Iki",
    "run": "Run",
}

#: What an entry's revision says of who made it, to a reader it isn't disclosed to.
UNDISCLOSED = "Made through a project you can’t read"

COLUMNS = [
    "Record",
    "Project",
    "Of",
    "Revision",
    "When (UTC)",
    "What",
    "Who",
    "Email",
    "How",
    "Run",
    "Agent",
    "Reason",
    "Field",
    "Before",
    "After",
    "Signatures",
    "Rule reviews",
    # Added after the rest, so a reader of the earlier file finds each column where it was.
    "Source deployment",
    "Source event",
    "Bundle import",
    "Person ID",
    "Current name",
    "Current email",
    "Current project",
    "Event ID",
    "Action",
]

#: What the trail calls an event an import brought (ADR 0378).
BEFORE = "Before it came here"

_NOT_IN_A_NAME = re.compile(r"[^\w .()-]+")


def _curates(user: User, record: Entity) -> bool:
    """Whether the reader is a registrar of the record's entry's registry: they're told
    every revision of it in full, as ``/entries/{ref}/revisions`` tells them."""
    entry = record.entry
    if entry is None or entry.registry is None:
        return False
    return permissions.can(user, Action.REGISTRY_CURATE, entry.registry)


def _entry_revisions(user: User, record: Entity) -> tuple[Any, set[Any], bool]:
    """The record's entry's revisions, the projects the reader reads, and whether they
    curate the entry. None of the first, for a record of no entry."""
    if record.entry_id is None:
        return None, readable_owners(user, [record]), False
    readable = set(access.readable_projects(user).values_list("pk", flat=True))
    return Revision.objects.filter(entity_id=record.entry_id), readable, _curates(user, record)


class ContributorParams(PageParams):
    project: UUID | None = Field(None, description="Whose record, as for reading it.")


@router.get(
    "/entities/{ref}/contributors",
    response=Page[UserOut],
    summary="Who changed it",
    by_alias=True,
)
def list_contributors(
    request: HttpRequest, ref: str, params: Query[ContributorParams]
) -> dict[str, Any]:
    """Everyone who made a revision or visible organization change, by name: whom its trail can be
    narrowed to (``person``). For a record of a registry entry, also who made the entry's
    revisions, of those you're told who made. ``project`` says whose record, as for
    reading it."""
    me = caller(request)
    record = resolve.find(me, ref, params.project)
    made = (
        Q(pk__in=Revision.objects.filter(entity=record).values("user_id"))
        | Q(pk__in=folders.events(me, record).values("actor_id"))
        | Q(pk__in=comments.audit_events(me, [record.pk]).values("actor_id"))
    )
    entry, readable, curates = _entry_revisions(me, record)
    if entry is not None:
        told = entry if curates else entry.filter(services.disclosing(readable))
        made |= Q(pk__in=told.values("user_id"))
    return page_by(User.objects.filter(made), params, by=("name", "email", "pk"))


class OrganizationEventParams(ContributorParams):
    person: UUID | None = Field(None, description="Only organization events by this person.")


class OrganizationEventOut(Schema):
    id: UUID
    occurred_at: dt.datetime
    action: folders.OrganizationAction
    project: ProjectRef
    actor_id: UUID | None
    actor_name: str
    actor_email: str
    recorded_project_name: str | None = None
    via: str
    before: list[FolderCrumb]
    after: list[FolderCrumb]


@router.get(
    "/entities/{ref}/organization-events",
    response=Page[OrganizationEventOut],
    summary="List a record's organization events",
)
def list_entity_organization_events(
    request: HttpRequest, ref: str, params: Query[OrganizationEventParams]
) -> dict[str, Any]:
    """Folder placement and path changes, newest first, for the record's audit trail.
    Only events from projects whose folders the caller can read are shown.
    """
    user = caller(request)
    record = resolve.find(user, ref, params.project)
    events = folders.events(user, record)
    if params.person is not None:
        events = events.filter(actor_id=params.person)
    found = page_by(events, params, by=("-occurred_at", "-id"))
    return {
        **found,
        "items": [
            {
                "id": e.pk,
                "occurred_at": e.occurred_at,
                "action": e.action,
                "project": e.project,
                "actor_id": e.actor_id,
                "actor_name": e.actor_name,
                "recorded_project_name": e.project_name or None,
                "actor_email": e.actor_label,
                "via": e.via,
                "before": e.data["before"],
                "after": e.data["after"],
            }
            for e in found["items"]
        ],
    }


class ImportedTarget(Schema):
    type: str = Field(description="What kind of thing it was about, such as entity.")
    id: str = Field(description="Its ID there, which an import keeps for the records it brings.")
    label: str = Field(description="Its name then.")


class ImportedEventOut(Schema):
    id: UUID = Field(description="The event's ID at the deployment that recorded it.")
    deployment: str = Field(description="The deployment it happened at.")
    bundle_import: UUID | None = Field(
        description="The import that first brought it, if you may see it: an Org Admin who is "
        "the project's Admin."
    )
    import_project_slug: str | None = Field(
        description="The project that import brought it into, for the import's link: null "
        "when `bundle_import` is."
    )
    occurred_at: dt.datetime = Field(description="When it happened there.")
    action: str = Field(description="The audit action there, such as comment.replied.")
    action_label: str = Field(
        description="What the action did, as this deployment's audit log says it: the action "
        "itself for one this deployment doesn't record."
    )
    recorded_actor_name: str | None = None
    recorded_project_name: str | None = None
    actor_label: str = Field(description="The actor's email address there, when they acted.")
    actor: PersonRef | None = Field(
        description="Who the actor is here, as the import matched them: someone with their "
        "email address, or a placeholder who can't sign in."
    )
    agent: AgentOut | None = Field(description="The agent that acted for them, if one did.")
    via: str
    target: ImportedTarget
    data: dict[str, Any] = Field(description="The details it recorded, as recorded.")


class ImportedHistoryParams(ContributorParams):
    person: UUID | None = Field(None, description="Only what the person they map to here did.")


@router.get(
    "/entities/{ref}/imported-history",
    response=Page[ImportedEventOut],
    summary="What happened to it before it was imported",
)
def list_imported_history(
    request: HttpRequest, ref: str, params: Query[ImportedHistoryParams]
) -> dict[str, Any]:
    """The audit events of the deployments it was imported from (ADR 0378), newest first:
    about it, or about its registry entry. They're the source's record, kept as the bundle
    signed them, never part of this deployment's audit log, whose trail starts with the
    import (``bundle.imported``). An event brought by more than one import is listed once.
    Anyone who can read the record may read them, as its own audit trail, and narrow them
    to a person as it is narrowed."""
    from iki_server.bundles.members.audit import deployment, first
    from iki_server.bundles.models import ImportedEvent

    me = caller(request)
    record = resolve.find(me, ref, params.project)
    about = [str(record.pk), *([str(record.entry_id)] if record.entry_id else [])]
    events = ImportedEvent.objects.filter(target_id__in=about)
    if params.person is not None:
        events = events.filter(actor_id=params.person)
    found = page_by(
        first(events).select_related("actor", "agent", "bundle_import__project"),
        params,
        by=("-occurred_at", "-pk"),
    )
    imports: dict[UUID, bool] = {}

    def may_see(event: ImportedEvent) -> UUID | None:
        made = event.bundle_import
        if made.pk not in imports:
            imports[made.pk] = permissions.can(me, Action.PROJECT_IMPORT, made.project)
        return made.pk if imports[made.pk] else None

    return {
        **found,
        "items": [
            {
                "id": e.event_id,
                "deployment": deployment(e),
                "bundle_import": may_see(e),
                "import_project_slug": e.bundle_import.project.slug if may_see(e) else None,
                "occurred_at": e.occurred_at,
                "action": e.action,
                "action_label": audit.ACTIONS.get(e.action, e.action),
                "actor_label": e.actor_label,
                "recorded_actor_name": e.actor_name or None,
                "recorded_project_name": e.project_name or None,
                "actor": e.actor,
                "agent": agent_out(e.agent),
                "via": e.via,
                "target": {"type": e.target_type, "id": e.target_id, "label": e.target_label},
                "data": e.data,
            }
            for e in found["items"]
        ],
    }


_CSV = {"responses": {200: {"description": "As CSV", "content": {"text/csv": {}}}}}


@router.get(
    "/entities/{ref}/revisions.csv",
    summary="Download its audit trail, for inspection",
    openapi_extra=_CSV,
)
def trail_csv(request: HttpRequest, ref: str, project: UUID | None = None) -> Any:  # noqa: ANN401 - a streamed response
    """Every revision, oldest first, a row for each field it set with that field's value
    before and after: who made it, how (the web app, the API, a run, …), when in UTC, why,
    the electronic signatures that set a state (ADR 0126) and the holds it opened (ADR
    0127). For a record of a registry entry, its entry's revisions follow, as you're told
    them: one made through a project you can't read says what it set, not who, how or when.

    What happened to it before an import brought it here (ADR 0378) follows the revisions,
    oldest first: the source deployment's audit events about it and its registry entry, as
    ``/entities/{ref}/imported-history`` lists them, each marked "Before it came here", with
    the deployment that recorded it in Source deployment, its ID there in Source event, the
    actor’s recorded name and email in Who and Email, and the details it
    recorded, as recorded, in After. Then what happened here: organization events in
    readable projects, with a blank revision number, and discussion events, each with the
    revision its thread is pinned to and, in After, the thread, anchor and message text of
    that version (ADR 0362). Source deployment and Source event are blank for what happened
    here. Imported revisions name the source deployment and, for readers with access,
    the bundle import ID.
    The record’s other audit events follow, including signature decisions and date
    checks. Person ID identifies the person here. Who, Email and Project are recorded
    labels, blank when unknown. Current columns give today’s labels.
    Anyone who can read the record may download it, and each download is in the audit
    log (``entity.trail_exported``) before its first row is sent, with the record's
    ``revision`` and its entry's ``entry_revision``: the file holds those and the ones
    before them, and nothing made after. No cell starts as a
    formula would (OWASP's CSV injection guidance): one that would starts with a quote."""
    me = caller(request)
    record = resolve.find(me, ref, project)
    entry, readable, curates = _entry_revisions(me, record)
    place = record.owner_project
    name = _file_name(record, readable)
    with transaction.atomic():
        # The file holds the trail as of this event (ADR 0207): the record's and its
        # entry's revisions, read together in one statement, bound what's streamed below,
        # however late it's read.
        bounds = dict(
            Entity.objects.filter(pk__in=[record.pk, record.entry_id]).values_list("pk", "revision")
        )
        upto = bounds[record.pk]
        entry_upto = bounds.get(record.entry_id) if record.entry_id is not None else None
        exported = audit.record(
            "entity.trail_exported",
            actor=me,
            target=record,
            project=place,
            data={"format": "csv", "file": name, "revision": upto, "entry_revision": entry_upto},
        )
    rows = _Trail(me, record, readable)

    def table() -> Iterator[list[Any]]:
        yield COLUMNS
        yield from revisions()
        yield from _imported(record, exported.occurred_at)
        yield from events()

    def revisions() -> Iterator[list[Any]]:
        mine = Revision.objects.filter(entity=record, number__lte=upto)
        yield from rows.of(record, mine, told=None)
        if entry is not None and record.entry is not None and entry_upto is not None:
            yield from rows.of(
                record.entry,
                entry.filter(number__lte=entry_upto),
                told=None if curates else readable,
                of="Registry entry",
            )

    def events() -> Iterator[list[Any]]:
        organization = folders.events(me, record).filter(occurred_at__lte=exported.occurred_at)
        discussion = comments.audit_details(
            comments.audit_events(me, [record.pk]).filter(occurred_at__lte=exported.occurred_at)
        )
        other = (
            records.events(me, record)
            .filter(occurred_at__lte=exported.occurred_at)
            .exclude(action__in=folders.ORGANIZATION_ACTIONS)
            .exclude(pk=exported.pk)
        )
        for category, events in (
            ("Organization", organization),
            ("Discussion", discussion),
            ("Audit", other),
        ):
            found = events.select_related("actor", "agent", "project").order_by("occurred_at", "id")
            with cursors.rows(found, chunk_size=_Trail.BATCH) as scan:
                for event in scan:
                    details = records.details(event)
                    number = details.get("revision")
                    if isinstance(number, int) and number > upto:
                        continue
                    field, before = "", ""
                    if category == "Organization":
                        field = "Folder"
                        before = json.dumps(event.data["before"], ensure_ascii=False)
                        after = event.data["after"]
                    elif category == "Discussion":
                        field = "Comment"
                        after = comments.event_out(event)
                    else:
                        field = details.get("field", "")
                        after = details
                    yield [
                        record.hrid,
                        event.project_name,
                        category,
                        number or "",
                        _utc(event.occurred_at),
                        audit.ACTIONS.get(event.action, event.action),
                        event.actor_name,
                        event.actor_label,
                        VIA.get(event.via, event.via),
                        "",
                        event.agent.client_name if event.agent else event.oauth_client,
                        details.get("reason", ""),
                        field,
                        before,
                        json.dumps(after, ensure_ascii=False),
                        "",
                        "",
                        "",
                        "",
                        "",
                        *_identity(event.actor, event.project.name if event.project else ""),
                        str(event.pk),
                        event.action,
                    ]

    return csvs.streamed(request, csvs.chunks(table()), name)


def _identity(person: User | None, project: str) -> list[str]:
    return [str(person.pk), person.name, person.email, project] if person else ["", "", "", project]


def _imported(record: Entity, upto: dt.datetime) -> Iterator[list[Any]]:
    """The source deployments' events about the record and its registry entry that the
    imports applied by ``upto`` brought (ADR 0378), oldest first, each once: as
    ``/entities/{ref}/imported-history`` lists them, newest first, on its page."""
    from iki_server.bundles.members.audit import deployment, first
    from iki_server.bundles.models import ImportedEvent

    about = [str(record.pk), *([str(record.entry_id)] if record.entry_id else [])]
    events = first(ImportedEvent.objects.filter(target_id__in=about)).filter(
        bundle_import__applied_at__lte=upto
    )
    ordered = events.select_related("actor", "agent", "bundle_import").order_by(
        "occurred_at", "event_id"
    )
    with cursors.rows(ordered, chunk_size=_Trail.BATCH) as scan:
        for e in scan:
            what = audit.ACTIONS.get(e.action, e.action)
            if record.entry_id is not None and e.target_id == str(record.entry_id):
                what += ", on its registry entry"
            reason = e.data.get("reason") if isinstance(e.data, dict) else None
            yield [
                record.hrid,
                e.project_name,
                BEFORE,
                "",
                _utc(e.occurred_at),
                what,
                e.actor_name,
                e.actor_label,
                VIA.get(e.via, e.via),
                "",
                e.agent.client_name if e.agent else "",
                reason if isinstance(reason, str) else "",
                "",
                "",
                json.dumps(e.data, ensure_ascii=False),
                "",
                "",
                deployment(e),
                str(e.event_id),
                "",
                *_identity(e.actor, ""),
                "",
                e.action,
            ]


def _file_name(record: Entity, readable: set[Any]) -> str:
    """``PRT-000001 Kinase Atlas audit trail.csv``: a record of an entry is named for its
    project too, as other projects' records have its ID."""
    place = record.owner_project if record.owner_project_id in readable else None
    words = f"{record.hrid} {place.name}" if record.entry_id and place else record.hrid
    return " ".join(_NOT_IN_A_NAME.sub("_", f"{words} audit trail").split())[:150] + ".csv"


def _value_bytes(value: object) -> int:
    """Charge both sides of a change, including the cells of list and row fields."""
    size = sys.getsizeof(value)
    if isinstance(value, dict):
        return size + sum(sys.getsizeof(k) + _value_bytes(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return size + sum(_value_bytes(v) for v in value)
    return size


class _Trail:
    """The rows of a record's trail, a revision at a time."""

    #: Find references, runs, holds and signatures together. A large revision travels alone.
    BATCH = 200
    CHANGE_BYTES = 2 * 1024 * 1024

    def __init__(self, user: User, record: Entity, readable: set[Any]) -> None:
        self.user = user
        self.record = record
        self.readable = readable
        entity_type = registry.types().get(record.type)
        self.labels: dict[str, Mapping[str, Any]] = (
            {f["name"]: f for f in _type_out(entity_type)["fields"]}
            if entity_type is not None
            else {}
        )

    def of(
        self,
        entity: Entity,
        revisions: Any,  # noqa: ANN401 - a QuerySet of Revision
        *,
        told: set[Any] | None,
        of: str = "Record",
    ) -> Iterator[list[Any]]:
        """``entity``'s revisions as rows: the record's, or its entry's. ``told``, for an
        entry, says which projects' revisions the reader is told who made."""
        fields = (
            shape(entity.type).entry_fields(removed=True)
            if entity.registry_id is not None
            else shape(entity.type).fields(removed=True)
        )
        pinned = pins.pins_of([entity])
        batch: list[tuple[Revision, services.Changes]] = []
        size = 0
        ordered = revisions.select_related("user", "agent", "project").order_by("number")
        with cursors.rows(ordered, chunk_size=self.BATCH) as scan:
            for revision, changes in services.changes_over(entity, scan):
                found = {name: pair for name, pair in changes.items() if name in fields}
                cost = _value_bytes(found)
                if batch and (len(batch) == self.BATCH or size + cost > self.CHANGE_BYTES):
                    yield from self._rows(entity, batch, fields, told, of, pinned)
                    batch = []
                    size = 0
                batch.append((revision, found))
                size += cost
        if batch:
            yield from self._rows(entity, batch, fields, told, of, pinned)

    def _lookups(
        self, fields: Mapping[str, Any], edits: Iterable[services.Changes]
    ) -> tuple[dict[Any, dict[str, Any]], dict[str, Any]]:
        """Resolve both sides of every change as this reader sees them in this project."""
        wanted: dict[str, set[Any]] = {"ref": set(), "file": set(), "person": set()}
        for changes in edits:
            for side in (0, 1):
                values = {name: pair[side] for name, pair in changes.items()}
                for kind, ids in ids_in(fields, values).items():
                    wanted[kind].update(ids)
        owner = self.record.owner_project_id
        refs, files = resolve.lookup(self.user, wanted, projects={owner})
        row = {
            "refs": refs_in(refs, wanted["ref"], owner),
            "files": {str(i): f for i, f in files.items()},
            "people": _people_out(self.user, wanted["person"], self.record),
            "request": None,
        }
        return refs, row

    def _rows(
        self,
        entity: Entity,
        batch: list[tuple[Revision, services.Changes]],
        fields: Mapping[str, Any],
        told: set[Any] | None,
        of: str,
        pinned: Mapping[Any, pins.Pin | None],
    ) -> Iterator[list[Any]]:
        revisions = [revision for revision, _ in batch]
        runs = _runs_of(self.user, revisions)
        imports = _imports_of(self.user, revisions)
        holds = (
            _holds_opened(self.user, self.record, revisions) if entity.pk == self.record.pk else {}
        )
        signed = _signatures(revisions)
        refs, row = self._lookups(fields, (changes for _, changes in batch))
        # In the type's field order, with removed fields last.
        order = {n: i for i, n in enumerate(self.labels)}
        for revision, changes in batch:
            disclosed = told is None or services.discloses(revision, told)
            project = None
            if disclosed and revision_project_id(revision, self.record, self.readable):
                project = (
                    self.record.owner_project if entity.pk == self.record.pk else revision.project
                )
            head = [
                self.record.hrid,
                revision.project_name if project else "",
                of,
                revision.number,
            ]
            if disclosed:
                run = runs.get((revision.entity_id, revision.number))
                head += [
                    _when(revision),
                    _what(entity, revision, pinned),
                    revision.user_name,
                    revision.user_email,
                    VIA.get(revision.via, revision.via),
                    run["hrid"]
                    if run
                    else ("A run in a project you can’t read" if run is not None else ""),
                    revision.agent.client_name if revision.agent else revision.client,
                    revision.reason,
                ]
            else:
                head += ["", KIND.get(revision.kind, revision.kind), UNDISCLOSED]
                head += [""] * 5
            source = (
                imports[revision.bundle_import_id]
                if disclosed and revision.bundle_import_id
                else {}
            )
            tail = [
                " ".join(signed.get(revision.pk, [])) if disclosed else "",
                " ".join(_hold_text(h) for h in holds.get(revision.number, [])),
                source.get("source_deployment", ""),
                "",
                str(source.get("bundle_import") or ""),
                *(
                    _identity(revision.user, project.name if project else "")
                    if disclosed
                    else [""] * 4
                ),
                "",
                "",
            ]
            if not changes:
                yield [*head, "", "", "", *tail]
            for name in sorted(changes, key=lambda n: order.get(n, len(order))):
                f = self.labels.get(name)
                cells = [
                    _cell(f, to_json(fields[name], value, readable_refs=refs), row)
                    for value in changes[name]
                ]
                yield [*head, f["label"] if f else name, *cells, *tail]


def _cell(f: Mapping[str, Any] | None, value: Any, row: Mapping[str, Any]) -> str:  # noqa: ANN401 - JSON
    if f is None:
        # A field since removed from its type: its value as stored.
        return text({"type": "json"}, value, row)
    result = text(f, value, row)
    if f["type"] == "person" and str(value) in row["people"]:
        return f"{result} (current name, {value})"
    return result


def _utc(when: dt.datetime) -> str:
    return when.astimezone(dt.UTC).strftime("%Y-%m-%d %H:%M:%S")


def _when(revision: Revision) -> str:
    return _utc(revision.created_at)


def _what(entity: Entity, revision: Revision, pinned: Mapping[Any, pins.Pin | None]) -> str:
    if revision.kind != RevisionKind.STATE_CHANGED:
        return KIND.get(revision.kind, revision.kind)
    change = services.state_change(entity, revision, pinned=pinned)
    said = f"{change['field']['label']} set to {(change['to'] or {}).get('label', '')}"
    return f"{said}, from {change['from']['label']}" if change["from"] else said


def _signatures(revisions: Iterable[Revision]) -> dict[Any, list[str]]:
    """The signatures that set each revision's state, as people read them, with the reason
    each signer gave; one gone from the database says so."""
    wanted = {i for r in revisions for i in r.signatures or ()}
    if not wanted:
        return {}
    kept = {s.pk: s for s in signing_models.Signature.objects.filter(pk__in=wanted)}
    out: dict[Any, list[str]] = {}
    for revision in revisions:
        for i in revision.signatures or ():
            found = kept.get(i)
            if found is None:
                said = f"Signature {i} is gone from the database: something outside Iki deleted it."
            else:
                document = sig_services.parsed(found)
                said = sig_services.manifestation(document) if document else str(i)
                if reason := document.get("reason"):
                    said += f" Reason: “{reason}”."
            out.setdefault(revision.pk, []).append(said)
    return out


def _hold_text(hold: Mapping[str, Any]) -> str:
    """What a revision added to a rule review (ADR 0127) and how it was reviewed."""
    how = "Saved anyway" if hold["held_by"] is not None else "Found by Iki’s check of its rules"
    through = f", through {hold['agent']}" if hold["agent"] else ""
    said = f"Rule review: {hold['label']}. {hold['message']} {how}{through}: “{hold['reason']}”."
    if hold["entry_revision"] is not None:
        said += f" Registry entry revision {hold['entry_revision']}."
    if hold["reviewer"] is not None and hold["reviewed_at"] is not None:
        who = hold["reviewer"].name or hold["reviewer"].email
        when = _utc(hold["reviewed_at"])
        said += f" Reviewed by {who} (current name) on {when} UTC: “{hold['review_reason']}”."
    else:
        said += " Not reviewed yet."
    return said
