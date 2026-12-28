"""Who a bundle's people are where it's imported (ADR 0382): matched by what their identity
provider vouched for, or by an email mapping the admin reviews; anyone else a placeholder,
claimed across providers by the same ladder. What was recorded about them never changes."""

import contextlib
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from allauth.socialaccount.models import SocialAccount
from api_client import Api, problem
from django.db import transaction
from django.test import Client
from django.utils import timezone
from live_scim import live_token
from org_world import World
from test_bundle_imports import PUBLIC, SOURCE, applied, made_at, run_tasks, upload
from test_bundle_imports import world as world  # a fixture

from iki_server.accounts import linking
from iki_server.accounts.models import PLACEHOLDER_DOMAIN, IdentityProvider, User
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export, people
from iki_server.bundles.models import BundleImport, ImportPerson
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.setup.models import Installation, PersonalPasskey
from iki_server.signatures import services as signature_services
from iki_server.signatures.models import Signature
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db

#: The institute's Okta, which the larger deployment signs people in with.
OKTA = "https://institute.okta.example.org"
#: The small server's Keycloak realm, where a lab's work was before it moved.
KEYCLOAK = "https://keycloak.lab-a.example.org/realms/lab-a"
#: The postdoc's laptop, a personal install (ADR 0360) whose bundles the server trusts.
LAPTOP = "priya-laptop"
PRIYA_TYPED = "priya.sharma@gmail.example.com"
PRIYA_HERE = "p.sharma@institute.example.org"
PRIYA_ID = uuid.UUID("0193a1c2-7e00-7000-8000-00000000a7a1")


@pytest.fixture(autouse=True)
def laptop_trusted(world: World, settings: Any) -> None:
    settings.IKI_BUNDLE_TRUSTED_KEYS = {
        **settings.IKI_BUNDLE_TRUSTED_KEYS,
        LAPTOP: (PUBLIC,),
    }


def identity_provider(issuer: str, *, enabled: bool = True) -> IdentityProvider:
    made = IdentityProvider(
        display_name="Okta" if issuer == OKTA else "Keycloak",
        issuer=issuer,
        client_id="iki",
        authorization_endpoint=f"{issuer}/authorize",
        is_enabled=enabled,
        enabled_at=timezone.now() if enabled else None,
    )
    made.client_secret = "secret"
    made.save()
    return made


class _UndoError(Exception):
    pass


def bundle_from(world: World, tmp_path: Path, source: str, make: Any, *, by: str = "admin") -> Path:
    """A bundle of what ``make`` makes at ``source``, exported by ``by`` there (``make`` may
    return its exporter instead of the world's), which is then undone."""
    out = tmp_path / f"{source}-{len(list(tmp_path.iterdir()))}.tar.gz"
    with (
        contextlib.suppress(_UndoError),
        transaction.atomic(),
        made_at(source),
    ):
        made, exporter = make()
        export.write(
            world.project,
            made,
            out,
            by=exporter or world.users[by],
            reason="Moving the kinase assays to the institute",
            selection="ABL1 assays",
        )
        raise _UndoError
    return out


def laptop_owner(world: World, email: str = PRIYA_TYPED) -> User:
    """The postdoc who set up Iki on her laptop with a passkey, and typed her address."""
    # Her account's ID on the laptop, the same in each bundle it exports.
    priya = User.objects.create_user(email, "Priya Sharma", id=PRIYA_ID)
    PersonalPasskey.objects.create(installation=Installation.get(), owner=priya, credential=b"k")
    ProjectMembership.objects.create(project=world.project, user=priya, role=ProjectRole.ADMIN)
    return priya


#: Human ABL1's SH3 domain (UniProt P00519, residues 61-121).
ABL1_SH3 = "NLFVALYDFVASGDNTLSITKGEKLRVLGYNHNGEWCEAQTKNGQGWVPSNYITPVNSLEK"
#: Human ubiquitin (UniProt P0CG48, one repeat): her pull-down's loading control.
UBIQUITIN = "MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG"


def made_by(world: World, user: User, name: str, sequence: str = ABL1_SH3) -> Entity:
    """A protein someone made, at the deployment a bundle is from."""
    made = services.create(
        user, "acme/protein.Protein", world.project, {"sequence": sequence, "name": name}
    ).entity
    return Entity.objects.get(pk=made.pk)


