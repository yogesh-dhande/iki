"""Moves: one deployment's work going to another, project by project (ADR 0380).

**Where it's from.** An Org Admin who is the Admin of every project starts a move. In the
same transaction the deployment goes read-only, naming the move, so what's exported is what
stays: every write waits for the move to end. A whole-project bundle (ADR 0378) is written
for each project but a sample's (ADR 0360). Once they're all written, the move's manifest is
signed with the deployment's bundle key: its ID, the deployment's ID and label, each
project's bundle by SHA-256, and the order they're applied in, worked out from what each
project refers to of the others. The deployment stays read-only until an Org Admin ends
the move, with what the other deployment reported it applied, or abandons it.

**Where it goes.** An Org Admin imports the move: Iki checks the manifest's signature
against the key it trusts for the source (ADR 0096), makes a project for each (or finds the
one an earlier import of it went into) and starts an import of its bundle. Each is planned
as an import is, except that what it refers to in the move's other projects isn't missing:
it arrives with the move. The admin reviews the plans together and applies them, with the
plans' token. Projects are applied in the manifest's order, each all or nothing, and a group
of projects that refer to each other together, in one transaction. One that stops, for a
conflict or a change since its review, stops what needs it, not the rest. Retrying plans
again what isn't applied; what is stays.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import structlog
from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.bundles import exports, imports, members
from iki_server.bundles import people as bundle_people
from iki_server.bundles import signing as bundle_signing
from iki_server.bundles.models import (
    OPEN_MOVE_STATES,
    BundleExport,
    BundleImport,
    ExportState,
    ImportEntity,
    ImportPerson,
    ImportState,
    Move,
    MoveProject,
    MoveProjectState,
    OutgoingMove,
    OutgoingMoveProject,
    OutgoingMoveState,
)
from iki_server.bundles.review import Settled
from iki_server.core import identity, read_only
from iki_server.entities.models import Entity
from iki_server.org.models import Project, Team
from iki_server.org.permissions import Action, can, forget, principals
from iki_server.org.services import Refused
from iki_server.tasks import maintenance, ownership, task
from iki_spec import releases, schemas
from iki_spec.bundles import keys, reading

logger = structlog.get_logger("iki.bundles")

#: How many records' owners are looked up at once.
BATCH = 5000


# --- Where it's from ---------------------------------------------------------------------------


def start(by: User, *, reason: str) -> OutgoingMove:
    """Starts moving this deployment's work: read-only from now, and a bundle of each project
    but a sample's, written in the background."""
    if not can(by, Action.ORG_MANAGE):
        raise Refused("Moving this deployment's work needs an Org Admin.")
    reason = reason.strip()
    if not reason:
        raise Refused("Say why the work moves: the move and the audit log keep it.", field="reason")
    if not settings.IKI_BUNDLE_SIGNING_KEY:
        raise Refused(
            "This deployment has no bundle signing key, so it can't export: set "
            "IKI_BUNDLE_SIGNING_KEY (make one with `iki-server bundle_key`)."
        )
    with transaction.atomic():
        move = OutgoingMove(
            started_by=by,
            agent=audit.current_agent(),
            via=audit.current_via(),
            reason=reason,
        )
        move.read_only_reason = (
            f"This deployment's work is moving to another (move {move.pk}, started by "
            f"{by.name or by.email}): {reason}"
        )[:900] + ". It stays read-only until an Org Admin ends or abandons the move."
        try:
            read_only.enter(move.read_only_reason, actor=by, data={"move": str(move.pk)})
        except read_only.AlreadyReadOnlyError as already:
            raise Refused(
                f"Iki is read-only already ({already}): a move starts only when it isn't."
            ) from None
        # Roles may have changed while we waited for admitted writers to finish.
        for principal in principals(by):
            principal.refresh_from_db(fields=["is_active"])
        forget(by)
        moving, move.skipped = _inventory(by)
        move.save(force_insert=True)
        for project in moving:
            made = exports.start(
                by,
                project,
                reason=f"Moving this deployment's work (move {move.pk}): {reason}",
                whole_project=True,
            )
            OutgoingMoveProject.objects.create(move=move, project=project, export=made)
        audit.record(
            "move.started",
            actor=by,
            target=move,
            data={
                "move": str(move.pk),
                "reason": reason,
                "projects": [str(p.pk) for p in moving],
                "skipped": move.skipped,
            },
        )
    return move


def _inventory(by: User) -> tuple[list[Project], list[dict[str, str]]]:
    """List the projects and check authority under the move's exclusive fence."""
    from iki_server import samples

    if not can(by, Action.ORG_MANAGE):
        raise Refused("Moving this deployment's work needs an Org Admin.")
    moving, skipped = [], []
    for project in Project.objects.select_related("team").order_by("team__name", "name"):
        if samples.is_sample(project):
            skipped.append({"id": str(project.pk), "name": project.name, "why": "sample"})
        else:
            moving.append(project)
    if not moving:
        raise Refused("There's nothing to move: this deployment has no projects but samples.")
    if missing := [p.name for p in moving if not can(by, Action.PROJECT_EXPORT, p)]:
        named = ", ".join(missing[:5]) + (
            f" and {len(missing) - 5:,} more" if len(missing) > 5 else ""
        )
        raise Refused(
            f"Moving every project needs its Admin role, and you aren't the Admin of {named}. "
            "An Org Admin can add themselves to a project's members as its Admin first."
        )
    return moving, skipped


