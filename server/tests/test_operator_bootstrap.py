"""First-admin invitations through the real OIDC and SAML callback paths."""

import json
import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests
import structlog
from browser import Browser, path_of, saml_sign_in, setup_link_token, sign_in
from django.conf import settings
from django.core.management import CommandError, call_command
from django.utils import timezone
from fake_idp import FakeIdP
from fake_saml_idp import FakeSamlIdP

from iki_server.accounts.adapters import SocialAccountAdapter
from iki_server.accounts.models import IdentityProvider, User
from iki_server.audit.models import AuditEvent
from iki_server.org.models import OrgRole, OrgRoleAssignment
from iki_server.setup.models import BootstrapInvitation, Installation

pytestmark = pytest.mark.django_db

ADMIN = {"sub": "the-invited-admin", "email": "admin@example.test", "name": "First Admin"}
OTHER = {**ADMIN, "sub": "another-subject"}


@pytest.fixture
def oidc_config(tmp_path: Path, fake_idp: FakeIdP) -> Path:
    path = tmp_path / "bootstrap.json"
    path.write_text(
        json.dumps(
            {
                "protocol": "oidc",
                "organization_name": "Example Bio",
                "time_zone": "Asia/Tokyo",
                "admin_subject": ADMIN["sub"],
                "display_name": "Test SSO",
                "issuer": fake_idp.issuer,
                "provider_id": "example-sso",
                "client_id": fake_idp.client_id,
                "client_secret": fake_idp.client_secret,
            }
        )
    )
    return path


def stage(config: Path) -> str:
    output = StringIO()
    call_command("operator_bootstrap", "--operator", "Ada", "--config", str(config), stdout=output)
    return output.getvalue()


def test_oidc_invites_only_the_declared_subject_and_completes_setup(
    client: Browser,
    fake_idp: FakeIdP,
    oidc_config: Path,
    django_capture_on_commit_callbacks: Callable[..., AbstractContextManager[object]],
) -> None:
    with structlog.testing.capture_logs() as logs, django_capture_on_commit_callbacks(execute=True):
        output = stage(oidc_config)
        assert output.startswith("First administrator invited until ")
        invitation = BootstrapInvitation.objects.get()
        assert invitation.subject_hash != ADMIN["sub"]
        assert invitation.expires_at <= timezone.now() + timedelta(minutes=30)
        assert not invitation.provider.is_enabled
        assert not Installation.get().is_set_up
        assert not User.objects.exists()
        assert path_of(client.get("/")) == "/login/"
        login = client.get("/login/")
        assert invitation.provider.authorization_origin in login["Content-Security-Policy"]
        assert fake_idp.client_secret.encode() not in login.content

        # Even an identity with the same address cannot redeem the invitation.
        assert sign_in(Browser(), fake_idp, OTHER).status_code == 403
        assert not User.objects.exists()
        assert path_of(sign_in(client, fake_idp, ADMIN)) == "/"
    assert fake_idp.client_secret not in output + repr(logs)
    assert ADMIN["sub"] not in output + repr(logs)
    assert Installation.get().is_set_up
    assert not BootstrapInvitation.objects.exists()
    provider = IdentityProvider.objects.get(is_enabled=True)
    assert provider.client_secret == fake_idp.client_secret
    assert fake_idp.client_secret not in provider.client_secret_encrypted
    admin = User.objects.get()
    assert admin.email == ADMIN["email"]
    assert not admin.has_usable_password()
    assert OrgRoleAssignment.objects.filter(user=admin, role=OrgRole.ORG_ADMIN).exists()
    issued = AuditEvent.objects.get(action="setup.bootstrap_invited")
    completed = AuditEvent.objects.get(action="setup.completed")
    assert issued.data["invitation_id"] == completed.data["invitation_id"] == str(invitation.pk)
    assert issued.via == "cli"
    assert completed.actor == admin and completed.data["method"] == "operator"


@pytest.mark.parametrize("verified", [True, False])
def test_the_first_admins_address_is_vouched_for_as_the_provider_verified_it(
    client: Browser, fake_idp: FakeIdP, oidc_config: Path, verified: bool
) -> None:
    from live_scim import live_token
    from test_scim import Scim, okta_user

    stage(oidc_config)
    assert path_of(sign_in(client, fake_idp, {**ADMIN, "email_verified": verified})) == "/"
    admin = User.objects.get()
    provider = IdentityProvider.objects.get(is_enabled=True)
    assert admin.email_verified_by == (provider if verified else None)

    # SCIM then takes the first admin's account over only when the provider vouches for it.
    created = Scim(live_token(admin)).post("/Users", okta_user(ADMIN["email"]))
    assert created.status_code == (201 if verified else 409)