def her_assays(
    world: World,
    email: str = PRIYA_TYPED,
    name: str = "ABL1 SH3 domain",
    sequence: str = ABL1_SH3,
) -> Any:
    def make() -> tuple[list[Any], User]:
        priya = laptop_owner(world, email)
        return [made_by(world, priya, name, sequence)], priya

    return make


def provisioned(email: str, name: str, *, external_id: str = "", issuer: str = OKTA) -> User:
    """Someone the institute's provider provisioned over SCIM: it vouches for their address."""
    provider = IdentityProvider.objects.get(issuer=issuer)
    return User.objects.create_user(
        email,
        name,
        provisioned_at=timezone.now(),
        scim_user_name=email,
        scim_external_id=external_id,
        email_verified_by=provider,
    )


def person(api: Api, made: dict[str, Any], email: str) -> dict[str, Any]:
    found: dict[str, Any] = next(
        p for p in api.get(f"/imports/{made['id']}/people").json()["items"] if p["email"] == email
    )
    return found


def mapped(api: Api, made: dict[str, Any], csv: str, name: str = "people.csv") -> dict[str, Any]:
    answer = api.put(f"/imports/{made['id']}/people-mapping", {"csv": csv, "name": name})
    assert answer.status_code == 202, answer.content
    assert answer.json()["state"] == "planning"
    run_tasks()
    planned: dict[str, Any] = api.get(f"/imports/{made['id']}").json()
    return planned


# --- What the bundle says about each person ---------------------------------------------------


def test_a_bundle_says_how_its_source_knew_each_person(world: World, tmp_path: Path) -> None:
    def make() -> tuple[list[Any], User | None]:
        keycloak = identity_provider(KEYCLOAK)
        analyst = User.objects.create_user(
            "m.okafor@lab-a.example.org", "Mira Okafor", email_verified_by=keycloak
        )
        analyst.scim_external_id, analyst.scim_user_name = "kc-7f3a", "mokafor"
        analyst.save()
        SocialAccount.objects.create(user=analyst, provider=keycloak.provider_id, uid="kc-7f3a")
        ProjectMembership.objects.create(
            project=world.project, user=analyst, role=ProjectRole.ADMIN
        )
        return [made_by(world, analyst, "ABL1 kinase domain")], analyst

    path = bundle_from(world, tmp_path, "lab-a-server", make)
    bundle = reading.read(path, {"lab-a-server": (PUBLIC,)}, limit=1024**3)
    (line,) = [p for p in bundle.lines("people.ndjson") if p["name"] == "Mira Okafor"]
    assert line["email_verified_by"] == {"issuer": KEYCLOAK, "protocol": "oidc"}
    assert "email_typed" not in line
    assert line["identities"] == [
        {"issuer": KEYCLOAK, "protocol": "oidc", "ids": ["kc-7f3a"]},
        {"issuer": KEYCLOAK, "protocol": "scim", "ids": ["kc-7f3a"], "user_name": "mokafor"},
    ]

    laptop = bundle_from(world, tmp_path, LAPTOP, her_assays(world))
    (owner,) = reading.read(laptop, {LAPTOP: (PUBLIC,)}, limit=1024**3).lines("people.ndjson")
    assert owner["email"] == PRIYA_TYPED and owner["email_typed"] is True
    assert "email_verified_by" not in owner and "identities" not in owner


# --- The plan's ladder ---------------------------------------------------------------------


