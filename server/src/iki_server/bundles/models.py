"""Bundles: exports of a project's entities for another deployment, and imports from one."""

from typing import Any, ClassVar, cast

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from iki_server.core.ids import uuid7
from iki_server.org.models import Project


class ExportState(models.TextChoices):
    QUEUED = "queued", "Queued"
    WRITING = "writing", "Writing"
    READY = "ready", "Ready"
    FAILED = "failed", "Failed"
    #: Its archive was deleted when it expired; the record stays.
    EXPIRED = "expired", "Expired"


class BundleExport(models.Model):
    """A bundle someone asked for (ADR 0096): what they picked and why, and once it's written,
    the archive's SHA-256, size and what it holds. The archive is kept for a week."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    # Queue history expires independently of the request (ADR 0430).
    task_id = models.UUIDField(null=True, editable=False)
    archive_id = models.UUIDField(null=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    via = models.CharField(max_length=16)
    reason = models.TextField()
    #: What was picked, in words, as the bundle says it.
    selection = models.TextField()
    picked = ArrayField(models.UUIDField())
    #: The selection is the whole project (ADR 0378): its records are found as the bundle is
    #: written, so ``picked`` is empty.
    whole_project = models.BooleanField(default=False, db_default=False)
    #: The local identities needed to read the exact retained archive.
    references = ArrayField(models.UUIDField(), null=True)
    #: The immutable sources checked before the archive was written, including registrations.
    scanned_blobs = ArrayField(models.UUIDField(), null=True)
    #: Frozen revision selection and authorization for an inspection export.
    inspection = models.JSONField(null=True)
    #: Safe to show to the requester. Contains no identifiers for withheld items.
    inspection_result = models.JSONField(default=dict, blank=True)
    #: The file identities needed to download an inspection export.
    inspection_files = ArrayField(models.UUIDField(), null=True)
    state = models.CharField(max_length=16, choices=ExportState.choices, default=ExportState.QUEUED)
    #: Why it failed, said to the person who asked.
    error = models.TextField(blank=True, default="")
    sha256 = models.CharField(max_length=64, blank=True, default="")
    size = models.BigIntegerField(null=True, blank=True, db_comment="Bytes.")
    #: Its entities, revisions, files and what's outside it, as bundle.json counts them.
    counts = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(db_default=Now())
    finished_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "iki_bundle_export"
        db_table_comment = "Bundles of a project's entities asked for, for another deployment."
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["project", "-created_at"], name="iki_bundle_export_by_project"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(condition=~Q(reason=""), name="iki_bundle_export_reason"),
            models.CheckConstraint(
                condition=~Q(state="ready") | Q(sha256__regex=r"^[0-9a-f]{64}$"),
                name="iki_bundle_export_ready_sha256",
            ),
        ]

    #: Not stored: an inspection export's records, named as the API's caller can read them now.
    named: dict[str, Any]

    def inspection_plan(self) -> dict[str, Any]:
        """The persisted selection for an inspection export."""
        assert self.inspection is not None  # noqa: S101 - only called for inspection rows
        return cast("dict[str, Any]", self.inspection)

    def __str__(self) -> str:
        return f"Bundle of {self.selection}"[:254]


EVIDENCE_BATCH = 1024


class InspectionBatch(models.Model):
    """Evidence visible when a request was made. Source rows can be purged independently."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    export = models.ForeignKey(
        BundleExport, on_delete=models.CASCADE, related_name="+", db_index=False
    )
    entity_id = models.UUIDField()
    kind = models.CharField(max_length=12)
    ids = ArrayField(models.UUIDField(), size=EVIDENCE_BATCH)

    class Meta:
        db_table = "iki_inspection_batch"
        db_table_comment = "Frozen inspection evidence until the export is written."
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["export", "entity_id", "kind"], name="iki_inspection_evidence"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(ids__len__range=(1, EVIDENCE_BATCH)), name="iki_inspection_batch_size"
            ),
        ]


class ImportState(models.TextChoices):
    #: Its archive is being uploaded (see its upload).
    UPLOADING = "uploading", "Uploading"
    #: Checking the archive and its signature, and working out the plan.
    PLANNING = "planning", "Planning"
    PLANNED = "planned", "Planned"
    #: The archive didn't check out, or isn't from a deployment this one trusts.
    REFUSED = "refused", "Refused"
    APPLYING = "applying", "Applying"
    APPLIED = "applied", "Applied"
    FAILED = "failed", "Failed"
    #: Discarded before it was applied; its archive goes under its project's retention.
    DISCARDED = "discarded", "Discarded"