def export_finished(export_id: uuid.UUID) -> None:
    """Called once a bundle is written or fails: once every bundle of its move is written,
    the move's manifest is signed. A move's bundles are kept until it ends."""
    found = OutgoingMoveProject.objects.filter(export_id=export_id).first()
    if found is None:
        return
    with transaction.atomic():
        move = OutgoingMove.objects.select_for_update().get(pk=found.move_id)
        BundleExport.objects.filter(pk=export_id).update(expires_at=None)
        if move.state != OutgoingMoveState.EXPORTING:
            return
        made = list(BundleExport.objects.filter(move__move=move).select_related("project__team"))
        if failed := [e for e in made if e.state == ExportState.FAILED]:
            move.state = OutgoingMoveState.FAILED
            move.error = f"{failed[0].project.name}'s bundle couldn't be written: {failed[0].error}"
            move.save(update_fields=["state", "error"])
            audit.record("move.failed", target=move, data={"move": str(move.pk), "why": move.error})
            return
        if all(e.state == ExportState.READY for e in made):
            _seal(move, made)


def _seal(move: OutgoingMove, made: list[BundleExport]) -> None:
    projects = {e.project_id: e for e in made}
    refers = {pk: _refers_to(e, projects.keys()) for pk, e in projects.items()}
    joins = {pk: _joins(e.project, projects.keys()) for pk, e in projects.items()}
    depends = {pk: sorted(set(refers[pk]) | joins[pk], key=str) for pk in projects}
    order = order_of(
        {pk: set(d) for pk, d in depends.items()},
        {pk: e.project.name for pk, e in projects.items()},
    )
    here = identity.current()
    signing, created_at = bundle_signing.key()
    manifest: dict[str, Any] = {
        "apiVersion": "iki/v1",
        "kind": "Move",
        "id": str(move.pk),
        "created_at": created_at.isoformat(),
        "source": {
            "deployment": here.name,
            "deployment_id": here.id,
            "label": here.label,
            "url": settings.IKI_PUBLIC_URL,
            "iki": releases.iki(),
            "key": keys.public_text(signing),
        },
        "started_by": {"name": move.started_by.name[:200], "email": move.started_by.email},
        "reason": move.reason[:2000],
        "projects": [
            {
                "id": str(pk),
                "name": e.project.name,
                "slug": e.project.slug,
                "team": e.project.team.name,
                "archived": e.project.is_archived,
                "regulated": e.project.regulated,
                "bundle": {
                    "file": exports.file_name(e),
                    "sha256": e.sha256,
                    "size": e.size,
                },
                "depends_on": [str(d) for d in depends[pk]],
                "refers_to": {
                    str(other): sorted(str(i) for i in ids) for other, ids in refers[pk].items()
                },
            }
            for group in order
            for pk in group
            for e in [projects[pk]]
        ],
        "order": [[str(pk) for pk in group] for group in order],
        "skipped": move.skipped,
    }
    issues = schemas.check("move", manifest)
    if issues:  # pragma: no cover - what's written here is checked by its tests
        raise RuntimeError(f"The move manifest isn't valid: {issues[0].message}")
    text = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
    move.manifest = text
    move.signature = keys.sign(signing, text)
    move.state = OutgoingMoveState.READY
    move.sealed_at = timezone.now()
    move.save(update_fields=["manifest", "signature", "state", "sealed_at"])
    audit.record(
        "move.ready",
        target=move,
        data={
            "move": str(move.pk),
            "manifest_sha256": hashlib.sha256(text).hexdigest(),
            "key": manifest["source"]["key"],
            "order": manifest["order"],
        },
    )


def _refers_to(made: BundleExport, moving: Iterable[uuid.UUID]) -> dict[uuid.UUID, set[uuid.UUID]]:
    """The records of the move's other projects that the project's bundle refers to: what
    it needs, by the project that owns it."""
    others = set(moving) - {made.project_id}
    found: dict[uuid.UUID, set[uuid.UUID]] = {}
    references = list(made.references or [])
    for start_at in range(0, len(references), BATCH):
        for pk, owner in Entity.objects.filter(
            pk__in=references[start_at : start_at + BATCH], owner_project__in=others
        ).values_list("pk", "owner_project_id"):
            found.setdefault(owner, set()).add(pk)
    return found