def test_a_laptop_owners_typed_address_is_a_suggestion_until_the_mapping_names_her(
    world: World, tmp_path: Path
) -> None:
    """She typed her institute address on her laptop: the account here with it is only a
    suggestion, as anyone could have typed it. The admin confirms it in the mapping."""
    identity_provider(OKTA)
    path = bundle_from(world, tmp_path, LAPTOP, her_assays(world, PRIYA_HERE))
    here = provisioned(PRIYA_HERE, "Priya Sharma", external_id="00u1priya")
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]
    assert made["plan"]["counts"]["placeholders"] == 1
    assert made["plan"]["counts"]["suggested"] == 1
    priya = person(api, made, PRIYA_HERE)
    assert priya["placeholder"] is True and priya["user"] is None
    assert priya["email_typed"] is True and priya["email_verified"] is False
    assert priya["matched_by"] is None and priya["suggested"]["id"] == str(here.pk)
    assert "typed on a personal install and never verified" in priya["why"]

    reviewed = made["planned_at"]
    remapped = mapped(api, made, f"source,target,note\n{PRIYA_HERE},{PRIYA_HERE},her Okta\n")
    assert remapped["planned_at"] != reviewed
    assert remapped["people_mapping"]["entries"] == [
        {"line": 2, "source": PRIYA_HERE, "target": PRIYA_HERE}
    ]
    priya = person(api, remapped, PRIYA_HERE)
    assert priya["matched_by"] == "mapping" and priya["user"]["id"] == str(here.pk)
    assert priya["placeholder"] is False and priya["suggested"] is None
    assert priya["why"] == f"The mapping confirms their address here, {PRIYA_HERE}."
    # The plan the admin reviewed before the mapping can't be applied.
    stale = api.post(
        f"/imports/{made['id']}/apply", {"reason": "Moving her assays", "planned_at": reviewed}
    )
    problem(stale, 409, "stale_plan")

    done = applied(api, remapped, "Moving Priya's ABL1 assays to the institute")
    assert done["state"] == "applied", done
    assert Entity.objects.filter(created_by=here, owner_project=world.project).exists()
    assert not User.objects.filter(imported_from=LAPTOP).exists()
    # Confirmed, never claimed: the import names no address a placeholder is reserved for.
    confirmed = person(api, made, PRIYA_HERE)
    assert confirmed["placeholder"] is False and confirmed["claimable_by"] == ""
    event = AuditEvent.objects.get(action="bundle.imported")
    assert event.data["people_mapping"]["entries"] == [{"source": PRIYA_HERE, "target": PRIYA_HERE}]
    assert event.data["people_mapping"]["mapped"] == [
        {
            "source_id": priya["id"],
            "email": PRIYA_HERE,
            "user": str(here.pk),
            "claimable_by": "",
        }
    ]
    assert AuditEvent.objects.filter(action="bundle.import_people_mapped").count() == 1


def test_the_same_providers_id_matches_someone_under_a_new_address(
    world: World, tmp_path: Path
) -> None:
    """The lab's Keycloak moves with it: Mira's ID there is her account here, though her
    address changed when the lab joined the institute."""
    keycloak = identity_provider(KEYCLOAK)

    def make() -> tuple[list[Any], User]:
        mira = User.objects.create_user("m.okafor@lab-a.example.org", "Mira Okafor")
        SocialAccount.objects.create(user=mira, provider=keycloak.provider_id, uid="kc-7f3a")
        ProjectMembership.objects.create(project=world.project, user=mira, role=ProjectRole.ADMIN)
        return [made_by(world, mira, "ABL1 kinase domain")], mira

    path = bundle_from(world, tmp_path, SOURCE, make)
    here = User.objects.create_user("mira.okafor@institute.example.org", "Mira Okafor")
    SocialAccount.objects.create(user=here, provider=keycloak.provider_id, uid="kc-7f3a")
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    mira = person(api, made, "m.okafor@lab-a.example.org")
    assert mira["matched_by"] == "external_id" and mira["user"]["id"] == str(here.pk)
    assert "gave them the same ID there as Mira Okafor" in mira["why"]


def test_an_address_matches_only_when_both_providers_verified_it(
    world: World, tmp_path: Path
) -> None:
    keycloak = identity_provider(KEYCLOAK, enabled=False)
    okta = identity_provider(OKTA)

    def make() -> tuple[list[Any], User]:
        jonas = User.objects.create_user(
            "jonas.berg@institute.example.org", "Jonas Berg", email_verified_by=keycloak
        )
        ProjectMembership.objects.create(project=world.project, user=jonas, role=ProjectRole.ADMIN)
        return [made_by(world, jonas, "ABL1 kinase domain")], jonas

    path = bundle_from(world, tmp_path, SOURCE, make)
    here = User.objects.create_user("jonas.berg@institute.example.org", "Jonas Berg")
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    jonas = person(api, made, here.email)
    # Verified there, but nobody here vouches for his account's address yet.
    assert jonas["matched_by"] is None and jonas["suggested"]["id"] == str(here.pk)
    assert "this deployment's identity provider hasn't verified it" in jonas["why"]

    User.objects.filter(pk=here.pk).update(email_verified_by=okta)
    made = mapped(api, made, f"source,target\n{here.email},{here.email}\n")
    api.delete(f"/imports/{made['id']}/people-mapping")
    run_tasks()
    made = api.get(f"/imports/{made['id']}").json()
    assert made["people_mapping"] is None
    jonas = person(api, made, here.email)
    assert jonas["matched_by"] == "email" and jonas["user"]["id"] == str(here.pk)

    # A deactivated account doesn't answer to an address: it may be a colleague's now.
    User.objects.filter(pk=here.pk).update(is_active=False)
    made = mapped(api, made, "source,target\nnobody@lab-a.example.org,x@example.org\n")
    jonas = person(api, made, here.email)
    assert jonas["matched_by"] is None and jonas["user"] is None


