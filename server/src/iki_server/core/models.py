"""Shared infrastructure tables."""

from datetime import timedelta
from typing import ClassVar
from uuid import uuid4

from django.db import models
from django.db.models.functions import Now
from django.utils import timezone

from iki_server.core.ids import uuid7


class RateLimitCounter(models.Model):
    """Requests counted against one limit in one fixed window, shared by every web pod.

    The table is UNLOGGED: counters are worth losing in a crash rather than
    paying for write-ahead logging on every counted request.
    """

    key = models.CharField(max_length=200)
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "iki_rate_limit"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["key", "window_start"], name="iki_rate_limit_window"),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["window_start"], name="iki_rate_limit_age"),
        ]

    def __str__(self) -> str:
        return f"{self.key} @ {self.window_start:%H:%M}: {self.count}"


class IdempotencyReceipt(models.Model):
    """The durable identities a POST made, committed with the work (ADR 0414)."""

    lifetime = timedelta(hours=24)
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    caller_id = models.UUIDField()
    operation = models.CharField(max_length=100)
    key = models.CharField(max_length=128)
    digest = models.CharField(max_length=64)
    status = models.PositiveSmallIntegerField()
    # One [resource type, UUID] pair per result, in submission order for bulk work.
    resources = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "iki_idempotency_receipt"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["caller_id", "operation", "key"], name="iki_idempotency_key"
            ),
        ]


class BackupHealth(models.Model):
    """The latest provider observations for this deployment's database and file bucket."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    source = models.CharField(max_length=64)
    configuration = models.CharField(max_length=64)
    observed_at = models.DateTimeField()
    pitr = models.CharField(max_length=16)
    latest_restorable_at = models.DateTimeField(null=True)
    failed_backups = models.PositiveIntegerField(null=True)
    file_replication_lag_seconds = models.PositiveIntegerField(null=True)
    recovery_window_days = models.PositiveIntegerField(null=True)
    locked_files_lag_seconds = models.PositiveIntegerField(null=True)

    class Meta:
        db_table = "iki_backup_health"


class BackupAlert(models.Model):
    """A backup health condition that's on now (ADR 0366): when a task runner's sweep first
    saw it, and when Org Admins were told of it. It's deleted when the condition ends."""

    code = models.CharField(max_length=64, primary_key=True)
    severity = models.CharField(max_length=16)
    raised_at = models.DateTimeField()
    told_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "iki_backup_alert"

    def __str__(self) -> str:
        return self.code


class InstallerBackup(models.Model):
    """What the single-machine installer reports of its backups (ADR 0360): how they're
    configured, the latest recovery point it took, and its recent runs. The installer
    writes it after each run with ``iki-server record_backup``; Admin → Backup health
    reads it."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    #: Where backups go, how often and how long they're kept (the report's ``configuration``).
    configuration = models.JSONField()
    #: The latest recovery point taken, or null until one is.
    latest_point = models.JSONField(null=True)
    last_run_at = models.DateTimeField()
    last_result = models.CharField(max_length=16)
    last_stage = models.CharField(max_length=32, blank=True, default="")
    last_message = models.CharField(max_length=1000, blank=True, default="")
    #: The last seven days' runs, newest last: ``{"at", "result", "stage"}``.
    runs = models.JSONField(default=list)
    points = models.PositiveIntegerField(default=0)
    oldest_point_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "iki_installer_backup"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(condition=models.Q(id=1), name="iki_installer_backup_singleton")
        ]

    def __str__(self) -> str:
        return f"Installer backups ({self.last_result} at {self.last_run_at:%Y-%m-%d %H:%M})"


class DeploymentMode(models.Model):
    """A deployment-wide maintenance reason. A blank reason permits writes."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    reason = models.CharField(max_length=1000, blank=True, default="")
    authority_generation = models.CharField(max_length=128, blank=True, default="")
    authority_checked_at = models.DateTimeField(null=True)
    authority_readable = models.BooleanField(default=False)
    authority_standby = models.JSONField(default=dict)
    deposed_generation = models.CharField(max_length=128, blank=True, default="")
    #: The beginning of the continuous pause across read-only and recovery modes.
    worker_paused_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "iki_deployment_mode"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(condition=models.Q(id=1), name="iki_deployment_mode_singleton")
        ]

    def __str__(self) -> str:
        return "Deployment"