class EntityPlan(models.TextChoices):
    NEW = "new", "New"
    #: Here at an earlier revision, from an earlier import: the newer ones are added.
    UPDATE = "update", "Newer revisions"
    #: Here as it is, or with later revisions of this deployment's own: nothing changes.
    SKIP = "skip", "Here already"
    CONFLICT = "conflict", "Conflict"


class BundleImport(models.Model):
    """A bundle uploaded to import into a project (ADR 0096): who brought it and from where,
    what checking it found, and the plan for each entity and person before anything changes."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    # Queue history expires independently of the request (ADR 0430).
    task_id = models.UUIDField(null=True, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    via = models.CharField(max_length=16)
    upload = models.OneToOneField(
        "iki_files.Upload", on_delete=models.PROTECT, related_name="bundle_import"
    )
    state = models.CharField(
        max_length=16, choices=ImportState.choices, default=ImportState.UPLOADING
    )
    #: A discard commits before storage cleanup. Maintenance retries after a hold or outage.
    archive_pending_deletion = models.BooleanField(default=False)
    #: Why it was refused or failed, said to the person importing it.
    error = models.TextField(blank=True, default="")
    sha256 = models.CharField(max_length=64, db_comment="The archive's, as uploaded.")
    size = models.BigIntegerField(db_comment="The archive's, in bytes.")
    #: bundle.json's ID, once it's read.
    bundle_id = models.UUIDField(null=True, blank=True)
    #: Where it's from, as its bundle.json says: deployment, URL, Iki release, who exported
    #: it, when and why, and from which project.
    source = models.JSONField(default=dict, blank=True)
    #: Which deployment it's from (ADR 0380): its ID, or, for a bundle made before
    #: deployments had IDs, its name. What matches it to earlier imports from there.
    source_deployment = models.CharField(max_length=100, blank=True, default="")
    #: The name this deployment trusts its signature's key under: the source's deployment ID
    #: or its environment's name (``IKI_BUNDLE_TRUSTED_KEYS``).
    trusted_as = models.CharField(max_length=100, blank=True, default="")
    #: ``bundle.json`` and its signature as they were in the archive, kept once it's planned,
    #: so what it brought can be checked against the source's signature after the archive is
    #: gone (``iki-server verify_imported_history``, ADR 0378).
    manifest = models.BinaryField(null=True, blank=True)
    signature = models.BinaryField(null=True, blank=True)
    #: The plan's summary: its counts, its types, files and what's outside it, and the
    #: problems that keep it from being applied.
    plan = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(db_default=Now())
    planned_at = models.DateTimeField(null=True, blank=True)
    #: Who confirmed applying it, and why.
    confirmation = models.ForeignKey(
        "iki_audit.AuditEvent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.TextField(blank=True, default="")
    applied_at = models.DateTimeField(null=True, blank=True)
    #: The reviewed email mapping an admin gave it (ADR 0382): who some of the bundle's people
    #: are here. ``entries``, each a CSV line's ``line`` number, ``source`` (an email address
    #: or a person's ID in the bundle) and ``target`` (an address here); who gave it
    #: (``by``), when (``at``), and the file's ``name``. Empty: none.
    people_mapping = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "iki_bundle_import"
        db_table_comment = "Bundles from other deployments, uploaded to import into a project."
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["project", "-created_at"], name="iki_bundle_import_by_project"),
            models.Index(fields=["source_deployment", "state"], name="iki_bundle_import_by_source"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$"), name="iki_bundle_import_sha256"
            ),
        ]

    def __str__(self) -> str:
        return f"Import of {self.sha256[:12]}"

    @property
    def source_label(self) -> str:
        """Where it's from, as people know that deployment (ADR 0380)."""
        source = self.source or {}
        return str(source.get("label") or source.get("deployment") or self.trusted_as)


