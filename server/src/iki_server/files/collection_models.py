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
    worker = models.ForeignKey("iki_runs.Worker", on_delete=models.PROTECT, related_name="+")
    sha256 = models.CharField(max_length=64)
    size = models.BigIntegerField()
    source_created_at = models.DateTimeField(null=True)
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
    worker = models.ForeignKey("iki_runs.Worker", on_delete=models.PROTECT, related_name="+")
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
