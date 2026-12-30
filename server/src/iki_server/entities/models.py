"""The core entity row, its revisions, and the projects it belongs to (ADR 0007, ADR 0035).

Every entity, of any type, has one ``Entity`` row: its identity and
bookkeeping. Plugin types are generated models that extend it with
multi-table inheritance, so a protein is an ``iki_entity`` row joined to a
``protein_protein`` row by ``entity_id``.

A type with an identity has **registry entries** and **project records**
(ADR 0115). An entry is an ``iki_entity`` row with a registry and no project,
joined to its type's entry table (``iki__protein_protein__entry``): its identity
and what's derived from it or curated about it, with its ID (``PRT-000123``).
A record is a row in a project, joined to the type's own table: the project's
data about the entry, which it names, with the entry's ID. A type without an
identity has records only. References to a type with an identity hold entries.

Every change to an entity is a numbered :class:`Revision`: who made it, how,
when, why, and which fields it changed. The values at each revision are in
the plugin tables' history tables. Both are append-only.
"""

from collections.abc import Collection, Iterable
from typing import Any, ClassVar

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import (
    ArrayField,
    DateTimeRangeField,
    DecimalRangeField,
    RangeOperators,
)
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import models, transaction
from django.db.models import Q
from django.db.models.functions import Now, Upper

from iki_server.core.ids import uuid7
from iki_server.entities import hrids, identity, registry
from iki_server.entities.page_order import tie
from iki_server.org.models import Project

#: A qualified type name, ``plugin.Type``.
TYPE_PATTERN = r"^[a-z][a-z0-9]*(_[a-z0-9]+)*/[a-z][a-z0-9]*(_[a-z0-9]+)*\.[A-Z][A-Za-z0-9]*$"
#: The constraint a second record in a project breaks with a ``unique`` rule's values
#: (ADR 0127), a unique field's among them (ADR 0082).
UNIQUE_CONSTRAINT = "iki_unique_value_once"
#: The one a second entry in a registry breaks with a ``within: registry`` rule's (ADR 0115).
UNIQUE_IN_REGISTRY = "iki_unique_value_once_in_registry"
#: The unique indexes a second option of a lab list in a registry with a label in another
#: case breaks start with this (ADR 0270), one for each list.
LIST_LABEL_INDEX = "iki_list_label__"
#: The constraints two of a project's records break whose ranges a rule says mustn't
#: overlap (ADR 0127): of dates and datetimes, and of numbers.
RANGE_CONSTRAINT = "iki_range_value_apart"
SPAN_CONSTRAINT = "iki_range_value_span_apart"
#: ``PRT-000123``: a type's prefix and a number, zero-padded to the type's digits.
HRID_PATTERN = r"^[A-Z0-9]{2,8}-[0-9]{3,}$"


class Entity(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    #: The entity's own type, the most specific one, such as ``iki/protein.Protein``.
    type = models.CharField(
        max_length=112, db_comment="The entity's type, such as iki/protein.Protein."
    )
    #: In byte order (the C collation, ADR 0103): the same on every machine and through every
    #: operating system update, with each prefix's IDs together.
    hrid = models.CharField(
        max_length=32,
        db_collation="C",
        db_comment="Human-readable ID, such as PRT-000123. A record of an entry has the entry's.",
    )
    #: The project a record belongs to, which decides its changes. An entry has none.
    owner_project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    #: A registry entry's registry (ADR 0115). Records have none: theirs is their project's.
    registry = models.ForeignKey(
        "iki_org.Registry",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        db_comment="For a registry entry: its registry (ADR 0115).",
    )
    #: A project's record of a registry entry: the entry (ADR 0115).
    entry = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="entities",
        db_comment="For a project's record of a registry entry: the entry (ADR 0115).",
    )
    #: A registry entry a registrar superseded: the entry that replaced it (ADR 0115).
    superseded_by = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    superseded_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(db_default=Now())
    archived_at = models.DateTimeField(null=True, blank=True)
    #: A registry entry's SHA-256 of its type's identity fields, by which it's found. An
    #: entry superseded by one of the same identity as another type (ADR 0165) has handed
    #: it to its replacement, which registering that identity finds now.
    identity_hash = models.CharField(max_length=64, null=True, blank=True)
    #: The latest revision's number. Edits name it, so two people's edits can't cross.
    revision = models.PositiveIntegerField(default=0)
    #: The state fields whose states lock it (ADR 0125): while any does, its other fields
    #: can't change. Kept with the fields, which are in its type's tables; triggers on the
    #: tables holding its values refuse changes while it's locked.
    locked_by = ArrayField(
        models.CharField(max_length=50),
        default=list,
        db_default=models.Value([], output_field=ArrayField(models.CharField(max_length=50))),
        db_comment="The state fields whose states lock it (ADR 0125).",
    )
    #: Remains true after reopening, including when a plugin migration changes its lock.
    has_been_locked = models.BooleanField(default=False, db_default=False)
    #: A signed result delivered to its requester holds this reviewed revision for good.
    released_review_revision = models.PositiveIntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(db_default=Now())
    #: Its plugin's data was purged (ADR 0092): this row is its tombstone, and its values
    #: are gone. It's in no list or search, and reading it says so.
    purged_at = models.DateTimeField(
        null=True, blank=True, db_comment="When its plugin's data was purged (ADR 0092)."
    )

    class Meta:
        db_table = "iki_entity"
        db_table_comment = "Every entity, of every type. Each type's own table joins on entity_id."
        verbose_name_plural = "entities"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["type", "created_at"], name="iki_entity_type"),
            models.Index("type", "updated_at", tie(), name="iki_entity_updated"),
            # When records changed, of every type: the lists' default order, newest first, which
            # names no type (ADR 0176). Read backwards, a page reads its rows and no more.
            models.Index("updated_at", tie(), name="iki_entity_changed"),
            # A type's entities by ID, as a page sorted by it reads them (ADR 0103). Records
            # share their entry's, so neither index of IDs below orders them all.
            models.Index("type", "hrid", tie(), include=["id"], name="iki_entity_hrid_sorted"),
            GinIndex(fields=["hrid"], opclasses=["gin_trgm_ops"], name="iki_entity_hrid_trgm"),
            # Also serves record lookups by HRID and, in byte order, the IDs starting with what
            # someone typed (PRT-00): one range of it. Without a type, order ties by ID.
            models.Index("hrid", tie(), include=["id"], name="iki_entity_hrid_id"),
            models.Index(
                fields=["entry"], name="iki_entity_records", condition=Q(entry__isnull=False)
            ),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(condition=Q(type__regex=TYPE_PATTERN), name="iki_entity_type"),
            models.CheckConstraint(condition=Q(hrid__regex=HRID_PATTERN), name="iki_entity_hrid"),
            models.CheckConstraint(
                condition=Q(identity_hash__regex=r"^[0-9a-f]{64}$"),
                name="iki_entity_identity_hash",
            ),
            # An entry has a registry and an identity, and no project; a record has a
            # project, and no registry or identity of its own.
            models.CheckConstraint(
                condition=(
                    # An entry's identity is gone only once its plugin's purged, or once it
                    # was superseded by an entry of its identity as another type (ADR 0165).
                    (
                        Q(registry__isnull=False, owner_project__isnull=True, entry__isnull=True)
                        & (
                            Q(identity_hash__isnull=False)
                            | Q(purged_at__isnull=False)
                            | Q(superseded_by__isnull=False)
                        )
                    )
                    | Q(
                        registry__isnull=True,
                        owner_project__isnull=False,
                        identity_hash__isnull=True,
                    )
                ),
                name="iki_entity_entry_or_record",
            ),
            models.CheckConstraint(
                condition=Q(superseded_by__isnull=True, superseded_at__isnull=True)
                | Q(
                    registry__isnull=False, superseded_by__isnull=False, superseded_at__isnull=False
                ),
                name="iki_entity_superseded",
            ),
            models.CheckConstraint(
                condition=Q(released_review_revision__isnull=True)
                | (Q(revision=models.F("released_review_revision") + 2) & ~Q(locked_by=[])),
                name="iki_released_review_locked",
            ),
            # An ID names one entry, or one record without an entry. Records of an entry
            # share its ID.
            models.UniqueConstraint(
                fields=["hrid"], condition=Q(entry__isnull=True), name="iki_entity_hrid_once"
            ),
            # One entry per identity in a registry.
            models.UniqueConstraint(
                fields=["registry", "identity_hash"],
                condition=Q(registry__isnull=False),
                name="iki_entity_identity_once",
            ),
            # One record of an entry in a project.
            models.UniqueConstraint(
                fields=["owner_project", "entry"],
                condition=Q(entry__isnull=False),
                name="iki_entity_record_once",
            ),
        ]

    def __str__(self) -> str:
        return self.hrid

    @property
    def locked(self) -> bool:
        """Whether a state field locks it (ADR 0125): its other values can't change."""
        return bool(self.locked_by) or self.released_review_revision is not None

    @property
    def is_entry(self) -> bool:
        """Whether it's a registry entry, rather than a project's record (ADR 0115)."""
        return self.registry_id is not None

    def save(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 - Django's signature
        """A new entity of a plugin type gets its type and HRID here, and a new registry
        entry its identity hash. A record of an entry has the entry's HRID."""
        model = type(self)
        # A concrete record's save also updates its Entity parent. State transitions
        # alone maintain its lock columns, even on a full save of an existing row.
        if not self._state.adding and kwargs.get("update_fields") is None:
            from iki_server.core.db_roles import LOCK_COLUMNS

            kwargs["update_fields"] = [
                f.name
                for f in model._meta.concrete_fields
                if not f.primary_key
                and not f.generated
                and f.name not in LOCK_COLUMNS
                and f.attname in self.__dict__
            ]
        iki_type = getattr(model, "IKI_TYPE", None)
        if self._state.adding and iki_type is not None:
            entering = getattr(model, "IKI_ENTRY", False)
            if not entering or not self.type:
                entity_type = registry.types()[iki_type]
                if entity_type.abstract:
                    raise ValueError(f"{iki_type} is abstract: create one of its subtypes.")
                if self.type and self.type != iki_type:
                    raise ValueError(f"A {iki_type} can't have the type {self.type}.")
                self.type = iki_type
            # An entry's table is its identity's type's, which subtypes share.
            entity_type = registry.types()[self.type]
            if entering and self.identity_hash is None:
                self.identity_hash = identity.hash_for(self, entity_type)
            if not self.hrid:
                # Its number is drawn in the transaction that records it (see hrids).
                with transaction.atomic(savepoint=False):
                    self.hrid = hrids.next_hrid(entity_type)
                    super().save(*args, **kwargs)
                return
        super().save(*args, **kwargs)


class ProjectLink(models.Model):
    """A project an entity belongs to. Its owner project has one too.

    Reading an entity takes a role in any of its projects. Changing it takes
    Editor in its owner project. An entity reused from another project (a
    duplicate) is linked into the new one rather than copied.
    """

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    # No index of their own: each leads one of the two below, which serve its lookups too.
    entity = models.ForeignKey(
        Entity, on_delete=models.PROTECT, related_name="links", db_index=False
    )
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+", db_index=False)
    linked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    linked_at = models.DateTimeField(db_default=Now())
    #: The request it came with (ADR 0132): the request itself, sent to its service; a
    #: record it sends; or a result released back to the asking project. Readable there,
    #: but not passed on to other projects.
    via_request = models.ForeignKey(
        Entity,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        db_comment="The request it came with, if a request linked it here (ADR 0132).",
    )

    class Meta:
        db_table = "iki_entity_project"
        db_table_comment = "The projects each entity belongs to, its owner project included."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["entity", "project"], name="iki_entity_project_once"),
            models.UniqueConstraint(fields=["project", "id"], name="iki_entity_project_by_id"),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["project", "entity"], name="iki_entity_project_by_project"),
        ]

    def __str__(self) -> str:
        return f"{self.entity_id} in {self.project_id}"