def _joins(project: Project, moving: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """The move's other projects that a member's rows join this one to (ADR 0380)."""
    others = set(moving) - {project.pk}
    out: set[uuid.UUID] = set()
    for member in members.registered():
        if member.joins is not None:
            out |= set(member.joins(project)) & others
    return out


def order_of(
    depends: Mapping[uuid.UUID, set[uuid.UUID]], names: Mapping[uuid.UUID, str]
) -> list[list[uuid.UUID]]:
    """The groups projects are applied in: each project after those it depends on, and
    projects that depend on each other, directly or through others (a strongly connected
    component), one group. Ties go by name, so the order is the same every time."""
    index: dict[uuid.UUID, int] = {}
    low: dict[uuid.UUID, int] = {}
    stack: list[uuid.UUID] = []
    on_stack: set[uuid.UUID] = set()
    groups: list[list[uuid.UUID]] = []

    def key(pk: uuid.UUID) -> tuple[str, str]:
        return names.get(pk, ""), str(pk)

    def visit(root: uuid.UUID) -> None:
        # Tarjan's algorithm, iteratively: a whole lab's projects may chain deeply.
        work = [(root, iter(sorted(depends.get(root, ()), key=key)))]
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        while work:
            node, edges = work[-1]
            advanced = False
            for nxt in edges:
                if nxt not in depends:
                    continue
                if nxt not in index:
                    index[nxt] = low[nxt] = len(index)
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(depends.get(nxt, ()), key=key))))
                    advanced = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                group = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    group.append(member)
                    if member == node:
                        break
                groups.append(sorted(group, key=key))

    for pk in sorted(depends, key=key):
        if pk not in index:
            visit(pk)
    # Tarjan's finds a component after every component it depends on.
    return groups


def end(by: User, move: OutgoingMove, *, reason: str, receipt: Mapping[str, Any]) -> OutgoingMove:
    """Ends the move once the other deployment applied it all, as its receipt says: this
    deployment leaves read-only, and the move's bundles are kept their week from now."""
    if not can(by, Action.ORG_MANAGE):
        raise Refused("Ending a move needs an Org Admin.")
    reason = reason.strip()
    if not reason:
        raise Refused("Say why you're ending the move: the audit log keeps it.", field="reason")
    with transaction.atomic():
        locked = OutgoingMove.objects.select_for_update().get(pk=move.pk)
        if locked.state != OutgoingMoveState.READY:
            raise Refused(
                f"It's {locked.get_state_display().lower()}: only a move whose bundles are all "
                "written can end. Abandon it instead."
            )
        _check_receipt(locked, receipt)
        return _finish(by, locked, OutgoingMoveState.ENDED, reason, dict(receipt))


def abandon(by: User, move: OutgoingMove, *, reason: str) -> OutgoingMove:
    """Abandons the move: this deployment leaves read-only, and keeps its work."""
    if not can(by, Action.ORG_MANAGE):
        raise Refused("Abandoning a move needs an Org Admin.")
    reason = reason.strip()
    if not reason:
        raise Refused("Say why you're abandoning the move: the audit log keeps it.", field="reason")
    with transaction.atomic():
        locked = OutgoingMove.objects.select_for_update().get(pk=move.pk)
        if locked.state not in OPEN_MOVE_STATES:
            raise Refused(f"It's {locked.get_state_display().lower()} already.")
        return _finish(by, locked, OutgoingMoveState.ABANDONED, reason, {})


def _finish(
    by: User, move: OutgoingMove, state: str, reason: str, receipt: dict[str, Any]
) -> OutgoingMove:
    lifted = read_only.leave(move.read_only_reason, actor=by, data={"move": str(move.pk)})
    move.state = state
    move.finished_by = by
    move.finished_at = timezone.now()
    move.finish_reason = reason
    move.receipt = receipt
    move.save(update_fields=["state", "finished_by", "finished_at", "finish_reason", "receipt"])
    BundleExport.objects.filter(move__move=move, state=ExportState.READY).update(
        expires_at=timezone.now() + exports.KEPT
    )
    audit.record(
        "move.ended" if state == OutgoingMoveState.ENDED else "move.abandoned",
        actor=by,
        target=move,
        data={
            "move": str(move.pk),
            "reason": reason,
            # An operator who changed read-only's reason since keeps it as they left it.
            "read_only_lifted": lifted,
            **({"receipt": receipt} if receipt else {}),
        },
    )
    return move


def _check_receipt(move: OutgoingMove, receipt: Mapping[str, Any]) -> None:
    """The other deployment's receipt is this move's, complete, with every bundle as written."""
    manifest = json.loads(bytes(move.manifest or b"{}"))
    if receipt.get("kind") != "MoveReceipt" or receipt.get("move") != str(move.pk):
        raise Refused(
            "That receipt isn't this move's: give the one `iki move status` printed "
            "where it was imported.",
            field="receipt",
        )
    if receipt.get("source_deployment") != manifest["source"]["deployment_id"]:
        raise Refused("That receipt is of a move from another deployment.", field="receipt")
    if not receipt.get("complete"):
        raise Refused(
            "The other deployment hasn't applied every project yet: end the move once it "
            "has, or abandon it.",
            field="receipt",
        )
    written = {p["id"]: p["bundle"]["sha256"] for p in manifest["projects"]}
    applied = {
        str(p.get("source_project")): str(p.get("sha256"))
        for p in receipt.get("projects") or []
        if isinstance(p, Mapping)
    }
    if applied != written:
        raise Refused(
            "The receipt doesn't list every project of the move with its bundle as written here.",
            field="receipt",
        )


def signed_manifest(move: OutgoingMove) -> tuple[bytes, bytes]:
    if move.manifest is None or move.signature is None:
        raise Refused("Its bundles aren't all written yet: its manifest is signed once they are.")
    return bytes(move.manifest), bytes(move.signature)


# --- Where it goes -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Received:
    move: Move
    #: The imports whose archive is to be sent: new ones, and those to send again.
    uploading: list[BundleImport]


