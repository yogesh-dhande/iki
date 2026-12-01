"""Deployment checks for electronic signatures."""

from collections.abc import Sequence

from django.apps import AppConfig
from django.conf import settings
from django.core.checks import CheckMessage, Tags, Warning, register
from django.db import DatabaseError, transaction

from iki_server.accounts import signing

LOCAL_ENVIRONMENTS = frozenset({"build", "ci", "dev", "development", "e2e", "harness", "test"})


@register(Tags.security, Tags.database, deploy=True)
def signing_assurance(
    *,
    app_configs: Sequence[AppConfig] | None,
    databases: Sequence[str] | None,
    **kwargs: object,
) -> list[CheckMessage]:
    if settings.IKI_ENVIRONMENT in LOCAL_ENVIRONMENTS or "default" not in (databases or ()):
        return []
    try:
        with transaction.atomic():
            provider = signing.active_provider()
    except DatabaseError:
        return [
            Warning(
                "Iki could not check the identity provider’s signing assurance.",
                hint="Apply migrations and check database access, then run the check again.",
                id="iki_signatures.W002",
            )
        ]
    if signing.requires_second_factor(provider):
        return []
    return [
        Warning(
            "Electronic signatures in this deployment do not require a second factor.",
            hint="Require one in Admin → Sign-in and provisioning → Signing assurance.",
            id="iki_signatures.W001",
        )
    ]