def test_two_accounts_answering_to_one_id_match_nobody(world: World, tmp_path: Path) -> None:
    keycloak = identity_provider(KEYCLOAK)

    def make() -> tuple[list[Any], User]:
        mira = User.objects.create_user("m.okafor@lab-a.example.org", "Mira Okafor")
        SocialAccount.objects.create(user=mira, provider=keycloak.provider_id, uid="kc-7f3a")
        ProjectMembership.objects.create(project=world.project, user=mira, role=ProjectRole.ADMIN)
        return [made_by(world, mira, "ABL1 kinase domain")], mira

    path = bundle_from(world, tmp_path, SOURCE, make)
    for email in ("mira.okafor@institute.example.org", "okafor@institute.example.org"):
        User.objects.create_user(email, "Mira Okafor", scim_external_id="kc-7f3a")
    api = Api(world.browser("admin"))
    mira = person(api, upload(api, world.project, path), "m.okafor@lab-a.example.org")
    assert mira["user"] is None and mira["matched_by"] is None
    assert mira["why"] == (
        "More than one person here answers to their ID at their identity provider, so nobody is "
        "matched, and a placeholder stands for them. The mapping can confirm a matching "
        "address, or say which address can claim the placeholder."
    )


# --- The mapping ------------------------------------------------------------------------------


def test_a_mapping_that_isnt_csv_or_names_nobody_is_refused_saying_where(
    world: World, tmp_path: Path
) -> None:
    identity_provider(OKTA)
    path = bundle_from(world, tmp_path, LAPTOP, her_assays(world))
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    url = f"/imports/{made['id']}/people-mapping"
    for csv, said in (
        ("email,account\na@example.org,b@example.org\n", "Its first line names its columns"),
        ("source,target\n", "It maps nobody"),
        ("source,target\npriya,p.sharma@institute.example.org\n", "Line 2's source isn't"),
        (f"source,target\n{PRIYA_TYPED},\n", "Line 2 needs a source and a target"),
    ):
        answer = api.put(url, {"csv": csv})
        assert answer.status_code == 422, answer.content
        assert said in answer.json()["errors"][0]["detail"]
    assert BundleImport.objects.get(pk=made["id"]).people_mapping == {}

    # What the bundle and this deployment say of each line is in the plan, which can't be
    # applied until the mapping is right.
    provisioned(PRIYA_HERE, "Priya Sharma")
    ops = User.objects.create_user("ops@example.org", "Former postdoc", is_active=False)
    made = mapped(
        api,
        made,
        f"source,target\nrosalind@lab-a.example.org,{PRIYA_HERE}\n{PRIYA_TYPED},{ops.email}\n",
    )
    problems = made["plan"]["problems"]
    assert not made["plan"]["applicable"]
    assert (
        "The mapping's line 2 names rosalind@lab-a.example.org, whom the bundle doesn't name."
        in problems
    )
    assert f"The mapping's line 3 maps {PRIYA_TYPED} to {ops.email}, who is deactivated here." in (
        problems
    )