class ImportEntity(models.Model):
    """What importing does to one of a bundle's entities."""

    id = models.BigAutoField(primary_key=True)
    bundle_import = models.ForeignKey(BundleImport, on_delete=models.CASCADE, related_name="+")
    entity_id = models.UUIDField(db_comment="Its ID, which an import keeps.")
    type = models.CharField(max_length=112)
    hrid = models.CharField(max_length=32, db_comment="Its HRID where it's from.")
    #: Its HRID here: the same, or blank when it's renumbered from this deployment's own
    #: sequence as it's applied.
    hrid_here = models.CharField(max_length=32, blank=True, default="")
    title = models.TextField(blank=True, default="")
    action = models.CharField(max_length=16, choices=EntityPlan.choices)
    revisions = models.PositiveIntegerField(db_comment="How many it has in the bundle.")
    #: How many of them are added here.
    adds = models.PositiveIntegerField(default=0)
    #: Why it's skipped or a conflict, or what else happens to it, for people.
    why = models.TextField(blank=True, default="")
    #: For a record of a registry entry (ADR 0115): the entry here, or the ID the import
    #: registers it with, and whether it does.
    entry_id = models.UUIDField(null=True, blank=True)
    registers = models.BooleanField(default=False)

    class Meta:
        db_table = "iki_bundle_import_entity"
        db_table_comment = "What an import does to each entity in its bundle."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["bundle_import", "entity_id"], name="iki_bundle_import_entity_once"
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["bundle_import", "action", "id"], name="iki_import_entity_action"),
            # Finding an entity by the HRID it had where it was imported from.
            models.Index(fields=["hrid"], name="iki_import_entity_hrid"),
            models.Index(fields=["entity_id"], name="iki_import_entity_entity"),
        ]

    def __str__(self) -> str:
        return f"{self.hrid}: {self.action}"


class ImportPerson(models.Model):
    """Someone a bundle's records name, and who they are here (ADR 0382): matched by what
    their identity provider vouched for, by the reviewed email mapping, or else a
    placeholder made as the import is applied."""

    id = models.BigAutoField(primary_key=True)
    bundle_import = models.ForeignKey(BundleImport, on_delete=models.CASCADE, related_name="+")
    source_id = models.UUIDField(db_comment="Their ID where the bundle is from.")
    kind = models.CharField(max_length=16, db_comment="person or service.")
    name = models.CharField(max_length=200)
    email = models.CharField(max_length=254)
    #: Who they are here; None means a placeholder, made as the import is applied.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    #: How the source knew them, as the bundle says (ADR 0382): the provider that verified
    #: their address (``email_verified_by``), whether it was typed on a personal install
    #: (``email_typed``), and their IDs at providers (``identities``).
    identity = models.JSONField(default=dict, blank=True)
    #: The rule that says who they are here: ``here`` (the bundle is from this deployment),
    #: ``imported`` (an earlier import from the same deployment), ``external_id``,
    #: ``user_name``, ``email``, ``address`` (a service account's), ``mapping``; blank for a
    #: placeholder nobody named.
    matched_by = models.CharField(max_length=16, blank=True, default="")
    #: Why, in words, for the admin reviewing the plan.
    why = models.TextField(blank=True, default="")
    #: Someone here with their address, whom no rule matched: the admin confirms it's them by
    #: naming them in the mapping.
    suggested = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    #: For a placeholder: the address whose verified owner takes it over, if any.
    claimable_by = models.CharField(max_length=254, blank=True, default="")

    class Meta:
        db_table = "iki_bundle_import_person"
        db_table_comment = "Who each person an import's bundle names is on this deployment."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["bundle_import", "source_id"], name="iki_bundle_import_person_once"
            ),
        ]

    def __str__(self) -> str:
        return self.email