def receive(
    by: User,
    *,
    manifest: bytes,
    signature: str,
    team: Team,
    names: Mapping[str, str] | None = None,
    people_mapping: Mapping[str, str] | None = None,
) -> Received:
    """Takes a move here, or resumes it: its manifest is checked, a project made or found for
    each of its projects, and an import of each started, whose archive is to be sent."""
    if not can(by, Action.ORG_MANAGE):
        raise Refused("Importing a move needs an Org Admin.")
    try:
        raw = base64.b64decode(signature, validate=True)
        document = json.loads(manifest)
    except (binascii.Error, ValueError):
        raise Refused("That isn't a move manifest and its signature.", field="manifest") from None
    if not isinstance(document, dict) or document.get("kind") != "Move":
        raise Refused("That isn't a move manifest (move.json).", field="manifest")
    if issues := schemas.check("move", document):
        raise Refused(f"The move manifest isn't valid: {issues[0].message}", field="manifest")
    source = document["source"]
    if not keys.verify(source["key"], raw, manifest):
        raise Refused(
            "The manifest's signature doesn't match it: it was changed after it was signed.",
            field="signature",
        )
    trusted_as = reading.trusted_as(source, settings.IKI_BUNDLE_TRUSTED_KEYS)
    if trusted_as is None:
        raise Refused(imports.untrusted(source), field="manifest")
    if source["deployment_id"] == identity.deployment_id():
        raise Refused("It's a move of this deployment's own work: import it elsewhere.")
    names = dict(names or {})
    mapping = _mapping_of(by, people_mapping)
    with transaction.atomic():
        move = Move.objects.select_for_update().filter(pk=document["id"]).first()
        if move is not None:
            if bytes(move.manifest) != manifest:
                raise Refused("A move with this ID was imported here from another manifest.")
            return Received(move, _resume(by, move))
        if not can(by, Action.PROJECT_CREATE, team):
            raise Refused(
                f"Making the move's projects in {team.name} needs you to be one of its members."
            )
        move = Move.objects.create(
            id=document["id"],
            source={
                **source,
                "started_by": document["started_by"],
                "reason": document["reason"],
                "created_at": document["created_at"],
                "skipped": document["skipped"],
            },
            source_deployment=source["deployment_id"],
            trusted_as=trusted_as,
            manifest=manifest,
            signature=raw,
            team=team,
            requested_by=by,
            agent=audit.current_agent(),
            via=audit.current_via(),
            people_mapping=mapping,
        )
        groups = {pk: n for n, group in enumerate(document["order"]) for pk in group}
        uploading = []
        for position, line in enumerate(document["projects"]):
            project = _project_for(by, move, line, team, names.get(line["slug"]))
            made = _start_import(by, project, line, mapping)
            MoveProject.objects.create(
                move=move,
                source_project=line["id"],
                name=line["name"],
                slug=line["slug"],
                depends_on=line["depends_on"],
                position=position,
                group=groups[line["id"]],
                sha256=line["bundle"]["sha256"],
                size=line["bundle"]["size"],
                project=project,
                bundle_import=made,
            )
            uploading.append(made)
        audit.record(
            "move.import_started",
            actor=by,
            target=move,
            team=team,
            data={
                "move": str(move.pk),
                "source": source["label"],
                "source_deployment": source["deployment_id"],
                "projects": [p["id"] for p in document["projects"]],
                **(
                    {"people_mapping": move.people_mapping.get("name", "")}
                    if move.people_mapping
                    else {}
                ),
            },
        )
    return Received(move, uploading)


def _project_for(
    by: User, move: Move, line: Mapping[str, Any], team: Team, renamed: str | None
) -> Project:
    """The project an earlier import of the same project, from the same deployment, went
    into; or a new one in ``team``, named as it was there, or as the admin renames it."""
    earlier = (
        BundleImport.objects.filter(
            state=ImportState.APPLIED,
            source_deployment=move.source_deployment,
            source__project__id=line["id"],
        )
        .select_related("project")
        .order_by("-applied_at", "-pk")
        .first()
    )
    if earlier is not None:
        if not can(by, Action.PROJECT_IMPORT, earlier.project):
            raise Refused(
                f"{line['name']} was imported here before, into {earlier.project.name}: "
                "importing into it again needs an Org Admin who is also its Admin."
            )
        return earlier.project
    from iki_server.org.services import create_project

    name = (renamed or line["name"]).strip()
    try:
        return create_project(
            team,
            name,
            f"Moved from {move.source['label']} (move {move.pk}).",
            by=by,
        )
    except Refused as error:
        raise Refused(
            f"{error} Rename it here with --name {line['slug']}=NEW-NAME, or import the move "
            "into another team.",
            field="names",
        ) from None


def _mapping_of(by: User, given: Mapping[str, str] | None) -> dict[str, Any]:
    """The move's reviewed email mapping (ADR 0382), as each of its imports keeps it."""
    if not given:
        return {}
    try:
        return bundle_people.mapping_of(by, given["csv"], name=given.get("name", ""))
    except Refused as error:
        raise Refused(str(error), field="people_mapping/csv") from None