class Folder(models.Model):
    """A project folder, outside the entity and revision tables."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.RESTRICT, related_name="children"
    )
    name = models.CharField(max_length=200)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "iki_folder"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["project", "id"], name="iki_folder_by_project_id"),
            models.CheckConstraint(condition=~Q(parent=models.F("id")), name="iki_folder_not_self"),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["project", "parent", "position", "id"], name="iki_folder_siblings"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class FolderPlacement(models.Model):
    """A folder's reference to a record through its membership in that project."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    folder = models.ForeignKey(Folder, on_delete=models.CASCADE, related_name="placements")
    membership = models.ForeignKey(
        ProjectLink, on_delete=models.CASCADE, related_name="folder_placements"
    )

    class Meta:
        db_table = "iki_folder_placement"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["folder", "membership"], name="iki_folder_record_once"),
        ]


class Request(models.Model):
    """A request its record's project sent to another project's service (ADR 0132).

    The asking project owns the record and its own fields; the service may change only
    the fields its type gives the service, and sees only what the request sends. Sent
    once, to one service, for good: withdrawing or declining it is its type's states'.
    """

    entity = models.OneToOneField(
        Entity, primary_key=True, on_delete=models.PROTECT, related_name="iki_request"
    )
    #: The project serving it, which it's linked into.
    service = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    #: The agent that submitted it for them, if one did (ADR 0072).
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    submitted_at = models.DateTimeField(db_default=Now())
    #: The request's revision the service was sent: its latest once sending wrote what it
    #: writes, so for one pinned as it's sent, its ``sent`` revision (ADR 0305).
    revision = models.PositiveIntegerField()

    class Meta:
        db_table = "iki_request"
        db_table_comment = (
            "Requests sent from their records' projects to other projects' services (ADR 0132)."
        )
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["service", "submitted_at"], name="iki_request_queue"),
        ]

    def __str__(self) -> str:
        return f"{self.entity_id} to {self.service_id}"


class LineState(models.TextChoices):
    """Where one sample of a request is (ADR 0335): set by the service, by its receiving, and
    by its results' release."""

    EXPECTED = "expected", "Expected"
    RECEIVED = "received", "Received"
    REJECTED = "rejected", "Rejected"
    IN_PROGRESS = "in_progress", "In progress"
    FAILED = "failed", "Failed"
    RELEASED = "released", "Released"
    WITHDRAWN = "withdrawn", "Withdrawn"


