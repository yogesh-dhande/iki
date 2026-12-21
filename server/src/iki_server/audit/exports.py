"""One activity CSV from one database snapshot, kept as a private record export."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import structlog
from django.contrib.postgres.expressions import ArraySubquery
from django.db import transaction
from django.db.models import Func, Q, QuerySet, UUIDField
from django.db.models.functions import Cast
from django.http import QueryDict

from iki_server.accounts.models import User
from iki_server.api import csvs
from iki_server.audit import export_batches, log
from iki_server.audit.filters import FilterForm, filtered, visible_to
from iki_server.audit.models import ActivityBatch, AuditEvent
from iki_server.core import standby_drain
from iki_server.core.postgresql import clock
from iki_server.core.snapshots import snapshot
from iki_server.entities import access, record_exports
from iki_server.entities.models import RecordExport, RecordExportState, Revision
from iki_server.files import storage
from iki_server.org import holds, permissions
from iki_server.org.models import Project, Team
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.web import timezones

logger = structlog.get_logger("iki.activity_exports")

#: The most of a person's files the log lists.
LISTED = 50


def _utc(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def filters_of(made: RecordExport) -> QueryDict:
    query = QueryDict(mutable=True)
    query.update(made.search or {})
    return query


def _selection(
    by: User, form: FilterForm, through: datetime
) -> tuple[QuerySet[AuditEvent], QuerySet[Revision]]:
    events, changes = filtered(form)
    return (
        visible_to(by, events).filter(occurred_at__lte=through),
        changes.filter(created_at__lte=through),
    )


def start(by: User, form: FilterForm) -> RecordExport:
    """Use the request's database clock and resolved calendar days even after queueing."""
    filters = {
        key: str(value.pk if isinstance(value, Project | Team) else value)
        for key, value in form.cleaned_data.items()
        if value
    }
    through = clock.now()
    events, changes = _selection(by, form, through)
    # A bounded probe chooses the existing inline path. Both writers take
    # their selection snapshot after the upload ID has committed.
    left = record_exports.INLINE
    for source in (events, changes):
        left -= len(list(source.order_by().values_list("pk", flat=True)[: left + 1]))
        if left < 0:
            break
    made = RecordExport(
        requested_by=by,
        agent=log.current_agent(),
        via=log.current_via(),
        format=record_exports.ACTIVITY,
        selection="Organization audit log",
        created_at=through,
        search=filters,
        records=[],
        background=left < 0,
        name=f"Organization audit log recorded through {_utc(through).replace(':', '-')}.csv",
    )
    with transaction.atomic():
        if previous := record_exports.submit(made, []):
            return previous
        log.record(
            "audit.export_requested",
            actor=by,
            target=made,
            data={"filters": filters, "through": _utc(through)},
        )
    if not made.background:
        write(made, last=True)
    return made


def _auditor(made: RecordExport) -> User:
    by = User.objects.get(pk=made.requested_by_id)
    if not by.is_active or not permissions.can(by, Action.AUDIT_READ):
        raise Refused("You need the Auditor role to export the audit log.")
    return by


def _check_discussion(by: User, made: RecordExport) -> None:
    source = RecordExport.objects.filter(pk=made.pk)
    targets = source.values_list(Func("references", function="unnest", output_field=UUIDField()))
    visible = access.visible(by).filter(pk__in=targets).values("pk")
    if (
        source.filter(references__isnull=False)
        .exclude(references__contained_by=ArraySubquery(visible))
        .exists()
    ):
        raise Refused("The CSV includes discussion you can no longer read. Ask for a new copy.")


def _pin(made: RecordExport) -> tuple[int, str]:
    with snapshot(writable=True):
        at = _utc(clock.now())
        by = _auditor(made)
        query = filters_of(made)
        zone = timezones.zone_named(query.get("tz"))
        if zone is None or not (form := FilterForm(query, zone=zone)).is_valid():
            raise Refused("Check the audit log filters and ask for the CSV again.")
        events, changes = _selection(by, form, made.created_at)
        pages = export_batches.pin(made, events, changes)
        # Keep distinct discussion targets in PostgreSQL for access checks.
        targets = (
            events.filter(action__startswith="comment.")
            .order_by()
            .values_list(Cast("target_id", UUIDField()), flat=True)
            .distinct()
        )
        RecordExport.objects.filter(pk=made.pk).update(references=ArraySubquery(targets))
        return pages, at