def test_a_mapping_to_someone_not_here_yet_makes_a_placeholder_their_address_claims(
    world: World, tmp_path: Path
) -> None:
    """Without SCIM, people get accounts when they first sign in: the mapping names the
    address whose verified owner takes over her placeholder."""
    okta = identity_provider(OKTA)
    path = bundle_from(world, tmp_path, LAPTOP, her_assays(world))
    api = Api(world.browser("admin"))
    made = mapped(
        api, upload(api, world.project, path), f"source,target\n{PRIYA_TYPED},{PRIYA_HERE}\n"
    )
    priya = person(api, made, PRIYA_TYPED)
    assert priya["matched_by"] == "mapping" and priya["placeholder"] is True
    assert priya["claimable_by"] == PRIYA_HERE
    done = applied(api, made)
    assert done["state"] == "applied", done
    placeholder = User.objects.get(imported_from=LAPTOP)
    assert placeholder.email == PRIYA_HERE and not placeholder.is_active
    assert placeholder.imported_identity["email"] == PRIYA_TYPED
    assert placeholder.imported_identity["claimable_by"] == PRIYA_HERE

    # Her first sign-in through the institute's Okta, with that address verified.
    claim = linking.placeholder_for(okta, ["00u1priya"], PRIYA_HERE, True)
    assert claim is not None and claim.account == placeholder and claim.matched_by == "email"
    # Never by an address the provider didn't verify.
    assert linking.placeholder_for(okta, ["00u1priya"], PRIYA_HERE, False) is None


@pytest.mark.parametrize("known", ["", KEYCLOAK])
def test_only_a_freed_address_claims_a_placeholder_with_no_id_at_the_provider_here(
    world: World, tmp_path: Path, known: str
) -> None:
    """She has no ID where she's from, or only one at a provider this deployment doesn't use,
    and someone here has the address the mapping names: the plan names no other way to claim
    her placeholder, and there is none."""
    okta = identity_provider(OKTA)
    if known:
        keycloak = identity_provider(KEYCLOAK, enabled=False)

        def make() -> tuple[list[Any], User]:
            priya = User.objects.create_user(PRIYA_TYPED, "Priya Sharma", id=PRIYA_ID)
            SocialAccount.objects.create(user=priya, provider=keycloak.provider_id, uid="kc-1")
            ProjectMembership.objects.create(
                project=world.project, user=priya, role=ProjectRole.ADMIN
            )
            return [made_by(world, priya, "ABL1 SH3 domain")], priya

        path = bundle_from(world, tmp_path, LAPTOP, make)
    else:
        path = bundle_from(world, tmp_path, LAPTOP, her_assays(world))
    provisioned(PRIYA_HERE, "Priya Sharma")
    api = Api(world.browser("admin"))
    csv = f"source,target\n{PRIYA_TYPED},{PRIYA_HERE}\n"
    made = mapped(api, upload(api, world.project, path), csv)
    cant = "can't claim it while it belongs to that account."
    planned = person(api, made, PRIYA_TYPED)
    assert planned["claimable_by"] == PRIYA_HERE
    assert planned["why"].endswith(f"their records and signatures. {PRIYA_HERE} {cant}")
    assert applied(api, made)["state"] == "applied"
    identities = User.objects.get(imported_from=LAPTOP).imported_identity.get("identities", [])
    ids = [one for identity in identities for one in identity["ids"]]
    assert ids == (["kc-1"] if known else [])
    assert linking.placeholder_for(okta, ids, "someone.new@example.org", True) is None

    again = mapped(api, upload(api, world.project, path), csv)
    assert person(api, again, PRIYA_TYPED)["why"].endswith(
        f"{PRIYA_HERE} already has an account here, so that address {cant}"
    )


def test_without_a_mapping_a_typed_address_holds_and_claims_nothing(
    world: World, tmp_path: Path
) -> None:
    okta = identity_provider(OKTA)
    path = bundle_from(world, tmp_path, LAPTOP, her_assays(world))
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert person(api, made, PRIYA_TYPED)["why"] == (
        f"Nobody here is them, and {PRIYA_TYPED} was typed on a personal install and never "
        "verified, so it claims nothing: a placeholder stands for them. Name them in the "
        "mapping to say which address can claim it."
    )
    done = applied(api, made)
    assert done["state"] == "applied", done
    placeholder = User.objects.get(imported_from=LAPTOP)
    assert placeholder.email.endswith("@" + PLACEHOLDER_DOMAIN)
    assert placeholder.name == "Priya Sharma"
    assert linking.placeholder_for(okta, [], PRIYA_TYPED, True) is None
    # Anyone may still be given the address she typed.
    assert provisioned(PRIYA_TYPED, "Someone else").pk != placeholder.pk