def _start_import(
    by: User, project: Project, line: Mapping[str, Any], mapping: dict[str, Any]
) -> BundleImport:
    """An import of one of the move's projects, with the move's mapping: one reviewed mapping
    says who the source's people are here across the whole move (ADR 0380)."""
    made = imports.start(
        by,
        project,
        name=line["bundle"]["file"],
        size=line["bundle"]["size"],
        sha256=line["bundle"]["sha256"],
    )
    if mapping:
        made.people_mapping = mapping
        made.save(update_fields=["people_mapping"])
    return made


#: An import whose archive is gone or never arrived: sending it again needs a new import.
_LOST = (ImportState.REFUSED, ImportState.DISCARDED)


def _resume(by: User, move: Move) -> list[BundleImport]:
    """Each project not applied is planned again, and an import is started again for one
    whose archive didn't arrive or was refused: the archives to send again."""
    if move.abandoned_at is not None:
        raise Refused("This move was abandoned here.")
    if move.projects.filter(bundle_import__state=ImportState.APPLYING).exists():
        raise Refused("It's being applied: retry once it stops.")
    _settle_committed(move)
    move.task_id = None
    move.save(update_fields=["task_id"])
    uploading = []
    attempts = []
    rows = move.projects.select_for_update(of=("self",)).select_related(
        "bundle_import__upload", "project"
    )
    for row in rows:
        if row.state == MoveProjectState.APPLIED:
            continue
        made = row.bundle_import
        state = imports.state_of(made)[0] if made is not None else ImportState.DISCARDED
        if (
            made is None
            or state in _LOST
            or (made.state == ImportState.UPLOADING and state == ImportState.FAILED)
        ):
            if made is not None and made.state not in _LOST:
                imports.discard(by, made)
            row.bundle_import = _start_import(
                by, row.project, _line(move, row.source_project), move.people_mapping
            )
            uploading.append(row.bundle_import)
        elif made.state == ImportState.UPLOADING:
            uploading.append(made)
        elif made.state in (ImportState.PLANNED, ImportState.FAILED):
            BundleImport.objects.filter(pk=made.pk).update(state=ImportState.PLANNING)
            imports.queue_plan(made)
        row.state = MoveProjectState.PENDING
        row.save(update_fields=["bundle_import", "state"])
        attempts.append(
            {
                "project": str(row.project_id),
                "previous": str(made.pk) if made else None,
                "import": str(row.bundle_import_id),
            }
        )
    if attempts:
        audit.record(
            "move.retried", actor=by, target=move, team=move.team, data={"projects": attempts}
        )
    return uploading


def _line(move: Move, source_project: uuid.UUID) -> dict[str, Any]:
    """The manifest's line of one of its projects."""
    document = _parsed(bytes(move.manifest))
    return next(p for p in document["projects"] if p["id"] == str(source_project))


@lru_cache(maxsize=8)
def _parsed(text: bytes) -> dict[str, Any]:
    """A manifest, read once: a plan reads it for each of the move's projects."""
    parsed: dict[str, Any] = json.loads(text)
    return parsed


def set_mapping(by: User, move: Move, text: str | None, *, name: str = "") -> Move:
    """Gives the move a reviewed email mapping (ADR 0382), replacing any it had, or takes it
    away (``text`` None): the mapping of every project's import not applied yet, each planned
    again with it. So a review of the move's plans before it can't be applied: their token
    changes."""
    if not can(by, Action.ORG_MANAGE):
        raise Refused("Changing who a move's people are needs an Org Admin.")
    mapping = bundle_people.mapping_of(by, text, name=name) if text is not None else {}
    with transaction.atomic():
        locked = Move.objects.select_for_update().get(pk=move.pk)
        state = state_of(locked)
        if state in ("applying", "complete", "abandoned"):
            raise Refused(
                f"It's {state}: who its people are can be changed only while its plans are "
                "being made or reviewed."
            )
        locked.people_mapping = mapping
        locked.save(update_fields=["people_mapping"])
        rows = locked.projects.exclude(state=MoveProjectState.APPLIED).exclude(
            bundle_import__isnull=True
        )
        for made in (
            BundleImport.objects.select_for_update(of=("self",))
            .filter(pk__in=rows.values("bundle_import_id"))
            .select_related("project")
        ):
            if made.state in (ImportState.PLANNED, ImportState.FAILED):
                bundle_people.remap(by, made, mapping)
            elif made.state in (ImportState.UPLOADING, ImportState.PLANNING):
                # Its plan, made once its archive is here, or being made now, reads it then:
                # planning takes the import's lock first.
                made.people_mapping = mapping
                made.save(update_fields=["people_mapping"])
        audit.record(
            "move.people_mapped",
            actor=by,
            target=locked,
            team=locked.team,
            data={
                "move": str(locked.pk),
                "name": name if mapping else "",
                "entries": [
                    {"source": e["source"], "target": e["target"]}
                    for e in mapping.get("entries", [])
                ],
            },
        )
    return locked


def retry(by: User, move: Move) -> Received:
    """Plans again what isn't applied, keeping what is."""
    if not can(by, Action.ORG_MANAGE):
        raise Refused("Retrying a move needs an Org Admin.")
    with transaction.atomic():
        locked = Move.objects.select_for_update().get(pk=move.pk)
        return Received(locked, _resume(by, locked))


# Planning and applying ---------------------------------------------------------------------


