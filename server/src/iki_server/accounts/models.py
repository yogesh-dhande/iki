"""People, their sessions, and the identity provider they sign in with.

Iki has no local passwords. Everyone signs in through the organization's
identity provider, over OpenID Connect or SAML 2.0. A user record is created
by SCIM provisioning or, when SCIM is off, the first time someone signs in.
"""

from typing import Any, ClassVar
from urllib.parse import urlsplit

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.sessions.base_session import AbstractBaseSession
from django.db import models, transaction
from django.db.models import Q
from django.db.models.functions import Collate, Lower
from django.db.models.lookups import EndsWith
from django.urls import reverse
from django.utils import timezone

from iki_server.core import crypto
from iki_server.core.ids import uuid7

#: Case-insensitive ICU collation, created by the first migration. Email
#: addresses compare equal regardless of case, while keeping the case the
#: identity provider sent for display.
CASE_INSENSITIVE = "iki_case_insensitive"


class UserManager(BaseUserManager["User"]):
    use_in_migrations = True

    def create_user(self, email: str, name: str = "", **extra: Any) -> "User":  # noqa: ANN401
        if not email:
            raise ValueError("users need an email address")
        user = self.model(email=self.normalize_email(email), name=name, **extra)
        user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, *args: object, **kwargs: object) -> "User":
        raise NotImplementedError(
            "Iki has no local passwords. Run `iki-server setup_link` to create the "
            "first administrator through your identity provider."
        )


#: Service accounts get an address under this reserved domain (RFC 2606), so
#: it can never belong to a real mailbox or to anyone the identity provider
#: vouches for.
SERVICE_ACCOUNT_DOMAIN = "service-accounts.iki.invalid"

#: A placeholder whose address nobody vouched for gets an address under this reserved domain
#: (RFC 2606): a typed address must neither claim someone's records nor keep the address's
#: owner from signing in (ADR 0382).
PLACEHOLDER_DOMAIN = "placeholders.iki.invalid"


class Kind(models.TextChoices):
    PERSON = "person", "Person"
    SERVICE = "service", "Service account"


class User(AbstractBaseUser):
    """Someone who signs in through the identity provider, or a service account.

    What they may do comes only from org roles and project memberships,
    decided by :mod:`iki_server.org.permissions`. Django's own permission
    and group tables are not used.

    Service accounts are non-person users that scripts, pipelines and
    instruments act as (ADR 0027). They never sign in through the identity
    provider, aren't provisioned over SCIM and don't join teams; Org Admins
    create them and project Admins grant them project roles.
    """

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    kind = models.CharField(
        max_length=16, choices=Kind.choices, default=Kind.PERSON, editable=False
    )
    email = models.EmailField(max_length=254, unique=True, db_collation=CASE_INSENSITIVE)
    #: Full name as the identity provider reports it.
    name = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(
        default=True, help_text="Inactive users can't sign in, and their sessions end at once."
    )
    date_joined = models.DateTimeField(default=timezone.now)
    #: The time zone of the browser they last signed in with, an IANA name such as
    #: ``America/Los_Angeles``: what their notifications give times in. UTC when empty.
    time_zone = models.CharField(max_length=64, blank=True, default="")

    #: Set while the identity provider manages this person over SCIM.
    provisioned_at = models.DateTimeField(null=True, blank=True)
    #: The identity provider's own identifier for this person (SCIM ``externalId``).
    scim_external_id = models.CharField(max_length=255, blank=True)
    #: SCIM ``userName``, usually the person's sign-in name at the identity provider.
    scim_user_name = models.CharField(max_length=254, blank=True, db_collation=CASE_INSENSITIVE)
    #: The SCIM name parts (``givenName``, ``familyName``, ...) the name is built from.
    scim_name = models.JSONField(default=dict, blank=True)
    #: The SCIM token that provisioned them. Until they first sign in, only it changes who
    #: they are at the provider (ADR 0404). Kept when they're deprovisioned.
    scim_token = models.UUIDField(null=True, blank=True)
    #: A placeholder's: the deployment their records were imported from (ADR 0096). They
    #: can't sign in until the person they stand for does, and takes them over (ADR 0382).
    imported_from = models.TextField(blank=True, default="")
    #: A placeholder's: who the deployment it was imported from knew them as (ADR 0382):
    #: ``deployment`` and ``source_id``, their ``email`` there, the provider that verified it
    #: (``email_verified_by``: ``issuer`` and ``protocol``), whether it was typed on a personal
    #: install and never verified (``email_typed``), their IDs at providers
    #: (``identities``: ``issuer``, ``protocol``, ``ids``, ``user_name``), and the address
    #: whose verified owner takes it over (``claimable_by``), if any. Kept once it's claimed.
    imported_identity = models.JSONField(default=dict, blank=True)
    #: The identity provider that vouches for their current address: it verified it when they
    #: last signed in, or provisioned it over SCIM. None: nobody here did (ADR 0382).
    email_verified_by = models.ForeignKey(
        "IdentityProvider",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    objects: ClassVar[UserManager] = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    class Meta:
        db_table = "iki_user"
        ordering = ("email",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["scim_user_name"],
                condition=~Q(scim_user_name=""),
                name="iki_user_scim_user_name_unique",
            ),
            models.UniqueConstraint(
                Lower("name"),
                condition=Q(kind=Kind.SERVICE),
                name="iki_service_account_name_unique",
            ),
            models.CheckConstraint(
                condition=Q(kind=Kind.PERSON)
                | Q(
                    # Match the ASCII domain on a deterministic collation, so PostgreSQL 17
                    # can evaluate the constraint without changing email identity comparisons.
                    EndsWith(Lower(Collate("email", "C")), "@" + SERVICE_ACCOUNT_DOMAIN),
                    provisioned_at__isnull=True,
                    scim_user_name="",
                ),
                name="iki_service_account_shape",
            ),
        ]

    def __str__(self) -> str:
        return self.email

    @property
    def is_placeholder(self) -> bool:
        """Someone a bundle's records named, whom nobody here was (ADR 0096)."""
        return bool(self.imported_from)

    def get_full_name(self) -> str:
        return self.name or self.email

    def get_short_name(self) -> str:
        return self.name.split(" ")[0] if self.name else self.email

    @property
    def is_provisioned(self) -> bool:
        return self.provisioned_at is not None

    @property
    def is_service_account(self) -> bool:
        return self.kind == Kind.SERVICE