def test_a_later_mapping_names_who_takes_over_an_earlier_imports_placeholder(
    world: World, tmp_path: Path
) -> None:
    """Her first bundle came without a mapping. Her second names the address her institute
    gives her: her placeholder becomes that address's, so her records from both stay one
    person's. Iki never merges accounts, so it can't be someone's who is here already."""
    identity_provider(OKTA)
    api = Api(world.browser("admin"))
    first = bundle_from(world, tmp_path, LAPTOP, her_assays(world))
    assert applied(api, upload(api, world.project, first))["state"] == "applied"
    placeholder = User.objects.get(imported_from=LAPTOP)
    assert placeholder.email.endswith("@" + PLACEHOLDER_DOMAIN)

    second = bundle_from(
        world,
        tmp_path,
        LAPTOP,
        her_assays(world, name="Ubiquitin loading control", sequence=UBIQUITIN),
    )
    made = upload(api, world.project, second)
    priya = person(api, made, PRIYA_TYPED)
    assert priya["matched_by"] == "imported" and priya["user"]["id"] == str(placeholder.pk)
    made = mapped(api, made, f"source,target\n{PRIYA_TYPED},{PRIYA_HERE}\n")
    priya = person(api, made, PRIYA_TYPED)
    assert priya["matched_by"] == "imported" and priya["claimable_by"] == PRIYA_HERE
    assert made["plan"]["applicable"], made["plan"]["problems"]

    # Mapped to someone here already, it would split her records between two accounts.
    here = provisioned(PRIYA_HERE, "Priya Sharma")
    refused = mapped(api, made, f"source,target\n{PRIYA_TYPED},{PRIYA_HERE}\n")
    assert not refused["plan"]["applicable"]
    assert any("Iki doesn't merge accounts" in p for p in refused["plan"]["problems"])
    here.delete()

    made = mapped(api, made, f"source,target\n{PRIYA_TYPED},{PRIYA_HERE}\n")
    assert applied(api, made)["state"] == "applied"
    placeholder.refresh_from_db()
    assert placeholder.email == PRIYA_HERE and placeholder.is_placeholder
    assert placeholder.imported_identity["claimable_by"] == PRIYA_HERE
    event = AuditEvent.objects.get(action="user.placeholder_claimable")
    assert event.data["to"] == PRIYA_HERE and event.data["from"] == ""
    assert Entity.objects.filter(created_by=placeholder).count() >= 2


def test_setting_a_mapping_needs_a_plan_waiting_to_be_applied(world: World, tmp_path: Path) -> None:
    identity_provider(OKTA)
    path = bundle_from(world, tmp_path, LAPTOP, her_assays(world))
    api = Api(world.browser("admin"))
    made = applied(api, upload(api, world.project, path))
    answer = api.put(
        f"/imports/{made['id']}/people-mapping",
        {"csv": f"source,target\n{PRIYA_TYPED},{PRIYA_HERE}\n"},
    )
    problem(answer, 409, "refused")
    with pytest.raises(Refused, match="needs an Org Admin"):
        people.set_mapping(
            world.users["editor"], BundleImport.objects.get(pk=made["id"]), "source,target\n"
        )


# --- Claiming, and what was recorded ----------------------------------------------------------