def regulated_source(row: MoveProject) -> bool:
    """Earlier manifests have no project-wide setting."""
    return bool(_line(row.move, row.source_project).get("regulated"))


def preserve_regulation(made: BundleImport) -> None:
    """Keep a moving project's protection, within the import's transaction."""
    from iki_server.org.services import can_change_regulated, set_project_regulated

    row = MoveProject.objects.select_related("move").get(bundle_import=made)
    if regulated_source(row) and not made.project.regulated:
        if made.applied_by is None or not can_change_regulated(made.project, made.applied_by):
            raise Refused("A project Admin must confirm the move of a regulated project.")
        set_project_regulated(made.project, True, by=made.applied_by, reason=made.reason)


def arriving(made: BundleImport) -> frozenset[str]:
    """For an import of a move's project: the records of the move's other projects it refers
    to, which arrive with the move, so its plan doesn't count them missing."""
    row = MoveProject.objects.filter(bundle_import=made).select_related("move").first()
    if row is None:
        return frozenset()
    line = _line(row.move, row.source_project)
    return frozenset(i for ids in line["refers_to"].values() for i in ids)


def settling(made: BundleImport) -> Settled | None:
    """What the move's projects applied before this one's import brought here, which its
    plan's differences from its review may be explained by."""
    row = MoveProject.objects.filter(bundle_import=made).first()
    if row is None:
        return None
    applied = BundleImport.objects.filter(
        move_project__move_id=row.move_id, state=ImportState.APPLIED
    ).exclude(pk=made.pk)
    entities = ImportEntity.objects.filter(bundle_import__in=applied)
    # Only what this import's plan names: a whole lab's records needn't be read.
    outside = list(made.plan.get("members", {}).get("outside", {}))
    mine = ImportPerson.objects.filter(bundle_import=made).values_list("source_id", flat=True)
    people = dict(
        ImportPerson.objects.filter(
            bundle_import__in=applied, user__isnull=False, source_id__in=mine
        )
        .order_by("-bundle_import__applied_at", "-pk")
        .values_list("source_id", "user_id")
    )
    entries: set[str] = set()
    for plan in applied.values_list("plan", flat=True):
        entries |= set((plan or {}).get("members", {}).get("entries", {}))
    return Settled(
        entities=frozenset(
            str(e)
            for e in entities.filter(entity_id__in=outside).values_list("entity_id", flat=True)
        ),
        people=people,
        entries=frozenset(entries),
        entries_here=frozenset(
            e
            for e in entities.filter(registers=True).values_list("entry_id", flat=True)
            if e is not None
        ),
    )


def token(move: Move) -> str | None:
    """What a review of the move's plans confirms: each import not applied, at its plan's
    revision. None until every one is planned."""
    rows = list(move.projects.select_related("bundle_import"))
    parts = []
    for row in rows:
        if row.state == MoveProjectState.APPLIED:
            continue
        made = row.bundle_import
        if made is None or made.state not in (ImportState.PLANNED, ImportState.FAILED):
            return None
        if made.planned_at is None:
            return None
        parts.append(f"{made.pk}@{made.planned_at.isoformat()}")
    if not parts:
        return None
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


class StaleReview(Refused):
    """The review confirmed isn't of the move's plans as they are now."""


def apply(by: User, move: Move, *, reason: str, reviewed: str) -> Move:
    """Applies the move's plans, as reviewed: ``reviewed`` is their :func:`token`. Each that
    can be applied is confirmed now; a task applies them in the manifest's order."""
    if not can(by, Action.ORG_MANAGE):
        raise Refused("Applying a move needs an Org Admin.")
    reason = reason.strip()
    if not reason:
        raise Refused(
            "Say why you're applying it: the move and the audit log keep it.", field="reason"
        )
    with transaction.atomic():
        locked = Move.objects.select_for_update().get(pk=move.pk)
        rows = list(
            locked.projects.select_related("bundle_import__upload", "project").select_for_update(
                of=("self",)
            )
        )
        if locked.abandoned_at is not None:
            raise Refused("This move was abandoned here.")
        if all(r.state == MoveProjectState.APPLIED for r in rows):
            raise Refused("Every project of it is applied already.")
        current = token(locked)
        if current is None:
            raise Refused("Its projects aren't all planned yet: review them once they are.")
        if current != reviewed:
            raise StaleReview(
                "A plan changed since you reviewed them. Review the move's plans again, then "
                "apply them with the new plans' token."
            )
        locked.confirmation = audit.record(
            "move.confirmed",
            actor=by,
            target=locked,
            team=locked.team,
            data={"plan": reviewed, "reason": reason},
        )
        locked.task_id = uuid.UUID(apply_move.enqueue(str(locked.pk)).id)
        for row in rows:
            made = row.bundle_import
            if row.state == MoveProjectState.APPLIED or made is None:
                continue
            if not made.plan.get("applicable"):
                row.state = MoveProjectState.FAILED
                row.why = "Its plan can't be applied: " + " ".join(made.plan.get("problems", []))
                row.save(update_fields=["state", "why"])
                continue
            row.state = MoveProjectState.PENDING
            row.why = ""
            row.save(update_fields=["state", "why"])
            made.task_id = locked.task_id
            made.state = ImportState.APPLYING
            made.confirmation = locked.confirmation
            made.applied_by = by
            made.reason = reason
            made.error = ""
            made.save(
                update_fields=["state", "task_id", "confirmation", "applied_by", "reason", "error"]
            )
        locked.applied_by = by
        locked.reason = reason
        locked.save(update_fields=["task_id", "confirmation", "applied_by", "reason"])
    return locked