class ServiceAccount(models.Model):
    """What Iki keeps about a service account besides its user record."""

    user = models.OneToOneField(
        User, primary_key=True, on_delete=models.CASCADE, related_name="service_account"
    )
    description = models.TextField(max_length=1000, blank=True)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "iki_service_account"

    def __str__(self) -> str:
        return str(self.user)


class UserSession(AbstractBaseSession):
    """A browser session, linked to its user so sessions can be listed and revoked."""

    user = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name="sessions"
    )

    class Meta:
        db_table = "iki_session"

    @classmethod
    def get_session_store_class(cls) -> type:
        from iki_server.accounts.sessions import SessionStore

        return SessionStore


class Protocol(models.TextChoices):
    OIDC = "oidc", "OpenID Connect"
    SAML = "saml", "SAML 2.0"


#: The path segment in Iki's SAML URLs (``/accounts/saml/sso/acs/``). It is
#: the same for every SAML provider, so the URLs and the service provider's
#: entity ID entered at the identity provider survive reconfiguration.
SAML_SLUG = "sso"


class TokenAuthMethod(models.TextChoices):
    CLIENT_SECRET_BASIC = "client_secret_basic", "HTTP Basic"
    CLIENT_SECRET_POST = "client_secret_post", "Form POST"


class SigningAssurance(models.TextChoices):
    RE_SIGN_IN = "re_sign_in", "Signing in again only"
    OIDC_ACR = "oidc_acr", "Second factor required (OpenID Connect acr)"
    OIDC_AMR = "oidc_amr", "Second factor required (OpenID Connect amr)"
    ENTRA_ACRS = "entra_acrs", "Second factor required (Microsoft Entra authentication context)"
    SAML_CONTEXT = "saml_context", "Second factor required (SAML authentication context)"


def new_provider_id() -> str:
    return f"sso-{uuid7().hex[-8:]}"