class RequestLine(models.Model):
    """One sample a request sent (ADR 0335), whatever it travelled in: alone, or at a
    position of a plate, rack or box the request named, as that held it when it was sent.

    Its state is the service's, and changes only through :mod:`request_lines`, which keeps
    each change in :class:`RequestLineEvent`."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    request = models.ForeignKey(Request, on_delete=models.PROTECT, related_name="lines")
    #: Its place in the request, from 1, in the order it was sent.
    number = models.PositiveIntegerField()
    sample = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="+")
    #: What the request names that it went in: the sample itself, or its container.
    item = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="+")
    #: The container that held it, at the revision sent, and where: None when sent alone.
    container = models.ForeignKey(
        Entity, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    container_revision = models.PositiveIntegerField(null=True, blank=True)
    row = models.PositiveSmallIntegerField(null=True, blank=True)
    column = models.PositiveSmallIntegerField(null=True, blank=True)
    #: The position as its container names it, such as A1, kept as it was named when sent.
    position = models.CharField(max_length=16, blank=True, default="")
    #: Whether the service receives it with a receipt (ADR 0180), not by hand.
    by_receipt = models.BooleanField()
    state = models.CharField(max_length=16, choices=LineState.choices, default=LineState.EXPECTED)
    reason = models.TextField(blank=True, default="")
    line_revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_request_line"
        db_table_comment = "Each sample a request sent, and where it is (ADR 0335)."
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["sample"], name="iki_request_line_sample"),
            models.Index(fields=["request", "item"], name="iki_request_line_item"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["request", "sample"], name="iki_request_line_once"),
            models.UniqueConstraint(fields=["request", "number"], name="iki_request_line_number"),
            models.CheckConstraint(
                condition=Q(number__gt=0, line_revision__gt=0),
                name="iki_request_line_positive",
            ),
            models.CheckConstraint(
                condition=Q(container__isnull=True, container_revision__isnull=True, position="")
                | Q(container__isnull=False, container_revision__isnull=False),
                name="iki_request_line_container",
            ),
            models.CheckConstraint(
                condition=~Q(state__in=["rejected", "failed", "withdrawn"]) | ~Q(reason=""),
                name="iki_request_line_reason",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.request_id} line {self.number}"


class RequestLineEvent(models.Model):
    """A request line's state, as each change set it: who, when, and why (ADR 0335)."""

    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    line = models.ForeignKey(RequestLine, on_delete=models.PROTECT, related_name="events")
    #: The line's revision this change made: 1 for the line as it was sent.
    line_revision = models.PositiveIntegerField()
    before = models.CharField(max_length=16, choices=LineState.choices, null=True, blank=True)
    state = models.CharField(max_length=16, choices=LineState.choices)
    reason = models.TextField(blank=True, default="")
    #: What changed it, besides a person: the receipt that received it, or the result whose
    #: release released it.
    receipt = models.ForeignKey(
        "iki_storage.Receipt", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    result = models.ForeignKey(
        Entity, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    via = models.CharField(max_length=16, blank=True, default="")
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_request_line_event"
        db_table_comment = "Each change to a request line's state, attributed (ADR 0335)."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["line", "line_revision"], name="iki_request_line_event_once"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.line_id} {self.before} to {self.state}"


class RequestLineResult(models.Model):
    """A released result of a request, linked to each line it covers (ADR 0335): a sample's
    own, or one for a whole plate, which covers each of the plate's lines."""

    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    line = models.ForeignKey(RequestLine, on_delete=models.PROTECT, related_name="results")
    result = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="+")
    #: The result's revision that released it.
    revision = models.PositiveIntegerField()
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_request_line_result"
        db_table_comment = "The released results covering each request line (ADR 0335)."
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["result"], name="iki_request_line_by_result"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["line", "result"], name="iki_request_line_result_once"),
        ]

    def __str__(self) -> str:
        return f"{self.result_id} for {self.line_id}"


class Intake(models.Model):
    """What a project takes as a service (ADR 0132): the request types it accepts, and from
    which projects in its registry. Its Admins set it."""

    project = models.OneToOneField(
        Project, primary_key=True, on_delete=models.CASCADE, related_name="iki_intake"
    )
    #: The request types it accepts, by qualified name; their subtypes too.
    types = ArrayField(models.CharField(max_length=112), default=list, blank=True)
    #: Every project in its registry may ask; otherwise only those in ``sources``.
    from_registry = models.BooleanField(default=False)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_intake"
        db_table_comment = "The request types each service project accepts (ADR 0132)."

    def __str__(self) -> str:
        return f"intake of {self.project_id}"


class IntakeSource(models.Model):
    """A project a service accepts requests from (ADR 0132)."""

    id = models.BigAutoField(primary_key=True)
    intake = models.ForeignKey(Intake, on_delete=models.CASCADE, related_name="sources")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "iki_intake_source"
        db_table_comment = "The projects each service accepts requests from (ADR 0132)."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["intake", "project"], name="iki_intake_source_once"),
            models.CheckConstraint(
                condition=~Q(intake_id=models.F("project_id")), name="iki_intake_not_itself"
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["project"], name="iki_intake_source_by_project"),
        ]

    def __str__(self) -> str:
        return f"{self.project_id} asks {self.intake_id}"


