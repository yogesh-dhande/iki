"""The audit log: who did what, when, from where. Append-only.

Event rows are never updated or deleted. The app's database role may only INSERT
and SELECT them (``iki-server grant_app_privileges``), and a trigger refuses
UPDATE, DELETE and TRUNCATE from any role, including the table's owner
(ADR 0025). Every event is also written to the ``iki.audit`` log stream,
so a SIEM keeps its own copy outside the database.
"""

from typing import ClassVar

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models.functions import Now
from django.utils import timezone

from iki_server.core.ids import uuid7


class Via(models.TextChoices):
    WEB = "web", "Web"
    API = "api", "API"
    MCP = "mcp", "MCP"
    CLI = "cli", "Command line"
    SCIM = "scim", "SCIM provisioning"
    #: A run a project's trigger started (ADR 0080).
    TRIGGER = "trigger", "Trigger"
    #: A run a calculation started, as a change to what it reads followed (ADR 0310).
    CALCULATION = "calculation", "Calculation"
    RUN = "run", "Run"
    SYSTEM = "system", "System"


class Agent(models.Model):
    """An agent that acted for a person (ADR 0072): an OAuth client, through one of the
    person's grants, in an MCP session, saying what software and model it is.

    Each distinct agent is stored once, and records of what it did point to it. Like
    audit events, agents are never changed or deleted.
    """

    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    #: A digest of the rest, which finds the agent again.
    key = models.CharField(max_length=64, unique=True)
    client_id = models.CharField(max_length=255, db_index=True)
    #: The client's name when the agent first acted.
    client_name = models.CharField(max_length=255)
    #: The person's consent the client acted under (``Consent.grant``), or none for a
    #: service account's own credential.
    grant = models.UUIDField(null=True, blank=True, db_index=True)
    #: The MCP session, before MCP 2026-07-28 (which has none).
    session = models.CharField(max_length=64, blank=True)
    #: What the agent says it is: its software (MCP's ``clientInfo``) and its model (the
    #: ``Iki-Agent-Model`` header). Iki can't check either.
    software = models.CharField(max_length=255, blank=True)
    model = models.CharField(max_length=255, blank=True)
    first_seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "iki_audit_agent"

    def __str__(self) -> str:
        return self.label()

    def label(self) -> str:
        """The client’s display label: "Name (client ID)"."""
        return f"{self.client_name} ({self.client_id[:40]})"[:254]


class AuditEvent(models.Model):
    #: Tables the app may only INSERT into and SELECT from.
    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    occurred_at = models.DateTimeField(db_default=Now(), db_index=True)
    #: Dotted name, e.g. ``project.member_added``. See ``iki_server.audit.ACTIONS``.
    action = models.CharField(max_length=64, db_index=True)
    #: Who did it. Empty for the system and for unauthenticated requests.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        db_index=True,
    )
    actor_name = models.CharField(max_length=200, blank=True, default="", db_default="")
    project_name = models.CharField(max_length=100, blank=True, default="", db_default="")
    team_name = models.CharField(max_length=100, blank=True, default="", db_default="")
    #: The actor's email address at the time, kept even if it changes later.
    actor_label = models.CharField(max_length=254, blank=True)
    via = models.CharField(max_length=16, choices=Via.choices)
    target_type = models.CharField(max_length=32, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    #: The target's name at the time, for reading the log without joins.
    target_label = models.CharField(max_length=254, blank=True)
    project = models.ForeignKey(
        "iki_org.Project", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    team = models.ForeignKey(
        "iki_org.Team", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    #: Details of the change. Never secrets.
    data = models.JSONField(default=dict, blank=True)
    request_id = models.CharField(max_length=128, blank=True)
    client_ip = models.GenericIPAddressField(null=True, blank=True)
    #: The OAuth client the actor used, e.g. "Claude Code (client …4f2a)".
    oauth_client = models.CharField(max_length=254, blank=True, db_default="")
    #: The agent that acted for ``actor``, if one did (ADR 0072).
    agent = models.ForeignKey(
        Agent, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "iki_audit_event"
        ordering = ("-occurred_at", "-id")
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["project", "-occurred_at"], name="iki_audit_project_time"),
            models.Index(fields=["target_type", "target_id"], name="iki_audit_target"),
        ]

    def __str__(self) -> str:
        return f"{self.occurred_at:%Y-%m-%d %H:%M:%S} {self.actor_label or 'system'} {self.action}"


ACTIVITY_BATCH = 1024


class ActivityBatch(models.Model):
    """One page of the merged stream, with each source's keys in display order."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    export = models.ForeignKey(
        "iki_entities.RecordExport", on_delete=models.CASCADE, related_name="+", db_index=False
    )
    position = models.PositiveIntegerField()
    events = ArrayField(models.UUIDField(), size=ACTIVITY_BATCH)
    revisions = ArrayField(models.UUIDField(), size=ACTIVITY_BATCH)

    class Meta:
        db_table = "iki_activity_batch"
        db_table_comment = "The activity selected for one private CSV until the writer finishes."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["export", "position"], name="iki_activity_batch_order"),
            models.CheckConstraint(
                condition=models.Q(events__len__lte=ACTIVITY_BATCH - models.F("revisions__len")),
                name="iki_activity_batch_size",
            ),
        ]


class Pending(models.Model):
    """The transactional queue for the independent stream. Only unacknowledged rows."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    queued_at = models.DateTimeField(db_default=Now(), db_index=True)
    # Audit events are immutable and already stored under this ID. Revision receipts
    # include the context that was available to the operation, even during migrations.
    receipt = models.JSONField(null=True)

    class Meta:
        db_table = "iki_audit_pending"


class StreamCursor(models.Model):
    """One active window. A retry sees exactly its original membership and number."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    number = models.BigIntegerField(default=0)
    window_id = models.UUIDField(null=True)
    predecessor = models.UUIDField(null=True)
    recovery_point = models.UUIDField(null=True)
    members = ArrayField(models.UUIDField(), default=list)
    sealed_at = models.DateTimeField(null=True)
    acknowledged_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "iki_audit_stream_cursor"


class RecordCheck(models.Model):
    """One resumable scan and its last completed result. Individual details stay in the log."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    started_at = models.DateTimeField()
    advanced_at = models.DateTimeField()
    through = models.UUIDField(null=True)
    last_key = models.UUIDField(null=True)
    checked = models.BigIntegerField(default=0)
    mismatched = models.BigIntegerField(default=0)
    unavailable = models.BigIntegerField(default=0)
    first_missing_type = models.TextField(blank=True)
    running = models.BooleanField(default=True)
    interrupted = models.BooleanField(default=False)
    finished_at = models.DateTimeField(null=True)
    last_success = models.DateTimeField(null=True)
    last_checked = models.BigIntegerField(default=0)
    last_mismatched = models.BigIntegerField(default=0)
    last_unavailable = models.BigIntegerField(default=0)
    last_seconds = models.BigIntegerField(default=0)

    class Meta:
        db_table = "iki_audit_record_check"
