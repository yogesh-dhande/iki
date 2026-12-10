"""State of this Iki installation and the one-time links that start setup."""

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import ClassVar

from django.db import models
from django.db.models import Q
from django.utils import timezone

from iki_server.accounts.models import IdentityProvider, User
from iki_server.core.ids import uuid7
from iki_server.org.calendar import DEFAULT_ZONE, ZONE_LENGTH, validate_zone

#: How long a setup link can be opened after it is created.
LINK_LIFETIME = timedelta(minutes=60)
#: How long the wizard stays open after the link is opened.
GRANT_LIFETIME = timedelta(minutes=60)


class SetupProfile(models.TextChoices):
    ORGANIZATION = "organization", "Organization"
    PERSONAL = "personal", "Personal"


class Installation(models.Model):
    """The single row describing this deployment (one organization per deployment)."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    organization_name = models.CharField(max_length=100, blank=True)
    time_zone = models.CharField(
        max_length=ZONE_LENGTH, default=DEFAULT_ZONE, validators=[validate_zone]
    )
    setup_completed_at = models.DateTimeField(null=True, blank=True)
    setup_profile = models.CharField(
        max_length=16, choices=SetupProfile.choices, blank=True, db_default=""
    )
    passkey_origin = models.URLField(max_length=300, blank=True, db_default="")
    #: New self-registered OAuth clients wait for an Org Admin's approval (ADR 0028).
    require_oauth_app_approval = models.BooleanField(default=True)
    #: Notification emails say what happened (project names, who did it).
    #: Off, they only say there's something new in Iki, for organizations
    #: that keep project details out of email.
    email_details = models.BooleanField(default=True)
    #: Project Admins may add webhooks to their projects. Off, only Org
    #: Admins add webhooks, and project webhooks stop sending.
    project_webhooks = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "iki_installation"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(condition=Q(id=1), name="iki_installation_singleton")
        ]

    def __str__(self) -> str:
        return self.organization_name or "Iki"

    @classmethod
    def get(cls) -> "Installation":
        installation, _ = cls.objects.get_or_create(pk=1)
        return installation

    @classmethod
    def locked(cls) -> "Installation":
        cls.get()
        return cls.objects.select_for_update().get(pk=1)

    @property
    def is_set_up(self) -> bool:
        return self.setup_completed_at is not None

    @property
    def is_personal(self) -> bool:
        return self.setup_profile == SetupProfile.PERSONAL


class PasskeyInvitation(models.Model):
    """One first-administrator grant in a personal deployment."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    installation = models.OneToOneField(Installation, on_delete=models.CASCADE)
    token_digest = models.CharField(max_length=64)
    admin_name = models.CharField(max_length=200)
    admin_email = models.EmailField(max_length=254)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "iki_passkey_invitation"


class PersonalPasskey(models.Model):
    """The personal administrator's public credential and authenticator counter."""

    installation = models.OneToOneField(Installation, on_delete=models.CASCADE)
    owner = models.OneToOneField(User, on_delete=models.PROTECT)
    credential = models.BinaryField()
    counter = models.PositiveBigIntegerField(default=0)
    backup_eligible = models.BooleanField(default=False)

    class Meta:
        db_table = "iki_personal_passkey"


class PasskeyChallenge(models.Model):
    """A short-lived same-browser WebAuthn ceremony shared by the web replicas."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    session_digest = models.CharField(max_length=64)
    purpose = models.CharField(max_length=16)
    state = models.JSONField()
    expires_at = models.DateTimeField(db_index=True)
    related_id = models.UUIDField(null=True)
    credential = models.BinaryField(null=True)
    counter = models.PositiveBigIntegerField(default=0)
    backup_eligible = models.BooleanField(default=False)

    class Meta:
        db_table = "iki_passkey_challenge"


class BootstrapInvitation(models.Model):
    """The single outstanding invitation, redeemable by one SSO identity."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    installation = models.OneToOneField(Installation, on_delete=models.CASCADE)
    provider = models.ForeignKey(IdentityProvider, on_delete=models.CASCADE)
    subject_hash = models.CharField(max_length=64)
    converts_personal = models.BooleanField(default=False, db_default=False)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "iki_bootstrap_invitation"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SetupTokenQuerySet(models.QuerySet["SetupToken"]):
    def live(self) -> "SetupTokenQuerySet":
        return self.filter(revoked_at__isnull=True)


class SetupToken(models.Model):
    """A one-time setup link, created with ``iki-server setup_link``.

    Only the SHA-256 of the token is stored. Opening the link exchanges the
    token for a setup grant in that browser's session; the token can't be
    used again. Creating a new link revokes every earlier one.
    """

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    token_hash = models.CharField(max_length=64, unique=True)
    #: Reconfigures sign-in on an installation that is already set up (break-glass).
    recovery = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    exchanged_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects = SetupTokenQuerySet.as_manager()

    class Meta:
        db_table = "iki_setup_token"

    def __str__(self) -> str:
        return f"setup token {self.id}"

    @classmethod
    def issue(cls, *, recovery: bool) -> tuple["SetupToken", str]:
        """Revokes earlier tokens and returns a new one with its plaintext value."""
        now = timezone.now()
        cls.objects.live().update(revoked_at=now)
        token = secrets.token_urlsafe(32)
        record = cls.objects.create(
            token_hash=hash_token(token),
            recovery=recovery,
            created_at=now,
            expires_at=now + LINK_LIFETIME,
        )
        return record, token

    @property
    def grant_expires_at(self) -> datetime | None:
        return self.exchanged_at + GRANT_LIFETIME if self.exchanged_at else None