class AppDraft(models.Model):
    """An app's spec to look at before saving it (ADR 0090): what an agent drafts for its
    person, say. Only the person it's for can open it, and only until it expires. It's
    never an entity, has no history, and nothing points to it."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    #: The person it's for, whose reading it shows and who alone can open it.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    #: The agent that drafted it for them, if one did (ADR 0072).
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    name = models.CharField(max_length=200)
    spec = models.JSONField()
    #: For an app about an entity, the one it's shown on.
    about = models.ForeignKey(
        Entity, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    created_at = models.DateTimeField(db_default=Now())
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        db_table = "iki_app_draft"
        db_table_comment = "Apps' specs to look at before saving, each for one person, for a day."
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["created_by", "created_at"], name="iki_app_draft_by"),
        ]


class ProjectDashboard(models.Model):
    """The app a project's page opens with (ADR 0090), chosen by its Admins from its own
    apps. The app shows what each person viewing it may read, as it does anywhere."""

    project = models.OneToOneField(
        Project, on_delete=models.CASCADE, primary_key=True, related_name="+"
    )
    app = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="+")
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    set_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_project_dashboard"
        db_table_comment = "The app each project's page opens with, chosen by its Admins."

    def __str__(self) -> str:
        return f"{self.app_id} on {self.project_id}"


class UniqueValue(models.Model):
    """A record's values under a ``unique`` rule (ADR 0127), a unique field's among them
    (ADR 0082): held once per project, or for a ``within: registry`` rule, once per
    registry (ADR 0115).

    Triggers on the plugin tables keep these rows, so whatever writes the values, a
    person, a run, a bulk import or SQL, a second record in the project (or entry in the
    registry) with the same ones is refused by the database. ``iki-server sync_plugins``
    installs the triggers and fills in rows for records already there.
    """

    id = models.BigAutoField(primary_key=True)
    #: A ``within: project`` rule's: the record's owner project, where its values are
    #: unique. Exactly one of this and ``registry`` is set: the rule's scope.
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    #: A ``within: registry`` rule's: the entry's registry.
    registry = models.ForeignKey(
        "iki_org.Registry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    #: The rule, as ``table:rule``, such as ``lims_protein:lims_id``.
    key = models.CharField(max_length=127)
    #: Its fields' values, as a JSON array of their text, such as ``["LIMS-1"]``.
    value = models.TextField()
    #: The SHA-256 of ``value``'s UTF-8, which is what's unique: any length of value fits
    #: the index.
    digest = models.BinaryField(max_length=32)
    entity = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "iki_unique_value"
        db_table_comment = (
            "Each record's values under each unique rule, once per project or registry. Kept "
            "by triggers on the plugin tables."
        )
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["project", "key", "digest"],
                condition=Q(project__isnull=False),
                name=UNIQUE_CONSTRAINT,
            ),
            models.UniqueConstraint(
                fields=["registry", "key", "digest"],
                condition=Q(registry__isnull=False),
                name=UNIQUE_IN_REGISTRY,
            ),
            models.UniqueConstraint(fields=["entity", "key"], name="iki_unique_value_entity"),
            models.CheckConstraint(
                condition=Q(project__isnull=False, registry__isnull=True)
                | Q(project__isnull=True, registry__isnull=False),
                name="iki_unique_value_scope",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["key", "digest"], name="iki_unique_value_lookup"),
        ]

    def __str__(self) -> str:
        return f"{self.key}={self.value}"


class RevisionKind(models.TextChoices):
    CREATED = "created", "Created"
    EDITED = "edited", "Edited"
    MIGRATED = "migrated", "Migrated"
    ARCHIVED = "archived", "Archived"
    RESTORED = "restored", "Restored"
    #: One of its state fields set to another state (ADR 0125).
    STATE_CHANGED = "state_changed", "State changed"
    #: A registrar changed a registry entry's facts (ADR 0115).
    CURATED = "curated", "Curated"
    #: A registry entry a registrar superseded with another (ADR 0115).
    SUPERSEDED = "superseded", "Superseded"
    #: A record moved from a superseded entry to the one that replaced it.
    MOVED = "moved", "Moved"
    #: Put on hold (ADR 0321): its hold's fields set, with the reason.
    HELD = "held", "Put on hold"
    #: Its hold lifted (ADR 0321), with the reason.
    HOLD_LIFTED = "hold_lifted", "Hold lifted"
    #: A request sent to a service, pinned to the service's choice of how its deliverables
    #: are reviewed (ADR 0305): its ``review_procedure`` and ``review_flow`` set.
    SENT = "sent", "Sent"


class Evaluator(models.Model):
    """A build of what works out computed values and checks rules (ADR 0297, ADR 0419): the
    iki-wasm module, by its SHA-256, and what evaluating an expression means with it
    (:data:`iki_spec.rules.SEMANTICS`). The deploy that migrates the database records its
    own build's once, and its ``deployment.migration_finished`` event names it. Never
    changed: only the migrator writes them, and the app reads them."""

    APPEND_ONLY = True

    id = models.SmallAutoField(primary_key=True)
    module_sha256 = models.CharField(max_length=64)
    semantics = models.PositiveIntegerField()
    recorded_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_evaluator"
        db_table_comment = (
            "Each build of iki-wasm and its evaluation semantics a deploy recorded (ADR 0419)."
        )
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["module_sha256", "semantics"], name="iki_evaluator_once"
            ),
            models.CheckConstraint(
                condition=Q(module_sha256__regex=r"^[0-9a-f]{64}$"),
                name="iki_evaluator_sha256",
            ),
        ]

    def __str__(self) -> str:
        return f"iki-wasm {self.module_sha256[:12]} semantics {self.semantics}"


class RevisionQuerySet(models.QuerySet["Revision"]):
    def bulk_create(
        self,
        objs: Iterable["Revision"],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Collection[str] | None = None,
        unique_fields: Collection[str] | None = None,
    ) -> list["Revision"]:
        from iki_server.audit import stream

        if ignore_conflicts or update_conflicts:
            raise ValueError("Each revision must be a new row.")
        created = super().bulk_create(objs, batch_size=batch_size)
        for row in created:
            stream.revision(row, using=self.db)
        return created


class Revision(models.Model):
    """One change to an entity. Append-only, for every role (ADR 0035).

    A field's provenance is the latest revision that changed it: who or what
    set its current value, how, and when.
    """

    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    entity = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="revisions")
    bundle_import = models.ForeignKey(
        "iki_bundles.BundleImport", null=True, on_delete=models.PROTECT, related_name="+"
    )
    #: 1 for the entity's creation, then 2, 3, ...
    number = models.PositiveIntegerField()
    kind = models.CharField(max_length=16, choices=RevisionKind.choices)
    # The database stamps every writer, including bulk imports and SQL migrations.
    history_seen = models.PositiveBigIntegerField(
        db_default=models.Func(function="iki_history_seen")
    )
    #: The fields whose values this revision set.
    changed_fields = ArrayField(models.CharField(max_length=63), default=list, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    #: Display labels at the change. An empty label carries no historical claim.
    user_name = models.CharField(max_length=200, blank=True, default="", db_default="")
    user_email = models.CharField(max_length=254, blank=True, default="", db_default="")
    project_name = models.CharField(max_length=100, blank=True, default="", db_default="")
    #: How the change was made: web, api, mcp, cli or system (as in the audit log), or run
    #: for a run's results (its RunEffect names the run).
    via = models.CharField(max_length=16)
    #: The OAuth app it came through, if any, as the audit log names it: an MCP client,
    #: say, acting for ``user``.
    client = models.CharField(max_length=255, blank=True, default="")
    #: The agent that made it for ``user``, if one did (ADR 0072).
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    #: Why, if the person said.
    reason = models.TextField(blank=True, default="")
    #: A record's first, of a registry entry its identity found (ADR 0138): the identity
    #: values as given, where they're spelled other than the entry's (a plasmid from
    #: another origin, a protein with its stop), so what was submitted is kept.
    submitted = models.JSONField(null=True, blank=True)
    date_rules = models.JSONField(default=list, db_default=[], blank=True)
    #: For a state change (ADR 0125): the state field set, and the states it went from
    #: and to. A plugin's migration moving records out of a state it removed makes one by no
    #: one, ``via`` the system.
    state_field = models.CharField(max_length=50, blank=True, default="", db_default="")
    state_from = models.CharField(max_length=50, blank=True, default="", db_default="")
    state_to = models.CharField(max_length=50, blank=True, default="", db_default="")
    #: For a state set by signing for it (ADR 0126): the signatures that set it, in order.
    signatures = ArrayField(models.UUIDField(), default=list, blank=True, db_default=[])
    #: For a record that moved (ADR 0115): the superseded entry it held before. For a
    #: registry entry's first, when a registrar registered it in place of an entry of
    #: another type (ADR 0165): that entry.
    moved_from = models.ForeignKey(
        Entity, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    #: A record's owner, or the project through which an entry was registered or
    #: filled in (ADR 0115). Registrar changes have no project. The project/time
    #: index serves the foreign key too.
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="+", db_index=False
    )
    #: For a revision that set a computed value (ADR 0297): the evaluator build that worked
    #: it out. None for one that set none, and for history a bundle brought.
    evaluator = models.ForeignKey(
        Evaluator,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        db_index=False,
    )
    created_at = models.DateTimeField(db_default=Now())

    objects = RevisionQuerySet.as_manager()

    def save(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 - Django's signature
        from iki_server.audit import stream

        super().save(*args, **kwargs)
        stream.revision(self, using=self._state.db or "default")

    class Meta:
        db_table = "iki_revision"
        db_table_comment = "Every change to every entity: who, how, when, why, and which fields."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["entity", "number"], name="iki_revision_number"),
            models.CheckConstraint(condition=Q(number__gte=1), name="iki_revision_number_min"),
            models.CheckConstraint(
                condition=Q(kind__in=RevisionKind.values), name="iki_revision_kind"
            ),
            models.CheckConstraint(
                condition=~Q(kind="migrated") | Q(via="system", user__isnull=True, reason__gt=""),
                name="iki_revision_migration_reason",
            ),
            # A state change names its field and states; nothing else does.
            models.CheckConstraint(
                condition=Q(kind="state_changed", state_field__gt="", state_to__gt="")
                | (~Q(kind="state_changed") & Q(state_field="", state_from="", state_to="")),
                name="iki_revision_state",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["-created_at", "-id"], name="iki_revision_time"),
            models.Index(
                fields=["project", "-created_at", "-id"], name="iki_revision_project_time"
            ),
            # What someone changed lately, newest first: what searching everything shows
            # before anything is typed (ADR 0176).
            models.Index(fields=["user", "id"], name="iki_revision_by_user"),
            # A record's state history, field by field: who set which state when.
            models.Index(
                fields=["entity", "state_field", "number"],
                name="iki_revision_states",
                condition=Q(kind="state_changed"),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.entity_id} r{self.number}"


class Tombstone(models.Model):
    """What a purge keeps of an entity (ADR 0092), besides its core row: the purge that
    deleted it, and a SHA-256 of its last values, which proves what existed without
    keeping it. Only ever added to."""

    APPEND_ONLY = True

    entity = models.OneToOneField(
        Entity, primary_key=True, on_delete=models.PROTECT, related_name="tombstone"
    )
    purge = models.ForeignKey("iki_plugins.PluginPurge", on_delete=models.PROTECT, related_name="+")
    #: Of its last revision's values, as canonical JSON: see ``plugins.purge.fingerprint``.
    content_sha256 = models.CharField(max_length=64)
    revision = models.PositiveIntegerField()
    purged_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_tombstone"
        db_table_comment = "What a purge keeps of each entity it deleted (ADR 0092)."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(content_sha256__regex=r"^[0-9a-f]{64}$"), name="iki_tombstone_sha256"
            ),
        ]

    def __str__(self) -> str:
        return f"Tombstone of {self.entity_id}"


class RangeValue(models.Model):
    """A record's range under a rule that no two of a project's records' ranges overlap
    (ADR 0127), such as a booking's time on an instrument.

    Triggers on the plugin tables keep these rows, as they keep unique values (ADR 0082),
    so the database refuses an overlap whatever writes it: a person, a run, a bulk import
    or SQL. ``iki-server sync_plugins`` installs the triggers and fills in ranges already
    there.
    """

    id = models.BigAutoField(primary_key=True)
    #: The record's owner project: ranges are apart within it.
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    #: The rule, as ``table:rule``.
    key = models.CharField(max_length=127)
    #: What the ranges are compared per, as a JSON array of its fields' values: the same
    #: instrument, say. ``[]`` when the rule compares all of a project's records.
    scope = models.CharField(max_length=600)
    #: A range of dates (from midnight UTC on the first to midnight after the last) or of
    #: datetimes: from where it starts, up to where it ends.
    during = DateTimeRangeField(null=True, blank=True)
    #: A range of numbers: from where it starts, up to where it ends.
    span = DecimalRangeField(null=True, blank=True)
    #: Which records' ranges may overlap it: those with the same values of the rule's
    #: ``unless_same`` fields, as a JSON array (ADR 0327). A record whose rule has none, or
    #: with one of them empty, is alike only itself: its ID.
    alike = models.CharField(max_length=600)
    entity = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "iki_range_value"
        db_table_comment = (
            "Each record's range under a rule that ranges mustn't overlap (ADR 0127). Kept by "
            "triggers on the plugin tables."
        )
        constraints: ClassVar[list[models.BaseConstraint]] = [
            ExclusionConstraint(
                name=RANGE_CONSTRAINT,
                expressions=[
                    ("project", RangeOperators.EQUAL),
                    ("key", RangeOperators.EQUAL),
                    ("scope", RangeOperators.EQUAL),
                    ("during", RangeOperators.OVERLAPS),
                    ("alike", RangeOperators.NOT_EQUAL),
                ],
                condition=Q(during__isnull=False),
            ),
            ExclusionConstraint(
                name=SPAN_CONSTRAINT,
                expressions=[
                    ("project", RangeOperators.EQUAL),
                    ("key", RangeOperators.EQUAL),
                    ("scope", RangeOperators.EQUAL),
                    ("span", RangeOperators.OVERLAPS),
                    ("alike", RangeOperators.NOT_EQUAL),
                ],
                condition=Q(span__isnull=False),
            ),
            models.UniqueConstraint(fields=["entity", "key"], name="iki_range_value_entity"),
            models.CheckConstraint(
                condition=Q(during__isnull=False) | Q(span__isnull=False),
                name="iki_range_value_range",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.key} {self.scope}"


class RuleHold(models.Model):
    """A record held by a rule a save of it broke (ADR 0127): the save was kept, with
    why, as a result out of its specification must be, and the record is held until
    someone with one of the rule's lab roles, other than whoever held it, reviews it.
    While it's held, it can't be set to a state that locks it.

    The rule's label, message and roles are kept as they were, so a plugin that drops
    the rule later doesn't leave a hold no one can review.
    """

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    entity = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="holds")
    #: The rule's key among its type's rules (``Rule.key``).
    rule = models.CharField(max_length=160)
    label = models.CharField(max_length=100)
    #: What the save that held it was told.
    message = models.TextField()
    #: Qualified lab roles: someone with one of them, in the record's project, reviews it.
    roles = ArrayField(models.CharField(max_length=112))
    #: The revision that held it, and the latest that broke the rule while it was held.
    revision = models.PositiveIntegerField()
    last_revision = models.PositiveIntegerField()
    #: Who saved it, or None for a deploy's check of records saved before the rule.
    held_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    #: The agent that saved it for ``held_by``, if one did (ADR 0072).
    held_agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    held_at = models.DateTimeField(db_default=Now())
    #: Why it was saved anyway, as whoever saved it said, or as a run's results say.
    reason = models.TextField()
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_reason = models.TextField(blank=True, default="")

    class Meta:
        db_table = "iki_rule_hold"
        db_table_comment = (
            "Records held by rules their saves broke (ADR 0127), and who reviewed each, when "
            "and why."
        )
        constraints: ClassVar[list[models.BaseConstraint]] = [
            # One open hold of a rule on a record: breaking it again while it's held adds
            # to that one.
            models.UniqueConstraint(
                fields=["entity", "rule"],
                condition=Q(reviewed_at__isnull=True),
                name="iki_rule_hold_open",
            ),
            models.CheckConstraint(
                condition=Q(reviewed_at__isnull=True, reviewed_by__isnull=True)
                | Q(reviewed_at__isnull=False, reviewed_by__isnull=False),
                name="iki_rule_hold_review",
            ),
            models.CheckConstraint(condition=~Q(reason=""), name="iki_rule_hold_reason"),
            models.CheckConstraint(
                condition=Q(reviewed_at__isnull=True) | ~Q(review_reason=""),
                name="iki_rule_hold_review_reason",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["entity"],
                name="iki_rule_hold_held",
                condition=Q(reviewed_at__isnull=True),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.entity_id} held by {self.rule}"


class RuleHoldOccurrence(models.Model):
    """The evidence of one failing observation, preserved for the hold's review."""

    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    hold = models.ForeignKey(RuleHold, on_delete=models.PROTECT, related_name="occurrences")
    revision = models.PositiveIntegerField()
    entry = models.ForeignKey(Entity, null=True, on_delete=models.PROTECT, related_name="+")
    entry_revision = models.PositiveIntegerField(null=True)
    label = models.CharField(max_length=100)
    message = models.TextField()
    reason = models.TextField()
    held_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    held_agent = models.ForeignKey(
        "iki_audit.Agent", null=True, on_delete=models.PROTECT, related_name="+"
    )
    held_at = models.DateTimeField(db_default=Now())

    date_rule = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = "iki_rule_hold_occurrence"
        db_table_comment = "Each failing observation that a rule held, and why it was kept."
        ordering = ("revision", "held_at", "id")