@task(long=True, max_attempts=3)
def apply_move(move_id: str) -> str:
    """Applies the move's confirmed imports, a group at a time, in the manifest's order."""
    with transaction.atomic():
        move = Move.objects.select_for_update().get(pk=move_id)
        if not _owns(move):
            return state_of(move)
        _settle_committed(move)
    with audit.confirmed(move.confirmation, move.applied_by_id):
        return _apply_confirmed(move)


def _owns(move: Move) -> bool:
    return (
        move.confirmation_id is not None
        and move.task_id is not None
        and move.abandoned_at is None
        and ownership.owns(move.task_id, lock=True)
    )


def _settle_committed(move: Move) -> None:
    """Under the move lock, finish any group committed before its progress was recorded."""
    if move.confirmation_id is None or move.completed_at or move.abandoned_at:
        return
    with audit.confirmed(move.confirmation, move.applied_by_id):
        committed = list(
            move.projects.exclude(state=MoveProjectState.APPLIED).filter(
                bundle_import__state=ImportState.APPLIED,
                bundle_import__confirmation_id=move.confirmation_id,
            )
        )
        if committed:
            _record_group(move, committed)
        if not move.projects.exclude(state=MoveProjectState.APPLIED).exists():
            _finish_here(move)


def recover() -> int:
    from iki_server.bundles import applying

    def end(move: Move) -> bool:
        with audit.confirmed(move.confirmation, move.applied_by_id):
            for made in BundleImport.objects.select_for_update(of=("self",)).filter(
                move_project__move=move,
                state=ImportState.APPLYING,
                confirmation_id=move.confirmation_id,
            ):
                applying.interrupted(made)
            rows = list(
                move.projects.filter(
                    state=MoveProjectState.PENDING,
                    bundle_import__confirmation_id=move.confirmation_id,
                    bundle_import__state__in=[ImportState.APPLIED, ImportState.FAILED],
                )
            )
            _record_group(move, rows)
            _finish_here(move)
        return True

    # Include an interrupted confirmation made before the task column was added.
    unfinished = MoveProject.objects.filter(
        move_id=OuterRef("pk"),
        state=MoveProjectState.PENDING,
        bundle_import__state__in=[ImportState.APPLYING, ImportState.APPLIED],
    )
    return maintenance.reconcile(
        Move.objects.filter(
            Q(task_id__isnull=False) | Exists(unfinished),
            confirmation__isnull=False,
            completed_at__isnull=True,
            abandoned_at__isnull=True,
        ),
        end,
    )


def _apply_confirmed(move: Move) -> str:
    rows = list(move.projects.select_related("bundle_import__upload", "project"))
    by_source = {str(r.source_project): r for r in rows}
    groups: dict[int, list[MoveProject]] = {}
    for row in rows:
        groups.setdefault(row.group, []).append(row)
    for number in sorted(groups):
        group = [r for r in groups[number] if r.state != MoveProjectState.APPLIED]
        if not group:
            continue
        names = {str(r.source_project) for r in groups[number]}
        needs = {d for r in group for d in map(str, r.depends_on)} - names
        waiting = sorted(
            by_source[d].name
            for d in needs
            if d in by_source and by_source[d].state != MoveProjectState.APPLIED
        )
        confirmed = [
            r for r in group if r.bundle_import and r.bundle_import.state == ImportState.APPLYING
        ]
        if waiting or len(confirmed) != len(group):
            why = (
                f"Waits for {', '.join(waiting)}, which it refers to: apply that first."
                if waiting
                else "Waits for the projects it's applied together with: "
                + ", ".join(r.name for r in group if r not in confirmed)
                + "."
            )
            _hold(move, confirmed, group, why)
            continue
        made = [r.bundle_import for r in confirmed if r.bundle_import is not None]
        if any(m.confirmation_id != move.confirmation_id for m in made):
            return state_of(move)
        from iki_server.bundles.applying import apply_together

        apply_together(made, settling=settling)
        _settle_group(move, confirmed)
    return _complete(move)


def _hold(move: Move, confirmed: list[MoveProject], group: list[MoveProject], why: str) -> None:
    """The group can't be applied yet: its confirmed imports go back to their plans."""
    with transaction.atomic():
        if not _owns(Move.objects.select_for_update().get(pk=move.pk)):
            return
        for row in group:
            if row in confirmed and row.bundle_import is not None:
                BundleImport.objects.filter(
                    pk=row.bundle_import.pk, state=ImportState.APPLYING, task_id=move.task_id
                ).update(state=ImportState.PLANNED)
            if row.state != MoveProjectState.FAILED:
                row.why = why
                row.save(update_fields=["why"])


def _settle_group(move: Move, rows: list[MoveProject]) -> None:
    with transaction.atomic():
        if _owns(Move.objects.select_for_update().get(pk=move.pk)):
            _record_group(move, rows)


