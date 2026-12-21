"""Freeze an inspection selection and issue its readable copies in a background task."""

from __future__ import annotations

import json
import tempfile
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import structlog
from django.db import connection, transaction
from django.db.models import Q
from django.tasks import TaskContext
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.api.problems import Problem
from iki_server.audit import log as audit
from iki_server.bundles import export, exports
from iki_server.bundles.models import BundleExport, ExportState
from iki_server.core import standby_drain
from iki_server.core.snapshots import snapshot
from iki_server.entities import access, comments, notebook_references, services
from iki_server.entities.models import Entity, NotebookCaptureRow, NotebookEdit, Revision
from iki_server.entities.values import shape
from iki_server.files import storage
from iki_server.graph.models import Edge, EdgeKind
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.permissions import Action, can
from iki_server.org.services import Refused
from iki_server.signatures.models import Signature
from iki_server.tasks import task

Kind = Literal["copy", "pack"]
MAX_RECORDS = 1000
MAX_EDGES = 25_000
MAX_COMMENT_EVENTS = 2_000
ATTEMPTS = 4
logger = structlog.get_logger("iki.inspection")


@dataclass(frozen=True)
class Pick:
    record: str
    revision: int | None = None


@dataclass(frozen=True)
class Pin:
    record: str
    revision: int
    entry_revision: int | None = None


def action(kind: Kind) -> Action:
    return Action.PROJECT_EXPORT if kind == "pack" else Action.PROJECT_READ


def start(
    user: User,
    project: Project,
    *,
    kind: Kind,
    records: Sequence[Pick],
    linked: bool,
    reason: str,
) -> BundleExport:
    if not can(user, Action.PROJECT_READ, project) or not can(user, action(kind), project):
        raise Refused("You can't export inspection evidence from this project.")
    if not records or len(records) > MAX_RECORDS:
        raise Refused(f"Pick between 1 and {MAX_RECORDS:,} records.", field="records")
    if (kind == "copy" or linked) and len(records) != 1:
        raise Refused("Pick one record for a readable copy or linked pack.", field="records")
    if kind == "copy" and linked:
        raise Refused("Choose an inspection pack to include linked records.", field="linked")
    reason = reason.strip()
    if not reason:
        raise Refused("Say why you're exporting this evidence.", field="reason")
    with snapshot():
        frozen_at = timezone.now()
        selected, pins, withheld, amendments = _freeze(
            user, project, records, linked=linked, pack=kind == "pack"
        )
        if not pins:
            raise Problem(404, "No selected record can be read in this project.")
        locked_records = [
            str(pk)
            for pk in Entity.objects.filter(
                pk__in={pin.record for pin in pins}, has_been_locked=True
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        ]
        revisions: dict[str, set[int]] = {}
        for pin in pins:
            revisions.setdefault(pin.record, set()).add(pin.revision)
        discussion = comments.frozen_event_ids(user, revisions, frozen_at, MAX_COMMENT_EVENTS + 1)
    limits = permissions.token_limits(user)
    with transaction.atomic():
        _limit_pending(user)
        made = BundleExport.objects.create(
            project=project,
            requested_by=user,
            agent=audit.current_agent(),
            via=audit.current_via(),
            reason=reason,
            selection="Readable copy" if kind == "copy" else "Inspection pack",
            picked=list({uuid.UUID(p.record) for p in pins}),
            inspection={
                "kind": kind,
                "linked": linked,
                "selected": [asdict(p) for p in selected],
                "pins": [asdict(p) for p in pins],
                "amendments": amendments,
                "locked_records": locked_records,
                "comment_events": [str(pk) for pk in discussion[:MAX_COMMENT_EVENTS]],
                "comment_events_limited": len(discussion) > MAX_COMMENT_EVENTS,
                "withheld": withheld,
                "frozen_at": frozen_at.isoformat(),
                "limits": limits.stored() if limits is not None else None,
            },
        )
        audit.record(
            "inspection.export_requested",
            actor=user,
            target=made,
            project=project,
            data={
                "kind": kind,
                "linked": linked,
                "copies": len(pins),
                "withheld": withheld,
                "reason": reason,
            },
        )
        write.enqueue(str(made.pk))
    return made


def _limit_pending(user: User) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"iki-inspection:{user.pk}"],
        )
    if (
        BundleExport.objects.filter(
            requested_by=user,
            inspection__isnull=False,
            state__in=[ExportState.QUEUED, ExportState.WRITING],
        ).count()
        >= 3
    ):
        raise Problem(
            429,
            "Wait for an inspection export to finish before starting another.",
            code="too_many_exports",
            headers={"Retry-After": "60"},
        )