class RuleBreach(models.Model):
    """A record that breaks a rule it was saved before (ADR 0127): one its plugin added
    or changed later, one a bundle brought from another deployment, or one a change to its
    registry entry's values broke (ADR 0115). It's reported, not refused, until a save that
    checks the rule finds it kept."""

    id = models.BigAutoField(primary_key=True)
    entity = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="breaches")
    rule = models.CharField(max_length=160)
    label = models.CharField(max_length=100)
    message = models.TextField()
    found_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_rule_breach"
        db_table_comment = "Records that break a rule added or changed after they were saved."
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["entity", "rule"], name="iki_rule_breach_once"),
        ]

    def __str__(self) -> str:
        return f"{self.entity_id} breaks {self.rule}"


class GuardLapse(models.Model):
    """A record in a state whose standing guard no longer holds (ADR 0320): a record
    referring to it was made or revised since it was set, such as an investigation opened
    on a released lot. It's shown on its page and in the API, and the state's setters were
    told, until the guard holds again or the record leaves the state."""

    id = models.BigAutoField(primary_key=True)
    entity = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="lapses")
    field = models.CharField(max_length=50, db_comment="The state field.")
    state = models.CharField(max_length=50, db_comment="The state it's in, which it was set to.")
    guard = models.CharField(max_length=63, db_comment="The standing guard that doesn't hold.")
    #: The plugin whose extension added the guard, or "" for the type's own.
    added_by = models.CharField(max_length=112, blank=True, default="")
    #: What it says, by its description, or its name.
    label = models.TextField()
    #: Its message, naming only the records everyone who reads the record can open.
    message = models.TextField()
    #: The records whose change found it, in order: ``{id, hrid, change}``, ``change`` being
    #: ``created`` or ``revised``.
    since = models.JSONField(default=list)
    #: The records referring to it its message counted and didn't name.
    unseen = ArrayField(models.UUIDField(), default=list, blank=True)
    found_at = models.DateTimeField(db_default=Now())
    updated_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_guard_lapse"
        db_table_comment = (
            "Records in a state whose standing guard no longer holds since they were set to it."
        )
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["entity", "field", "guard"], name="iki_guard_lapse_once"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.entity_id}'s {self.field} {self.state}: {self.guard} lapsed"


