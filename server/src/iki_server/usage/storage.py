"""Sample durable bytes near UTC midnight and publish when the day has ended."""

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from itertools import chain
from typing import Any

import structlog
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import Exists, Q
from django.utils import timezone

from iki_server.core.models import UsageJournal, UsageRevision, UsageStorageOpening
from iki_server.files import gcs
from iki_server.files import storage as files
from iki_server.tasks import task
from iki_server.usage import journal

OPENING_WINDOW = timedelta(minutes=5)
DAYS_PER_PAGE = 30
logger = structlog.get_logger("iki.usage")


def _window(now: datetime) -> bool:
    opening = datetime.combine(now.date(), time.min, now.tzinfo)
    return now - opening < OPENING_WINDOW


def _database_bytes() -> int | None:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_database_size(current_database())")
            row = cursor.fetchone()
        return int(row[0]) if row is not None else None
    except DatabaseError:
        logger.warning("usage_database_sample_unavailable")
        return None


def _sizes(prefix: str) -> Iterable[tuple[str, int | None]]:
    bucket = files.bucket()
    if settings.IKI_FILES_BACKEND == "gcs":
        client = gcs.clients().client
        versions = client.list_blobs(bucket, prefix=prefix, versions=True)
        retained = client.list_blobs(bucket, prefix=prefix, soft_deleted=True)
        for blob in chain(versions, retained):
            yield blob.name, blob.size
        return
    pages = files.client().get_paginator("list_object_versions")
    for page in pages.paginate(Bucket=bucket, Prefix=prefix):
        for version in page.get("Versions", ()):
            yield version["Key"], version["Size"]


def _bucket_bytes() -> int | None:
    prefix = f"{settings.IKI_FILES_PREFIX}/" if settings.IKI_FILES_PREFIX else ""
    try:
        total = 0
        for key, size in _sizes(prefix):
            # Multipart parts are absent from version listings. This prefix is for uploads
            # still being checked before they are made durable.
            if not key.startswith(prefix) or key.startswith(f"{prefix}uploads/"):
                continue
            if type(size) is not int or size < 0:
                logger.warning("usage_bucket_sample_unavailable")
                return None
            total += size
        return total if total <= journal.MAX_BYTES else None
    except (
        BotoCoreError,
        ClientError,
        files.NotConfigured,
        files.StorageError,
        KeyError,
        *gcs.ERRORS,
    ):
        logger.warning("usage_bucket_sample_unavailable")
        return None


@task(max_attempts=2)
def collect_opening(day: str) -> None:
    now = timezone.now()
    if now.date().isoformat() != day or not _window(now):
        return
    pending = UsageStorageOpening.objects.filter(pk=day, sampled_at__isnull=True)
    if pending.exists():
        database_bytes = _database_bytes()
        bucket_bytes = _bucket_bytes()
        pending.update(sampled_at=now, bucket_bytes=bucket_bytes, database_bytes=database_bytes)


@transaction.atomic
def _schedule(today: date) -> None:
    _, new = UsageStorageOpening.objects.get_or_create(day=today)
    if new:
        collect_opening.enqueue(today.isoformat())


@transaction.atomic
def publish(today: date) -> int:
    # Take the same lock as other journal writers. Only a complete transaction advances
    # the sample day, and an operator's reconciliation for a day is never replaced here.
    stream = UsageJournal.objects.select_for_update().get(pk=1)
    day = stream.storage_through + timedelta(days=1) if stream.storage_through else stream.opened_on
    days = [day + timedelta(days=i) for i in range(min((today - day).days, DAYS_PER_PAGE))]
    if not days:
        return 0
    openings = UsageStorageOpening.objects.in_bulk(days)
    identities = [f"storage:{value}" for value in days]
    already = set(
        UsageRevision.objects.filter(source_id__in=identities).values_list("source_id", flat=True)
    )
    records: list[dict[str, Any]] = []
    for sampled_on, source_id in zip(days, identities, strict=True):
        if source_id in already:
            continue
        opening = openings.get(sampled_on)
        records.append(
            {
                "kind": "storage",
                "id": source_id,
                "day": sampled_on.isoformat(),
                "bucket_bytes": opening.bucket_bytes if opening else None,
                "database_bytes": opening.database_bytes if opening else None,
            }
        )
    count = journal.append(records)
    stream.storage_through = days[-1]
    stream.save(update_fields=["storage_through"])
    return count


def due(now: datetime) -> Q:
    """A journal with a completed day to publish or today's opening to schedule."""
    today = now.date()
    pending = Q(storage_through__lt=today - timedelta(days=1)) | Q(
        storage_through__isnull=True, opened_on__lt=today
    )
    if _window(now):
        pending |= ~Q(Exists(UsageStorageOpening.objects.filter(pk=today)))
    return pending


def tick() -> int:
    now = timezone.now()
    if _window(now):
        _schedule(now.date())
    return publish(now.date())
