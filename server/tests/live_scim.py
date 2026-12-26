"""A working SCIM token for tests that provision people: one Org Admin makes it, and a
second approves it (ADR 0404). Tests of approval itself call ``tokens.approve``."""

from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.scim import tokens


def live_token(by: User, *, overlap_hours: int = tokens.DEFAULT_OVERLAP_HOURS) -> str:
    """A token ``by`` made, as approved by another Org Admin, without adding a person who
    would change what the tests count."""
    secret = tokens.create(by=by, overlap_hours=overlap_hours)
    waiting = tokens.pending().get()
    waiting.approved_at = timezone.now()
    waiting.save(update_fields=["approved_at"])
    return secret