class RulesChecked(models.Model):
    """What a type's records were last checked against by a deploy (ADR 0127): a digest of
    its rules and its plugins' versions. A deploy that changes it checks them again."""

    type = models.CharField(max_length=160, primary_key=True)
    digest = models.CharField(max_length=64)
    checked_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_rules_checked"
        db_table_comment = "What each type's records were last checked against (ADR 0127)."

    def __str__(self) -> str:
        return f"{self.type} {self.digest[:12]}"


class StandingChecked(models.Model):
    """What a type's records in a state were last checked again by a deploy against (ADR
    0320): a digest of its standing guards, its ``referred_by`` sets and the versions of the
    plugins of it and of the types in them. A deploy that changes it checks them again."""

    type = models.CharField(max_length=160, primary_key=True)
    digest = models.CharField(max_length=64)
    checked_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_standing_checked"
        db_table_comment = (
            "What each type's standing guards were last checked again against (ADR 0320)."
        )

    def __str__(self) -> str:
        return f"{self.type} {self.digest[:12]}"


class EntityExportState(models.TextChoices):
    QUEUED = "queued", "Queued"
    WRITING = "writing", "Writing"
    READY = "ready", "Ready"
    FAILED = "failed", "Failed"
    #: Its file was deleted when it expired; the record of it stays.
    EXPIRED = "expired", "Expired"


class EntityExport(models.Model):
    """Many records as one file of a format each exports (ADR 0229), asked for by someone
    who can read them all: each at the revision it had when they asked, written in the
    background, and kept for them to download for a week."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    via = models.CharField(max_length=16)
    #: Iki's format, including the Auditor-only activity CSV (ADR 0025), or a
    #: plugin's writer by its qualified ID (ADR 0230).
    format = models.CharField(max_length=200)
    #: What was picked, in words: "12 plasmids picked", or the search.
    selection = models.TextField()
    #: A table search or the activity filters with their time zone. None for records picked.
    search = models.JSONField(null=True, blank=True)
    #: Each record, in the file's order, at the revision it had when asked for:
    #: [[its UUID, its HRID, its revision], …].
    entities = models.JSONField()
    #: The fields an SDF carries as data, in order; empty for other formats.
    fields = ArrayField(models.CharField(max_length=100), default=list, blank=True)
    #: The projects its records belong to, so a legal hold on one keeps its file.
    projects = ArrayField(models.UUIDField(), default=list, blank=True)
    #: A project its requester read each record through, when they asked: it's theirs to
    #: see while they can read each of these (ADR 0152).
    read_in = ArrayField(models.UUIDField(), default=list, blank=True)
    #: Every record read to write it, its own and what they refer to: whoever downloads it
    #: must still be able to read them all. For activity this lists discussion targets.
    references = ArrayField(models.UUIDField(), null=True, blank=True)
    #: The limits of the token it was asked for with (ADR 0152), which writing it keeps
    #: to in the background as it would while the request waited; None when it was asked
    #: for in the browser.
    limits = models.JSONField(null=True, blank=True)
    state = models.CharField(
        max_length=16, choices=EntityExportState.choices, default=EntityExportState.QUEUED
    )
    #: Written by a background task, which tries again if its runner stops; not while its
    #: request waits, where nothing would if the request's process stopped partway.
    background = models.BooleanField(default=False)
    #: Why it failed, said to the person who asked.
    error = models.TextField(blank=True, default="")
    #: How many of its records are written so far.
    done = models.PositiveIntegerField(default=0)
    name = models.CharField(max_length=200, db_comment="The file's name.")
    sha256 = models.CharField(max_length=64, blank=True, default="")
    size = models.BigIntegerField(null=True, blank=True, db_comment="Bytes.")
    #: What the file couldn't hold, by each record's HRID, as the file says it.
    notes = models.JSONField(default=dict, blank=True)
    #: Records its writer refused, by HRID, and why: it failed, so no file has fewer
    #: records than were asked for.
    refused = models.JSONField(default=dict, blank=True)
    #: Which code wrote it: a built-in writer's name and Iki's version (ADR 0230).
    writer = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(db_default=Now())
    finished_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "iki_entity_export"
        db_table_comment = "Many records asked for as one file, such as FASTA or SDF."
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["requested_by", "-created_at"], name="iki_entity_export_by"),
            models.Index(
                fields=["expires_at"],
                name="iki_entity_export_expiring",
                condition=Q(state="ready"),
            ),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(state__in=EntityExportState.values), name="iki_entity_export_state"
            ),
            models.CheckConstraint(
                condition=~Q(state="ready") | Q(sha256__regex=r"^[0-9a-f]{64}$"),
                name="iki_entity_export_ready_sha256",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name}"[:254]


class NotebookEdit(models.Model):
    """An append-only document save or checkpoint, serialized by the entry's row lock."""

    APPEND_ONLY = True

    pk = models.CompositePrimaryKey("entity", "sequence")
    entity = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="+")
    sequence = models.PositiveIntegerField()
    base_revision = models.PositiveIntegerField()
    revision = models.PositiveIntegerField(null=True)
    kind = models.CharField(max_length=16)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    via = models.CharField(max_length=16)
    client = models.CharField(max_length=255, blank=True)
    agent = models.ForeignKey("iki_audit.Agent", null=True, on_delete=models.PROTECT)
    body = models.JSONField()
    changes = models.JSONField()
    #: Why, once the entry has been locked: each save after its lock is lifted has one
    #: (ADR 0120). A checkpoint's is its revision's combined summary.
    reason = models.TextField(blank=True, default="", db_default="")
    #: Only what the revision author supplied at the checkpoint, even when it repeats an autosave.
    supplied_reason = models.TextField(blank=True, default="", db_default="")
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = "iki_notebook_edit"
        db_table_comment = "Every saved notebook document edit and its checkpoint."
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["entity", "-sequence"],
                condition=Q(revision__isnull=False),
                name="iki_notebook_numbered_edit",
            ),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(sequence__gt=0, base_revision__gt=0),
                name="iki_notebook_edit_numbers",
            ),
            models.CheckConstraint(
                condition=Q(kind="autosave", revision__isnull=True)
                | Q(kind__in=["checkpoint", "idle", "submit", "sign"], revision__isnull=False),
                name="iki_notebook_edit_checkpoint",
            ),
        ]


