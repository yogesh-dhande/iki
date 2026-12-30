"""Imports: a bundle from another deployment, checked and planned before anything changes.

An Org Admin who is also the project's Admin uploads a bundle into the project (its upload
is of kind ``bundle``, kept under its own key). Once its bytes are in, a task reads it,
trusting nothing until it checks out (:mod:`.reading`), and works out the plan (ADR 0096):

- every type it holds is here, active, at the same schema version and with the same units;
- each registry entry its records are of (ADR 0115) is registered in the project's registry
  already, which its record then refers to, or is registered by the import: its facts
  must agree with the registry's, and it mustn't be superseded here;
- each entity is new, here already (skipped), here at an earlier revision from an earlier
  import (its newer revisions are added), or a conflict: in another project here, changed
  here and there since, or sharing a unique value or an identity with an entity here;
- each HRID another entity has here is renumbered from this deployment's own sequence;
- each person is matched by what their identity provider vouched for, or by the reviewed
  email mapping, or becomes a placeholder who can't sign in (:mod:`.people`, ADR 0382).

Nothing changes until the plan is applied, whole.
"""

from __future__ import annotations

import datetime as dt
import tempfile
import uuid
from collections.abc import Container, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any

import structlog
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.bundles import members, waiting
from iki_server.bundles import people as bundle_people
from iki_server.bundles.models import (
    BundleImport,
    EntityPlan,
    ImportEntity,
    ImportPerson,
    ImportState,
)
from iki_server.core import standby_drain
from iki_server.core.identity import deployment_id
from iki_server.core.postgresql import cursors
from iki_server.core.sizes import human_size
from iki_server.entities import access, identity, notebooks, registry, requests, unique
from iki_server.entities import services as entity_services
from iki_server.entities.models import Entity, Revision
from iki_server.entities.services import frozen
from iki_server.entities.values import Shape, reference_ids, shape
from iki_server.files import scan_state, storage
from iki_server.files import services as files
from iki_server.files.cleanup import Cleanup
from iki_server.files.models import Blob, File, Upload, UploadKind
from iki_server.org import holds
from iki_server.org.models import Project, registry_of
from iki_server.org.permissions import Action, can
from iki_server.org.services import Refused
from iki_server.runs.models import ActionRun
from iki_server.storage.codes import RESERVED_VENDOR_MESSAGE
from iki_server.tasks import maintenance, ownership, task
from iki_spec import titles
from iki_spec.bundles import amendments, entry_history, keys, reading, spool
from iki_spec.model import LIST_CODE, Field, quantity_units

logger = structlog.get_logger("iki.bundles")

MEDIA_TYPE = "application/gzip"
#: Entities planned at a time.
BATCH = 500
#: A batch of records also closes once it holds this many of their revisions, so a
#: project of long-lived records plans in what a project of new ones does (ADR 0401).
BATCH_REVISIONS = 50_000
#: What ``outside.ndjson`` lists (ADR 0378).
OUTSIDE_KINDS = ("record", "file", "run")
#: How many references outside the bundle the plan lists; it counts them all.
OUTSIDE_SHOWN = 200
#: The rows waiting for another project the plan lists; it counts the rest.
WAITING_SHOWN = members.WAITING_SHOWN


def start(by: User, project: Project, *, name: str, size: int, sha256: str) -> BundleImport:
    """Starts uploading a bundle to import into ``project``. Its parts go as any upload's."""
    if not can(by, Action.PROJECT_IMPORT, project):
        raise Refused(
            f"Importing into {project.name} needs an Org Admin who is also its Admin: an import "
            "can add people."
        )
    if size <= 0:
        raise Refused("An empty file isn't a bundle.", field="size")
    with transaction.atomic():
        upload = files.start(
            by,
            project,
            name=name,
            media_type=MEDIA_TYPE,
            size=size,
            sha256=sha256,
            kind=UploadKind.BUNDLE,
        )
        return BundleImport.objects.create(
            project=project,
            requested_by=by,
            agent=audit.current_agent(),
            via=audit.current_via(),
            upload=upload,
            sha256=upload.sha256,
            size=size,
        )


def uploaded(upload: Upload) -> None:
    """Plan a verified upload or resume work after release of a retained finding."""
    made = BundleImport.objects.select_for_update().get(upload=upload)
    if archive_hold(made):
        return
    if made.state == ImportState.UPLOADING:
        made.state = ImportState.PLANNING
        made.save(update_fields=["state"])
    if made.state == ImportState.PLANNING:
        queue_plan(made)
    elif (
        made.state == ImportState.APPLYING
        and made.planned_at is not None
        and not hasattr(made, "move_project")
    ):
        from iki_server.bundles.applying import apply_import

        made.task_id = uuid.UUID(apply_import.enqueue(str(made.pk), made.planned_at.isoformat()).id)
        made.save(update_fields=["task_id"])


def queue_plan(made: BundleImport) -> None:
    made.task_id = uuid.UUID(plan_import.enqueue(str(made.pk)).id)
    made.save(update_fields=["task_id"])


def _stopped(made: BundleImport) -> None:
    # A replan may still carry the previous plan. Only a new review can authorise it.
    made.state = ImportState.REFUSED
    made.error = "The check stopped. Discard this import and upload it again."
    made.save(update_fields=["state", "error"])


def recover() -> int:
    """Scan decisions resume held archives. A move owns its whole apply group."""
    from iki_server.bundles import applying

    def end(made: BundleImport) -> bool:
        if archive_hold(made):
            return False
        if made.state == ImportState.PLANNING:
            _stopped(made)
        else:
            with audit.confirmed(made.confirmation, made.applied_by_id):
                applying.interrupted(made)
        return True

    pending = BundleImport.objects.filter(
        state__in=[ImportState.PLANNING, ImportState.APPLYING]
    ).exclude(state=ImportState.APPLYING, move_project__isnull=False)
    return maintenance.reconcile(pending, end)


def archive_hold(made: BundleImport) -> str | None:
    """The hold that keeps an archive from being opened, including pre-upgrade archives."""
    if made.upload.state != "ready":
        return "scanning"
    prefetched = getattr(made.upload, "_current_scan", None)
    scan = (
        scan_state.status_for(made.upload)
        if prefetched is None
        else scan_state.status_from_decision(next(iter(prefetched), None))
    )
    if scan.decision_id is None or scan.usable:
        return None
    return "quarantined" if scan.state == "infected" else "not_scanned"


def state_of(made: BundleImport) -> tuple[str, str]:
    """Progress of the archive and import, including a hold while planning or applying."""
    if (
        made.state in (ImportState.UPLOADING, ImportState.PLANNING, ImportState.APPLYING)
        and made.upload.state in ("scanning", "ready")
        and (hold := archive_hold(made))
    ):
        return hold, ""
    if made.state == ImportState.UPLOADING and made.upload.state in ("failed", "cancelled"):
        return ImportState.FAILED, made.upload.error or "Its upload was cancelled."
    if made.state == ImportState.UPLOADING and made.upload.state == "expired":
        return ImportState.FAILED, "Its upload wasn't finished in time. Upload it again."
    return made.state, made.error