class ImportedEvent(models.Model):
    """One of the source's audit events, as an applied import brought it (ADR 0378):
    provenance, never part of this deployment's audit log, which is never backdated.

    Each row is a line of the bundle's ``audit.ndjson``: its exact bytes, as signed, and the
    fields read from it. Every line of every applied import is kept, so each import's member
    rehashes to the SHA-256 its signed ``bundle.json`` lists. An event a later import brings
    again is stored again for that import; readers show each source event once, as its
    first import's row (the lowest ``id``). Rows are never changed or deleted: the app's
    role may only INSERT and SELECT them, and triggers refuse the rest to every role.
    """

    APPEND_ONLY = True

    id = models.BigAutoField(primary_key=True)
    bundle_import = models.ForeignKey(BundleImport, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField(db_comment="Its line's number in audit.ndjson, from 1.")
    #: The line exactly as it was in the archive, its line end included.
    line = models.BinaryField()
    event_id = models.UUIDField(db_comment="The event's ID where it was recorded.")
    occurred_at = models.DateTimeField()
    action = models.CharField(max_length=64)
    via = models.CharField(max_length=16)
    target_type = models.CharField(max_length=32, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    target_label = models.CharField(max_length=254, blank=True)
    data = models.JSONField(default=dict, blank=True)
    request_id = models.CharField(max_length=128, blank=True)
    #: The deployment that recorded it, when that isn't the import's source: an event the
    #: source had itself imported from a third, before it moved again. Its label (ADR 0380).
    origin = models.TextField(blank=True)
    #: That deployment's ID (ADR 0380), when the line gave it.
    origin_id = models.CharField(max_length=36, blank=True, default="")
    actor_name = models.CharField(max_length=200, blank=True, default="", db_default="")
    project_name = models.CharField(max_length=100, blank=True, default="", db_default="")
    #: The actor's email address there, when they acted.
    actor_label = models.CharField(max_length=254, blank=True)
    #: Who the actor is here, as the import matched them (or their placeholder).
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "iki_bundle_imported_event"
        db_table_comment = "Audit events from other deployments, as imports brought them."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["bundle_import", "number"], name="iki_bundle_imported_event_line"
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["target_id", "occurred_at"], name="iki_imported_event_target"),
            models.Index(fields=["event_id", "id"], name="iki_imported_event_first"),
        ]

    def __str__(self) -> str:
        return f"{self.occurred_at:%Y-%m-%d %H:%M:%S} {self.actor_label or 'system'} {self.action}"


# --- Moves (ADR 0380) ---------------------------------------------------------------------------


class OutgoingMoveState(models.TextChoices):
    #: The deployment is read-only, and its projects' bundles are being written.
    EXPORTING = "exporting", "Exporting"
    #: Every bundle is written and the move manifest signed: they're to be downloaded and
    #: imported where the work goes.
    READY = "ready", "Ready"
    #: A bundle couldn't be written: abandon the move, and start it again.
    FAILED = "failed", "Failed"
    #: The operator ended it once the other deployment had it all: no longer read-only.
    ENDED = "ended", "Ended"
    #: The operator abandoned it: no longer read-only, and nothing moved.
    ABANDONED = "abandoned", "Abandoned"


#: The states of a move that's still under way: the deployment is read-only in each.
OPEN_MOVE_STATES = (
    OutgoingMoveState.EXPORTING,
    OutgoingMoveState.READY,
    OutgoingMoveState.FAILED,
)


