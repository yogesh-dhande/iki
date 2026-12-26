"""A refresh token's family: the chain of tokens one sign-in began (ADR 0403).

Rotation replaces a refresh token each time it's used, and keeps its family. A family
refreshes until it is as old as the refresh lifetime, however often its client
refreshes; then the person signs in again, at their identity provider, through the
consent page or the device flow.
"""

from datetime import datetime, timedelta
from typing import Any

from django.db.models import Min
from django.utils import timezone
from oauth2_provider.models import get_refresh_token_model, refresh_token_expire_timedelta

from iki_server.oauth.models import TokenFamily


def record(instance: Any, created: bool, **_: Any) -> None:  # noqa: ANN401 - a RefreshToken
    """Remembers when a family began, as its first token is saved."""
    if created and instance.token_family:
        TokenFamily.objects.get_or_create(
            family=instance.token_family, defaults={"started_at": instance.created}
        )


def started(token: Any) -> datetime:  # noqa: ANN401 - a RefreshToken
    """When ``token``'s family began: its earliest token, as recorded or still stored."""
    if not token.token_family:
        return token.created
    first = (
        get_refresh_token_model()
        .objects.filter(token_family=token.token_family)
        .aggregate(first=Min("created"))["first"]
    )
    recorded = (
        TokenFamily.objects.filter(family=token.token_family)
        .values_list("started_at", flat=True)
        .first()
    )
    return min(t for t in (recorded, first, token.created) if t is not None)


def lifetime() -> timedelta | None:
    """How long a family refreshes: the refresh lifetime."""
    return refresh_token_expire_timedelta()


def ended(token: Any) -> bool:  # noqa: ANN401 - a RefreshToken
    """Whether ``token``'s family is as old as the refresh lifetime."""
    longest = lifetime()
    return longest is not None and started(token) + longest <= timezone.now()


def prune() -> int:
    """Forgets families too old to refresh. Returns how many."""
    longest = lifetime()
    if longest is None:
        return 0
    deleted, _ = TokenFamily.objects.filter(started_at__lte=timezone.now() - longest).delete()
    return int(deleted)