def discard(by: User, made: BundleImport) -> BundleImport:
    """Discard an unapplied plan. Its archive is removed after commit when eligible."""
    with transaction.atomic():
        locked = BundleImport.objects.select_for_update().get(pk=made.pk)
        if locked.state == ImportState.APPLYING:
            raise Refused(
                "Iki is applying this import. Wait for it to finish and check the result."
            )
        if locked.state == ImportState.APPLIED:
            raise Refused("It was applied: what it imported stays, as the record of it.")
        if locked.state == ImportState.DISCARDED:
            return locked
        locked.state = ImportState.DISCARDED
        locked.archive_pending_deletion = True
        locked.save(update_fields=["state", "archive_pending_deletion"])
        ImportEntity.objects.filter(bundle_import=locked).delete()
        ImportPerson.objects.filter(bundle_import=locked).delete()
        audit.record(
            "bundle.import_discarded",
            actor=by,
            target=locked,
            project=locked.project,
            data={"import": str(locked.pk), "sha256": locked.sha256},
        )
        transaction.on_commit(lambda: _delete_archive(locked.pk))
    return locked


def delete_discarded(*, cleanup: Cleanup | None = None) -> int:
    """Revisit deferred discards after release of the last project hold."""
    due = BundleImport.objects.filter(archive_pending_deletion=True).exclude(
        project__in=holds.held_projects()
    )
    candidates = due.order_by("pk").values_list("project_id", "pk")[:100]
    return (cleanup or Cleanup()).singles("discarded_archive", candidates, _delete_archive)


@transaction.atomic
def _delete_archive(pk: uuid.UUID) -> bool:
    made = (
        BundleImport.objects.select_related("project", "upload")
        .select_for_update(skip_locked=True, of=("self", "upload"))
        .filter(pk=pk, state=ImportState.DISCARDED, archive_pending_deletion=True)
        .first()
    )
    if made is None:
        return False
    holds.lock_projects([made.project_id], shared=True)
    if holds.is_held(made.project):
        return False
    # The standby drain must admit the write before we touch storage. A failed
    # deletion rolls it back, and repeating a successful deletion is safe.
    made.archive_pending_deletion = False
    made.save(update_fields=["archive_pending_deletion"])
    with storage.cleanup_window():
        if made.upload.state in ("pending", "checking", "scanning"):
            files.cancel(made.upload)
        else:
            storage.delete_for_good(storage.imported_key(made.upload_id))
    return True


# --- Planning -------------------------------------------------------------------------------


@task(long=True, max_attempts=3)
def plan_import(import_id: str) -> str:
    """Reads the uploaded bundle and works out what importing it does."""
    made = BundleImport.objects.select_related("project", "requested_by", "upload").get(
        pk=import_id
    )
    if made.state != ImportState.PLANNING:
        return made.state
    if hold := archive_hold(made):
        return hold
    try:
        if not ownership.owns(made.task_id):
            return made.state
        return _plan(made)
    except Exception as error:
        if standby_drain.refusal(error) or ownership.retrying():
            raise
        with transaction.atomic():
            locked = BundleImport.objects.select_for_update().get(pk=made.pk)
            if locked.state != ImportState.PLANNING or not ownership.owns(
                locked.task_id, lock=True
            ):
                return locked.state
            _stopped(locked)
        logger.exception("bundle_plan_crashed", import_id=import_id)
        raise


def _plan(made: BundleImport) -> str:
    with tempfile.TemporaryDirectory(prefix="iki-import-") as tmp:
        path = Path(tmp) / "bundle.tar.gz"
        storage.download_file(storage.imported_key(made.upload_id), path)
        try:
            bundle = reading.read(
                path, settings.IKI_BUNDLE_TRUSTED_KEYS, limit=settings.IKI_BUNDLE_MAX_BYTES
            )
            with transaction.atomic():
                # A discard or another worker can finish while this one reads the archive.
                # Use the current project's registry and keep it fixed during publication.
                made = (
                    BundleImport.objects.select_related("project")
                    .select_for_update(of=("self", "project"))
                    .get(pk=made.pk)
                )
                if made.state != ImportState.PLANNING or not ownership.owns(made.task_id):
                    return made.state
                check_archive(made, bundle)
                made.bundle_id = uuid.UUID(bundle.manifest["id"])
                made.source = _source(bundle.manifest)
                made.source_deployment = bundle.origin
                if bundle.trusted_as is None:
                    raise reading.BundleError(untrusted(bundle.manifest["source"]))
                made.trusted_as = bundle.trusted_as
                # Kept with the import, so what it brings can be checked against the source's
                # signature once the archive is gone (ADR 0378).
                made.manifest = bundle.manifest_bytes
                made.signature = bundle.signature
                made.plan = _Planner(made, bundle).plan()
                if not ownership.owns(made.task_id, lock=True):
                    transaction.set_rollback(True)
                    return made.state
                made.state = ImportState.PLANNED
                made.planned_at = timezone.now()
                made.save()
                audit.record(
                    "bundle.import_planned",
                    actor=made.requested_by,
                    agent=made.agent,
                    target=made,
                    project=made.project,
                    data={
                        "import": str(made.pk),
                        "bundle": str(made.bundle_id),
                        "sha256": made.sha256,
                        "planned_at": made.planned_at.isoformat(),
                        "source": made.trusted_as,
                        **made.plan["counts"],
                    },
                )
                return made.state
        except reading.BundleError as error:
            return _refuse(made, str(error))


def check_archive(made: BundleImport, bundle: reading.Bundle) -> None:
    """The reviewed archive is the one whose size and SHA-256 the upload verified."""
    if "inspection" in bundle.manifest:
        raise reading.BundleError("An inspection pack is for review and cannot be imported.")
    if (bundle.sha256, bundle.size) != (made.sha256, made.size):
        raise reading.BundleError("The bundle's SHA-256 or size differs from the verified upload.")


def untrusted(source: dict[str, Any]) -> str:
    """Why a bundle or move signed with a key this deployment doesn't trust is refused, and
    how an administrator trusts it: by the source's deployment ID where it has one, which
    names no other deployment (ADR 0380)."""
    name = source.get("deployment_id") or source["deployment"]
    who = source.get("label") or source["deployment"]
    return (
        f"It's signed with {who}'s key {source['key']}, which this deployment doesn't trust. "
        f"To import from {who}, an administrator adds {name}={source['key']} to the "
        "deployment's trusted bundle keys (bundles.trusted, IKI_BUNDLE_TRUSTED_KEYS)."
    )