class IdentityProvider(models.Model):
    """The organization's identity provider, configured in the first-run wizard.

    Exactly one provider is enabled at a time. Each issuer gets its own
    ``provider_id``, so accounts from one issuer can never be matched to
    subject identifiers from another.
    """

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    provider_id = models.SlugField(max_length=32, unique=True, default=new_provider_id)
    protocol = models.CharField(max_length=8, choices=Protocol.choices, default=Protocol.OIDC)
    display_name = models.CharField(max_length=100)
    #: The OIDC issuer URL, or the SAML identity provider's entity ID.
    issuer = models.CharField(max_length=500)
    # OpenID Connect
    client_id = models.CharField(max_length=255, blank=True)
    client_secret_encrypted = models.TextField(blank=True)
    token_auth_method = models.CharField(
        max_length=32,
        choices=TokenAuthMethod.choices,
        default=TokenAuthMethod.CLIENT_SECRET_BASIC,
    )
    #: Where sign-in sends the browser: the OIDC authorization endpoint or the
    #: SAML single sign-on URL. Sign-in forms post to Iki, which redirects
    #: here, so the CSP form-action must allow this origin.
    authorization_endpoint = models.URLField(max_length=500)
    #: Allowed ID-token hosted domains when the OIDC issuer is Google.
    google_workspace_domains = models.JSONField(default=list, blank=True)
    #: Who can sign in when the OIDC issuer is CILogon: upstream provider IDs (its ``idp``
    #: claim) and email domains (:mod:`iki_server.accounts.cilogon`).
    cilogon_allowed = models.JSONField(default=list, blank=True)
    # SAML
    #: The identity provider's signing certificate (PEM). Responses must be
    #: signed with its key; it changes only through the setup wizard.
    saml_certificate = models.TextField(blank=True)
    saml_certificate_expires_at = models.DateTimeField(null=True, blank=True)
    #: Where the metadata was read from, if it came from a URL. Informational.
    saml_metadata_url = models.URLField(max_length=1000, blank=True)
    #: Literal shibmd:Scope domains pinned from the IdP's metadata during setup.
    saml_scopes = models.JSONField(default=list, blank=True)
    signing_assurance = models.CharField(
        max_length=16, choices=SigningAssurance.choices, default=SigningAssurance.RE_SIGN_IN
    )
    signing_contexts = models.JSONField(default=list, blank=True)
    is_enabled = models.BooleanField(default=False)
    enabled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "iki_identity_provider"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["is_enabled"],
                condition=Q(is_enabled=True),
                name="iki_one_enabled_identity_provider",
            ),
            # Keycloak uses its realm URL as both OIDC issuer and SAML entity ID.
            models.UniqueConstraint(
                fields=["protocol", "issuer"], name="iki_identity_provider_issuer_unique"
            ),
        ]

    @transaction.atomic
    def save(self, *, setup_operation: str = "", actor: User | None = None, **kwargs: Any) -> None:  # noqa: ANN401
        """A live provider and its field-name-only change event commit together."""
        from iki_server.audit import log as audit

        before = IdentityProvider.objects.select_for_update().filter(pk=self.pk).first()
        super().save(**kwargs)
        after = IdentityProvider.objects.get(pk=self.pk)
        if not (after.is_enabled or (before and before.is_enabled)):
            return
        changed = sorted(
            "client_secret" if field.name == "client_secret_encrypted" else field.name
            for field in self._meta.concrete_fields
            if field.name not in {"id", "created_at", "updated_at"}
            and (before is None or getattr(before, field.name) != getattr(after, field.name))
        )
        audit.record(
            "identity_provider.changed",
            actor=actor,
            target=after,
            data={
                "fields": changed,
                "protocol": after.protocol,
                "enabled": after.is_enabled,
                **({"setup_operation": setup_operation} if setup_operation else {}),
            },
        )

    def __str__(self) -> str:
        return f"{self.display_name} ({self.issuer})"

    @property
    def is_saml(self) -> bool:
        return self.protocol == Protocol.SAML

    @property
    def is_google_workspace_oidc(self) -> bool:
        from iki_server.accounts.google_workspace import is_google

        return not self.is_saml and is_google(self.issuer)

    @property
    def is_cilogon(self) -> bool:
        from iki_server.accounts.oidc import CILOGON_ISSUER

        return not self.is_saml and self.issuer == CILOGON_ISSUER

    @property
    def client_secret(self) -> str:
        return crypto.decrypt(self.client_secret_encrypted)

    @client_secret.setter
    def client_secret(self, value: str) -> None:
        self.client_secret_encrypted = crypto.encrypt(value)

    @property
    def authorization_origin(self) -> str:
        parts = urlsplit(self.authorization_endpoint)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def allauth_provider(self) -> str:
        return "saml" if self.is_saml else "openid_connect"

    def sign_in_url(self) -> str:
        """Where the sign-in form posts to start signing in with this provider."""
        if self.is_saml:
            return reverse("saml_login", kwargs={"organization_slug": SAML_SLUG})
        return reverse("openid_connect_login", kwargs={"provider_id": self.provider_id})

    def to_social_app(self) -> Any:  # noqa: ANN401 - allauth's SocialApp, built per request
        """An unsaved allauth ``SocialApp`` for this provider.

        allauth normally stores client secrets in plain text in its own
        table. Building the app per request keeps the secret encrypted at rest.
        """
        from allauth.socialaccount.models import SocialApp

        from iki_server.accounts.oidc import discovery_url, scopes

        if self.is_saml:
            from iki_server.accounts import saml

            return SocialApp(
                provider="saml",
                provider_id=self.provider_id,
                name=self.display_name,
                client_id=SAML_SLUG,
                settings=saml.app_settings(self),
            )
        return SocialApp(
            provider="openid_connect",
            provider_id=self.provider_id,
            name=self.display_name,
            client_id=self.client_id,
            secret=self.client_secret,
            settings={
                "server_url": discovery_url(self.issuer),
                "scope": scopes(self.issuer),
                "oauth_pkce_enabled": True,
                "token_auth_method": self.token_auth_method,
                "fetch_userinfo": not self.is_google_workspace_oidc,
            },
        )


def claim_placeholder(user: User, matched_by: str) -> None:
    """The person a placeholder stood for signs in, or is provisioned: the account, and the
    records imported under it, are theirs (ADR 0096). ``matched_by`` is the rule that said
    who they are (:mod:`iki_server.accounts.linking`, ADR 0382).

    The placeholder's row becomes their account: nothing imported under it is rewritten, so
    its signatures and history read as they were recorded."""
    from iki_server.audit import log as audit

    source = user.imported_from
    user.imported_from = ""
    user.is_active = True
    user.save(update_fields=["imported_from", "is_active"])
    audit.record(
        "user.placeholder_claimed",
        actor=user,
        target=user,
        data={"from": source, "matched_by": matched_by},
    )