class NotebookFileBlock(models.Model):
    """A file a notebook entry's file block has held in any of its edits, written with
    each edit: the latest numbered revision and the latest autosave that held it there."""

    pk = models.CompositePrimaryKey("entity", "block_id", "file_id")
    entity = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="+")
    block_id = models.UUIDField()
    # The ID, as the entry's edits hold it. The file is read only through the caller's access.
    file_id = models.UUIDField()
    revision = models.PositiveIntegerField(null=True)
    #: The numbered revision's edit.
    edit = models.PositiveIntegerField(null=True)
    #: The latest autosave's edit.
    draft = models.PositiveIntegerField(null=True)

    class Meta:
        db_table = "iki_notebook_file_block"
        db_table_comment = "Where notebook entries' edits hold each file, for its backlinks."
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["file_id"], name="iki_notebook_file_block_file"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(revision__isnull=True, edit__isnull=True)
                | Q(revision__isnull=False, edit__isnull=False),
                name="iki_notebook_file_block_numbered",
            ),
            models.CheckConstraint(
                condition=Q(edit__isnull=False) | Q(draft__isnull=False),
                name="iki_notebook_file_block_held",
            ),
        ]


class NotebookLastEdit(models.Model):
    """One ordering key per notebook entry, including drafts and empty entries."""

    entity = models.OneToOneField(Entity, primary_key=True, on_delete=models.CASCADE)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, db_index=False)
    archived = models.BooleanField()
    edited_at = models.DateTimeField()

    class Meta:
        db_table = "iki_notebook_last_edit"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                "project",
                "archived",
                "edited_at",
                tie("entity_id"),
                name="iki_notebook_recent",
                include=("entity",),
            ),
        ]


class NotebookSearchDocument(models.Model):
    """The numbered document currently indexed for an entry."""

    entity = models.OneToOneField(Entity, primary_key=True, on_delete=models.CASCADE)
    sequence = models.PositiveIntegerField()
    revision = models.PositiveIntegerField()
    #: The projection's layout that built it (``notebook_search.VERSION``).
    version = models.PositiveSmallIntegerField(db_default=1)

    class Meta:
        db_table = "iki_notebook_search_document"


class NotebookSearchState(models.Model):
    """Where an operator's interrupted full rebuild should resume."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    backfilled_at = models.DateTimeField(
        null=True,
        db_comment="For earlier web pods. Remove in the next release (ADR 0363).",
    )
    #: The last entry an unfinished ``--all`` rebuild reached, which it resumes after.
    rebuild_after = models.UUIDField(null=True)

    class Meta:
        db_table = "iki_notebook_search_state"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(condition=Q(id=1), name="iki_notebook_search_state_one"),
        ]


class NotebookSearchPassage(models.Model):
    """One independently searchable part of a block, or a reference to an attachment."""

    pk = models.CompositePrimaryKey("document", "block_order", "part")
    document = models.ForeignKey(NotebookSearchDocument, on_delete=models.CASCADE)
    block_order = models.PositiveIntegerField()
    part = models.PositiveIntegerField()
    block_id = models.UUIDField()
    passage = models.TextField()
    # Keep the ID. The file's name is read only through the caller's file access.
    file_id = models.UUIDField(null=True)

    class Meta:
        db_table = "iki_notebook_search_passage"
        indexes: ClassVar[list[models.Index]] = [
            GinIndex(
                fields=["passage"],
                opclasses=["gin_trgm_ops"],
                condition=Q(file_id__isnull=True),
                name="iki_notebook_passage_trgm",
            ),
            models.Index(
                fields=["file_id"],
                condition=Q(file_id__isnull=False),
                name="iki_notebook_passage_file",
            ),
        ]


class NotebookSearchNote(models.Model):
    """What an entry says about its work beside its document (ADR 0363): what was done in
    place of a protocol step and why, why one was skipped, why the entry amends a released
    one, and why a review returned it for correction. Read from the entry's values and its
    revisions, kept current with them, and checked against the reader's access as a search
    runs: an amendment's reason only for whoever may read the entry it amends (ADR 0361)."""

    pk = models.CompositePrimaryKey("document", "kind", "number", "part")
    document = models.ForeignKey(NotebookSearchDocument, on_delete=models.CASCADE)
    #: ``deviation``, ``skip``, ``amendment`` or ``return``.
    kind = models.CharField(max_length=16)
    #: Which one of its kind: a step's position in the protocol run, a return's revision.
    number = models.PositiveIntegerField()
    #: A deviation's what was done instead (0) and why (1); a skip's why (1).
    part = models.PositiveSmallIntegerField()
    #: Where it shows in the document: a step's block, and that block's place in it. None,
    #: and 0, for what the entry says above its document.
    block_id = models.UUIDField(null=True)
    block_order = models.PositiveIntegerField()
    #: The revision that recorded it, a return's state change; None for what holds as the
    #: entry is now, a step's outcome or an amendment's reason, opened at its latest.
    revision = models.PositiveIntegerField(null=True)
    #: The released entry an amendment amends: its reason shows only to whoever may read it.
    source_id = models.UUIDField(null=True)
    text = models.TextField()

    class Meta:
        db_table = "iki_notebook_search_note"
        indexes: ClassVar[list[models.Index]] = [
            GinIndex(fields=["text"], opclasses=["gin_trgm_ops"], name="iki_notebook_note_trgm"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(kind__in=("deviation", "skip", "amendment", "return")),
                name="iki_notebook_note_kind",
            ),
        ]


class NotebookRunSnapshot(models.Model):
    """A worker run's evidence at a notebook signing checkpoint, addressed by its hash."""

    APPEND_ONLY = True

    sha256 = models.CharField(max_length=64, primary_key=True)
    content = models.JSONField()

    class Meta:
        db_table = "iki_notebook_run_snapshot"