def from_here(bundle: reading.Bundle) -> bool:
    """Whether ``bundle`` is from this deployment: signed with its own key, and its ID is this
    one's (ADR 0380). Its ID alone isn't enough, since any deployment's bundles may claim it.
    A bundle made before deployments had IDs is told by its name."""
    if not settings.IKI_BUNDLE_SIGNING_KEY or bundle.manifest["source"]["key"] != keys.public_text(
        keys.private_key(settings.IKI_BUNDLE_SIGNING_KEY)
    ):
        return False
    if bundle.deployment_id:
        return bundle.deployment_id == deployment_id()
    return bundle.source == settings.IKI_ENVIRONMENT


@transaction.atomic
def _refuse(made: BundleImport, message: str) -> str:
    locked = BundleImport.objects.select_for_update().get(pk=made.pk)
    if locked.state != ImportState.PLANNING or not ownership.owns(locked.task_id, lock=True):
        return locked.state
    changed = BundleImport.objects.filter(pk=made.pk, state=ImportState.PLANNING).update(
        state=ImportState.REFUSED,
        error=message,
        bundle_id=made.bundle_id,
        source=made.source,
        source_deployment=made.source_deployment,
        trusted_as=made.trusted_as,
    )
    if not changed:
        return BundleImport.objects.get(pk=made.pk).state
    audit.record(
        "bundle.import_refused",
        actor=made.requested_by,
        agent=made.agent,
        target=made,
        project=made.project,
        data={"import": str(made.pk), "sha256": made.sha256, "why": message},
    )
    return ImportState.REFUSED


def _source(manifest: dict[str, Any]) -> dict[str, Any]:
    source = manifest["source"]
    return {
        "deployment": source["deployment"],
        "deployment_id": source.get("deployment_id", ""),
        "label": source.get("label") or source["deployment"],
        "url": source.get("url", ""),
        "iki": source["iki"],
        "exported_at": manifest["created_at"],
        "exported_by": {
            "name": manifest["exported_by"]["name"],
            "email": manifest["exported_by"]["email"],
        },
        "reason": manifest["reason"],
        "project": manifest["project"],
        "selection": manifest["selection"],
    }


@dataclass
class _Counts:
    new: int = 0
    update: int = 0
    skip: int = 0
    conflict: int = 0
    renumbered: int = 0
    revisions: int = 0
    runs: int = 0
    runs_here: int = 0
    runs_renumbered: int = 0
    registered: int = 0
    entries_here: int = 0


@dataclass
class _Entry:
    """A bundle's registry entry, here: the entry it is, or the ID and HRID it's registered
    with (blank: a new one, its own being another's here), and why it can't be."""

    here: Entity | None
    pk: uuid.UUID
    hrid: str
    why: str = ""