def test_expiry_and_replayed_callback_never_grant_the_admin_role_twice(
    client: Browser, fake_idp: FakeIdP, oidc_config: Path
) -> None:
    stage(oidc_config)
    provider = IdentityProvider.objects.get()
    start = client.submit("/login/", action=provider.sign_in_url())
    callback = urlsplit(fake_idp.authorize(start["Location"], ADMIN))
    url = f"{callback.path}?{callback.query}"
    BootstrapInvitation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert client.get(url).status_code == 404
    assert client.get("/login/").status_code == 503
    assert not Installation.get().is_set_up

    stage(oidc_config)
    start = client.submit("/login/", action=provider.sign_in_url())
    callback = urlsplit(fake_idp.authorize(start["Location"], ADMIN))
    url = f"{callback.path}?{callback.query}"
    assert path_of(client.get(url)) == "/"
    # The callback's state and invitation have both been spent.
    client.get(url)
    assert AuditEvent.objects.filter(action="setup.completed").count() == 1
    assert OrgRoleAssignment.objects.filter(role=OrgRole.ORG_ADMIN).count() == 1
    with pytest.raises(CommandError, match="already set up"):
        stage(oidc_config)


def test_saml_verifies_the_assertion_before_enabling_the_provider(
    client: Browser, tmp_path: Path, saml_idp: FakeSamlIdP
) -> None:
    config = tmp_path / "bootstrap.json"
    config.write_text(
        json.dumps(
            {
                "protocol": "saml",
                "organization_name": "Example Bio",
                "time_zone": "Asia/Tokyo",
                "display_name": "Test SSO",
                "admin_subject": "immutable-saml-admin",
                "metadata_xml": saml_idp.metadata(),
            }
        )
    )
    stage(config)
    assert not IdentityProvider.objects.get().is_enabled
    attrs = {"mail": "admin@example.test"}
    assert saml_sign_in(Browser(), saml_idp, "different-subject", attrs).status_code == 403
    assert path_of(saml_sign_in(client, saml_idp, "immutable-saml-admin", attrs)) == "/"
    assert IdentityProvider.objects.get(is_enabled=True).saml_certificate
    assert OrgRoleAssignment.objects.filter(
        user__email=attrs["mail"], role=OrgRole.ORG_ADMIN
    ).exists()


@pytest.mark.parametrize(
    ("failure", "hint"),
    [
        (requests.exceptions.SSLError, "--identity-provider-ca-file"),
        (requests.ConnectionError, "--identity-provider-network"),
        (requests.Timeout, "--identity-provider-network"),
    ],
)
def test_discovery_reports_the_kind_of_failure_without_provider_data(
    fake_idp: FakeIdP,
    oidc_config: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: type[requests.RequestException],
    hint: str,
) -> None:
    def fail(*_args: object, **kwargs: object) -> None:
        assert kwargs["verify"] == "institute.pem"
        assert kwargs["allow_redirects"] is False
        raise failure(fake_idp.client_secret)

    monkeypatch.setattr(settings, "IKI_IDENTITY_PROVIDER_CA_FILE", "institute.pem")
    with SocialAccountAdapter().get_requests_session() as session:
        assert session.verify == "institute.pem"
    monkeypatch.setattr(requests, "get", fail)
    with structlog.testing.capture_logs() as logs, pytest.raises(CommandError, match=hint) as error:
        stage(oidc_config)
    assert fake_idp.client_secret not in str(error.value) + repr(logs)
    assert not BootstrapInvitation.objects.exists()


@pytest.mark.parametrize(
    "field", ["response_types_supported", "token_endpoint_auth_methods_supported"]
)
def test_bad_metadata_has_a_safe_message(field: str, fake_idp: FakeIdP, oidc_config: Path) -> None:
    fake_idp.discovery_overrides = {field: 1, "detail": fake_idp.client_secret}
    with (
        structlog.testing.capture_logs() as logs,
        pytest.raises(CommandError, match="discovery document") as error,
    ):
        stage(oidc_config)
    assert fake_idp.client_secret not in str(error.value) + repr(logs)
    assert not BootstrapInvitation.objects.exists()


DOCS = Path(__file__).resolve().parents[2] / "docs"


def documented_bootstrap_files() -> list[Any]:
    """Each organization bootstrap file the operator guide and the sign-in guides show."""
    found = []
    for page in [DOCS / "operator-bootstrap.md", *sorted((DOCS / "guides").glob("*-sign-in.md"))]:
        for body in re.findall(r"^```json\n(.*?)^```", page.read_text(), re.S | re.M):
            config = json.loads(body)
            if "protocol" in config:
                found.append(pytest.param(page, config, id=page.stem))
    assert len(found) >= 4
    return found