def scim_provision(token: str, email: str, name: str, **extra: Any) -> str:
    body = {
        "userName": email,
        "emails": [{"value": email, "primary": True}],
        "displayName": name,
        **extra,
    }
    response = Client().post(
        "/scim/v2/Users",
        json.dumps(body),
        content_type="application/scim+json",
        secure=True,
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert response.status_code == 201, response.content
    return str(json.loads(response.content)["id"])


def signed_at_lab_a(world: World) -> Any:
    """A lot the lab's analyst signed In review on the lab's small server, signing in through
    its Keycloak: she has no account at the institute yet."""
    from test_signature_bundles import signed_lot

    def make() -> tuple[list[Any], None]:
        return signed_lot(world), None

    return make


@pytest.mark.parametrize("how", ["external_id", "mapping", "occupied", "occupied_id"])
def test_a_signature_imported_under_a_placeholder_verifies_once_another_address_claims_it(
    world: World, tmp_path: Path, how: str
) -> None:
    """The editor signed at Lab A as editor@…; the institute provisions her with another
    address. Her placeholder becomes her account, by the ID Keycloak gave her or as the
    mapping said, and her signature still verifies as signed: nothing imported changes."""
    from test_signatures import provider

    keycloak = provider(KEYCLOAK)
    editor = world.users["editor"]
    path = bundle_from(world, tmp_path, SOURCE, signed_at_lab_a(world))
    # The institute's deployment knows nobody from the lab's server: its own accounts have no
    # ID at the lab's Keycloak, and nobody here vouches for their addresses.
    SocialAccount.objects.filter(provider=keycloak.provider_id).delete()
    address = "e.lindqvist@institute.example.org"
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    occupied = how.startswith("occupied")
    # Keycloak gave her an ID there, and it's the provider here: whoever has it claims her
    # placeholder too, though someone else here has the address the mapping names.
    cant = (
        "can't claim it while it belongs to that account. Someone new here who signs in or is "
        "provisioned with the same identity provider ID can."
    )
    if occupied:
        other = User.objects.create_user(address, "Another scientist", email_verified_by=keycloak)
    if how != "external_id":
        made = mapped(api, made, f"source,target\n{editor.email},{address}\n")
        planned = person(api, made, editor.email)
        assert planned["matched_by"] == "mapping" and planned["placeholder"] is True
        assert planned["claimable_by"] == address
    if occupied:
        assert planned["why"] == (
            f"{address} already has an account here, but the bundle gives their address as "
            f"{editor.email}. Iki doesn't merge the two: a placeholder keeps their records and "
            f"signatures. {address} {cant}"
        )
    done = applied(api, made)
    assert done["state"] == "applied", done
    placeholder = User.objects.get(imported_from=SOURCE, name=editor.name)
    signatures = Signature.objects.filter(signer=placeholder)
    assert signatures.exists()
    documents = {s.pk: (s.document, s.signer_ref, s.signed_at) for s in signatures}
    for signature in signatures:
        assert all(check.ok for check in signature_services.verify(signature)), signature

    if occupied:
        assert not Signature.objects.filter(signer=other).exists()
        assert placeholder.is_placeholder and placeholder.email != address
        assert placeholder.imported_identity["claimable_by"] == address
        # Imported again, the plan says why the address can't claim it yet.
        again = mapped(
            api, upload(api, world.project, path), f"source,target\n{editor.email},{address}\n"
        )
        planned = person(api, again, editor.email)
        assert planned["matched_by"] == "imported" and planned["claimable_by"] == address
        assert planned["why"].endswith(
            f"their placeholder here. {address} already has an account here, so that address {cant}"
        )
    if how == "occupied":
        other.delete()
    elif how == "occupied_id":
        address = "elin.lindqvist@institute.example.org"
    token = live_token(world.users["org_admin"])
    by_id = how in {"external_id", "occupied_id"}
    extra = {"externalId": f"uid-{editor.email.partition('@')[0]}"} if by_id else {}
    before = person(api, made, editor.email)
    assert before["placeholder"] is True
    claimed = scim_provision(token, address, "Elin Lindqvist", **extra)
    assert claimed == str(placeholder.pk)
    placeholder.refresh_from_db()
    assert placeholder.is_active and not placeholder.is_placeholder
    assert placeholder.email == address
    event = AuditEvent.objects.get(action="user.placeholder_claimed")
    assert event.data == {"from": SOURCE, "matched_by": "external_id" if extra else "email"}
    for signature in Signature.objects.filter(signer=placeholder):
        assert (signature.document, signature.signer_ref, signature.signed_at) == documents[
            signature.pk
        ]
        document = json.loads(signature.document)
        assert document["signer"]["email"] == editor.email
        assert all(check.ok for check in signature_services.verify(signature)), signature
    # The applied import still says whom the mapping named, and that it isn't a placeholder now.
    assert person(api, made, editor.email) == {
        **before,
        "placeholder": False,
        "user": {**before["user"], "name": "Elin Lindqvist"},
    }
    assert bool(before["claimable_by"]) == (how != "external_id")
    # Who the bundle said made them is kept as it said.
    recorded = ImportPerson.objects.get(bundle_import_id=made["id"], user=placeholder)
    assert (recorded.email, recorded.name) == (editor.email, editor.name)
