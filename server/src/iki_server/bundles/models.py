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
    #: Discarded before it was applied; its archive is deleted.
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
    #: Why it was refused or failed, said to the person importing it.
    error = models.TextField(blank=True, default="")
    sha256 = models.CharField(max_length=64, db_comment="The archive's, as uploaded.")
    size = models.BigIntegerField(db_comment="The archive's, in bytes.")
    #: bundle.json's ID, once it's read.
    bundle_id = models.UUIDField(null=True, blank=True)
    #: Where it's from, as its bundle.json says: deployment, URL, Iki release, who exported
    #: it, when and why, and from which project.
    source = models.JSONField(default=dict, blank=True)
    #: The trusted deployment its signature is from.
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
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$"), name="iki_bundle_import_sha256"
            ),
        ]

    def __str__(self) -> str:
        return f"Import of {self.sha256[:12]}"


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
    #: source had itself imported from a third, before it moved again.
    origin = models.CharField(max_length=100, blank=True)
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
    records = models.JSONField(default=list, blank=True)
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
