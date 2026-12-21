"""Record evidence shared by the inspection pack and trail CSV (ADRs 0176, 0343)."""

from datetime import datetime
from typing import Any

from django.db.models import Q, QuerySet

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.entities import access
from iki_server.entities.models import Entity
from iki_server.entities.values import shape


def visible(user: User, at: datetime) -> QuerySet[AuditEvent]:
    """Projects permitted at read time. Discussion has separate visibility rules."""
    return (
        AuditEvent.objects.filter(occurred_at__lte=at)
        .exclude(action__startswith="comment.")
        .filter(
            Q(project_id__in=access.readable_projects(user).values("pk")) | Q(project__isnull=True)
        )
    )


def events(user: User, record: Entity, at: datetime) -> QuerySet[AuditEvent]:
    """For an already readable record."""
    types = {Entity._meta.model_name, shape(record.type).model._meta.model_name}
    return (
        visible(user, at)
        .filter(target_type__in=types, target_id=str(record.pk))
        .order_by("occurred_at", "pk")
    )


def details(event: AuditEvent) -> dict[str, Any]:
    """Only the record decision, never request metadata or arbitrary audit payloads."""
    keys = {"revision", "date_rules"}
    if event.action.startswith("signature."):
        keys.update(
            {
                "signing",
                "signature",
                "field",
                "from",
                "to",
                "index",
                "meaning",
                "entry_revision",
                "state",
                "reason",
                "code",
            }
        )
    return {key: value for key, value in event.data.items() if key in keys}