def _picked(user: User, project: Project, ref: str) -> Entity | None:
    # Resolve HRIDs in the chosen project. UUIDs also have to belong to it.
    records = access.visible(user).filter(links__project=project)
    try:
        return records.filter(pk=uuid.UUID(ref)).first()
    except ValueError:
        matches = list(records.filter(hrid=ref.strip().upper()).order_by("pk")[:2])
        return matches[0] if len(matches) == 1 else None


def _freeze(
    user: User, project: Project, records: Sequence[Pick], *, linked: bool, pack: bool
) -> tuple[list[Pin], list[Pin], int, dict[str, dict[str, Any]]]:
    """The records picked, as found; every revision the export holds; how many picked or
    linked records are withheld; and each notebook's amendment chain."""
    from iki_server.entities import notebook_amendments

    amendments: dict[str, dict[str, Any]] = {}
    pending: list[Pin] = []
    withheld = 0
    for pick in dict.fromkeys(records):
        entity = _picked(user, project, pick.record)
        if entity is None:
            withheld += 1
            continue
        if pick.revision is not None and not 0 < pick.revision <= entity.revision:
            raise Refused("Choose a saved revision of the selected record.", field="records")
        pending.append(Pin(str(entity.pk), pick.revision or entity.revision))

    selected = list(dict.fromkeys(pending))
    pins: dict[Pin, None] = {}
    missing: set[str] = set()
    seen: set[Pin] = set()
    walked: set[str] = {pin.record for pin in pending}
    expanded: set[str] = set()
    edges_left = MAX_EDGES
    named: dict[str, set[str]] = {}
    while pending:
        batch = [pin for pin in dict.fromkeys(pending) if pin not in seen]
        pending = []
        seen.update(batch)
        if len(seen) > MAX_RECORDS:
            raise Refused(f"An inspection export can include at most {MAX_RECORDS:,} revisions.")
        readable = {
            str(entity.pk): entity
            for entity in access.visible(user).filter(pk__in={pin.record for pin in batch})
        }
        chains = notebook_amendments.chains(user, readable.values())
        for pk, links in chains.items():
            amendments[str(pk)] = export._json(asdict(links))
        for pin in batch:
            entity = readable.get(pin.record)
            if entity is None or not 0 < pin.revision <= entity.revision:
                missing.add(pin.record)
                continue
            entry = services.entry_at(entity, pin.revision, pin.entry_revision)
            if pin.entry_revision is None and entry is not None:
                signed_entry_revision = (
                    Signature.objects.filter(
                        Q(revision=pin.revision) | Q(pk__in=_carried_ids(entity, pin.revision)),
                        entity=entity,
                        withdrawal__isnull=True,
                        entry_revision__isnull=False,
                    )
                    .order_by("-revision", "-signed_at", "-pk")
                    .values_list("entry_revision", flat=True)
                    .first()
                )
                if signed_entry_revision is not None:
                    entry = entry[0], signed_entry_revision
            pinned = Pin(pin.record, pin.revision, entry[1] if entry else None)
            pins[pinned] = None
            if not pack:
                continue
            values = services.values_at(entity, pinned.revision, pinned.entry_revision)
            if linked:
                named.setdefault(pin.record, set()).update(_mentioned(values))
            pending.extend(_pinned_links(entity, pinned, values))
            if chain := chains.get(entity.pk):
                pending.extend(
                    Pin(str(version.id), version.revision)
                    for version in (chain.amends, chain.amended_by, chain.pending)
                    if version is not None
                )
        frontier = readable.keys() - expanded
        if linked and (frontier or named):
            expanded.update(frontier)
            next_pins, hidden, used = _neighbors(
                user, [readable[pk] for pk in sorted(frontier)], named, walked, edges_left
            )
            named = {}
            pending.extend(next_pins)
            missing.update(hidden)
            edges_left -= used
    return selected, list(pins), withheld + len(missing), amendments