def _record_group(move: Move, rows: list[MoveProject]) -> None:
    for row in rows:
        made = BundleImport.objects.select_related("project", "applied_by").get(
            pk=row.bundle_import_id or uuid.UUID(int=0)
        )
        if made.confirmation_id != move.confirmation_id:
            continue
        if made.state == ImportState.APPLYING:
            # A peer in the group needed another review. No part of this group committed.
            made.state = ImportState.PLANNED
            made.error = "Review the plans together and apply the move again."
            made.save(update_fields=["state", "error"])
        if made.state == ImportState.APPLIED and made.applied_by is not None:
            row.state = MoveProjectState.APPLIED
            row.applied_at = made.applied_at
            row.why = ""
            if _line(move, row.source_project)["archived"] and not made.project.is_archived:
                from iki_server.org.services import set_project_archived

                set_project_archived(made.project, True, by=made.applied_by)
            audit.record(
                "move.project_applied",
                actor=made.applied_by,
                target=move,
                project=made.project,
                data={
                    "move": str(move.pk),
                    "source_project": str(row.source_project),
                    "import": str(made.pk),
                    "sha256": made.sha256,
                },
            )
        else:
            row.state = MoveProjectState.FAILED
            row.why = made.error or "Its import didn't apply."
            audit.record(
                "move.project_failed",
                actor=made.applied_by,
                target=move,
                project=made.project,
                data={
                    "move": str(move.pk),
                    "source_project": str(row.source_project),
                    "import": str(made.pk),
                    "why": row.why,
                },
            )
        row.save(update_fields=["state", "applied_at", "why"])


def _complete(move: Move) -> str:
    with transaction.atomic():
        locked = Move.objects.select_for_update().get(pk=move.pk)
        if _owns(locked):
            _finish_here(locked)
        return state_of(locked)


def _finish_here(locked: Move) -> None:
    rows = list(locked.projects.all())
    locked.task_id = None
    if locked.completed_at is None and all(r.state == MoveProjectState.APPLIED for r in rows):
        locked.completed_at = timezone.now()
        audit.record(
            "move.completed",
            actor=locked.applied_by,
            target=locked,
            team=locked.team,
            data={"move": str(locked.pk), "projects": len(rows)},
        )
    locked.save(update_fields=["task_id", "completed_at"])


def abandon_here(by: User, move: Move, *, reason: str) -> Move:
    """Stops taking the move here: each import not applied is discarded. What's applied
    stays, as the record of it."""
    if not can(by, Action.ORG_MANAGE):
        raise Refused("Abandoning a move needs an Org Admin.")
    reason = reason.strip()
    if not reason:
        raise Refused("Say why you're abandoning it: the audit log keeps it.", field="reason")
    with transaction.atomic():
        locked = Move.objects.select_for_update().get(pk=move.pk)
        _settle_committed(locked)
        rows = list(locked.projects.select_related("bundle_import__upload"))
        if any(r.bundle_import and r.bundle_import.state == ImportState.APPLYING for r in rows):
            raise Refused("It's being applied: abandon it once it stops.")
        for row in rows:
            made = row.bundle_import
            if row.state != MoveProjectState.APPLIED and made is not None:
                if made.state != ImportState.DISCARDED:
                    imports.discard(by, made)
                row.state = MoveProjectState.FAILED
                row.why = "The move was abandoned here."
                row.save(update_fields=["state", "why"])
        locked.abandoned_at = timezone.now()
        locked.save(update_fields=["abandoned_at"])
        audit.record(
            "move.import_abandoned",
            actor=by,
            target=locked,
            team=locked.team,
            data={"move": str(locked.pk), "reason": reason},
        )
    return locked


def state_of(move: Move) -> str:
    """Where the move stands here: importing (its archives arriving, its plans being made),
    review (every plan ready to review), applying, complete, or stopped (some project didn't
    apply: retry it), or abandoned."""
    rows = list(move.projects.select_related("bundle_import"))
    if move.completed_at is not None or all(r.state == MoveProjectState.APPLIED for r in rows):
        return "complete"
    if move.abandoned_at is not None:
        return "abandoned"
    if any(r.bundle_import and r.bundle_import.state == ImportState.APPLYING for r in rows):
        return "applying"
    if move.applied_by_id is not None and any(r.state == MoveProjectState.FAILED for r in rows):
        return "stopped"
    return "review" if token(move) is not None else "importing"


def receipt(move: Move) -> dict[str, Any]:
    """What this deployment applied of the move, for the source to end it with."""
    here = identity.current()
    rows = list(move.projects.select_related("bundle_import", "project"))
    return {
        "kind": "MoveReceipt",
        "move": str(move.pk),
        "source_deployment": move.source_deployment,
        "target": {"deployment_id": here.id, "label": here.label},
        "complete": all(r.state == MoveProjectState.APPLIED for r in rows),
        "completed_at": move.completed_at.isoformat() if move.completed_at else None,
        "projects": [
            {
                "source_project": str(r.source_project),
                "sha256": r.sha256,
                "project": str(r.project_id),
                "import": str(r.bundle_import_id) if r.bundle_import_id else None,
                "applied_at": r.applied_at.isoformat() if r.applied_at else None,
            }
            for r in rows
            if r.state == MoveProjectState.APPLIED
        ],
    }