class RecoverySeedMarker(models.Model):
    """Source-side evidence identifying each published quiet-window transaction."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    recorded_at = models.DateTimeField()
    source_lsn = models.CharField(max_length=24)
    source_xid = models.CharField(max_length=24)

    class Meta:
        db_table = "iki_recovery_seed_marker"


class RecoveryHeartbeat(models.Model):
    """The latest published source-clock observation and sequence allocation watermark."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    recorded_at = models.DateTimeField()
    sequences = models.JSONField(default=dict)

    class Meta:
        db_table = "iki_recovery_heartbeat"


class UsageJournal(models.Model):
    """The identity and current tail of this deployment's usage journal."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    deployment_id = models.UUIDField(default=uuid4, editable=False)
    opened_on = models.DateField(default=timezone.localdate)
    storage_through = models.DateField(null=True)
    tail = models.CharField(max_length=32, default="", blank=True)

    class Meta:
        db_table = "iki_usage_journal"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(condition=models.Q(id=1), name="iki_usage_journal_singleton"),
        ]


class UsagePage(models.Model):
    """One immutable segment of the journal, addressed by its predecessor or its cursor."""

    cursor = models.CharField(primary_key=True, max_length=32)
    previous = models.CharField(unique=True, max_length=32, blank=True)
    recorded_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_usage_page"


class UsageRevision(models.Model):
    source_id = models.CharField(max_length=128)
    revision = models.PositiveIntegerField()
    page = models.ForeignKey(UsagePage, on_delete=models.PROTECT, related_name="revisions")
    position = models.PositiveSmallIntegerField()
    fact = models.JSONField()

    class Meta:
        db_table = "iki_usage_revision"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["source_id", "revision"], name="iki_usage_fact_version"
            ),
            models.UniqueConstraint(fields=["page", "position"], name="iki_usage_fact_position"),
        ]


class UsageStorageOpening(models.Model):
    """One attempt to sample this deployment's storage at the opening of a UTC day."""

    day = models.DateField(primary_key=True)
    sampled_at = models.DateTimeField(null=True)
    bucket_bytes = models.PositiveBigIntegerField(null=True)
    database_bytes = models.PositiveBigIntegerField(null=True)

    class Meta:
        db_table = "iki_usage_storage_opening"


class RecoverySession(models.Model):
    """An operator's pause of work that could act on deployment state."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    reason = models.CharField(max_length=1000)
    restored = models.BooleanField(default=False)
    restored_at = models.DateTimeField(null=True)
    evidence_checked_at = models.DateTimeField(null=True)
    started_at = models.DateTimeField(db_default=Now())
    ended_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "iki_recovery_session"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                models.Value(1),
                condition=models.Q(ended_at__isnull=True),
                name="iki_one_recovery_session",
            )
        ]


class RecoveryKind(models.TextChoices):
    JOB = "job", "Worker attempt"
    WEBHOOK = "webhook", "Webhook delivery"
    EMAIL = "email", "Notification email"
    OUTSIDE_JOB = "outside_job", "Outside job"
    OUTSIDE_WRITE = "outside_write", "Outside write"
    SETUP = "setup", "Environment setup"
    WORKFLOW = "workflow", "Workflow continuation"
    FIRING = "firing", "Queued trigger"
    SCHEDULE = "schedule", "Missed schedule"
    #: A receipt this release can't read (ADR 0418): the operator settles or accepts it.
    RECEIPT = "receipt", "Unreadable acknowledgement"


class RecoveryOutcome(models.TextChoices):
    UNRESOLVED = "unresolved", "Unresolved"
    DONE = "done", "Already acted"
    NOT_DONE = "not_done", "Safe to resume"
    ACCEPTED = "accepted", "Accepted and held from replay"


class RecoveryItem(models.Model):
    """A potentially replayable effect and the evidence for its recovery decision."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    session = models.ForeignKey(RecoverySession, on_delete=models.PROTECT, related_name="items")
    kind = models.CharField(max_length=20, choices=RecoveryKind.choices)
    object_id = models.UUIDField()
    # Receiver message ID, provider job ID or another correlation reference.
    reference = models.CharField(max_length=254, blank=True, default="")
    job_id = models.UUIDField(null=True)
    outcome = models.CharField(
        max_length=12, choices=RecoveryOutcome.choices, default=RecoveryOutcome.UNRESOLVED
    )
    evidence = models.CharField(max_length=254, blank=True, default="")
    observed_at = models.DateTimeField(null=True)
    settled_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "iki_recovery_item"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["session", "kind", "object_id"], name="iki_recovery_item_once"
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["session", "outcome"], name="iki_recovery_item_outcome"),
        ]