def _carried_ids(entity: Entity, number: int) -> list[uuid.UUID]:
    return (
        Revision.objects.filter(entity=entity, number=number)
        .values_list("signatures", flat=True)
        .first()
        or []
    )


def signed_pins(document: str) -> Iterable[Pin]:
    """The records a signature expressly named, at the revisions its signer reviewed."""
    for evidence in json.loads(document).get("evidence", {}).values():
        for record in evidence["records"]:
            yield Pin(record["id"], record["revision"], record.get("entry_revision"))


def _neighbors(
    user: User, batch: list[Entity], mentions: dict[str, set[str]], walked: set[str], limit: int
) -> tuple[list[Pin], set[str], int]:
    # Registry entry edges are also edges of their records. Backlinks belong to
    # their source, so the graph never even counts one from an unreadable source.
    # A notebook's mentions, record blocks and working table cells (ADR 0335) aren't graph
    # edges but link the same way: an entry to what it names, at the frozen revision, and a
    # record to the readable entries whose latest revision names it.
    readable = access.readable(user)
    frontier = {str(e.pk) for e in batch}
    frontier.update(
        str(pk)
        for pk in access.readable_reference_ids(
            user, {e.entry_id for e in batch if e.entry_id is not None}
        )
    )
    edges = list(
        Edge.objects.filter(
            Q(node_id__in=frontier) | Q(on_id__in=frontier, node_id__in=readable.values("pk"))
        )
        .exclude(kind=EdgeKind.RECORD)
        .order_by("id")
        .values_list("node_id", "on_id", "revision")[: limit + 1]
    )
    captures = list(
        NotebookCaptureRow.objects.filter(
            record_id__in=[uuid.UUID(pk) for pk in frontier],
            capture__entity_id__in=readable.values("pk"),
        )
        .order_by("record_id")
        .values_list("capture__entity_id", "record_id", "revision")[
            : max(0, limit + 1 - len(edges))
        ]
    )
    edges.extend(captures)
    # Only records count: a mention of a file or a run isn't a record withheld.
    mentioned = {target for targets in mentions.values() for target in targets}
    records = {
        str(pk)
        for pk in Entity.objects.filter(pk__in=[uuid.UUID(pk) for pk in mentioned]).values_list(
            "pk", flat=True
        )
    }
    forward = sorted(
        (source, target) for source, targets in mentions.items() for target in targets & records
    )
    writing = notebook_references.mentioning(
        [uuid.UUID(pk) for pk in frontier], max(0, limit + 1 - len(edges) - len(forward))
    )
    writers = set(
        readable.filter(pk__in={writer for writer, _ in writing}).values_list("pk", flat=True)
    )
    edges.extend((writer, target, None) for writer, target in writing if writer in writers)
    if len(edges) + len(forward) > limit:
        raise Refused("This record's linked evidence is too large. Pick a set of records instead.")
    next_ids: set[str] = set()
    named: set[str] = set()
    pinned: set[tuple[str, int]] = set()
    for source, target in forward:
        if target not in walked:
            next_ids.add(target)
        if source != target:
            named.add(target)
    for node, on, number in edges:
        source, target = str(node), str(on)
        neighbor = target if source in frontier else source
        if neighbor not in walked:
            next_ids.add(neighbor)
        if source in frontier and source != target:
            named.add(target)
            if number:
                pinned.add((target, number))
    candidates = next_ids | {pk for pk, _ in pinned}
    walked.update(next_ids)
    available = {
        str(pk): (number, registry_id)
        for pk, number, registry_id in readable.filter(pk__in=candidates).values_list(
            "pk", "revision", "registry_id"
        )
    }
    entries = {pk for pk in next_ids & available.keys() if available[pk][1] is not None}
    records_of_entries = (
        access.visible(user).filter(entry_id__in=[uuid.UUID(pk) for pk in entries]).order_by("pk")
    )
    results = [Pin(pk, available[pk][0]) for pk in sorted((next_ids & available.keys()) - entries)]
    results.extend(
        Pin(str(pk), number)
        for pk, number in records_of_entries.values_list("pk", "revision")[: MAX_RECORDS + 1]
        if str(pk) not in walked
    )
    walked.update(pin.record for pin in results)
    results.extend(
        Pin(pk, number)
        for pk, number in sorted(pinned)
        if pk in available and available[pk][1] is None
    )
    return results, (named & candidates) - available.keys(), len(edges) + len(forward)