@dataclass
class _Planner:
    made: BundleImport
    bundle: reading.Bundle
    prepared_blobs: set[uuid.UUID] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)
    file_warnings: list[str] = field(default_factory=list)
    counts: _Counts = field(default_factory=_Counts)
    #: Each file's SHA-256, by its ID, for identities that name a file.
    file_sha: dict[str, str] = field(default_factory=dict)
    #: Body revisions that need their numbered edits, collected on the entity pass.
    notebook_bodies: dict[str, set[int]] = field(default_factory=dict)
    #: The bundle's registry entries, by their ID there, and what each is here.
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    resolved: dict[str, _Entry] = field(default_factory=dict)
    #: The lab lists' options (ADR 0270) the bundle's records name that can't be named
    #: here, by their ID there: why not. A record naming one is a conflict.
    unnamable: dict[uuid.UUID, str] = field(default_factory=dict)
    #: Per-source decisions for comparing the confirmed plan, including outside references
    #: beyond the display limit. Entities and people have their own plan tables.
    members: dict[str, dict[str, dict[str, Any]]] = field(
        default_factory=lambda: {"files": {}, "runs": {}, "outside": {}, "entries": {}}
    )
    #: The row IDs of the plan this one replaces, by person. Each keeps its row's ID,
    #: which orders the plan's pages, so planning again moves nobody's place; an entity's
    #: are kept on disk with the bundle's records' IDs (:meth:`plan`).
    kept_people: dict[uuid.UUID, int] = field(default_factory=dict)
    #: The bundle's records, by ID, and their rows' IDs in the plan this replaces.
    records: spool.Map = field(init=False)
    kept_entities: spool.Map = field(init=False)

    def plan(self) -> dict[str, Any]:
        """The plan. What it must remember of every record, their IDs and the rows of the
        plan it replaces, is kept on disk (ADR 0401), and a batch of records is held at a
        time, without their history's values."""
        with spool.Spool() as store:
            self.records = store.map("records")
            self.kept_entities = store.map("kept entities")
            return self._plan()

    def _plan(self) -> dict[str, Any]:
        amendments.validate(self._noted(self.bundle.records("entities.ndjson")))
        entry_history.validate(self.bundle.records("entries.ndjson"))
        self._replace_rows()
        types = self._types()
        people = self._people()
        stored = self._files()
        self._entries()
        planned = (_planned(line) for line in self.bundle.records("entities.ndjson"))
        for batch in _held(planned):
            self._entities(batch)
        outside = self._outside()
        self._runs()
        sections = self._sections()
        # The keys its signatures are checked with: those trusted here, and those it
        # brings, each shown before it's trusted (ADR 0126, ADR 0148).
        from iki_server.signatures import signing_keys

        listed = signing_keys.listed(
            self.bundle.manifest.get("signing_keys", []),
            source=self.bundle.source,
            source_id=self.bundle.deployment_id,
        )
        self.problems.extend(listed.problems)
        c = self.counts
        if c.conflict:
            self.problems.append(
                f"{c.conflict:,} entit{'y is' if c.conflict == 1 else 'ies are'} in conflict: "
                "see each one's reason. Resolve them where the bundle is from, or here, then "
                "export and import again."
            )
        return {
            "members": self.members,
            "counts": {
                "entities": c.new + c.update + c.skip + c.conflict,
                "new": c.new,
                "update": c.update,
                "skip": c.skip,
                "conflict": c.conflict,
                "renumbered": c.renumbered,
                "registered": c.registered,
                "entries_here": c.entries_here,
                "revisions": c.revisions,
                "people": people["people"],
                "placeholders": people["placeholders"],
                "mapped": people["mapped"],
                "suggested": people["suggested"],
                "files": stored["files"],
                "runs": c.runs,
                "runs_here": c.runs_here,
                "runs_renumbered": c.runs_renumbered,
            },
            "types": types,
            "files": stored,
            "outside": outside,
            "sections": sections,
            "waiting": _waiting(sections),
            # What earlier imports left waiting that this one completes (ADR 0378).
            "completes": waiting.preview(self.made, self.bundle, members.fates(self.made)),
            # What the source project had that no bundle carries yet: it stays there.
            "not_carried": self.bundle.manifest.get("not_carried", {}),
            "signing_keys": listed.new,
            "warnings": [*self._warnings(), *self.file_warnings],
            "problems": self.problems,
            "applicable": not self.problems,
        }

    def _noted(self, records: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        """``records``, each noted in :attr:`records` as it's read."""
        for record in records:
            self.records.put(record["id"], None)
            yield record

    def _warnings(self) -> list[str]:
        """What the admin should know, which doesn't keep it from being applied."""
        if self.bundle.deployment_id:
            return []
        return [
            f"It was made before deployments had IDs, so Iki tells where it's from by its "
            f"name alone, {self.bundle.source}, which other deployments may have too (every "
            "personal install is personal). Earlier imports from any deployment of that name "
            "count as from the same one. Export it again with this release to tell them apart."
        ]

    # Runs ---------------------------------------------------------------------------------

    def _runs(self) -> None:
        """Runs are records: one here already stays as it is, and a new one gets a new HRID
        when its own is another run's here. The plugin that ran it needn't be here."""
        for batch in _batched(self.bundle.lines("runs.ndjson"), BATCH):
            ids = [r["id"] for r in batch]
            here = set(ActionRun.objects.filter(pk__in=ids).values_list("pk", flat=True))
            taken = set(
                ActionRun.objects.filter(hrid__in=[r["hrid"] for r in batch]).values_list(
                    "hrid", flat=True
                )
            )
            for run in batch:
                if uuid.UUID(run["id"]) in here:
                    self.counts.runs_here += 1
                    action = "skip"
                else:
                    self.counts.runs += 1
                    action = "keep_hrid"
                    if run["hrid"] in taken:
                        self.counts.runs_renumbered += 1
                        action = "renumber"
                self.members["runs"][run["id"]] = {"label": run["hrid"], "action": action}

    # Optional members ---------------------------------------------------------------------

    def _sections(self) -> dict[str, dict[str, Any]]:
        """What each optional member (ADR 0378) adds, and what conflicts, by member: planned
        once the entities' fates are, since their rows go with their entity."""
        return {
            m.name: m.plan(
                members.Planning(
                    made=self.made,
                    bundle=self.bundle,
                    member=m,
                    problems=self.problems,
                    notebook_bodies=self.notebook_bodies,
                    decisions=self.members.setdefault(m.name, {}),
                    planned=self.members,
                )
            )
            for m in members.registered()
        }

    # Types --------------------------------------------------------------------------------

    def _types(self) -> list[dict[str, Any]]:
        out = []
        here = registry.types()
        for plugin in self.bundle.manifest["plugins"]:
            name, version = plugin["name"], plugin["version"]
            deploy = f"deploy {name} {version}, or a later release, first"
            for type_name, wanted in plugin["types"].items():
                found = here.get(type_name)
                row: dict[str, Any] = {
                    "type": type_name,
                    "plugin": name,
                    "schema_version": wanted["schema_version"],
                    "here": found.schema_version if found else None,
                }
                out.append(row)
                if found is None:
                    self.problems.append(f"This deployment has no {type_name}: {deploy}.")
                    continue
                if found.schema_version < wanted["schema_version"]:
                    self.problems.append(
                        f"{type_name} is at schema version {found.schema_version} here, and "
                        f"{wanted['schema_version']} in the bundle: {deploy}."
                    )
                elif found.schema_version > wanted["schema_version"]:
                    # Its values would need this deployment's plugin migrations, which
                    # importing doesn't run: the source's own deploy runs them.
                    installed = registry.plugins().get(found.plugin)
                    release = f"{found.plugin} {installed.version}" if installed else found.plugin
                    self.problems.append(
                        f"{type_name} is at schema version {found.schema_version} here, and "
                        f"{wanted['schema_version']} in the bundle. Upgrade the deployment "
                        f"the bundle is from to {release}, as here, which has schema version "
                        f"{found.schema_version}, then export the bundle again."
                    )
                if why := frozen(shape(type_name)):
                    self.problems.append(why)
                self._units(type_name, wanted["units"], found.fields)
            for type_name, wanted in plugin["extensions"].items():
                extension = next(
                    (
                        e
                        for e in registry.extensions()
                        if e.plugin == name and e.adds_to == type_name
                    ),
                    None,
                )
                if extension is None:
                    self.problems.append(
                        f"The bundle has the fields {name} adds to {type_name}, and this "
                        f"deployment doesn't: {deploy}."
                    )
                    continue
                self._units(type_name, wanted["units"], extension.fields)
        return out

    def _units(self, type_name: str, wanted: dict[str, str], fields: dict[str, Field]) -> None:
        """Each quantity's unit, by its path (a row's cells' too), the same here as in the
        bundle, as both sides' declarations name them."""
        mine = quantity_units(fields)
        for path in sorted(wanted.keys() | mine.keys()):
            there, here = wanted.get(path), mine.get(path)
            if there != here:
                self.problems.append(
                    f"{type_name}'s {path} is in {there or 'no unit'} in the bundle and "
                    f"{here or 'no unit'} here: the values would be read wrong."
                )

    def _replace_rows(self) -> None:
        """Clears the plan this one replaces, keeping its row IDs. Applying plans again, so a
        page of the plan read before it is followed by the next page read after it, with
        the same cursor; a plan that changes gets a new ``planned_at`` (ADR 0096)."""
        entities = ImportEntity.objects.filter(bundle_import=self.made)
        people = ImportPerson.objects.filter(bundle_import=self.made)
        with cursors.rows(entities.values_list("entity_id", "pk")) as kept:
            for entity_id, pk in kept:
                self.kept_entities.put(str(entity_id), pk)
        self.kept_people = dict(people.values_list("source_id", "pk"))
        entities.delete()
        people.delete()

    # People -------------------------------------------------------------------------------

    def _people(self) -> dict[str, int]:
        """Who each person is here (ADR 0382), by :mod:`.people`'s ladder and the mapping."""
        planned = bundle_people.People(
            self.made,
            list(self.bundle.lines("people.ndjson")),
            self.kept_people,
            here=from_here(self.bundle),
        )
        rows = planned.plan()
        self.problems.extend(planned.problems)
        ImportPerson.objects.bulk_create(rows, batch_size=BATCH)
        return {
            "people": len(rows),
            "placeholders": sum(1 for r in rows if r.user is None),
            "mapped": sum(1 for r in rows if r.matched_by == "mapping"),
            "suggested": sum(1 for r in rows if r.suggested is not None),
        }

    # Files --------------------------------------------------------------------------------

    def _files(self) -> dict[str, int]:
        lines = list(self.bundle.lines("files.ndjson"))
        carried = {
            m["path"].rsplit("/", 1)[1]: m["size"]
            for m in self.bundle.contents()
            if m["path"].startswith("blobs/")
        }
        shas = {f["sha256"] for f in lines}
        # Choose the first local blob of the digest, including externally registered
        # blobs. Several distinct registered objects can have the same bytes.
        blobs: dict[str, str] = {}
        for sha, pk in (
            Blob.objects.filter(sha256__in=shas)
            .exclude(pk__in=self.prepared_blobs, files__isnull=True)
            .order_by("pk")
            .values_list("sha256", "pk")
        ):
            blobs.setdefault(sha, str(pk))
        existing = {
            str(pk): (str(blob), sha)
            for pk, blob, sha in File.objects.filter(pk__in=[f["id"] for f in lines]).values_list(
                "pk", "blob_id", "blob__sha256"
            )
        }
        # If the bytes aren't here yet, the first new file of the digest determines how
        # every file of that digest will be stored, as in _Writer._store.
        sources: dict[str, str] = {}
        registered = 0
        for f in lines:
            source_id, sha = f["id"], f["sha256"]
            self.file_sha[source_id] = sha
            try:
                label = files.clean_name(f["name"])
            except Refused:
                label = source_id
            if sha in carried and carried[sha] != f["size"]:
                raise reading.BundleError(f"{label} differs from its declared size.")
            if f["registered"]:
                registered += 1
                if f["registered"]["version"].strip() in ("", "null"):
                    raise reading.BundleError(
                        f"{label} requires an immutable object version. Register a version of "
                        "the file at its source and export the bundle again."
                    )
                try:
                    files.registration_location(f["registered"]["uri"], self.made.project)
                except Refused as error:
                    self.problems.append(f"{label}: {error}")
            elif sha not in carried and sha not in blobs:
                raise reading.BundleError(f"It names {label}, but doesn't carry its bytes.")
            member = {"label": label, "action": "new"}
            if source_id in existing:
                blob_id, existing_sha = existing[source_id]
                member.update(action="skip", storage="keep", blob=blob_id)
                if existing_sha != sha:
                    self.problems.append(
                        f"{label} is here already with other bytes: a file never changes, so "
                        "one of the two deployments has it wrong."
                    )
            elif sha in blobs:
                member.update(storage="reuse_blob", blob=blobs[sha])
            else:
                first = sources.setdefault(sha, source_id)
                if first == source_id:
                    member.update(storage="register" if f["registered"] else "store")
                else:
                    member.update(storage="share_blob", source_file=first)
            self.members["files"][source_id] = member
        self._file_limits(lines, carried)
        return {
            "files": len(lines),
            "here": len(existing),
            "carried": len(carried),
            "registered": registered,
        }

    def _file_limits(self, lines: list[dict[str, Any]], carried: dict[str, int]) -> None:
        """Review oversized sources once, with the names the importer knows them by."""
        limit = settings.IKI_FILES_SCAN_MAX_BYTES
        files_here = self.members["files"]
        names: dict[str, list[str]] = {}
        sizes: dict[str, int] = {}
        for f in lines:
            if f["size"] > limit:
                sizes[f["sha256"]] = f["size"]
                names.setdefault(f["sha256"], []).append(f["id"])
        local = {
            uuid.UUID(files_here[i]["blob"])
            for ids in names.values()
            for i in ids
            if "blob" in files_here[i]
        }
        # An existing scan or a reviewed release stays valid when the ceiling changes.
        # An exception for size always depends on the current policy.
        inspected = {
            str(pk)
            for pk, status in scan_state.statuses_for_blobs(local).items()
            if status.usable and not status.allow_unscanned
        }
        for sha, ids in names.items():
            labels = ", ".join(dict.fromkeys(files_here[i]["label"] for i in ids))
            description = (
                f"{labels} ({human_size(sizes[sha])}, SHA-256 {sha[:12]}…) exceeds "
                f"this deployment's scan limit of {human_size(limit)}."
            )
            if all(files_here[i].get("blob") in inspected for i in ids):
                self.file_warnings.append(f"{description} Iki can use its existing scan decision.")
            elif settings.IKI_FILES_SCAN_OVERSIZE_POLICY == "allow":
                self.file_warnings.append(
                    f"{description} This deployment permits files of this size without a scan "
                    "and records the exception."
                )
            else:
                self.problems.append(
                    f"{description} Ask the administrator to set up scanning for larger files."
                )
        for sha, size in carried.items():
            if size > limit and sha not in names:
                self.file_warnings.append(
                    f"Unused blob {sha} ({human_size(size)}) exceeds the scan limit of "
                    f"{human_size(limit)}. Iki skips it."
                )

    # Registry entries ---------------------------------------------------------------------

    def _entries(self) -> None:
        """Finds each entry's identity in the project's registry, as registering it would."""
        registry_id = registry_of(self.made.project)
        # Without their history's values: how many revisions each has is what's needed.
        lines = [
            {
                **{k: v for k, v in e.items() if k not in ("revisions", "history")},
                "revisions": len(e.get("revisions") or ()),
            }
            for e in self.bundle.records("entries.ndjson")
        ]
        self.entries = {e["id"]: e for e in lines}
        digests: dict[str, str] = {}
        for line in lines:
            entity_type = registry.types().get(line["type"])
            if entity_type is None or not shape(line["type"]).has_entries:
                continue  # Its type's problem is the plan's already, or it isn't one.
            form = shape(line["type"])
            try:
                digest = identity.hash_of(
                    _typed(form, line["values"]),
                    entity_type,
                    lambda f: self.file_sha.get(str(f), ""),
                )
            except (ValueError, TypeError):
                digest = None
            if digest is not None:
                digests[line["id"]] = digest
        here = {
            e.identity_hash: e
            for e in Entity.objects.filter(
                registry_id=registry_id, identity_hash__in=list(digests.values())
            ).select_related("superseded_by")
        }
        taken_ids = {
            str(pk)
            for pk in Entity.objects.filter(pk__in=list(self.entries)).values_list("pk", flat=True)
        }
        remapped = self._remapped_ids({key for key in taken_ids if digests.get(key) not in here})
        taken_hrids = set(
            Entity.objects.filter(
                hrid__in=[e["hrid"] for e in lines], entry__isnull=True
            ).values_list("hrid", flat=True)
        )
        for line in lines:
            digest = digests.get(line["id"])
            if digest is None:
                self.resolved[line["id"]] = _Entry(
                    None,
                    remapped.get(line["id"], uuid.UUID(line["id"])),
                    "",
                    f"{line['hrid']}'s identity can't be read here: is its type's plugin here?",
                )
                continue
            found = here.get(digest)
            entity_type = registry.types().get(line["type"])
            listed = entity_type is not None and entity_type.is_lab_list
            if found is not None:
                self.counts.entries_here += 1
                why = self._against_entry(line, found)
                self.resolved[line["id"]] = _Entry(found, found.pk, found.hrid, why)
                if listed and why:
                    self.unnamable[uuid.UUID(line["id"])] = why
                continue
            if listed:
                # A lab list's option (ADR 0270) is its curators' to add, not an import's:
                # the bundle's records name it by its code, which the list here must have.
                assert entity_type is not None  # noqa: S101 - it's a list
                code = (line.get("values") or {}).get(LIST_CODE)
                why = (
                    f"It names `{code}` of {entity_type.label_plural}, which this registry's "
                    "list hasn't got: its curators add it first."
                )
                self.resolved[line["id"]] = _Entry(
                    None, remapped.get(line["id"], uuid.UUID(line["id"])), "", why
                )
                self.unnamable[uuid.UUID(line["id"])] = why
                continue
            self.counts.registered += 1
            pk = remapped.get(line["id"], uuid.UUID(line["id"]))
            hrid = line["hrid"] if line["hrid"] not in taken_hrids else ""
            if not hrid:
                self.counts.renumbered += 1
            self.resolved[line["id"]] = _Entry(None, pk, hrid)

        for batch in _batched(lines, BATCH):
            checks = _UniqueChecks(entry=True)
            for line in batch:
                entry = self.resolved[line["id"]]
                if entry.here is None and not entry.why:
                    form = shape(line["type"])
                    checks.add(line["id"], form, _typed(form, line["values"]))
            for source_id, why in checks.clashes(self.made.project, self.records).items():
                self.resolved[source_id].why = why

    def _remapped_ids(self, taken: set[str]) -> dict[str, uuid.UUID]:
        """Choose stable IDs for new entries whose source UUID belongs to something else.

        The import owns the UUID namespace. Reserve the bundle's other entries and records
        too: both occupy the entity table. Check proposed IDs together against that table
        before accepting them, retrying only collisions.
        """
        remapped: dict[str, uuid.UUID] = {}
        if not taken:
            return remapped
        reserved = {uuid.UUID(key) for key in self.entries}
        attempt = 0
        while taken:
            candidates = {
                key: uuid.uuid5(self.made.pk, f"entry:{key}:{attempt}") for key in sorted(taken)
            }
            occupied = set(
                Entity.objects.filter(pk__in=candidates.values()).values_list("pk", flat=True)
            )
            for key, candidate in candidates.items():
                if (
                    candidate not in reserved
                    and str(candidate) not in self.records
                    and candidate not in occupied
                ):
                    remapped[key] = candidate
                    reserved.add(candidate)
                    taken.remove(key)
            attempt += 1
        return remapped

    @staticmethod
    def _against_entry(line: dict[str, Any], here: Entity) -> str:
        """Why the bundle's entry can't be the one here: another type, superseded, or a
        fact with another value, which only its registrars change."""
        if here.type != line["type"]:
            return f"It's registered here already as a {here.type}, {here.hrid}."
        if here.superseded_by is not None:
            return (
                f"It's registered here as {here.hrid}, which was superseded by "
                f"{here.superseded_by.hrid}."
            )
        found = registry.types().get(here.type)
        if found is not None and found.is_lab_list:
            # A lab list's option is its code here (ADR 0270): its label, description and
            # place are this registry's curators', whatever the bundle's registry calls it.
            return ""
        form = shape(here.type)
        fields = form.entry_fields()
        current = entity_services.current_values(entity_services.specific(here))
        theirs = _typed(form, line["values"])
        for name, value in theirs.items():
            f = fields.get(name)
            if f is None or f.registry != "fact" or value is None or value == []:
                continue
            mine = current.get(name)
            if mine is not None and mine != [] and mine != value:
                return f"Its {f.label or name} isn't {here.hrid}'s here: a registry fact " + (
                    "that's fixed: no one changes it."
                    if f.immutable
                    else "only its registrars change."
                )
        return ""

    # Entities -----------------------------------------------------------------------------

    def _entities(self, batch: list[dict[str, Any]]) -> None:
        ids = [uuid.UUID(e["id"]) for e in batch]
        existing = {e.pk: e for e in Entity.objects.filter(pk__in=ids)}
        history: dict[uuid.UUID, list[uuid.UUID]] = {}
        for entity_id, revision_id in (
            Revision.objects.filter(entity_id__in=existing)
            .order_by("entity_id", "number")
            .values_list("entity_id", "id")
        ):
            history.setdefault(entity_id, []).append(revision_id)
        taken = set(
            Entity.objects.filter(hrid__in=[e["hrid"] for e in batch]).values_list(
                "hrid", flat=True
            )
        )
        held = dict(
            Entity.objects.filter(
                owner_project=self.made.project,
                entry_id__in=[r.pk for r in self.resolved.values() if r.here is not None],
            ).values_list("entry_id", "hrid")
        )
        checks = _UniqueChecks(entry=False)
        rows = [self._entity(line, existing, history, taken, held, checks) for line in batch]
        clashes = checks.clashes(self.made.project, self.records)
        for line, row in zip(batch, rows, strict=True):
            if why := clashes.get(line["id"]):
                row.action, row.adds, row.why = EntityPlan.CONFLICT, 0, why
            self._count_entity(line, row)
        ImportEntity.objects.bulk_create(rows, batch_size=BATCH)

    def _entity(
        self,
        line: dict[str, Any],
        existing: dict[uuid.UUID, Entity],
        history: dict[uuid.UUID, list[uuid.UUID]],
        taken: set[str],
        held: dict[uuid.UUID, str],
        checks: _UniqueChecks,
    ) -> ImportEntity:
        entity_id = uuid.UUID(line["id"])
        revisions = [uuid.UUID(r) for r in line["revisions"]]
        values = dict(line["current"])
        if line["bodies"]:
            self.notebook_bodies[line["id"]] = set(line["bodies"])
        entry = self.resolved.get(line.get("entry") or "")
        # How many revisions of its entry's history the bundle has (ADR 0378): none from
        # a bundle made before, or for an entry whose history didn't go.
        entry_history = int(self.entries.get(line.get("entry") or "", {}).get("revisions") or 0)
        if line.get("entry") and line["entry"] in self.entries:
            values = {**self.entries[line["entry"]]["values"], **values}
        row = ImportEntity(
            id=self.kept_entities.get(str(entity_id)),
            bundle_import=self.made,
            entity_id=entity_id,
            type=line["type"],
            hrid=line["hrid"],
            hrid_here=line["hrid"],
            title=_title(line, values),
            revisions=len(revisions),
        )
        here = existing.get(entity_id)
        if line.get("entry") and entry is None:
            raise reading.BundleError(
                f"{line['hrid']} is a record of a registry entry the bundle doesn't have."
            )
        if entry is not None:
            row.entry_id, row.registers = entry.pk, entry.here is None
            row.hrid_here = entry.hrid
        if here is not None:
            row.hrid_here = here.hrid
            action, adds, why = self._against(here, history.get(entity_id, []), revisions)
            if entry is not None and here.entry_id != entry.pk and action != EntityPlan.CONFLICT:
                action, adds, why = (
                    EntityPlan.CONFLICT,
                    0,
                    f"It's here already as {here.hrid}, a record of another registry entry.",
                )
            row.action, row.adds, row.why = action, adds, why
        elif entry is not None:
            row.action, row.adds = EntityPlan.NEW, len(revisions)
            if entry.why:
                row.action, row.adds, row.why = EntityPlan.CONFLICT, 0, entry.why
            elif entry.here is not None and entry.pk in held:
                row.action, row.adds, row.why = (
                    EntityPlan.CONFLICT,
                    0,
                    f"{self.made.project.name} has {held[entry.pk]} already, a record of the "
                    "same registry entry: a project has one record of each.",
                )
            elif entry.here is not None:
                row.why = f"Its registry entry here is {entry.hrid}." + (
                    " It keeps its own history: the bundle's isn't merged into it."
                    if entry_history
                    else ""
                )
            elif not entry.hrid:
                row.why = (
                    f"{line['hrid']} is another entity's HRID here: it's registered with a new one"
                    + (_with_history(entry_history) if entry_history else "")
                    + "."
                )
            elif entry_history:
                row.why = f"Its registry entry is registered here{_with_history(entry_history)}."
        else:
            row.action, row.adds = EntityPlan.NEW, len(revisions)
            if line["hrid"] in taken:
                row.hrid_here = ""
                row.why = f"{line['hrid']} is another entity's HRID here."
                self.counts.renumbered += 1
        entity_type = registry.types().get(line["type"])
        if row.action in (EntityPlan.NEW, EntityPlan.UPDATE) and self.unnamable:
            form = shape(line["type"]) if entity_type is not None else None
            named = reference_ids(form.fields(), _typed(form, values)) if form else set()
            blocked = sorted(named & self.unnamable.keys())
            if blocked:
                row.action, row.adds, row.why = EntityPlan.CONFLICT, 0, self.unnamable[blocked[0]]
        if row.action in (EntityPlan.NEW, EntityPlan.UPDATE) and entity_type is not None:
            work_errors = requests.check_work_item(
                self.made.project, entity_type.qualified_name, values
            )
            clash = "; ".join(message for errors in work_errors.values() for message in errors)
            if not clash:
                form = shape(entity_type.qualified_name)
                name = form.vendor_barcode
                if name is not None and form.is_reserved_vendor_code(name, values.get(name)):
                    clash = f"Its {name} {RESERVED_VENDOR_MESSAGE}"
                else:
                    checks.add(line["id"], form, values)
            if clash:
                row.action, row.adds, row.why = EntityPlan.CONFLICT, 0, clash
        return row

    def _count_entity(self, line: dict[str, Any], row: ImportEntity) -> None:
        """Count the final decision once all the batch's unique values have been checked."""
        if row.registers and row.action in (EntityPlan.NEW, EntityPlan.UPDATE):
            source = self.entries[line["entry"]]
            entry_history = source["revisions"]
            self.members["entries"][source["id"]] = {
                "label": source["hrid"],
                "registry": str(registry_of(self.made.project)),
                # Registered with its history (ADR 0378): its revisions, as they were made.
                **({"history": entry_history} if entry_history else {}),
            }
        setattr(self.counts, str(row.action), getattr(self.counts, str(row.action)) + 1)
        self.counts.revisions += row.adds

    def _against(
        self, here: Entity, mine: list[uuid.UUID], theirs: list[uuid.UUID]
    ) -> tuple[str, int, str]:
        if here.purged_at is not None:
            return EntityPlan.CONFLICT, 0, f"{here.hrid}'s plugin was purged here."
        if here.owner_project_id != self.made.project_id:
            return (
                EntityPlan.CONFLICT,
                0,
                f"It's here already as {here.hrid}, in another project: an entity belongs to "
                "one project.",
            )
        if mine == theirs:
            return EntityPlan.SKIP, 0, "Here already, as it is."
        if theirs[: len(mine)] == mine:
            if here.released_review_revision is not None:
                return (
                    EntityPlan.CONFLICT,
                    0,
                    f"{here.hrid} has been released and cannot be changed.",
                )
            sent = sent_request(here)
            if sent:
                return EntityPlan.CONFLICT, 0, sent
            added = len(theirs) - len(mine)
            return EntityPlan.UPDATE, added, ""
        if mine[: len(theirs)] == theirs:
            later = len(mine) - len(theirs)
            return (
                EntityPlan.SKIP,
                0,
                f"Here already, with {later:,} later revision{'' if later == 1 else 's'} of "
                "this deployment's own.",
            )
        return (
            EntityPlan.CONFLICT,
            0,
            f"{here.hrid} changed both here and where the bundle is from since it was last "
            "imported: Iki doesn't merge two histories.",
        )

    # Outside ------------------------------------------------------------------------------

    def _outside(self) -> dict[str, Any]:
        # A line without a kind is a record's, as a bundle made before files and runs were
        # listed has (ADR 0378).
        lines = [
            {"kind": "record", "name": None, "revision": None, **o}
            for o in self.bundle.lines("outside.ndjson")
        ]
        ids = {kind: [o["id"] for o in lines if o["kind"] == kind] for kind in OUTSIDE_KINDS}
        # A reference to a registry entry holds it only for a project with a record of it.
        here = (
            set(
                Entity.objects.filter(pk__in=ids["record"], registry__isnull=True)
                .filter(
                    Q(owner_project=self.made.project) | ~Q(type__in=requests.work_item_types())
                )
                .values_list("pk", flat=True)
            )
            | set(
                access.held_entries(self.made.project)
                .filter(pk__in=ids["record"])
                .values_list("pk", flat=True)
            )
            # A file or run a notebook names is here if it is anywhere here: its readers
            # show it to whoever may read it.
            | set(File.objects.filter(pk__in=ids["file"]).values_list("pk", flat=True))
            | set(ActionRun.objects.filter(pk__in=ids["run"]).values_list("pk", flat=True))
        )
        # A move's project's references to its other projects' records (ADR 0380): they
        # arrive with the move, before this project is applied or with it.
        from iki_server.bundles import moves

        coming = moves.arriving(self.made)
        items = []
        for o in lines:
            found = uuid.UUID(o["id"]) in here
            items.append(
                {
                    **o,
                    "here": found,
                    **({"arriving": True} if not found and o["id"] in coming else {}),
                }
            )
        self.members["outside"] = {
            i["id"]: {
                "label": i["hrid"] or i["name"] or i["id"],
                "here": i["here"],
                **({"arriving": True} if i.get("arriving") else {}),
            }
            for i in items
        }
        # Values refer to them now (history's references needn't resolve): they must be here.
        # A file or run only a notebook names needn't: the gap is listed, and its readers
        # show it once it's here. Nor need a record only a ledger names: its rows wait for it
        # (ADR 0378). Nor one of a move's other projects' records: it arrives with the move
        # (ADR 0380).
        missing = [
            i
            for i in items
            if not i["here"]
            and not i.get("arriving")
            and i["kind"] == "record"
            and i["why"] not in ("history", "run", "ledger")
        ]
        if missing:
            named = ", ".join(i["hrid"] or i["id"] for i in missing[:5])
            more = f" and {len(missing) - 5:,} more" if len(missing) > 5 else ""
            self.problems.append(
                f"Its entities refer to {named}{more}, which aren't in it or here: import "
                "them first, or export what refers to them with them."
            )
        return {
            "count": len(items),
            "here": sum(1 for i in items if i["here"]),
            "arriving": sum(1 for i in items if i.get("arriving")),
            "first": [
                {**item, "kind": "entity"} if item["kind"] == "record" else item
                for item in items[:OUTSIDE_SHOWN]
            ],
        }


def _waiting(sections: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The rows joining the bundle's records to another project's that wait for that project
    to be imported here (ADR 0378), from each member's section that has them: they don't
    stop the import, and the bundle that brings the other end adds them."""
    count, first = 0, []
    for name, section in sections.items():
        waiting = section.pop("waiting", None)
        if not waiting:
            continue
        count += waiting["count"]
        first += [{**row, "member": name} for row in waiting["first"]]
    return {"count": count, "first": first[:WAITING_SHOWN]}


def sent_request(here: Entity) -> str:
    """Why an import can't add revisions to a record that's a request sent from here to a
    service (ADR 0132), or "" if it isn't one. A bundle's revisions are the whole record's,
    the service's fields and what it sends among them, and the service works it here: each
    side changes only its own fields, as itself. The database's guard refuses the service's
    columns too, but this says why before anything's applied."""
    if requests.spec_of(here.type) is None:
        return ""
    request = requests.of(here)
    if request is None:
        return ""
    return (
        f"{here.hrid} is a request sent to {request.service.name}, which works it here: an "
        "import doesn't change a request once it's sent, as each side changes only its own "
        "fields. Change it here instead."
    )


def _with_history(revisions: int) -> str:
    return f", with its history ({revisions:,} revision{'' if revisions == 1 else 's'})"


def _number(revision: dict[str, Any]) -> int:
    return int(revision["number"])


def _batched(lines: Iterable[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    it = iter(lines)
    while batch := list(islice(it, size)):
        yield batch


def _planned(line: dict[str, Any]) -> dict[str, Any]:
    """What planning needs of a record's line, its history read beside it: its revisions'
    IDs, oldest first; its values now; and which of its revisions' notebook bodies need
    their numbered edits: the first, and each later one that edited the body (a title or
    state change can repeat the body in history without editing it)."""
    bodies = {
        h["revision"]
        for h in line["history"]
        if h["table"] == notebooks.ENTRY and h["values"].get(notebooks.BODY)
    }
    return {
        **{k: v for k, v in line.items() if k not in ("revisions", "history")},
        "revisions": [r["id"] for r in sorted(line["revisions"], key=_number)],
        "current": _current(line),
        "bodies": sorted(
            {min(bodies)}
            | {
                r["number"]
                for r in line["revisions"]
                if r["number"] in bodies and notebooks.BODY in r["changed_fields"]
            }
        )
        if bodies
        else [],
    }


def _held(lines: Iterable[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    """``lines``, planned, in batches of at most :data:`BATCH` records and, unless one
    record has more, :data:`BATCH_REVISIONS` revisions."""
    batch: list[dict[str, Any]] = []
    held = 0
    for line in lines:
        batch.append(line)
        held += len(line["revisions"])
        if len(batch) >= BATCH or held >= BATCH_REVISIONS:
            yield batch
            batch, held = [], 0
    if batch:
        yield batch


def _current(line: dict[str, Any]) -> dict[str, Any]:
    """The entity's values at its latest revision: each table's latest row, merged."""
    latest: dict[str, dict[str, Any]] = {}
    for row in sorted(line["history"], key=lambda r: int(r["revision"])):
        latest[row["table"]] = row["values"]
    out: dict[str, Any] = {}
    for values in latest.values():
        out.update(values)
    return out


def _title(line: dict[str, Any], values: dict[str, Any]) -> str:
    entity_type = registry.types().get(line["type"])
    if entity_type is None:
        return str(line["hrid"])
    try:
        return titles.render(
            registry.effective(entity_type.qualified_name).display_title,
            values,
            line["hrid"],
            shape(line["type"]).fields(),
        )
    except (KeyError, TypeError, ValueError):
        return str(line["hrid"])


def _typed(form: Shape, values: dict[str, Any]) -> dict[str, Any]:
    """Values from a bundle's JSON as the database has them, for identity hashes."""
    out: dict[str, Any] = {}
    fields = form.fields()
    for name, value in values.items():
        f = fields.get(name)
        if f is None or value is None:
            out[name] = value
        elif f.is_rows and f.items is not None and isinstance(value, list):
            cells = f.items.fields
            out[name] = [
                {n: _one(cell, row.get(n)) for n, cell in cells.items()}
                for row in value
                if isinstance(row, dict)
            ]
        elif f.type == "list" and f.items is not None and isinstance(value, list):
            out[name] = [_one(f.items, v) for v in value]
        else:
            out[name] = _one(f, value)
    return out


def _one(f: Field, value: Any) -> Any:  # noqa: ANN401 - JSON in, a database value out
    if value is None:
        return None
    if f.type == "ref":
        return uuid.UUID(str(value))
    if f.type == "datetime":
        return dt.datetime.fromisoformat(str(value))
    if f.type == "date":
        return dt.date.fromisoformat(str(value))
    return value


@dataclass
class _UniqueChecks:
    """One lookup per unique field in a batch, with conflicts in declaration order."""

    entry: bool
    values: dict[str, set[str]] = field(default_factory=dict)
    checks: list[tuple[str, str, str, str]] = field(default_factory=list)

    def add(self, source_id: str, form: Shape, values: dict[str, Any]) -> None:
        for part in form.parts:
            if part.entry != self.entry:
                continue
            for name, f in part.fields.items():
                value = values.get(name)
                if not f.unique or f.removed or value is None:
                    continue
                key = unique.key(part.model, name)
                text = str(value)
                self.values.setdefault(key, set()).add(text)
                self.checks.append((source_id, key, text, f.label or name))

    def clashes(self, project: Project, bundled: Container[str]) -> dict[str, str]:
        holders: dict[tuple[str, str], str] = {}
        for key, values in self.values.items():
            rows = unique.rows(key, values)
            if self.entry:
                # A registry conflict tells the project only that the value is taken.
                entries = rows.filter(registry_id=registry_of(project))
                for stored in entries.values_list("value", flat=True):
                    holders[key, unique.text(stored)] = "another registry entry"
            else:
                records = rows.filter(project=project).order_by("pk")
                for stored, pk, hrid in records.values_list("value", "entity_id", "entity__hrid"):
                    # The bundle sets the new values of every record it contains,
                    # including the record itself and records in later batches.
                    if str(pk) not in bundled:
                        holders.setdefault((key, unique.text(stored)), hrid)

        conflicts: dict[str, str] = {}
        for source_id, key, value, label in self.checks:
            holder = holders.get((key, value))
            if holder is not None and source_id not in conflicts:
                scope = "in a registry" if self.entry else "entities in a project"
                conflicts[source_id] = (
                    f"Its {label} {value} is {holder}'s here already: no two {scope} share it."
                )
        return conflicts
