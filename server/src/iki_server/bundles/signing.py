"""The key this deployment signs bundles with, and the dated record of each it has.

``IKI_BUNDLE_SIGNING_KEY`` holds the key (ADR 0096), and an operator rotates it by putting
a new one there. Whatever signs with it, a bundle, an inspection pack or a move, takes it
from :func:`key`, which notes each key's public half the first time it signs, and retires
the one before (``BundleKey``), in the audit log too (``bundle.key_rotated``). So the
deployment keeps every public key it signed with, and when, for as long as it exists: what
a bundle signed with a retired key says checks out against that key's dates, whenever it's
read (ADR 0425).
"""

from __future__ import annotations

from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.conf import settings
from django.db import connection, transaction

from iki_server.audit import log as audit
from iki_server.bundles import keys
from iki_server.bundles.models import BundleKey


def key() -> Ed25519PrivateKey:
    """The key that signs bundles now, its first use here recorded. The caller has checked
    that the deployment has one."""
    private = keys.private_key(settings.IKI_BUNDLE_SIGNING_KEY)
    public = keys.public_text(private)
    if BundleKey.objects.filter(public=public, retired_at__isnull=True).exists():
        return private
    with transaction.atomic():
        # One at a time: whichever signs first with a new key records it, and the rest
        # then find it recorded.
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT clock_timestamp() FROM "
                "pg_advisory_xact_lock(hashtextextended('iki_bundle_key', 0))"
            )
            (at,) = cursor.fetchone()
        current = list(BundleKey.objects.filter(retired_at__isnull=True))
        if [k.public for k in current] == [public]:
            return private
        # The one before stops as this one starts, by the database's clock.
        BundleKey.objects.filter(pk__in=[k.pk for k in current]).update(retired_at=at)
        BundleKey.objects.create(public=public, first_signed_at=at)
        audit.record(
            "bundle.key_rotated",
            agent=None,
            data={"key": public, "retired": [k.public for k in current]},
        )
    return private


def history() -> list[dict[str, Any]]:
    """Each key this deployment signed bundles with, oldest first, with when it began and
    stopped signing them."""
    return [
        {
            "key": k.public,
            "first_signed_at": k.first_signed_at,
            "retired_at": k.retired_at,
        }
        for k in BundleKey.objects.order_by("first_signed_at", "id")
    ]
