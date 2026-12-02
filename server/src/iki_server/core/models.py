"""Shared infrastructure tables."""

from typing import ClassVar

from django.db import models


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

    class Meta:
        db_table = "iki_backup_health"


class DeploymentMode(models.Model):
    """A deployment-wide maintenance reason. A blank reason permits writes."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    reason = models.CharField(max_length=1000, blank=True, default="")

    class Meta:
        db_table = "iki_deployment_mode"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(condition=models.Q(id=1), name="iki_deployment_mode_singleton")
        ]

    def __str__(self) -> str:
        return "Deployment"