class OutgoingMove(models.Model):
    """This deployment's work moving to another (ADR 0380): read-only from its start until an
    Org Admin ends or abandons it, one whole-project bundle per project, and a signed
    manifest that names them and the order they're applied in."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    via = models.CharField(max_length=16)
    reason = models.TextField()
    #: The read-only reason it set, which names it: ending it lifts read-only only if the
    #: reason is still this one.
    read_only_reason = models.CharField(max_length=1000)
    state = models.CharField(
        max_length=16, choices=OutgoingMoveState.choices, default=OutgoingMoveState.EXPORTING
    )
    error = models.TextField(blank=True, default="")
    #: The projects it leaves behind and why: each sample project (ADR 0360).
    skipped = models.JSONField(default=list, blank=True)
    #: ``move.json`` and its signature by this deployment's bundle key, once every bundle
    #: is written.
    manifest = models.BinaryField(null=True, blank=True)
    signature = models.BinaryField(null=True, blank=True)
    started_at = models.DateTimeField(db_default=Now())
    sealed_at = models.DateTimeField(null=True, blank=True)
    #: Who ended or abandoned it, when and why, and for an end, what the other deployment
    #: reported it had applied.
    finished_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    finished_at = models.DateTimeField(null=True, blank=True)
    finish_reason = models.TextField(blank=True, default="")
    receipt = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "iki_move_outgoing"
        db_table_comment = "This deployment's work moving to another, one bundle per project."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                models.Value(1),
                condition=Q(state__in=["exporting", "ready", "failed"]),
                name="iki_move_outgoing_one_open",
            ),
            models.CheckConstraint(condition=~Q(reason=""), name="iki_move_outgoing_reason"),
        ]

    def __str__(self) -> str:
        return f"Move {str(self.pk)[:8]}"


class OutgoingMoveProject(models.Model):
    """One project an outgoing move carries, and its whole-project bundle."""

    id = models.BigAutoField(primary_key=True)
    move = models.ForeignKey(OutgoingMove, on_delete=models.CASCADE, related_name="projects")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    export = models.OneToOneField(BundleExport, on_delete=models.PROTECT, related_name="move")

    class Meta:
        db_table = "iki_move_outgoing_project"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["move", "project"], name="iki_move_outgoing_project_once"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.move} of {self.project_id}"


class Move(models.Model):
    """Another deployment's work moving here (ADR 0380): its signed manifest, and an import
    of each of its projects, applied in the manifest's order, each all or nothing (a group
    of projects that refer to each other, together). Its ID is the source's move's."""

    id = models.UUIDField(primary_key=True, editable=False)
    # Queue history expires independently of the request (ADR 0430).
    task_id = models.UUIDField(null=True, editable=False)
    #: Where it's from, as the manifest says: deployment ID, name, label, URL and key, who
    #: started it, when and why.
    source = models.JSONField(default=dict)
    #: The source deployment's ID (ADR 0380).
    source_deployment = models.CharField(max_length=100)
    #: The name this deployment trusts the manifest's key under.
    trusted_as = models.CharField(max_length=100)
    manifest = models.BinaryField()
    signature = models.BinaryField()
    #: The team its new projects are made in.
    team = models.ForeignKey("iki_org.Team", on_delete=models.PROTECT, related_name="+")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    via = models.CharField(max_length=16)
    #: The reviewed mapping of the source's people to people here (ADR 0380), given to each
    #: project's import: ``csv`` and the file's ``name``. Empty: none.
    people_mapping = models.JSONField(default=dict, blank=True)
    #: Who last confirmed applying it, and why.
    confirmation = models.ForeignKey(
        "iki_audit.AuditEvent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(db_default=Now())
    #: When its last project was applied, or when an Org Admin stopped taking it here.
    completed_at = models.DateTimeField(null=True, blank=True)
    abandoned_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "iki_move"
        db_table_comment = "Other deployments' work moving here, one import per project."

    def __str__(self) -> str:
        return f"Move {str(self.pk)[:8]}"


class MoveProjectState(models.TextChoices):
    #: Not applied yet: uploading, planning, planned, or waiting for a project it needs.
    PENDING = "pending", "Pending"
    APPLIED = "applied", "Applied"
    #: Its apply stopped, and why: nothing of it (or of its group) was written. Retrying
    #: plans it again.
    FAILED = "failed", "Failed"


class MoveProject(models.Model):
    """One of a move's projects here: the source's project, the project it goes into, its
    import, and where it stands."""

    id = models.BigAutoField(primary_key=True)
    move = models.ForeignKey(Move, on_delete=models.CASCADE, related_name="projects")
    source_project = models.UUIDField()
    name = models.CharField(max_length=100)
    slug = models.CharField(max_length=100)
    #: The projects of the move it refers to, by their source IDs: they're applied first,
    #: or with it when they refer to it too.
    depends_on = ArrayField(models.UUIDField(), default=list, blank=True)
    #: Its place in the manifest's order, and its group: projects of one group refer to
    #: each other, and are applied together.
    position = models.PositiveIntegerField()
    group = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    size = models.BigIntegerField()
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    bundle_import = models.OneToOneField(
        BundleImport, null=True, blank=True, on_delete=models.PROTECT, related_name="move_project"
    )
    state = models.CharField(
        max_length=16, choices=MoveProjectState.choices, default=MoveProjectState.PENDING
    )
    why = models.TextField(blank=True, default="")
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "iki_move_project"
        ordering = ("position",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["move", "source_project"], name="iki_move_project_once"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name}: {self.state}"


class WaitingState(models.TextChoices):
    WAITING = "waiting", "Waiting"
    #: Written, or found here already as the bundle had it, once its ends were here.
    COMPLETED = "completed", "Completed"
    #: The same bundle, imported again, left it waiting instead: that copy is the row's now.
    ABANDONED = "abandoned", "Abandoned"


class WaitingRow(models.Model):
    """A row an applied import left waiting for another project (ADR 0378): one that joins
    the project's records to another project's, such as a request sent to a core, a trigger's
    firing about another project's record, or a tube's storage in a core's freezer box.

    It keeps what writing it takes: its member, the line as the bundle carried it and the
    plan's decision for it, who its people and agents were for its import, and what it waits
    for. Once those are all here, whatever import brings them, the member writes it in that
    import's transaction, and the row ends: ``completed``, by that import. A row is never
    deleted, and only its end changes it: triggers refuse the rest to every role.
    """

    id = models.BigAutoField(primary_key=True)
    bundle_import = models.ForeignKey(BundleImport, on_delete=models.PROTECT, related_name="+")
    member = models.CharField(max_length=64, db_comment="The bundle member whose row it is.")
    key = models.CharField(max_length=200, db_comment="Its source ID, among its member's rows.")
    #: What the import's plan listed: what it is, in words, the project it waits for (as it
    #: is where the bundle is from) and the records it waits for, by HRID.
    label = models.TextField()
    project = models.JSONField(null=True, blank=True)
    entity_hrids = models.JSONField(default=list, blank=True)
    #: The line (or the part of it) the member writes, as the bundle carried it, and the rest
    #: of the plan's decision for it.
    line = models.JSONField()
    decision = models.JSONField(default=dict, blank=True)
    #: What it waits for, by ID where the bundle is from: projects, found by their imports
    #: here; records, runs and files, here by the same IDs.
    projects = ArrayField(models.UUIDField(), default=list, blank=True)
    entities = ArrayField(models.UUIDField(), default=list, blank=True)
    runs = ArrayField(models.UUIDField(), default=list, blank=True)
    files = ArrayField(models.UUIDField(), default=list, blank=True)
    #: Who the people and agents its line names were for its import, here: by their IDs in
    #: the bundle (``people`` and ``agents``), so completing it never attributes it to
    #: whoever completes it.
    who = models.JSONField(default=dict, blank=True)
    state = models.CharField(
        max_length=16, choices=WaitingState.choices, default=WaitingState.WAITING
    )
    #: Why it still waits though its ends are here: what here differs from it.
    why = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(db_default=Now())
    #: The import that completed it, or that brought the same bundle again and replaced it,
    #: and when.
    ended_by = models.ForeignKey(
        BundleImport, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "iki_bundle_waiting_row"
        db_table_comment = (
            "Rows imports left waiting for another project, until what they join is here."
        )
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["bundle_import", "member", "key"], name="iki_bundle_waiting_row_once"
            ),
            models.CheckConstraint(
                condition=Q(state__in=["waiting", "completed", "abandoned"]),
                name="iki_bundle_waiting_row_state",
            ),
            models.CheckConstraint(
                condition=(
                    Q(state="waiting", ended_by__isnull=True, ended_at__isnull=True)
                    | (~Q(state="waiting") & Q(ended_by__isnull=False, ended_at__isnull=False))
                ),
                name="iki_bundle_waiting_row_ended",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["bundle_import", "id"], name="iki_waiting_row_by_import"),
            models.Index(
                fields=["id"], condition=Q(state="waiting"), name="iki_waiting_row_waiting"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.member} {self.key}: {self.state}"


class BundleKey(models.Model):
    """A bundle signing key this deployment signed with (``IKI_BUNDLE_SIGNING_KEY``), and
    when: from its first bundle until the first one a newer key signed. Only its public half
    is here, and the row is kept for as long as the deployment is: a bundle signed with a
    key stays verifiable by that key, whenever it's read (ADR 0425). A key used again after
    another has a second row."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    #: ``ed25519:`` and its 32 bytes in unpadded base64url, as a bundle names it.
    public = models.CharField(max_length=64)
    #: When this deployment first signed with it.
    first_signed_at = models.DateTimeField(db_default=Now())
    #: When it first signed with another key instead; empty while it signs.
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "iki_bundle_key"
        db_table_comment = "The bundle signing keys this deployment signed with, and when."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["retired_at"],
                condition=Q(retired_at__isnull=True),
                name="iki_bundle_key_one_current",
                nulls_distinct=False,
            ),
        ]

    def __str__(self) -> str:
        return self.public
