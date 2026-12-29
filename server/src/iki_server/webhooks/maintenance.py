"""Housekeeping for webhooks and their deliveries, run by ``iki-server maintain``."""

import json
from datetime import timedelta

from django.db.models import Exists, JSONField, OuterRef, Q
from django.db.models.expressions import RawSQL
from django.utils import timezone

from iki_server.core import read_only
from iki_server.tasks.maintenance import active_task
from iki_server.tasks.models import TaskRecord
from iki_server.webhooks import services
from iki_server.webhooks.models import Delivery, DeliveryStatus

#: Time to inspect a delivery after it settles.
KEEP = timedelta(days=30)
#: Time since the last attempt or scheduled send for a delivery whose task ended.
STALE = timedelta(days=2)


def prune() -> int:
    """Close abandoned deliveries while writes are open. Retain settled logs for 30 days."""
    now = timezone.now()
    cutoff = now - STALE
    with read_only.write_window() as why:
        if not why:
            recent = TaskRecord.objects.filter(pk=OuterRef("task_id")).filter(
                Q(run_after__gte=cutoff) | Q(last_attempted_at__gte=cutoff)
            )
            attempt = {
                "at": now.isoformat(),
                "status_code": None,
                "error": "Iki gave up.",
                "duration_ms": 0,
            }
            # PostgreSQL rechecks the pending status and activity after a concurrent
            # send commits. Append to the history on that same row in one statement.
            Delivery.objects.filter(
                ~active_task(),
                ~Exists(recent),
                status=DeliveryStatus.PENDING,
                finished_at__isnull=True,
                last_activity_at__lt=cutoff,
            ).update(
                status=DeliveryStatus.FAILED,
                finished_at=now,
                attempts=RawSQL(
                    "(CASE WHEN jsonb_array_length(attempts) >= %s "
                    "THEN attempts - 0 ELSE attempts END) || %s::jsonb",
                    (services.MAX_ATTEMPTS_RECORDED, json.dumps([attempt])),
                    output_field=JSONField(),
                ),
            )
    deleted, _ = Delivery.objects.filter(finished_at__lt=now - KEEP).delete()
    return deleted


def lapse() -> int:
    """Turns off webhooks apps added that they may no longer add, such as through a
    delegation that ran out (ADR 0152). Returns how many."""
    return services.lapse()
