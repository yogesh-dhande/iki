"""A deployment's label (ADR 0380) names its whole host in what it signs, and nothing that keeps
or shows it cuts it: the longest name and host Iki accepts fit, and a longer label is refused."""

import io
import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from api_client import Api
from org_world import LONGEST_HOST, World
from pypdf import PdfReader
from test_bundle_history import discussed, plasmid
from test_bundle_imports import (  # noqa: F401 - fixture
    applied,
    bundle_of,
    protein,
    upload,
    world,
)
from test_inspection_exports import download, start
from test_moves import institute, moved_from_elsewhere

from iki_server.accounts.models import User
from iki_server.bundles import applying, moves
from iki_server.bundles.models import ImportPerson
from iki_server.core import identity
from iki_server.core.models import UsageJournal
from iki_server.entities.models import Entity
from iki_server.org.models import Team
from iki_server.org.services import Refused
from iki_server.setup.models import Installation, PersonalPasskey, SetupProfile
from iki_spec import schemas

pytestmark = pytest.mark.django_db

#: As long as the format takes, and one more.
LIMIT = schemas.load("bundle")["$defs"]["deploymentLabel"]["maxLength"]


def longest(model: Any, field: str) -> int:
    length: int = model._meta.get_field(field).max_length
    return length


def fits(label: str) -> bool:
    return not schemas.check("bundle", label, part="deploymentLabel")


def test_the_longest_name_and_host_fit_whole(settings: Any) -> None:
    assert len(LONGEST_HOST) == 253 + len(":65535")
    settings.IKI_PUBLIC_URL = f"https://{LONGEST_HOST}"
    name = "R" * longest(Installation, "organization_name")
    Installation.objects.update_or_create(pk=1, defaults={"organization_name": name})
    assert identity.label() == f"{name} ({LONGEST_HOST})"
    assert fits(identity.label())

    # A personal install is named by its owner, whose name can be longer.
    owner = User.objects.create_user("alex@home.example.net", "A" * longest(User, "name"))
    Installation.objects.update(organization_name="", setup_profile=SetupProfile.PERSONAL)
    PersonalPasskey.objects.create(
        installation=Installation.objects.get(pk=1), owner=owner, credential=b"k"
    )
    assert identity.label() == f"{owner.name}'s personal Iki ({LONGEST_HOST})"
    assert fits(identity.label())


def test_bundles_and_moves_have_one_limit() -> None:
    shared = "https://ikisci.org/schemas/bundle/v1#/$defs/deploymentLabel"
    move = schemas.load("move")["properties"]["source"]["properties"]["label"]
    bundle = schemas.load("bundle")
    assert move["$ref"] == shared
    for part in (bundle["properties"]["source"], bundle["$defs"]["auditEvent"]):
        name = "label" if "label" in part["properties"] else "deployment"
        assert part["properties"][name]["$ref"] == "#/$defs/deploymentLabel"
    assert fits("x" * LIMIT) and not fits("x" * (LIMIT + 1))


@pytest.fixture
def long_label() -> str:
    label = f"{'Raman Lab '.ljust(LIMIT - len(LONGEST_HOST) - 3, 'R')} ({LONGEST_HOST})"
    assert len(label) == LIMIT
    return label


def bundle_from(world: World, tmp_path: Path, label: str, make: Callable[[], Entity]) -> Path:  # noqa: F811
    """A bundle of what ``make`` makes at another deployment, which ``label`` names."""

    def there() -> list[Any]:
        found = uuid.uuid5(uuid.NAMESPACE_URL, label)
        UsageJournal.objects.update_or_create(pk=1, defaults={"deployment_id": found})
        return [make()]

    with mock.patch.object(identity, "label", return_value=label):
        return bundle_of(world, tmp_path, there)


def discussed_prep(world: World) -> Entity:  # noqa: F811
    prep = plasmid(world)
    discussed(world, prep)
    return prep


def imported(world: World, path: Path) -> tuple[Api, Entity]:  # noqa: F811
    api = Api(world.browser("admin"))
    done = applied(api, upload(api, world.project, path))
    assert done["state"] == "applied", done
    return api, Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)


def happened_at(api: Api, record: Entity) -> set[str]:
    events = api.every(f"/entities/{record.pk}/imported-history")
    return {e["deployment"] for e in events if e["action"].startswith("comment.")}


def test_an_import_keeps_and_shows_the_whole_label(
    world: World,  # noqa: F811
    tmp_path: Path,
    long_label: str,
) -> None:
    path = bundle_from(world, tmp_path, long_label, lambda: discussed_prep(world))
    api, prep = imported(world, path)
    maria = User.objects.get(imported_identity__email="maria.chen@lab-a.example")
    assert maria.imported_from == long_label
    assert happened_at(api, prep) == {long_label}

    # The readable copy has every character of it, however its lines break.
    exporter, url = start(world, [{"record": str(prep.pk)}], "copy")
    copy, _ = download(exporter, url)
    text = "".join(page.extract_text() for page in PdfReader(io.BytesIO(copy)).pages)
    assert "".join(f"At {long_label} (imported)".split()) in "".join(text.split())


def test_events_moved_on_again_keep_the_whole_label(
    world: World,  # noqa: F811
    tmp_path: Path,
    long_label: str,
) -> None:
    first = bundle_from(world, tmp_path, long_label, lambda: discussed_prep(world))
    second = bundle_from(world, tmp_path, "Lab B", lambda: imported(world, first)[1])
    api, prep = imported(world, second)
    assert happened_at(api, prep) == {long_label}


def test_a_longer_label_is_refused_and_not_cut(
    world: World,  # noqa: F811
    tmp_path: Path,
    long_label: str,
) -> None:
    why = f"`source.label`: must be at most {LIMIT} characters long."
    path = bundle_from(world, tmp_path, long_label + "x", lambda: protein(world, "MKFFFFFF"))
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert (made["state"], made["error"]) == ("refused", f"Its bundle.json isn't valid: {why}")

    moved = moved_from_elsewhere(world, tmp_path, lambda: protein(world, "MKFFFFFF"))
    document = moved.document
    document["source"]["label"] = long_label + "x"
    with pytest.raises(Refused, match=re.escape(f"The move manifest isn't valid: {why}")):
        moves.receive(
            world.users["admin"],
            manifest=json.dumps(document).encode(),
            signature=moved.signature,
            team=Team.objects.get(pk=institute(world)),
        )


def test_an_imported_service_accounts_name_is_unique_and_never_a_cut_label(
    world: World,  # noqa: F811
    tmp_path: Path,
    long_label: str,
) -> None:
    def placeholder(name: str, source: str) -> str:
        person = ImportPerson(kind="service", name=name, email="reader@elsewhere.example")
        made = applying._placeholder(person, source, str(uuid.uuid4()))
        assert made.imported_from == source
        return made.name

    assert placeholder("Plate reader", "Lab A") == "Plate reader (Lab A)"
    assert placeholder("Plate reader", "Lab A") == "Plate reader (Lab A) 2"
    assert placeholder("Plate reader", long_label) == "Plate reader"
    assert placeholder("Plate reader", long_label) == "Plate reader 2"
    full = "P" * longest(User, "name")
    assert [placeholder(full, "Lab A") for _ in range(2)] == [full, full[:-2] + " 2"]