class NotebookCapture(models.Model):
    """One logical submission of a result table in a notebook entry."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    entity = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="+")
    block_id = models.UUIDField()
    key = models.UUIDField()
    completed_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "iki_notebook_capture"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["entity", "block_id"], name="iki_capture_block"),
            models.UniqueConstraint(fields=["entity", "key"], name="iki_capture_key"),
        ]


class NotebookCaptureRow(models.Model):
    """A submitted row, its document edit and the exact result revisions it produced."""

    APPEND_ONLY = True

    pk = models.CompositePrimaryKey("capture", "row_id")
    capture = models.ForeignKey(NotebookCapture, on_delete=models.PROTECT, related_name="rows")
    row_id = models.UUIDField()
    edit = models.PositiveIntegerField()
    entity = models.OneToOneField(Entity, on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()
    entry_revision = models.PositiveIntegerField(null=True)

    class Meta:
        db_table = "iki_notebook_capture_row"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(edit__gt=0, revision__gt=0)
                & (Q(entry_revision__isnull=True) | Q(entry_revision__gt=0)),
                name="iki_capture_row_numbers",
            ),
        ]


class StepWorkKind(models.TextChoices):
    DRAW = "draw", "Stock drawn"
    RUN = "run", "Analysis launched"
    BATCH = "batch", "Analyses launched"
    REQUEST = "request", "Samples sent to a service"


class NotebookStepWork(models.Model):
    """Bench work done from a step of a notebook entry (ADR 0335): stock drawn for it or an
    analysis launched, recorded once against the step whatever its retries.

    The permanent work key travels with the entry in bundles. The caller's
    Idempotency-Key belongs to the short-lived POST receipt."""

    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    entity = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="+")
    #: The step block in the entry's document, whose ID stays the same across revisions.
    block_id = models.UUIDField()
    key = models.UUIDField()
    kind = models.CharField(max_length=8, choices=StepWorkKind.choices)
    movement = models.OneToOneField(
        "iki_amounts.Movement", null=True, on_delete=models.PROTECT, related_name="+"
    )
    run = models.OneToOneField(
        "iki_runs.ActionRun", null=True, on_delete=models.PROTECT, related_name="+"
    )
    batch = models.OneToOneField(
        "iki_runs.RunBatch", null=True, on_delete=models.PROTECT, related_name="+"
    )
    #: The request it sent, in the entry's project.
    request = models.OneToOneField(Entity, null=True, on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    #: The agent that did it for them, if one did (ADR 0072).
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    via = models.CharField(max_length=16)
    client = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(db_default=Now())
    #: Step work an import brought (ADR 0378): the import, and the run or batch it launched
    #: where it was done when that didn't come with it (a batch, or a run that hadn't
    #: finished), as it was there: its ID, HRID, action, its status or size, and ``at``, the
    #: deployment it stayed at. Empty for work done here.
    imported = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "iki_notebook_step_work"
        db_table_comment = (
            "Bench work done from a notebook entry's step, once per idempotency key (ADR 0335)."
        )
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["entity", "block_id"], name="iki_step_work_step"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["entity", "key"], name="iki_step_work_key"),
            models.CheckConstraint(
                condition=(
                    Q(
                        kind=StepWorkKind.DRAW,
                        movement__isnull=False,
                        run__isnull=True,
                        batch__isnull=True,
                        request__isnull=True,
                    )
                    | (
                        Q(
                            kind=StepWorkKind.RUN,
                            movement__isnull=True,
                            batch__isnull=True,
                            request__isnull=True,
                        )
                        & (Q(run__isnull=False) | Q(run__isnull=True, imported__has_key="run"))
                    )
                    | (
                        Q(
                            kind=StepWorkKind.BATCH,
                            movement__isnull=True,
                            run__isnull=True,
                            request__isnull=True,
                        )
                        & (
                            Q(batch__isnull=False)
                            | Q(batch__isnull=True, imported__has_key="batch")
                        )
                    )
                    | Q(
                        kind=StepWorkKind.REQUEST,
                        movement__isnull=True,
                        run__isnull=True,
                        batch__isnull=True,
                        request__isnull=False,
                    )
                ),
                name="iki_step_work_one_target",
            ),
        ]


class NotebookSearchValue(models.Model):
    """A captured result value in the indexed numbered document, read at its row's pin.

    The value never changes once indexed: a later edit to the result leaves the pin alone.
    Its block and row order follow the current document. Access to the result, and to the
    registry entry for a registry field, is checked when a search runs (ADR 0363).
    """

    pk = models.CompositePrimaryKey("document", "capture", "row_id", "field")
    document = models.ForeignKey(NotebookSearchDocument, on_delete=models.CASCADE)
    capture = models.ForeignKey(NotebookCapture, on_delete=models.CASCADE, related_name="+")
    row_id = models.UUIDField()
    field = models.CharField(max_length=255)
    block_id = models.UUIDField()
    block_order = models.PositiveIntegerField()
    row_order = models.PositiveIntegerField()
    field_order = models.PositiveIntegerField()
    entity = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="+")
    revision = models.PositiveIntegerField()
    entry_revision = models.PositiveIntegerField(null=True)
    #: The registry entry that held a registry field's value at the pin; None for a
    #: record's own field.
    entry = models.ForeignKey(Entity, null=True, on_delete=models.CASCADE, related_name="+")
    #: Numbers, dates, times and Booleans match their canonical ``term`` exactly. Text
    #: matches a phrase within ``value``, or its whole ``term`` for a short phrase.
    scalar = models.BooleanField()
    value = models.TextField()
    term = models.TextField(null=True)
    #: A quantity's displayed unit, as a UCUM code.
    unit = models.TextField(null=True)

    class Meta:
        db_table = "iki_notebook_search_value"
        indexes: ClassVar[list[models.Index]] = [
            GinIndex(
                fields=["value"],
                opclasses=["gin_trgm_ops"],
                condition=Q(scalar=False),
                name="iki_notebook_value_trgm",
            ),
            models.Index(
                fields=["scalar", "term"],
                condition=Q(term__isnull=False),
                name="iki_notebook_value_term",
            ),
            models.Index(fields=["entity"], name="iki_notebook_value_entity"),
            models.Index(
                fields=["entry"], condition=Q(entry__isnull=False), name="iki_notebook_value_entry"
            ),
        ]


class CommentAnchor(models.TextChoices):
    ENTITY = "entity", "Record"
    SECTION = "section", "Notebook block"
    OBSERVATION = "observation", "Notebook table observation"


class CommentThread(models.Model):
    """A discussion pinned to an immutable record revision and optional notebook anchor."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    pin = models.ForeignKey(Revision, on_delete=models.PROTECT, related_name="comment_threads")
    anchor = models.CharField(max_length=16, choices=CommentAnchor.choices)
    block_id = models.UUIDField(null=True)
    row_id = models.UUIDField(null=True)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(db_default=Now())
    resolved_at = models.DateTimeField(null=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "iki_comment_thread"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=(
                    Q(anchor="entity", block_id__isnull=True, row_id__isnull=True)
                    | Q(anchor="section", block_id__isnull=False, row_id__isnull=True)
                    | Q(anchor="observation", block_id__isnull=False, row_id__isnull=False)
                ),
                name="iki_comment_anchor_shape",
            ),
        ]


class CommentMessage(models.Model):
    """The current text of a message, or an attributed tombstone."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    thread = models.ForeignKey(CommentThread, on_delete=models.PROTECT, related_name="messages")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    agent = models.ForeignKey(
        "iki_audit.Agent", null=True, on_delete=models.PROTECT, related_name="+"
    )
    body = models.TextField()
    created_at = models.DateTimeField(db_default=Now())
    deleted_at = models.DateTimeField(null=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "iki_comment_message"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["thread", "id"], name="iki_comment_thread_messages"),
            GinIndex(
                OpClass(Upper("body"), name="gin_trgm_ops"),
                condition=Q(deleted_at__isnull=True),
                name="iki_comment_body_trgm",
            ),
        ]


class CommentVersion(models.Model):
    """An immutable message snapshot written with its corresponding record audit event, or,
    for one an import brought, the source's event as the import keeps it (ADR 0378): one of
    the two, never both."""

    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    message = models.ForeignKey(CommentMessage, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    body = models.TextField()
    event = models.OneToOneField(
        "iki_audit.AuditEvent", null=True, on_delete=models.PROTECT, related_name="+"
    )
    imported_event = models.ForeignKey(
        "iki_bundles.ImportedEvent", null=True, on_delete=models.PROTECT, related_name="+"
    )
    deleted = models.BooleanField(default=False)

    class Meta:
        db_table = "iki_comment_version"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["message", "number"], name="iki_comment_version_number"
            ),
            models.CheckConstraint(
                condition=Q(event__isnull=False, imported_event__isnull=True)
                | Q(event__isnull=True, imported_event__isnull=False),
                name="iki_comment_version_one_event",
            ),
        ]

    @property
    def recorded(self) -> Any:  # noqa: ANN401 - an AuditEvent or an ImportedEvent
        """The event that wrote it: its time, actor and agent, here or at its source."""
        return self.event if self.event_id is not None else self.imported_event


class CommentMention(models.Model):
    """A recipient accepted for this message, kept after its notification expires."""

    message = models.ForeignKey(CommentMessage, on_delete=models.PROTECT, related_name="mentions")
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "iki_comment_mention"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["message", "recipient"], name="iki_comment_mention_once"
            ),
        ]