def _mentioned(values: dict[str, Any]) -> set[str]:
    """What a notebook revision names: its mentions, record blocks and working table cells.
    A linked pack takes each as it is now, beside any revision a checkpoint pinned."""
    body = values.get("body")
    if not notebook_references.is_document(body):
        return set()
    return {str(reference["record_id"]) for reference in notebook_references.references(body)}


def _pinned_links(entity: Entity, pin: Pin, values: dict[str, Any]) -> Iterable[Pin]:
    for document in (
        Signature.objects.filter(entity=entity, revision__lte=pin.revision)
        .order_by("revision", "signed_at", "pk")
        .values_list("document", flat=True)
    ):
        yield from signed_pins(document)
    # What its signing checkpoint pinned in a notebook's record blocks, working tables
    # and imported files (ADR 0335).
    body = values.get("body")
    if notebook_references.is_document(body):
        for found in notebook_references.pins(body):
            yield Pin(found["record_id"], found["record_revision"], found["entry_revision"])
    for name, definition in shape(entity.type).fields().items():
        if not definition.is_rows or definition.items is None:
            continue
        fields = definition.items.fields
        ref = fields.get("record_id")
        if ref is None or ref.type != "ref" or "record_revision" not in fields:
            continue
        for row in values.get(name) or ():
            if row.get("record_id") and row.get("record_revision"):
                yield Pin(str(row["record_id"]), row["record_revision"], row.get("entry_revision"))
    # Capture rows belong to the checkpoint that first included the submission.
    checkpoint = (
        NotebookEdit.objects.filter(entity=entity, revision__lte=pin.revision)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
    )
    if checkpoint:
        for record, revision, entry_revision in (
            NotebookCaptureRow.objects.filter(capture__entity=entity, edit__lte=checkpoint)
            .order_by("record_id")
            .values_list("record_id", "revision", "entry_revision")
        ):
            yield Pin(str(record), revision, entry_revision)


