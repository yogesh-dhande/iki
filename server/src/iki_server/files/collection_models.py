"""Instrument collection's rules, source identities and evidence."""

from typing import ClassVar

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from iki_server.core.ids import uuid7


class CollectionRule(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    project = models.ForeignKey("iki_org.Project", on_delete=models.PROTECT, related_name="+")
    version = models.PositiveIntegerField(default=0)
    worker = models.ForeignKey(
        "iki_runs.Worker", null=True, on_delete=models.PROTECT, related_name="+"
    )
    heartbeat_at = models.DateTimeField(null=True)
    last_collection_at = models.DateTimeField(null=True)
    backlog = models.PositiveIntegerField(default=0)
    error = models.TextField(default="", blank=True)
    quiet_notified = models.BooleanField(default=False)

    approved_at = models.DateTimeField(null=True)
    started_at = models.DateTimeField(null=True)
    preview_id = models.UUIDField(null=True)
    preview_at = models.DateTimeField(null=True)
    folder_missing = models.BooleanField(default=False, db_default=False)
    #: Why it can't collect here until an admin edits it, such as a rule imported from
    #: another deployment whose collector isn't here (ADR 0378); empty when it can.
    paused = models.TextField(default="", blank=True, db_default="")

    class Meta:
        app_label = "iki_files"
        db_table = "iki_collection_rule"


class CollectionRuleVersion(models.Model):
    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    rule = models.ForeignKey(CollectionRule, on_delete=models.PROTECT, related_name="versions")
    version = models.PositiveIntegerField()
    configured_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    config = models.JSONField()
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        app_label = "iki_files"
        db_table = "iki_collection_rule_version"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["rule", "version"], name="iki_collection_rule_version_key"
            ),
        ]


class CollectionSource(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    rule = models.ForeignKey(CollectionRule, on_delete=models.PROTECT, related_name="sources")
    # The digest indexes arbitrarily deep paths without PostgreSQL's btree row-size limit.
    path_key = models.CharField(max_length=64)
    folder = models.TextField()
    relative_path = models.TextField()
    observed_at = models.DateTimeField()
    current_sha256 = models.CharField(max_length=64, default="", blank=True)
    missing = models.BooleanField(default=False)

    class Meta:
        app_label = "iki_files"
        db_table = "iki_collection_source"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["rule", "path_key"], name="iki_collection_source_key"),
        ]


class Collection(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    source = models.ForeignKey(
        CollectionSource, on_delete=models.PROTECT, related_name="collections"
    )
    edition = models.ForeignKey(CollectionRuleVersion, on_delete=models.PROTECT, related_name="+")
    #: The worker that observed it; none when that was another deployment's, whose
    #: collection was imported here (ADR 0378). Its name says which it was either way.
    worker = models.ForeignKey(
        "iki_runs.Worker", null=True, on_delete=models.PROTECT, related_name="+"
    )
    worker_name = models.CharField(max_length=200, default="", blank=True, db_default="")
    sha256 = models.CharField(max_length=64)
    size = models.BigIntegerField()
    source_created_at = models.DateTimeField(null=True)
    source_changed_at = models.DateTimeField(null=True)
    first_seen_at = models.DateTimeField(null=True)
    source_modified_at = models.DateTimeField()
    observed_at = models.DateTimeField()
    file = models.OneToOneField(
        "iki_files.File", null=True, on_delete=models.PROTECT, related_name="collection"
    )
    original = models.ForeignKey(
        "self", null=True, on_delete=models.PROTECT, related_name="later_versions"
    )
    collected_at = models.DateTimeField(null=True)
    upload = models.OneToOneField(
        "iki_files.Upload", null=True, on_delete=models.PROTECT, related_name="collection"
    )
    registration = models.OneToOneField(
        "iki_files.Registration", null=True, on_delete=models.PROTECT, related_name="collection"
    )

    acquisition = models.ForeignKey(
        "CollectionAcquisition", null=True, on_delete=models.PROTECT, related_name="files"
    )

    class Meta:
        app_label = "iki_files"
        db_table = "iki_collection"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["source", "sha256"], name="iki_collection_content_key"),
        ]


class CollectionFlag(models.Model):
    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    source = models.ForeignKey(CollectionSource, on_delete=models.PROTECT, related_name="flags")
    edition = models.ForeignKey(CollectionRuleVersion, on_delete=models.PROTECT, related_name="+")
    #: As a collection's: none for one imported from another deployment's worker.
    worker = models.ForeignKey(
        "iki_runs.Worker", null=True, on_delete=models.PROTECT, related_name="+"
    )
    worker_name = models.CharField(max_length=200, default="", blank=True, db_default="")
    kind = models.CharField(max_length=16)
    previous_sha256 = models.CharField(max_length=64)
    observed_sha256 = models.CharField(max_length=64, null=True)
    observed_at = models.DateTimeField()
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        app_label = "iki_files"
        db_table = "iki_collection_flag"


class CollectionLink(models.Model):
    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    collection = models.OneToOneField(Collection, on_delete=models.PROTECT, related_name="link")
    entity = models.ForeignKey(
        "iki_entities.Entity", null=True, on_delete=models.PROTECT, related_name="+"
    )
    run = models.ForeignKey(
        "iki_runs.ActionRun", null=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        app_label = "iki_files"
        db_table = "iki_collection_link"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(entity__isnull=True, run__isnull=False)
                | Q(entity__isnull=False, run__isnull=True),
                name="iki_collection_one_target",
            ),
        ]


class CollectionAcquisition(models.Model):
    """One instrument acquisition, with its own files and versions."""

    APPEND_ONLY = True

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    rule = models.ForeignKey(CollectionRule, on_delete=models.PROTECT, related_name="acquisitions")
    folder = models.TextField()
    key = models.CharField(max_length=255)
    key_digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        app_label = "iki_files"
        db_table = "iki_collection_acquisition"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["rule", "key_digest"], name="iki_collection_acquisition_key"
            ),
        ]


class CollectionPreviewEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    rule = models.ForeignKey(CollectionRule, on_delete=models.CASCADE, related_name="+")
    preview = models.UUIDField()
    path_key = models.CharField(max_length=64)
    relative_path = models.TextField()
    size = models.BigIntegerField()
    complete = models.BooleanField()
    modified_at = models.DateTimeField()
    acquisition = models.CharField(max_length=255, blank=True)
    entity_id = models.UUIDField(null=True)
    run_id = models.UUIDField(null=True)

    class Meta:
        app_label = "iki_files"
        db_table = "iki_collection_preview_entry"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["rule", "preview", "path_key"], name="iki_collection_preview_key"
            ),
        ]