def write(made: RecordExport, *, last: bool) -> str:
    """A fresh selection per attempt. A completed file is private until the final check."""
    selected = ActivityBatch.objects.filter(export=made)
    selected.delete()
    made.state = RecordExportState.WRITING
    made.save(update_fields=["state"])
    made.done = 0
    projects: set[UUID] = set()
    snapshot_at = ""

    def history(pages: int) -> Iterator[AuditEvent]:
        for event in export_batches.read(made, pages):
            if event.project_id:
                projects.add(event.project_id)
            if event.action in log.SPANNING_PROJECTS:
                projects.update(UUID(pk) for pk in event.data.get("projects", []))
            made.done += 1
            yield event

    def content() -> Iterator[bytes]:
        nonlocal snapshot_at
        pages, snapshot_at = _pin(made)
        for line in csvs.lines(rows(history(pages), _utc(made.created_at), snapshot_at)):
            yield line.encode()

    try:
        made.sha256, made.size = record_exports.upload(made, content(), "text/csv; charset=utf-8")
        with transaction.atomic():
            by = _auditor(made)
            _check_discussion(by, made)
            made.projects = sorted(projects)
            made.state = RecordExportState.READY
            made.writer = {"snapshot": snapshot_at}
            made.finished_at = clock.now()
            made.expires_at = made.finished_at + record_exports.KEPT
            made.save(
                update_fields=[
                    "sha256",
                    "size",
                    "done",
                    "projects",
                    "state",
                    "writer",
                    "finished_at",
                    "expires_at",
                ]
            )
            with log.via(made.via):
                log.record(
                    "audit.export_ready",
                    actor=by,
                    target=made,
                    agent=made.agent,
                    data=_details(made),
                )
            selected.delete()
        return str(made.state)
    except Refused as error:
        message = str(error)
    except storage.TooManyPartsError:
        message = "The CSV exceeds 78 GiB. Choose a shorter date range."
    except Exception as error:
        if standby_drain.refusal(error):
            raise
        logger.exception("activity_export_failed", export=str(made.pk))
        if not last:
            selected.delete()
            raise
        message = (
            "The selected activity changed during export. Ask for a new CSV."
            if isinstance(error, export_batches.MissingRowError)
            else record_exports.storage_failure(
                error,
                fallback=(
                    "Something went wrong while writing the file. Export again, "
                    "and tell your administrator if it keeps failing."
                ),
            )
        )
    # Rolling back publication restores the upload receipt in PostgreSQL,
    # but Django keeps the attempted ready state on the Python instance.
    if made.state == RecordExportState.READY:
        made.refresh_from_db(fields=["state", "writer"])
        if made.state == RecordExportState.READY:
            return str(made.state)
    selected.delete()
    return record_exports.failed(made, message)


def _details(made: RecordExport) -> dict[str, object]:
    return {
        "file": made.name,
        "filters": made.search,
        "through": _utc(made.created_at),
        "snapshot": made.writer["snapshot"],
        "count": made.done,
        "size": made.size,
        "sha256": made.sha256,
    }


def kept(by: User, *, but: RecordExport | None = None) -> list[RecordExport]:
    """The files ``by`` can still download, and those asked for in the last week that are
    being prepared or failed, newest first: how they find one again."""
    since = clock.now() - record_exports.KEPT
    found = (
        RecordExport.objects.defer("references")
        .filter(
            Q(state=RecordExportState.READY) | Q(created_at__gte=since),
            requested_by=by,
            format=record_exports.ACTIVITY,
        )
        .exclude(state=RecordExportState.EXPIRED)
        .order_by("-created_at")
    )
    if but is not None:
        found = found.exclude(pk=but.pk)
    return list(found[:LISTED])


def held_past_expiry(made: RecordExport) -> bool:
    return (
        made.state == RecordExportState.READY
        and made.expires_at is not None
        and made.expires_at <= clock.now()
        and holds.on().filter(project_id__in=made.projects).exists()
    )


def download_url(made: RecordExport) -> str:
    """Issue the requester a short-lived URL after rechecking access to discussion."""
    by = made.requested_by
    if made.state != RecordExportState.READY:
        raise Refused("The CSV is not available for download.")
    _check_discussion(by, made)
    link = storage.download_url(
        storage.uri(storage.record_export_key(made.pk)), "", made.name, "text/csv; charset=utf-8"
    )
    log.record("audit.exported", actor=by, target=made, data=_details(made))
    return link


def rows(
    history: Iterator[AuditEvent], recorded_through: str, snapshot_at: str
) -> Iterator[list[object]]:
    yield [
        "Event ID",
        "Time (UTC)",
        "Action",
        "Actor ID",
        "Actor",
        "Through",
        "Target type",
        "Target ID",
        "Target",
        "Project ID",
        "Project",
        "Team ID",
        "Team",
        "Request ID",
        "Client IP",
        "OAuth client",
        "Agent ID",
        "Client ID",
        "Grant",
        "MCP session",
        "Agent software",
        "Agent model",
        "Details",
        "Actor name",
        "Current actor name",
        "Current actor email",
        "Current project",
        "Current team",
        "Recorded through (UTC)",
        "Snapshot (UTC)",
    ]
    for row in history:
        yield [
            row.pk,
            row.occurred_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            row.action,
            row.actor_id,
            row.actor_label,
            row.via,
            row.target_type,
            row.target_id,
            row.target_label,
            row.project_id,
            row.project_name,
            row.team_id,
            row.team_name,
            row.request_id,
            row.client_ip,
            row.oauth_client,
            row.agent_id,
            row.agent.client_id if row.agent else "",
            row.agent.grant if row.agent else None,
            row.agent.session if row.agent else "",
            row.agent.software if row.agent else "",
            row.agent.model if row.agent else "",
            json.dumps(row.data, ensure_ascii=False, sort_keys=True),
            row.actor_name,
            row.actor.name if row.actor else "",
            row.actor.email if row.actor else "",
            row.project.name if row.project else "",
            row.team.name if row.team else "",
            recorded_through,
            snapshot_at,
        ]