@task(takes_context=True, max_attempts=ATTEMPTS, long=True)
def write(context: TaskContext[Any, Any], export_id: str) -> str:
    from iki_server.bundles import inspection_evidence

    # The queued task can resume a writer without spending a retry on the drain.
    claimed = BundleExport.objects.filter(
        pk=export_id, state__in=[ExportState.QUEUED, ExportState.WRITING]
    ).update(state=ExportState.WRITING)
    made = BundleExport.objects.select_related("project__team", "agent", "requested_by").get(
        pk=export_id
    )
    if not claimed:
        return made.state
    user = made.requested_by
    plan = made.inspection_plan()
    if plan["limits"] is not None:
        limits = permissions.TokenLimits.restored(plan["limits"])
        if limits is None:
            return exports._failed(made, "The app this was requested through has lost access.")
        permissions.limit_to(user, limits)
    try:
        with tempfile.TemporaryDirectory(prefix="iki-inspection-") as directory:
            work = Path(directory)
            out = work / file_name(made)
            with snapshot():
                if (
                    not user.is_active
                    or not can(user, Action.PROJECT_READ, made.project)
                    or not can(user, action(plan["kind"]), made.project)
                ):
                    raise export.ExportError("You no longer have access to export this evidence.")
                evidence = inspection_evidence.collect(
                    user,
                    [Pin(**pin) for pin in plan["pins"]],
                    datetime.fromisoformat(plan["frozen_at"]),
                    plan["withheld"],
                    locked_records=set(plan.get("locked_records", [])),
                    comment_ids=plan.get("comment_events"),
                    comments_limited=plan.get("comment_events_limited", False),
                    amendments=plan.get("amendments", {}),
                )
            evidence.write(made, out, media_type(made))
            sha256, size = export._digest(out)
            storage.upload_file(out, storage.bundle_key(made.pk), media_type(made))
    except export.ExportError as error:
        return exports._failed(made, str(error))
    except Exception as error:
        if standby_drain.refusal(error):
            raise
        logger.exception("inspection_export_failed", export=export_id)
        if context.attempt >= ATTEMPTS:
            exports._failed(made, "Something went wrong writing the evidence. Try again.")
        raise
    with transaction.atomic():
        now = timezone.now()
        made.state = ExportState.READY
        made.sha256 = sha256
        made.size = size
        made.finished_at = now
        made.expires_at = now + exports.KEPT
        made.references = sorted(evidence.references)
        made.inspection_files = sorted(set(evidence.files) | evidence.mentioned_files)
        made.scanned_blobs = sorted(evidence.included_blobs)
        made.inspection = {
            **plan,
            "audit_projects": sorted(evidence.audit_projects()),
            "mention_runs": sorted(str(pk) for pk in evidence.mentioned_runs),
            "copies": [
                {
                    "record": copy["record"],
                    "revision": copy["revision"],
                    "entry_revision": copy["entry_revision"],
                }
                for record in evidence.records
                for copy in record.copies
            ],
            "verify_with": evidence.verify_with,
            "comment_records": sorted(
                str(record.entity.pk)
                for record in evidence.records
                if any(copy["comments"] for copy in record.copies)
            ),
        }
        made.inspection_result = evidence.summary()
        made.save(
            update_fields=[
                "state",
                "sha256",
                "size",
                "finished_at",
                "expires_at",
                "references",
                "inspection_files",
                "inspection",
                "scanned_blobs",
                "inspection_result",
            ]
        )
        audit.record(
            "inspection.exported",
            actor=user,
            agent=made.agent,
            target=made,
            project=made.project,
            data={"sha256": sha256, "size": size, **made.inspection_result},
        )
    return made.state


def file_name(made: BundleExport) -> str:
    suffix = "copy.pdf" if made.inspection_plan()["kind"] == "copy" else "pack.iki-bundle.tar.gz"
    return f"{made.project.slug}-{made.created_at:%Y%m%d-%H%M%S}-inspection-{suffix}"


def media_type(made: BundleExport) -> str:
    return "application/pdf" if made.inspection_plan()["kind"] == "copy" else exports.MEDIA_TYPE


def download_url(user: User, made: BundleExport) -> str:
    from iki_server.files.scan_state import statuses_for_blobs
    from iki_server.runs.services import visible_runs

    if made.state != ExportState.READY:
        raise Refused("The inspection export is unavailable or has expired.")
    if made.references is None or made.inspection_files is None or made.scanned_blobs is None:
        raise Refused("This export is missing its access checks. Export again.")
    if not access.all_references_readable(user, made.references):
        raise Refused("You no longer have access to the complete export.")
    if set(
        access.readable_files(user)
        .filter(pk__in=made.inspection_files)
        .values_list("pk", flat=True)
    ) != set(made.inspection_files):
        raise Refused("You no longer have access to the complete export.")
    comment_records = made.inspection_plan().get("comment_records", [])
    if access.visible(user).filter(pk__in=comment_records).count() != len(comment_records):
        raise Refused("You no longer have access to the complete export.")
    mention_runs = made.inspection_plan().get("mention_runs", [])
    if visible_runs(user).filter(pk__in=mention_runs).count() != len(mention_runs):
        raise Refused("You no longer have access to the complete export.")
    audit_projects = made.inspection_plan().get("audit_projects", [])
    if audit_projects and (
        access.readable_projects(user).filter(pk__in=audit_projects).count() != len(audit_projects)
    ):
        raise Refused("You no longer have access to the complete export.")
    for scan in statuses_for_blobs(made.scanned_blobs).values():
        scan.require_usable()
    audit.record(
        "inspection.downloaded",
        actor=user,
        target=made,
        project=made.project,
        data={"sha256": made.sha256},
    )
    return storage.download_url(
        storage.uri(storage.bundle_key(made.pk)), "", file_name(made), media_type(made)
    )