@pytest.mark.parametrize(("page", "config"), documented_bootstrap_files())
def test_each_documented_bootstrap_file_stages_an_invitation(
    page: Path,
    config: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    """As written, with only the provider's answers stood in for: its discovery document,
    or the metadata at the documented URL."""
    from iki_server.accounts import saml
    from iki_server.accounts.oidc import ProviderMetadata

    def discover(issuer: str, **_: object) -> ProviderMetadata:
        return ProviderMetadata(
            issuer, f"{issuer}/authorize", f"{issuer}/token", "client_secret_basic"
        )

    monkeypatch.setattr(
        "iki_server.setup.management.commands.operator_bootstrap.discover", discover
    )
    if config["protocol"] == "saml":
        served = request.getfixturevalue("saml_idp").metadata()
        monkeypatch.setattr(
            saml, "fetch_metadata", lambda _url, **k: saml.parse_metadata(served, **k)
        )
    path = tmp_path / "bootstrap.json"
    path.write_text(json.dumps(config))
    assert stage(path).startswith("First administrator invited until ")
    provider = BootstrapInvitation.objects.get().provider
    if config["protocol"] == "oidc":
        # The callback the page has you register is the one this provider_id answers on.
        assert provider.provider_id == config["provider_id"]
        assert f"/accounts/oidc/{config['provider_id']}/login/callback/" in page.read_text()


def test_discovery_errors_do_not_echo_configuration(
    fake_idp: FakeIdP, oidc_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.accounts.oidc import DiscoveryError

    def fail(*_args: object, **_kwargs: object) -> None:
        raise DiscoveryError(fake_idp.client_secret)

    monkeypatch.setattr("iki_server.setup.management.commands.operator_bootstrap.discover", fail)
    with structlog.testing.capture_logs() as logs, pytest.raises(CommandError) as error:
        stage(oidc_config)
    assert re.search("verify the identity provider", str(error.value))
    assert fake_idp.client_secret not in str(error.value) + repr(logs)
    assert not BootstrapInvitation.objects.exists()


def test_manual_setup_can_take_over_and_holds_exclusive_initial_authority(
    oidc_config: Path,
) -> None:
    stage(oidc_config)
    setup_link_token()
    assert not BootstrapInvitation.objects.exists()
    with pytest.raises(CommandError, match="manual setup"):
        stage(oidc_config)


@pytest.fixture
def personal_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "IKI_PUBLIC_URL", "https://personal.example.test:443/")
    path = tmp_path / "personal.json"
    path.write_text(
        json.dumps(
            {
                "profile": "personal",
                "organization_name": "Notebook",
                "time_zone": "Asia/Tokyo",
                "admin_name": "First Admin",
                "admin_email": "admin@example.test",
            }
        )
    )
    return path


def test_personal_invitation_is_private_and_reserves_the_profile(
    personal_config: Path, oidc_config: Path, tmp_path: Path
) -> None:
    from iki_server.setup.models import PasskeyInvitation

    code_file = tmp_path / "invite"
    out = StringIO()
    with structlog.testing.capture_logs() as logs:
        call_command(
            "operator_bootstrap",
            "--operator",
            "Ada",
            "--config",
            str(personal_config),
            "--invitation-out",
            str(code_file),
            stdout=out,
        )
    code = code_file.read_text().strip()
    assert len(code) >= 32
    assert code_file.stat().st_mode & 0o777 == 0o600
    assert code not in out.getvalue() + repr(logs)
    assert code not in repr(list(AuditEvent.objects.values_list("data", flat=True)))
    installation = Installation.get()
    assert installation.is_personal
    assert installation.passkey_origin == "https://personal.example.test"
    assert not installation.is_set_up
    record = PasskeyInvitation.objects.get(installation=installation)
    assert record.token_digest != code
    assert record.admin_email == "admin@example.test"
    assert record.expires_at <= timezone.now() + timedelta(minutes=30)
    assert not User.objects.exists()
    assert not IdentityProvider.objects.exists()
    with pytest.raises(CommandError, match="Personal setup has already been selected"):
        stage(oidc_config)
    with pytest.raises(CommandError, match="uses personal setup"):
        call_command("setup_link", "--operator", "Ada", stdout=StringIO())


def test_personal_invitation_can_be_replaced_after_expiry(
    personal_config: Path, tmp_path: Path
) -> None:
    from iki_server.setup.models import PasskeyInvitation

    first = tmp_path / "first"
    second = tmp_path / "second"
    call_command(
        "operator_bootstrap",
        "--operator",
        "Ada",
        config=str(personal_config),
        invitation_out=str(first),
    )
    old = PasskeyInvitation.objects.get()
    PasskeyInvitation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    with pytest.raises(CommandError, match="create the private invitation file"):
        call_command(
            "operator_bootstrap",
            "--operator",
            "Ada",
            config=str(personal_config),
            invitation_out=str(first),
        )
    assert PasskeyInvitation.objects.get().pk == old.pk
    call_command(
        "operator_bootstrap",
        "--operator",
        "Ada",
        config=str(personal_config),
        invitation_out=str(second),
    )
    assert PasskeyInvitation.objects.get().pk != old.pk
    assert first.read_text() != second.read_text()


def test_personal_invitation_cannot_replace_organization_setup(
    personal_config: Path, tmp_path: Path
) -> None:
    call_command("setup_link", "--operator", "Ada", stdout=StringIO())
    output = tmp_path / "invite"
    with pytest.raises(CommandError, match="requires an empty deployment"):
        call_command(
            "operator_bootstrap",
            "--operator",
            "Ada",
            config=str(personal_config),
            invitation_out=str(output),
        )
    assert not output.exists()
    assert not Installation.get().is_personal
