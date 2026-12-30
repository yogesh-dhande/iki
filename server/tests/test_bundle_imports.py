"""Importing bundles: uploaded by an Org Admin who is the project's Admin, checked, and
planned before anything changes (ADR 0096)."""

import contextlib
import hashlib
import io
import random
import tarfile
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast
from unittest import mock

import pytest
import requests
from api_client import Api, problem
from cleanup_fixtures import place_during_cleanup, refused_cleanup
from django.db import OperationalError, connection, transaction
from django.db.utils import ProgrammingError
from django.test import override_settings
from org_world import World, build_world
from scan_fixtures import clean_blob

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export, imports
from iki_server.bundles.models import BundleImport, ImportEntity
from iki_server.core import identity
from iki_server.core.models import UsageJournal
from iki_server.entities import registry, services
from iki_server.entities.consistency import check_current
from iki_server.entities.models import Entity
from iki_server.files import storage
from iki_server.files.cleanup import Cleanup
from iki_server.files.models import File
from iki_server.org import holds
from iki_server.org.models import (
    OrgRole,
    OrgRoleAssignment,
    Project,
    ProjectMembership,
    ProjectRole,
)
from iki_server.runs import catalog
from iki_server.tasks.runner import Runner
from iki_spec.model import action_to_dict

pytestmark = pytest.mark.django_db

PUBLIC = "ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4"
#: Another deployment, whose bundles this one trusts: signatures made there are signed by
#: its keys, never this deployment's (ADR 0126).
SOURCE = "Lab A"


@pytest.fixture
def world(s3: Any, settings: Any) -> World:
    settings.IKI_BUNDLE_TRUSTED_KEYS = {"test": (PUBLIC,), SOURCE: (PUBLIC,)}
    made = build_world()
    OrgRoleAssignment.objects.create(user=made.users["admin"], role=OrgRole.ORG_ADMIN)
    return made


class _UndoError(Exception):
    pass


def same_people(world: World) -> None:
    """The world's people sign in at Lab A and here through the same identity provider,
    which verified their addresses: an import matches them by it (ADR 0382)."""
    from test_signatures import provider

    User.objects.filter(pk__in=[u.pk for u in world.users.values()]).update(
        email_verified_by=provider()
    )


def bundle_of(
    world: World, tmp_path: Path, make: Callable[[], list[Any]], *, source: str | None = None
) -> Path:
    """A bundle of what ``make`` makes, which is then undone, as if made elsewhere: at the
    deployment named ``source``, made and signed there, if it's given."""
    out = tmp_path / f"bundle-{len(list(tmp_path.iterdir()))}.tar.gz"
    there = made_at(source) if source else contextlib.nullcontext()
    with contextlib.suppress(_UndoError), transaction.atomic(), there:
        export.write(world.project, make(), out, by=world.users["admin"], reason="r", selection="s")
        raise _UndoError
    return out


@contextlib.contextmanager
def made_at(source: str, deployment: uuid.UUID | None = None) -> Iterator[None]:
    """As another deployment (ADR 0380): its own name, label and ID, the same each time for
    the same name unless ``deployment`` is given, as two installs of one name have. Use it
    inside the transaction that undoes what's made there, which undoes its ID too."""
    found = deployment or uuid.uuid5(uuid.NAMESPACE_URL, f"https://{source}.example.org/")
    UsageJournal.objects.update_or_create(pk=1, defaults={"deployment_id": found})
    with (
        override_settings(IKI_ENVIRONMENT=source),
        mock.patch.object(identity, "label", return_value=source),
    ):
        yield


def protein(world: World, sequence: str, **values: Any) -> Any:
    return services.create(
        world.users["admin"],
        "acme/protein.Protein",
        world.project,
        {"sequence": sequence, **values},
    ).entity


def run_tasks() -> None:
    while Runner(queues=["default"]).run_ready():
        pass


def upload(api: Api, project: Project, path: Path) -> dict[str, Any]:
    """Uploads a bundle as the web app does, and waits for its plan."""
    data = path.read_bytes()
    route = f"/projects/{project.pk}/imports"
    payload = {"name": path.name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    started = api.post(route, payload, headers=headers)
    assert started.status_code == 201, started.content
    body = started.json()
    assert body["state"] == "uploading"
    for part in body["parts"]:
        start = (part["number"] - 1) * body["parts"][0]["size"]
        chunk = data[start : start + part["size"]]
        assert requests.put(part["url"], data=chunk, timeout=30).status_code == 200
    assert api.post(f"/imports/{body['id']}/complete").status_code == 202
    run_tasks()
    planned: dict[str, Any] = api.get(f"/imports/{body['id']}").json()
    replay = api.post(route, payload, headers=headers)
    assert replay.status_code == 201 and replay["Idempotent-Replayed"] == "true"
    assert replay.json()["id"] == body["id"] and replay.json()["parts"] == []
    return planned


def entities_of(api: Api, made: dict[str, Any], **query: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = api.get(f"/imports/{made['id']}/entities", **query).json()[
        "items"
    ]
    return items


def test_a_bundle_of_new_entities_is_planned_and_nothing_changes(
    world: World, tmp_path: Path
) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKTAYIAK", name="ABL1")])
    api = Api(world.browser("admin"))
    before = Entity.objects.count()
    made = upload(api, world.project, path)
    assert made["state"] == "planned", made
    assert made["trusted_as"] == "test"
    assert made["source"]["deployment"] == "test"
    assert made["source"]["exported_by"]["name"] == world.users["admin"].name
    plan = made["plan"]
    assert plan["applicable"] is True and plan["problems"] == []
    assert plan["counts"]["new"] == 1 and plan["counts"]["conflict"] == 0
    assert {t["type"] for t in plan["types"]} >= {"acme/protein.Protein", "iki/core.Sequence"}
    (row,) = entities_of(api, made)
    assert row["action"] == "new" and row["hrid_here"] == row["hrid"]
    assert row["title"] == "ABL1"
    people = api.get(f"/imports/{made['id']}/people").json()["items"]
    assert [p["user"]["id"] for p in people] == [str(world.users["admin"].pk)]
    assert Entity.objects.count() == before
    planned = AuditEvent.objects.get(action="bundle.import_planned")
    assert planned.actor_id == world.users["admin"].pk
    assert planned.data["sha256"] == made["sha256"]


def test_a_taken_hrid_is_renumbered_and_shared_values_are_conflicts(
    world: World, tmp_path: Path
) -> None:
    path = bundle_of(
        world,
        tmp_path,
        lambda: [protein(world, "MKVLAAGG"), protein(world, "MKVLCCDD", lims_id="LIMS-7")],
    )
    first, second = sorted(registry_lines(path), key=lambda e: e["hrid"])
    here = protein(world, "MKVLEEFF", lims_id="LIMS-7")
    # Its registry entry's HRID (ADR 0115), which its record has too.
    Entity.objects.filter(pk__in=[here.pk, here.entry_id]).update(hrid=first["hrid"])
    here.refresh_from_db()
    same = protein(world, "MKVLAAGG")  # the first one's identity, as another entity
    made = upload(Api(world.browser("admin")), world.project, path)
    rows = {r["hrid"]: r for r in entities_of(Api(world.browser("admin")), made)}
    assert rows[first["hrid"]]["action"] == "conflict"
    assert rows[first["hrid"]]["why"] == (
        f"Kinase Atlas has {same.hrid} already, a record of the same registry entry: a "
        "project has one record of each."
    )
    assert rows[second["hrid"]]["action"] == "conflict"
    assert rows[second["hrid"]]["why"] == (
        f"Its Lims id LIMS-7 is {here.hrid}'s here already: no two entities in a project share it."
    )
    assert made["plan"]["applicable"] is False
    assert "2 entities are in conflict" in made["plan"]["problems"][0]


def test_plan_accepts_a_unique_value_released_in_another_batch(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = world.users["admin"]
    first = protein(world, "MKVLAAGG", lims_id="LIMS-1")
    second = protein(world, "MKVLCCDD", lims_id="LIMS-2")

    def swapped() -> list[Entity]:
        services.update(admin, first, {"lims_id": None}, expected_revision=1)
        services.update(admin, second, {"lims_id": "LIMS-1"}, expected_revision=1)
        services.update(
            admin, Entity.objects.get(pk=first.pk), {"lims_id": "LIMS-2"}, expected_revision=2
        )
        return [first, second]

    path = bundle_of(world, tmp_path, swapped)
    monkeypatch.setattr(imports, "BATCH", 1)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["counts"]["update"] == 2
    assert made["plan"]["counts"]["conflict"] == 0


def test_only_the_taken_registry_value_conflicts_and_its_holder_stays_private(
    world: World, tmp_path: Path
) -> None:
    path = bundle_of(
        world,
        tmp_path,
        lambda: [
            protein(world, "MKVLAAGG", chembl_target="CHEMBL42"),
            protein(world, "MKVLCCDD", chembl_target="CHEMBL43"),
        ],
    )
    holder = protein(world, "MKVLEEFF", chembl_target="CHEMBL42")
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["counts"]["new"] == 1
    (row,) = entities_of(api, made, action="conflict")
    assert "CHEMBL42 is another registry entry's here already" in row["why"]
    assert holder.hrid not in row["why"]


def registry_lines(path: Path) -> list[dict[str, Any]]:
    from iki_spec.bundles import reading

    return list(reading.read(path, {}, limit=1024**3).records("entities.ndjson"))


def test_a_taken_hrid_alone_is_renumbered(world: World, tmp_path: Path) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKQQRRSS")])
    (line,) = registry_lines(path)
    here = protein(world, "MKQQRRTT")
    # Its registry entry's HRID (ADR 0115), which its record has too.
    Entity.objects.filter(pk__in=[here.pk, here.entry_id]).update(hrid=line["hrid"])
    made = upload(Api(world.browser("admin")), world.project, path)
    (row,) = entities_of(Api(world.browser("admin")), made)
    assert row["action"] == "new" and row["hrid_here"] == ""
    assert row["why"] == (
        f"{line['hrid']} is another entity's HRID here: it's registered with a new one, with "
        "its history (1 revision)."
    )
    assert made["plan"]["counts"]["renumbered"] == 1 and made["plan"]["applicable"] is True


def test_entities_here_are_skipped_updated_or_in_conflict(world: World, tmp_path: Path) -> None:
    admin = world.users["admin"]
    kept = protein(world, "MKAAAAAA", name="kept")
    newer = protein(world, "MKBBBBBB", name="newer")
    split = protein(world, "MKCCCCCC", name="split")

    def changed() -> list[Any]:
        for entity in (newer, split):
            services.update(admin, entity, {"name": "changed there"}, expected_revision=1)
        return [kept, newer, split]

    path = bundle_of(world, tmp_path, changed)
    services.update(admin, split, {"name": "changed here"}, expected_revision=1)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    rows = {r["id"]: r for r in entities_of(api, made)}
    assert (rows[str(kept.pk)]["action"], rows[str(kept.pk)]["why"]) == (
        "skip",
        "Here already, as it is.",
    )
    assert (rows[str(newer.pk)]["action"], rows[str(newer.pk)]["adds"]) == ("update", 1)
    assert rows[str(split.pk)]["action"] == "conflict"
    assert "changed both here and where the bundle is from" in rows[str(split.pk)]["why"]
    assert [r["id"] for r in entities_of(api, made, action="update")] == [str(newer.pk)]


def test_an_entity_of_another_project_is_a_conflict(world: World, tmp_path: Path) -> None:
    mine = protein(world, "MKDDDDDD")
    path = bundle_of(world, tmp_path, lambda: [mine])
    other = Project.objects.create(team=world.team, name="Screens 2")
    ProjectMembership.objects.create(
        project=other, user=world.users["admin"], role=ProjectRole.ADMIN
    )
    made = upload(Api(world.browser("admin")), other, path)
    (row,) = entities_of(Api(world.browser("admin")), made)
    assert row["action"] == "conflict"
    assert row["why"].startswith(f"It's here already as {mine.hrid}, in another project")


def test_types_must_be_here_at_the_bundles_version(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKEEEEEE")])
    real = registry.types()
    monkeypatch.setattr(
        registry, "types", lambda: {k: v for k, v in real.items() if k != "acme/protein.Protein"}
    )
    made = upload(Api(world.browser("admin")), world.project, path)
    assert made["plan"]["applicable"] is False
    assert made["plan"]["problems"][0].startswith(
        "This deployment has no acme/protein.Protein: deploy acme/protein "
    )


def test_an_untrusted_or_broken_bundle_is_refused(
    world: World, tmp_path: Path, settings: Any
) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKFFFFFF")])
    settings.IKI_BUNDLE_TRUSTED_KEYS = {}
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["state"] == "refused"
    assert made["error"].startswith(
        f"It's signed with {identity.label()}'s key {PUBLIC}, which this deployment"
    )
    assert made["plan"] is None
    assert not ImportEntity.objects.exists()
    junk = tmp_path / "junk.tar.gz"
    junk.write_bytes(b"not a bundle")
    broken = upload(api, world.project, junk)
    assert broken["state"] == "refused"
    assert broken["error"].startswith("It isn't a bundle Iki can read")
    assert AuditEvent.objects.filter(action="bundle.import_refused").count() == 2


def test_importing_needs_an_org_admin_who_is_the_projects_admin(world: World) -> None:
    body = {"name": "b.tar.gz", "size": 10, "sha256": "0" * 64}
    path = f"/projects/{world.project.pk}/imports"
    problem(Api(world.browser("org_admin")).post(path, body), 403, "forbidden")
    OrgRoleAssignment.objects.filter(user=world.users["admin"]).delete()
    problem(Api(world.browser("admin")).post(path, body), 403, "forbidden")
    problem(Api(world.browser("admin")).get(path), 403, "forbidden")


def test_a_discarded_import_keeps_its_record_and_not_its_archive(
    world: World, tmp_path: Path, django_capture_on_commit_callbacks: Any
) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKGGGGGG")])
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    kept = BundleImport.objects.get(pk=made["id"])
    key = storage.imported_key(kept.upload_id)
    assert storage.exists(key)
    # Discarding deletes the archive once it's committed.
    with django_capture_on_commit_callbacks(execute=True):
        assert api.delete(f"/imports/{made['id']}").status_code == 204
    assert not storage.exists(key)
    assert api.get(f"/imports/{made['id']}").json()["state"] == "discarded"
    assert not ImportEntity.objects.filter(bundle_import=kept).exists()
    assert AuditEvent.objects.filter(action="bundle.import_discarded").exists()
    other = Api(world.browser("editor"))
    problem(other.get(f"/imports/{made['id']}"), 404, "not_found")


@pytest.mark.parametrize("scanning", [False, True])
def test_discard_keeps_the_archive_until_the_last_hold_ends(
    world: World, tmp_path: Path, django_capture_on_commit_callbacks: Any, scanning: bool
) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKGGGGGG")])
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    kept = BundleImport.objects.get(pk=made["id"])
    if scanning:
        kept.upload.state = "scanning"
        kept.upload.save(update_fields=["state"])
    key = storage.imported_key(kept.upload_id)
    admin = world.users["admin"]
    with django_capture_on_commit_callbacks(execute=True):
        assert api.delete(f"/imports/{made['id']}").status_code == 204
        first = holds.place(admin, world.project, "Case A")
    assert storage.exists(key)
    second = holds.place(admin, world.project, "Case B")
    holds.release(admin, first, reason="Closed")
    assert imports.delete_discarded() == 0 and storage.exists(key)
    holds.release(admin, second, reason="Closed")
    with refused_cleanup(BundleImport):
        imports.delete_discarded()
    assert storage.exists(key)
    assert imports.delete_discarded() == 1
    assert not storage.exists(key)
    assert imports.delete_discarded() == 0
    assert AuditEvent.objects.filter(action="bundle.import_discarded").count() == 1


@pytest.mark.django_db(transaction=True)
def test_archive_removal_allows_edits_and_orders_hold_placement(
    world: World, tmp_path: Path
) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKGGGGGG")])
    made = upload(Api(world.browser("admin")), world.project, path)
    kept = BundleImport.objects.get(pk=made["id"])
    admin = world.users["admin"]
    hold = holds.place(admin, world.project, "Case A")
    imports.discard(admin, kept)
    holds.release(admin, hold, reason="Closed")
    place_during_cleanup(world, imports.delete_discarded)
    assert not storage.exists(storage.imported_key(kept.upload_id))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("failure", ["storage", "commit"])
def test_cleanup_retries_a_discard_even_if_its_archive_is_already_gone(
    world: World, tmp_path: Path, failure: str
) -> None:
    admin = world.users["admin"]
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKGGGGGG")])
    made = upload(Api(world.browser("admin")), world.project, path)
    kept = BundleImport.objects.get(pk=made["id"])
    key = storage.imported_key(kept.upload_id)
    hold = holds.place(admin, world.project, "Case A")
    imports.discard(admin, kept)
    holds.release(admin, hold, reason="Closed")
    assert storage.exists(key)

    if failure == "storage":
        cleanup = Cleanup()
        with mock.patch.object(storage, "delete_for_good", side_effect=OSError("Store offline")):
            assert imports.delete_discarded(cleanup=cleanup) == 0
        assert cleanup.failures == 1
        assert storage.exists(key)
    else:
        with (
            mock.patch.object(
                transaction.get_connection(),
                "commit",
                side_effect=OperationalError("Commit failed"),
            ),
            pytest.raises(OperationalError, match="Commit failed"),
        ):
            imports.delete_discarded()
        assert not storage.exists(key)

    pending = BundleImport.objects.filter(pk=kept.pk, archive_pending_deletion=True)
    assert pending.exists()
    assert imports.delete_discarded() == 1
    assert not storage.exists(key)
    assert not pending.exists()
    assert imports.delete_discarded() == 0


@pytest.mark.parametrize("outcome", ["planned", "discarded", "applied"])
@pytest.mark.parametrize("readable", [True, False], ids=["valid-archive", "unreadable-archive"])
def test_a_late_initial_planner_preserves_the_finished_import(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str, readable: bool
) -> None:
    from iki_server.bundles import imports
    from iki_server.bundles.models import ImportPerson

    api = Api(world.browser("admin"))
    archive = bundle_of(world, tmp_path, lambda: [protein(world, "MKLLLLLL")])
    plan = imports._plan
    delayed: list[BundleImport] = []

    def first_worker(made: BundleImport) -> str:
        # Two workers started with the same PLANNING state. Only one has published yet.
        delayed.append(BundleImport.objects.get(pk=made.pk))
        return plan(made)

    with monkeypatch.context() as workers:
        workers.setattr(imports, "_plan", first_worker)
        made = upload(api, world.project, archive)
    (earlier,) = delayed
    assert earlier.state == "planning" and made["state"] == "planned"
    if outcome == "discarded":
        assert api.delete(f"/imports/{made['id']}").status_code == 204
    elif outcome == "applied":
        assert applied(api, made)["state"] == "applied"

    def snapshot() -> tuple[Any, ...]:
        return (
            BundleImport.objects.values().get(pk=earlier.pk),
            list(ImportEntity.objects.filter(bundle_import=earlier).order_by("id").values()),
            list(ImportPerson.objects.filter(bundle_import=earlier).order_by("id").values()),
            AuditEvent.objects.count(),
        )

    before = snapshot()

    # The delayed worker has its own local copy even after a discard deletes the object.
    def downloaded(key: str, path: Path) -> None:
        path.write_bytes(archive.read_bytes() if readable else b"not a gzip archive")

    monkeypatch.setattr(storage, "download_file", downloaded)
    assert plan(earlier) == outcome
    assert snapshot() == before


def test_imported_agent_identity_is_derived_from_its_fields(world: World, tmp_path: Path) -> None:
    from dataclasses import asdict
    from unittest.mock import Mock

    from iki_server.audit.log import AgentInfo
    from iki_server.audit.models import Agent
    from iki_server.bundles import applying
    from iki_spec.bundles import reading

    identity = AgentInfo(client_id="acme", client_name="Workbench")
    local = Agent.objects.create(key=identity.key(), **asdict(identity))
    row = {
        "id": str(local.pk),
        "key": local.key,
        **asdict(identity),
        "first_seen_at": local.first_seen_at.isoformat(),
    }
    bundle = Mock(spec=reading.Bundle)
    writer = applying._Writer(Mock(), bundle, tmp_path)
    other_id = str(uuid.uuid4())
    bundle.lines.return_value = [
        row,
        {**row, "id": other_id, "first_seen_at": "2024-02-01T00:00:00Z"},
    ]
    writer._agents()
    assert writer.agents[other_id] == local
    assert writer.agents[row["id"]] == local
    bundle.lines.return_value = [{**row, "client_name": "Different identity"}]
    with pytest.raises(reading.BundleError, match="agent"):
        writer._agents()
    assert Agent.objects.get(pk=local.pk).client_name == identity.client_name


# --- Applying ----------------------------------------------------------------------------


PDB = b"HEADER    TRANSFERASE\nATOM      1  N   MET A   1      11.104  13.207   2.100\nEND\n"


def applied(api: Api, made: dict[str, Any], reason: str = "Moving the kinase work here") -> Any:
    response = api.post(
        f"/imports/{made['id']}/apply", {"reason": reason, "planned_at": made["planned_at"]}
    )
    assert response.status_code == 202, response.content
    assert response.json()["state"] == "applying"
    run_tasks()
    return api.get(f"/imports/{made['id']}").json()


def retried(api: Api, made: dict[str, Any]) -> Any:
    """Run the next scheduled attempt of this import immediately."""
    from test_tasks import due

    task_id = BundleImport.objects.get(pk=made["id"]).task_id
    assert task_id is not None
    due(str(task_id))
    run_tasks()
    return api.get(f"/imports/{made['id']}").json()


def test_applying_makes_its_entities_with_their_history_files_and_authors(
    world: World, tmp_path: Path
) -> None:
    admin = world.users["admin"]
    sha = hashlib.sha256(PDB).hexdigest()

    def elsewhere() -> list[Any]:
        chemist = User.objects.create_user("rosalind@lab-a.example", "Rosalind Franklin")
        ProjectMembership.objects.create(
            project=world.project, user=chemist, role=ProjectRole.EDITOR
        )
        kinase = services.create(
            chemist,
            "acme/protein.Protein",
            world.project,
            {"sequence": "MKTAYIAKQR", "name": "ABL1"},
            reason="From the LIMS",
        ).entity
        kinase = Entity.objects.get(pk=kinase.pk)
        services.update(admin, kinase, {"name": "ABL1 kinase"}, expected_revision=1, reason="Named")
        key = storage.blob_key(sha)
        storage.client().put_object(Bucket=storage.bucket(), Key=key, Body=PDB)
        blob = clean_blob(sha256=sha, size=len(PDB), storage_uri=storage.uri(key))
        pdb = File.objects.create(
            blob=blob, name="1abc.pdb", media_type="chemical/x-pdb", project=world.project
        )
        structure = services.create(
            chemist,
            "acme/protein.ProteinStructure",
            world.project,
            {"structure": str(pdb.pk), "method": "xray", "chains": [str(kinase.pk)]},
        ).entity
        return [Entity.objects.get(pk=kinase.pk), Entity.objects.get(pk=structure.pk)]

    path = bundle_of(world, tmp_path, elsewhere)
    storage.client().delete_object(Bucket=storage.bucket(), Key=storage.blob_key(sha))
    lines = {e["type"]: e for e in registry_lines(path)}
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]
    people = {p["email"]: p for p in api.get(f"/imports/{made['id']}/people").json()["items"]}
    assert people["rosalind@lab-a.example"]["placeholder"] is True
    assert people[admin.email]["placeholder"] is False

    from test_webhooks import deliveries, make

    hooks = [
        make(world, "https://hooks.example.com/p", ["bundle.imported"], org_level=org)
        for org in (True, False)
    ]
    done = applied(api, made)
    for hook in hooks:
        (sent,) = deliveries(hook)
        assert "reason" not in sent.payload["data"] and done["reason"] not in str(sent.payload)
        ref = sent.payload["data"]["import"]
        assert api.get(f"/imports/{ref}").json()["reason"] == done["reason"]
    assert done["state"] == "applied", done
    assert done["reason"] == "Moving the kinase work here"
    assert done["applied_by"]["id"] == str(admin.pk)

    # Each entity has its ID, HRID, revisions and values, as they were.
    kinase_line = lines["acme/protein.Protein"]
    kinase = Entity.objects.get(pk=kinase_line["id"])
    assert kinase.hrid == kinase_line["hrid"]
    assert kinase.owner_project_id == world.project.pk
    revisions = list(kinase.revisions.order_by("number"))
    assert [(r.number, r.reason) for r in revisions] == [(1, "From the LIMS"), (2, "Named")]
    chemist = revisions[0].user
    assert chemist is not None and chemist.is_placeholder and not chemist.is_active
    # Nobody vouched for her address there, so it's kept as hers there, and claims nothing
    # here (ADR 0382).
    assert (chemist.imported_identity["email"], chemist.imported_from) == (
        "rosalind@lab-a.example",
        identity.label(),
    )
    assert chemist.email.endswith("@placeholders.iki.invalid")
    assert revisions[1].user_id == admin.pk
    assert [r.created_at.isoformat() for r in revisions] == [
        r["created_at"] for r in sorted(kinase_line["revisions"], key=lambda r: r["number"])
    ]
    body = api.get(f"/entities/{kinase.hrid}").json()
    assert body["values"]["name"] == "ABL1 kinase" and body["revision"] == 2
    history = api.get(f"/entities/{kinase.hrid}/revisions").json()["items"]
    assert len(history) == 2
    # Its file's bytes came in the bundle.
    structure = Entity.objects.get(pk=lines["acme/protein.ProteinStructure"]["id"])
    detail = api.get(f"/entities/{structure.hrid}").json()
    assert detail["values"]["chains"] == [str(kinase.entry_id)]
    assert kinase.entry_id is not None
    keys = [kinase.pk, kinase.entry_id, structure.pk]
    checks = check_current(keys)
    assert all(checks[key].ok for key in keys)
    assert checks[kinase.pk].entry_revision == checks[kinase.entry_id].revision
    content = api.get(f"/files/{detail['values']['structure']}/content")
    assert content.status_code == 302
    assert requests.get(content["Location"], timeout=30).content == PDB
    # Its page says where it's from.
    origins = api.get(f"/entities/{kinase.hrid}/bundles")
    assert origins.status_code == 200, origins.content
    (origin,) = origins.json()["items"]
    assert origin["deployment"] == identity.label() and origin["hrid"] == kinase.hrid
    assert origin["action"] == "new" and origin["revisions"] == 2
    assert origin["bundle_import"] == made["id"]
    # Nobody else gets its number.
    assert protein(world, "MKNEWONE").hrid > kinase.hrid
    event = AuditEvent.objects.get(action="bundle.imported")
    assert event.actor_id == admin.pk
    assert event.data["created"] == 2 and event.data["placeholders"] == 1
    assert event.data["files"] == 1 and event.data["reason"] == "Moving the kinase work here"
    problem(api.delete(f"/imports/{made['id']}"), 409, "refused")


def structure_file(rng: random.Random, number: int) -> bytes:
    """A C-alpha trace's PDB file of its own, each the same size (4,164 bytes)."""
    atoms = [
        f"ATOM  {atom:5d}  CA  ALA A{atom:4d}    "
        + "".join(f"{rng.uniform(-99, 99):8.3f}" for _ in range(3))
        + "  1.00 20.00           C  "
        for atom in range(1, 52)
    ]
    return "\n".join([f"HEADER    TRANSFERASE {number:06d}", *atoms, "END", ""]).encode()


class _Counted(io.FileIO):
    """An archive's file, counting the compressed bytes read from it."""

    def __init__(self, name: Any, read: list[int]) -> None:
        super().__init__(name, "rb")
        self.counted = read

    def read(self, size: int | None = -1) -> bytes:
        data = super().read(size)
        self.counted[0] += len(data or b"")
        return data or b""

    def readinto(self, buffer: Any) -> int | None:
        n = super().readinto(buffer)
        self.counted[0] += n or 0
        return n


def imported_reading(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> tuple[int, int]:
    """How large a bundle of ``count`` structures, each with a file of its own, is; and how
    many of its compressed bytes uploading and applying it read."""
    rng = random.Random(count)  # noqa: S311 - made-up test data, not secrets
    data = [structure_file(rng, n) for n in range(count)]
    assert len({len(d) for d in data}) == 1
    assert len({hashlib.sha256(d).digest() for d in data}) == count
    keys = [storage.blob_key(hashlib.sha256(d).hexdigest()) for d in data]

    def structures() -> list[Any]:
        made = []
        for n, (pdb, key) in enumerate(zip(data, keys, strict=True)):
            storage.client().put_object(Bucket=storage.bucket(), Key=key, Body=pdb)
            blob = clean_blob(
                sha256=key.rsplit("/", 1)[1], size=len(pdb), storage_uri=storage.uri(key)
            )
            file = File.objects.create(
                blob=blob, name=f"{n}.pdb", media_type="chemical/x-pdb", project=world.project
            )
            made.append(
                services.create(
                    world.users["admin"],
                    "acme/protein.ProteinStructure",
                    world.project,
                    {"structure": str(file.pk), "method": "xray"},
                ).entity
            )
        return made

    path = bundle_of(world, tmp_path, structures)
    for key in keys:
        storage.client().delete_object(Bucket=storage.bucket(), Key=key)
    read = [0]
    handles: list[_Counted] = []
    real: Any = tarfile.open

    def counted(name: Any = None, mode: str = "r", fileobj: Any = None, **kw: Any) -> Any:
        if fileobj is None and name is not None and mode.startswith("r"):
            handles.append(fileobj := _Counted(name, read))
        return real(name, mode, fileobj=fileobj, **kw)

    api = Api(world.browser("admin"))
    with monkeypatch.context() as patched:
        patched.setattr(tarfile, "open", counted)
        try:
            done = applied(api, upload(api, world.project, path))
        finally:
            for handle in handles:
                handle.close()
    assert done["state"] == "applied", done
    event = AuditEvent.objects.get(action="bundle.imported", data__import=done["id"])
    assert event.data["files"] == count
    for pdb, key in zip(data, keys, strict=True):
        assert storage.client().get_object(Bucket=storage.bucket(), Key=key)["Body"].read() == pdb
    return path.stat().st_size, read[0]


def test_importing_reads_its_archive_in_proportion_to_its_size(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its files' bytes come in one pass over the archive, and each of its other members in
    a pass that stops there, so what planning and applying it read grows with the archive,
    not with the square of how many files it holds."""
    small = imported_reading(world, tmp_path, monkeypatch, 8)
    large = imported_reading(world, tmp_path, monkeypatch, 32)
    assert large[0] > 3 * small[0]
    # A few dozen passes, each through the archive at most once, however many files it
    # holds: a record's history is read beside its record (ADR 0397).
    for size, read in (small, large):
        assert read <= 64 * size, (small, large)
    assert large[1] <= 4 * small[1], (small, large)


def test_applying_renumbers_taken_hrids_and_adds_later_revisions(
    world: World, tmp_path: Path
) -> None:
    admin = world.users["admin"]
    here = protein(world, "MKHERE", name="here")

    def changed() -> list[Any]:
        services.update(admin, here, {"name": "changed there"}, expected_revision=1)
        return [Entity.objects.get(pk=here.pk), protein(world, "MKRENUMBER")]

    path = bundle_of(world, tmp_path, changed)
    renumbered = next(e for e in registry_lines(path) if e["id"] != str(here.pk))
    taken = protein(world, "MKTAKEN")
    # Its registry entry's HRID (ADR 0115), which its record has too.
    Entity.objects.filter(pk__in=[taken.pk, taken.entry_id]).update(hrid=renumbered["hrid"])
    api = Api(world.browser("admin"))
    done = applied(api, upload(api, world.project, path))
    assert done["state"] == "applied", done
    here.refresh_from_db()
    assert here.revision == 2
    imported, original = api.every(f"/entities/{here.hrid}/revisions")
    assert imported["bundle_import"] == done["id"]
    assert imported["import_project_slug"] == world.project.slug
    assert original["bundle_import"] is None and original["source_deployment"] is None
    provenance = api.get(f"/entities/{here.hrid}/provenance").json()
    assert provenance["name"]["bundle_import"] == done["id"]
    assert api.get(f"/entities/{here.hrid}").json()["values"]["name"] == "changed there"
    moved = Entity.objects.get(pk=renumbered["id"])
    assert moved.hrid != renumbered["hrid"]
    (origin,) = api.every(f"/entities/{moved.hrid}/bundles")
    assert origin["hrid"] == renumbered["hrid"]
    rows = {r["id"]: r for r in entities_of(api, done)}
    assert rows[renumbered["id"]]["hrid_here"] == moved.hrid
    assert rows[str(here.pk)]["action"] == "update"


def test_a_record_arrives_in_its_states_with_their_changes(world: World, tmp_path: Path) -> None:
    """ADR 0125: a bundle carries each record's state fields as values and each change to
    them as a revision, and a state that locks it locks it here."""
    from iki_server.entities import states
    from iki_server.org.models import LabRoleGrant

    admin = world.users["admin"]
    grant = world.project.memberships.get(user=admin)
    for role in ("acme/protein.analyst", "acme/protein.reviewer"):
        LabRoleGrant.objects.create(membership=grant, role=role, granted_by=admin)
    editor = world.users["editor"]
    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=editor),
        role="acme/protein.analyst",
        granted_by=admin,
    )
    from iki_server.org import permissions

    permissions.forget(admin)
    permissions.forget(editor)

    def tested() -> list[Any]:
        made = services.create(admin, "acme/protein.Sample", world.project, {"label": "S-1"})
        sample = Entity.objects.get(pk=made.entity.pk)
        states.set_state(editor, sample, "status", "in_testing", expected_revision=1)
        states.set_state(editor, sample, "status", "in_review", expected_revision=2)
        states.set_state(
            admin, sample, "status", "reviewed", expected_revision=3, reason="Looks right"
        )
        return [Entity.objects.get(pk=sample.pk)]

    path = bundle_of(world, tmp_path, tested)
    api = Api(world.browser("admin"))
    done = applied(api, upload(api, world.project, path))
    assert done["state"] == "applied", done
    (row,) = entities_of(api, done)
    here = api.get(f"/entities/{row['hrid_here']}").json()
    assert (here["values"]["status"], here["locked_by"], here["revision"]) == (
        "reviewed",
        ["status"],
        4,
    )
    history = api.get(f"/entities/{row['hrid_here']}/revisions").json()["items"]
    assert [
        (r["state"]["field"]["name"], r["state"]["to"]["name"]) if r["state"] else None
        for r in history
    ] == [("status", "reviewed"), ("status", "in_review"), ("status", "in_testing"), None]
    assert history[0]["reason"] == "Looks right"
    # Locked here as it was there.
    changed = api.patch(
        f"/entities/{row['hrid_here']}",
        {"values": {"notes": "x"}},
        headers={"If-Match": '"4"'},
    )
    assert changed.status_code == 409, changed.content


def test_the_people_a_record_names_come_with_it(world: World, tmp_path: Path) -> None:
    """ADR 0122: whom a record names is kept, as they are here: the same person by their
    email address, or a placeholder, whom the record needs reassigning from."""
    from iki_server.org.models import LabRoleGrant

    admin = world.users["admin"]
    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=world.users["editor"]),
        role="acme/protein.analyst",
        granted_by=admin,
    )

    def named() -> list[Any]:
        elsewhere = User.objects.create_user("rosalind@lab-a.example", "Rosalind Franklin")
        world.project.memberships.create(user=elsewhere, role=ProjectRole.EDITOR)
        made = services.create(
            admin,
            "acme/protein.Sample",
            world.project,
            {
                "label": "S-1",
                "analyst": str(world.users["editor"].pk),
                "received_by": str(elsewhere.pk),
                "helpers": [str(elsewhere.pk), str(admin.pk)],
            },
        )
        return [made.entity]

    path = bundle_of(world, tmp_path, named)
    assert not User.objects.filter(email="rosalind@lab-a.example").exists()
    api = Api(world.browser("admin"))
    done = applied(api, upload(api, world.project, path))
    assert done["state"] == "applied", done
    (row,) = entities_of(api, done)
    here = api.get(f"/entities/{row['hrid_here']}").json()
    placeholder = User.objects.get(imported_identity__email="rosalind@lab-a.example")
    assert not placeholder.is_active
    values = here["values"]
    assert values["analyst"] == str(world.users["editor"].pk)
    assert values["received_by"] == str(placeholder.pk)
    assert values["helpers"] == [str(placeholder.pk), str(admin.pk)]
    # Who isn't here can't be assigned it: the record says so.
    assert [s["field"] for s in here["needs_reassigning"]] == ["helpers"]


def test_rows_come_with_what_they_refer_to(world: World, tmp_path: Path) -> None:
    """ADR 0137: a list of rows travels with each row's fields, and what they refer to: a
    complex's parts (ADR 0161) and a fact's rows of its entry."""
    admin = world.users["admin"]

    def made() -> list[Any]:
        heavy = protein(world, "MKVHEAVY")
        other = protein(world, "MKVHEAVYTWO")
        light = protein(world, "MKVLIGHT")
        rows = [
            {"part": str(heavy.pk), "copies": 1, "role": "heavy"},
            {"part": str(other.pk), "copies": 1, "role": "heavy"},
            {"part": str(light.pk), "copies": 2, "role": "light"},
        ]
        arms = [
            {"heavy": str(heavy.pk), "light": str(light.pk), "target": "F9"},
            {"heavy": str(other.pk), "light": str(light.pk), "target": "F10"},
        ]
        bispecific = services.create(
            admin,
            "acme/protein.Bispecific",
            world.project,
            {"name": "BS-1", "components": rows, "arms": arms},
        ).entity
        return [Entity.objects.get(pk=bispecific.pk)]

    path = bundle_of(world, tmp_path, made)
    api = Api(world.browser("admin"))
    done = applied(api, upload(api, world.project, path))
    assert done["state"] == "applied", done
    here = {e["type"]: e for e in entities_of(api, done)}
    found = api.get(f"/entities/{here['acme/protein.Bispecific']['hrid_here']}").json()
    rows = found["values"]["components"]
    assert [(r["role"], r["copies"]) for r in rows] == [("heavy", 1), ("heavy", 1), ("light", 2)]
    named = [found["refs"][r["part"]]["title"] for r in rows]
    assert len(set(named)) == 3
    # Its arms, a registry fact, refer to the same chains here.
    arms = found["values"]["arms"]
    assert [a["target"] for a in arms] == ["F9", "F10"]
    assert [(a["heavy"], a["light"]) for a in arms] == [
        (rows[0]["part"], rows[2]["part"]),
        (rows[1]["part"], rows[2]["part"]),
    ]


def test_a_view_comes_with_the_entities_it_shows_each_at_its_revision(
    world: World, tmp_path: Path
) -> None:
    """A view of several entities (ADR 0110) goes with them, and arrives showing each at the
    revision it pinned, with what its viewers kept and its own history."""
    admin = world.users["admin"]

    def elsewhere() -> list[Any]:
        kinase = protein(world, "MKVIEWKINASE", name="kinase")
        antigen = protein(world, "MKVIEWANTIGEN", name="antigen")
        services.update(admin, antigen, {"name": "antigen, renamed"}, expected_revision=1)
        values = {
            "name": "Kinase with its antigen",
            "targets": [kinase.pk, antigen.pk],
            "target_revisions": [1, 1],
            "viewers": ["sequence", "sequence"],
            "state": {"version": 2, "targets": [{"label": "kinase"}, {}]},
        }
        view = cast(Entity, services.create(admin, "iki/core.View", world.project, values).entity)
        services.update(admin, view, {"target_revisions": [1, 2]}, expected_revision=1)
        return [Entity.objects.get(pk=view.pk)]

    path = bundle_of(world, tmp_path, elsewhere)
    lines = {e["type"]: e for e in registry_lines(path) if e["type"] == "iki/core.View"}
    api = Api(world.browser("admin"))
    done = applied(api, upload(api, world.project, path))
    assert done["state"] == "applied", done
    view = Entity.objects.get(pk=lines["iki/core.View"]["id"])
    body = api.get(f"/entities/{view.hrid}").json()
    shown = [body["refs"][t]["title"] for t in body["values"]["targets"]]
    assert shown == ["kinase", "antigen, renamed"]
    assert body["values"]["target_revisions"] == [1, 2]
    assert body["values"]["state"]["targets"][0] == {"label": "kinase"}
    assert body["revision"] == 2
    first = api.get(f"/entities/{view.hrid}/revisions/1").json()
    assert first["values"]["target_revisions"] == [1, 1]


def test_what_changed_since_it_was_planned_stops_it(world: World, tmp_path: Path) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKDRIFT")])
    (line,) = registry_lines(path)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    reviewed_at = BundleImport.objects.get(pk=made["id"]).planned_at
    assert reviewed_at is not None and made["planned_at"] == reviewed_at.isoformat()
    taken = protein(world, "MKSLIPPEDIN")
    # Its registry entry's HRID (ADR 0115), which its record has too.
    Entity.objects.filter(pk__in=[taken.pk, taken.entry_id]).update(hrid=line["hrid"])
    done = applied(api, made)
    assert done["state"] == "planned"
    assert done["error"].startswith("Something here changed since it was planned")
    assert done["plan"]["counts"]["renumbered"] == 1
    assert done["planned_at"] != made["planned_at"]
    assert not Entity.objects.filter(pk=line["id"]).exists()
    # An earlier open confirmation still names the plan it showed.
    stale = api.post(
        f"/imports/{made['id']}/apply", {"reason": "go", "planned_at": made["planned_at"]}
    )
    problem(stale, 409, "stale_plan")
    assert api.get(f"/imports/{made['id']}").json()["state"] == "planned"
    for section in ("entities", "people"):
        url = f"/imports/{made['id']}/{section}"
        problem(api.get(url, planned_at=made["planned_at"]), 409, "stale_plan")
        assert api.get(url, planned_at=done["planned_at"]).status_code == 200
    # Applying the new plan imports it.
    assert applied(api, done)["state"] == "applied"
    assert Entity.objects.filter(pk=line["id"]).exists()


def read_while(
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    meanwhile: Callable[[], object],
    **query: Any,
) -> Any:
    """``url``'s page, with ``meanwhile`` happening after the page is read and before the
    server checks that its plan still stands: what another request or task can do then."""
    from iki_server.api.pagination import page as real

    def page(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        meanwhile()
        return found

    with monkeypatch.context() as patched:
        patched.setattr("iki_server.api.bundles.page", page)
        return api.get(url, **query)


@pytest.mark.parametrize("section", ["entities", "people"])
def test_a_page_read_as_the_plan_is_applied_is_that_plans(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: str
) -> None:
    """Applying a plan doesn't replace it: a page read as the apply finishes is the plan's."""
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKAPPLY", name="A")])
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    url = f"/imports/{made['id']}"
    started = api.post(
        f"{url}/apply", {"reason": "Moving the kinase work", "planned_at": made["planned_at"]}
    )
    assert started.status_code == 202, started.content
    # The task applies it between the page's read and its check.
    during = read_while(
        api, monkeypatch, f"{url}/{section}", run_tasks, planned_at=made["planned_at"]
    )
    assert during.status_code == 200, during.content
    assert len(during.json()["items"]) == 1
    assert api.get(url).json()["state"] == "applied"


def test_the_plans_pages_read_on_across_its_apply(world: World, tmp_path: Path) -> None:
    """A cursor from a page read before the apply goes on to the next row after it: each
    row keeps its place, and comes once."""
    path = bundle_of(
        world,
        tmp_path,
        lambda: [protein(world, s, name=n) for s, n in (("MKAPPLY", "A"), ("MKBPPLY", "B"))],
    )
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    url = f"/imports/{made['id']}/entities"
    first = api.get(url, planned_at=made["planned_at"], limit=1).json()
    assert first["next_cursor"]
    assert applied(api, made)["state"] == "applied"
    rest = api.get(url, planned_at=made["planned_at"], limit=1, cursor=first["next_cursor"])
    assert rest.status_code == 200, rest.content
    assert rest.json()["next_cursor"] is None
    paged = [first["items"][0]["id"], *(r["id"] for r in rest.json()["items"])]
    whole = api.get(url, planned_at=made["planned_at"]).json()["items"]
    assert paged == [r["id"] for r in whole] and len(set(paged)) == 2


def test_a_page_read_as_the_plan_is_replaced_or_discarded_is_refused(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKREPLAN")])
    (line,) = registry_lines(path)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    url = f"/imports/{made['id']}"
    started = api.post(
        f"{url}/apply", {"reason": "Moving the kinase work", "planned_at": made["planned_at"]}
    )
    assert started.status_code == 202, started.content
    # Its HRID is taken here before the task applies it, so the task plans it again.
    taken = protein(world, "MKTAKENFIRST")
    Entity.objects.filter(pk__in=[taken.pk, taken.entry_id]).update(hrid=line["hrid"])
    replanned = read_while(
        api, monkeypatch, f"{url}/entities", run_tasks, planned_at=made["planned_at"]
    )
    problem(replanned, 409, "stale_plan")
    again = api.get(url).json()
    assert again["state"] == "planned" and again["planned_at"] != made["planned_at"]
    for section in ("entities", "people"):
        assert api.get(f"{url}/{section}", planned_at=again["planned_at"]).status_code == 200
    discarded = read_while(
        api,
        monkeypatch,
        f"{url}/people",
        lambda: imports.discard(world.users["admin"], BundleImport.objects.get(pk=made["id"])),
        planned_at=again["planned_at"],
    )
    problem(discarded, 409, "stale_plan")


def test_an_empty_projects_registry_change_requires_approval_of_the_new_hrids(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.bundles import applying
    from iki_server.entities.models import Revision
    from iki_server.org import registries
    from iki_server.org.models import Registry

    admin = world.users["admin"]
    other = registries.create_registry("Partner", "", all_teams=True, teams=(), by=admin)

    def catalog(name: str, registry: Registry) -> Project:
        project = Project.objects.create(team=world.team, name=name, registry=registry)
        ProjectMembership.objects.create(project=project, user=admin, role=ProjectRole.ADMIN)
        return project

    main_catalog = catalog("Main catalog", world.project.registry)
    partner_catalog = catalog("Partner catalog", other)
    services.create(admin, "acme/protein.Protein", main_catalog, {"sequence": "MKAAAAAA"})
    tau_bundle = tmp_path / "partner.tar.gz"

    def source() -> list[Any]:
        alpha = protein(world, "MKAAAAAA", name="Alpha")
        tau = protein(world, "MKTTTTTT", name="Tau")
        # A distinct project record of the same Tau identity preserves the entry's HRID
        # when it is brought into the partner registry.
        saved = services.create(
            admin, "acme/protein.Protein", main_catalog, {"sequence": "MKTTTTTT"}
        )
        export.write(
            main_catalog,
            [Entity.objects.get(pk=saved.entity.pk)],
            tau_bundle,
            by=admin,
            reason="Register the partner standard",
            selection="Tau",
        )
        return [alpha, tau]

    path = bundle_of(world, tmp_path, source)
    first, second = sorted(registry_lines(path), key=lambda r: r["hrid"])
    api = Api(world.browser("admin"))
    assert applied(api, upload(api, partner_catalog, tau_bundle))["state"] == "applied"
    made = upload(api, world.project, path)

    def hrids() -> dict[str, str]:
        return {row["hrid"]: row["hrid_here"] for row in entities_of(api, made)}

    before = {first["hrid"]: first["hrid"], second["hrid"]: ""}
    after = {first["hrid"]: "", second["hrid"]: second["hrid"]}
    assert hrids() == before
    assert made["plan"]["counts"]["new"] == 2
    assert made["plan"]["counts"]["renumbered"] == 1
    registries.set_project_registry(world.project, other, by=admin)
    records, revisions = Entity.objects.count(), Revision.objects.count()
    written: list[dict[str, str]] = []

    def observe(writer: applying._Writer) -> dict[str, int]:
        written.append(
            dict(
                ImportEntity.objects.filter(bundle_import=writer.made).values_list(
                    "hrid", "hrid_here"
                )
            )
        )
        return {}

    with monkeypatch.context() as guard:
        guard.setattr(applying._Writer, "write", observe)
        done = applied(api, made)
    assert hrids() == after
    assert done["plan"]["counts"] == made["plan"]["counts"]
    assert not written, f"Approved {before}, but the writer received {written}."
    assert done["state"] == "planned", done
    assert f"{first['hrid']} would now be renumbered" in done["error"], done["error"]
    assert f"{second['hrid']} would now keep its source HRID" in done["error"], done["error"]
    assert not Entity.objects.filter(owner_project=world.project).exists()
    assert (Entity.objects.count(), Revision.objects.count()) == (records, revisions)
    assert not AuditEvent.objects.filter(project=world.project, action="bundle.imported").exists()

    # Confirming the refreshed plan preserves the partner HRID and allocates only Alpha's.
    assert applied(api, done)["state"] == "applied"
    alpha_here, tau_here = (Entity.objects.get(pk=row["id"]) for row in (first, second))
    assert alpha_here.hrid not in before and tau_here.hrid == second["hrid"]
    assert hrids() == {first["hrid"]: alpha_here.hrid, second["hrid"]: tau_here.hrid}


def test_applying_needs_a_reason_and_a_plan_that_can_be(world: World, tmp_path: Path) -> None:
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKREASON")])
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    body = {"reason": "go", "planned_at": made["planned_at"]}
    url = f"/imports/{made['id']}/apply"
    problem(api.post(url, {"reason": "go"}), 422, "validation_failed")
    problem(api.post(url, {**body, "reason": "  "}), 422, "validation_failed")
    BundleImport.objects.filter(pk=made["id"]).update(plan={**made["plan"], "applicable": False})
    problem(api.post(url, body), 409, "refused")
    problem(Api(world.browser("editor")).post(url, body), 404, "not_found")


# --- Requests (ADR 0132) ---------------------------------------------------------------------

ASK = "acme/protein.AssayRequest"


def sent_request(world: World, tmp_path: Path) -> tuple[Path, Any, Project]:
    """A request here, sent to a core here, and a bundle with a later revision of it: from
    where it was sent too, and the service there wrote its notes."""
    from iki_server.entities import requests

    admin = world.users["admin"]
    core = Project.objects.create(team=world.team, name="Protein Core")
    tech = User.objects.create_user("tech@example.com", "Tech")
    ProjectMembership.objects.create(project=core, user=tech, role=ProjectRole.EDITOR)
    requests.set_intake(core, types=[ASK], from_registry=True, sources=[], by=admin)
    made = services.create(admin, ASK, world.project, {"title": "Purity"})
    asked = Entity.objects.get(pk=made.entity.pk)

    def worked_there() -> list[Any]:
        requests.submit(admin, asked, core, expected_revision=1)
        services.update(tech, asked, {"core_notes": "Bench 2"}, expected_revision=1)
        return [Entity.objects.get(pk=asked.pk)]

    path = bundle_of(world, tmp_path, worked_there)
    requests.submit(admin, Entity.objects.get(pk=asked.pk), core, expected_revision=1)
    return path, asked, core


def test_an_import_doesnt_change_a_sent_request(world: World, tmp_path: Path) -> None:
    """It would write the service's fields as the asking project, and what the request
    sends without sending it: the plan says why, before anything's applied."""
    path, asked, _ = sent_request(world, tmp_path)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    (row,) = entities_of(api, made)
    assert (row["action"], row["why"]) == (
        "conflict",
        f"{asked.hrid} is a request sent to Protein Core, which works it here: an import "
        "doesn't change a request once it's sent, as each side changes only its own fields. "
        "Change it here instead.",
    )
    assert made["plan"]["applicable"] is False
    problem(
        api.post(
            f"/imports/{made['id']}/apply", {"reason": "go", "planned_at": made["planned_at"]}
        ),
        409,
        "refused",
    )
    assert api.get(f"/entities/{asked.hrid}").json()["values"]["core_notes"] is None
    assert Entity.objects.get(pk=asked.pk).revision == 1


def test_the_database_refuses_an_import_writing_a_requests_service_fields(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defence in depth: were the plan not to see it, the request's guard (ADR 0132) refuses
    the service's columns written as the asking project, and nothing is imported."""
    from iki_server.bundles import imports

    path, asked, _ = sent_request(world, tmp_path)
    monkeypatch.setattr(imports, "sent_request", lambda here: "")
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    (row,) = entities_of(api, made)
    assert row["action"] == "update"
    done = applied(api, made)
    assert done["state"] == "failed", done
    assert done["error"] == "The database refused it, so nothing was imported."
    assert Entity.objects.get(pk=asked.pk).revision == 1


# --- Runs --------------------------------------------------------------------------------


def ran(
    world: World,
    made: Any,
    read: Any,
    *,
    hrid: str = "RUN-009001",
    parked: dict[str, Any] | None = None,
    advance: bool = True,
    entry_revision: int | None = None,
) -> Any:
    """A finished run that read ``read`` and made ``made``, as a worker leaves it. One that
    ``parked`` first (ADR 0130) has a parked attempt, with that output, before the one that
    made it.

    Its HRID is written as given, so the run sequence is moved past it, as every writer of a
    run's HRID leaves it here: a run renumbered later must not be handed the same number.
    Sequences outlive each test's rollback, so without that the next number drawn depends on
    which tests this database ran before. Not with ``advance=False``: for one whose HRID was
    drawn from the sequence, or that a test makes elsewhere just past where it is here.
    ``entry_revision``: the revision of ``read``'s registry entry it read (ADR 0115)."""
    from django.utils import timezone

    from iki_server.entities import hrids
    from iki_server.runs.models import (
        HRID_SEQUENCE,
        ActionRun,
        Job,
        JobLog,
        Lineage,
        RunEffect,
        RunInput,
        RunOutput,
    )

    now = timezone.now()
    run = ActionRun.objects.create(
        hrid=hrid,
        action="acme/protein.compute_properties",
        plugin_version="1.0.0",
        plugin_sha="a" * 40,
        spec=action_to_dict(catalog.actions()["acme/protein.compute_properties"]),
        project=world.project,
        requested_by=world.users["admin"],
        via="web",
        reason="Weigh them",
        tier="backend",
        environment="python",
        params={"window": 9},
        seed=42,
        status="succeeded",
        started_at=now,
        finished_at=now,
        timeout=600,
        max_attempts=1 if parked is None else 2,
    )
    if advance:
        hrids.settle(HRID_SEQUENCE, int(hrid.rpartition("-")[2]))
    if parked is not None:
        waited = Job.objects.create(
            run=run,
            attempt=1,
            state="parked",
            project=world.project,
            tier="backend",
            environment="acme/protein.python",
            started_at=now,
            finished_at=now,
        )
        RunOutput.objects.create(run=run, job=waited, document=parked)
    job = Job.objects.create(
        run=run,
        attempt=1 if parked is None else 2,
        state="succeeded",
        project=world.project,
        tier="backend",
        environment="acme/protein.python",
        started_at=now,
        finished_at=now,
    )
    JobLog.objects.create(job=job, offset=0, text="Weighing ABL1\n")
    RunOutput.objects.create(run=run, job=job, document={"creates": []})
    RunInput.objects.create(
        run=run,
        name="protein",
        position=0,
        entity_id=read.pk,
        revision=1,
        entry_revision=entry_revision,
    )
    RunEffect.objects.create(run=run, entity_id=made.pk, kind="created", revision=1)
    Lineage.objects.create(
        entity_id=made.pk, parent_id=read.pk, parent_revision=1, run=run, input="protein"
    )
    return run


def test_runs_come_with_what_they_made_and_read(world: World, tmp_path: Path) -> None:
    from iki_server.runs.models import (
        ActionRun,
        EntityMaking,
        ExternalOrigin,
        JobLog,
        Lineage,
        RunEffect,
        RunInput,
    )

    said = {"kind": "computational", "software": [{"name": "AlphaFold", "version": "2.3.2"}]}
    reference = {
        "af-db": {
            "build": "0197f42c-21ad-7100-8000-000000000001",
            "hrid": "SETUP-000003",
            "version": 3,
            "data_version": "2026-10",
        }
    }

    def elsewhere() -> list[Any]:
        read = protein(world, "MKREADIN", name="read")
        made = protein(world, "MKMADEBY", name="made")
        run = ran(world, made, read)
        run.jobs.update(volumes=reference)
        # How it was made (ADR 0106): Iki's record, and its source's word.
        origin = ExternalOrigin.objects.create(
            run=run,
            entity_id=made.pk,
            revision=1,
            source="AlphaFold DB",
            identifier="AF-1",
            made=said,
        )
        from iki_server.runs import makings
        from iki_spec.model import Software

        makings.record(run.pk, made.pk, [Software("PDBFixer", "1.12")], origin)
        return [made]  # what it read comes too

    path = bundle_of(world, tmp_path, elsewhere)
    from iki_spec.bundles import reading

    bundle = reading.read(path, {}, limit=1024**3)
    assert bundle.manifest["counts"]["entities"] == 2
    assert bundle.manifest["counts"]["runs"] == 1
    (line,) = bundle.lines("runs.ndjson")
    assert line["attempts"][0]["log"] == "Weighing ABL1\n"
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["counts"]["runs"] == 1, made["plan"]
    done = applied(api, made)
    assert done["state"] == "applied", done
    run = ActionRun.objects.get(pk=line["id"])
    event = AuditEvent.objects.get(action="run.ended", target_id=line["id"])
    assert (event.data["bundle_import"], event.data["attempt"]) == (made["id"], 1)
    assert (run.hrid, run.status, run.seed, run.reason) == (
        "RUN-009001",
        "succeeded",
        42,
        "Weigh them",
    )
    assert run.project_id == world.project.pk
    assert run.imported["from"] == identity.label() and run.imported["inputs"] == []
    (job,) = run.jobs.all()
    assert run.volumes == job.volumes == reference
    assert JobLog.objects.get(job=job).text == "Weighing ABL1\n"
    assert job.output.document == {"creates": []}
    assert RunInput.objects.filter(run=run).count() == 1
    assert RunEffect.objects.filter(run=run, kind="created").count() == 1
    assert Lineage.objects.filter(run=run).count() == 1
    assert ExternalOrigin.objects.get(run=run).made == said
    assert sorted(
        EntityMaking.objects.filter(run=run).values_list("by", "software", "version")
    ) == [("iki", "PDBFixer", "1.12"), ("source", "AlphaFold", "2.3.2")]
    body = api.get(f"/runs/{run.hrid}").json()
    assert body["imported"]["deployment"] == identity.label()
    assert body["imported"]["hrid"] == "RUN-009001"
    assert body["imported"]["bundle_import"] == made["id"]
    # Runs here later aren't given its number.
    from iki_server.runs import services as run_services

    assert run_services._next_hrid() > "RUN-009001"


def test_a_runs_files_come_with_it_and_still_list_it(world: World, tmp_path: Path) -> None:
    """The files a run read and made go with it, each with how, so Files traces each to
    the run on the deployment it's imported into (ADR 0177). A param file nothing holds
    goes too; one only another project's record held stays there."""
    from iki_server.runs.models import RunFile

    confidential = Project.objects.create(team=world.team, name="Confidential Assays")

    def stored(name: str, body: bytes, project: Project) -> File:
        sha = hashlib.sha256(body).hexdigest()
        key = storage.blob_key(sha)
        storage.client().put_object(Bucket=storage.bucket(), Key=key, Body=body)
        blob = clean_blob(sha256=sha, size=len(body), storage_uri=storage.uri(key))
        return File.objects.create(blob=blob, name=name, media_type="text/csv", project=project)

    used: dict[str, str] = {}

    def elsewhere() -> list[Any]:
        read = protein(world, "MKREADIN", name="read")
        made = protein(world, "MKMADEBY", name="made")
        run = ran(world, made, read)
        plate = stored("plate-07-layout.csv", b"well,compound\nA1,DMSO\n", world.project)
        results = stored("plate-07-ic50.csv", b"compound,ic50_nM\nimatinib,38\n", world.project)
        hidden = stored("donor-ids.csv", b"donor\nD-17\n", confidential)
        RunFile.objects.bulk_create(
            [
                RunFile(run=run, file=plate, role="param"),
                RunFile(run=run, file=results, role="made"),
                RunFile(run=run, file=hidden, role="input"),
            ]
        )
        used.update(run=run.hrid, plate=str(plate.pk), results=str(results.pk))
        used.update(hidden=str(hidden.pk))
        return [made]

    path = bundle_of(world, tmp_path, elsewhere)
    from iki_spec.bundles import reading

    bundle = reading.read(path, {}, limit=1024**3)
    (line,) = bundle.lines("runs.ndjson")
    assert line["files"] == sorted(
        [{"file": used["plate"], "role": "param"}, {"file": used["results"], "role": "made"}],
        key=lambda f: f["file"],
    )
    carried = {f["id"] for f in bundle.lines("files.ndjson")}
    assert carried == {used["plate"], used["results"]}
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    done = applied(api, made)
    assert done["state"] == "applied", done
    runs = api.get(f"/files/{used['plate']}/runs").json()["items"]
    assert [(r["hrid"], r["roles"]) for r in runs] == [(used["run"], ["param"])]
    runs = api.get(f"/files/{used['results']}/runs").json()["items"]
    assert [(r["hrid"], r["roles"]) for r in runs] == [(used["run"], ["made"])]
    listed = api.get("/files", project=str(world.project.pk), run=used["run"], sort="name")
    assert [f["name"] for f in listed.json()["items"]] == [
        "plate-07-ic50.csv",
        "plate-07-layout.csv",
    ]
    assert not File.objects.filter(pk=used["hidden"]).exists()


@pytest.mark.parametrize("location", ["previous_output", "imported_trigger"])
def test_export_checks_the_dependencies_of_immutable_run_data(
    world: World, tmp_path: Path, location: str
) -> None:
    admin = world.users["admin"]
    other = Project.objects.create(team=world.team, name="Reference collection")
    grant = ProjectMembership.objects.create(project=other, user=admin, role=ProjectRole.EDITOR)
    source = services.create(admin, "acme/protein.Protein", other, {"sequence": "MKSOURCE"}).entity
    assert isinstance(source, Entity)
    read = protein(world, "MKREADIN")
    made = protein(world, "MKMADEBY")
    if location == "previous_output":
        previous = {"creates": [{"type": made.type, "values": {"source": str(source.pk)}}]}
        ran(world, made, read, parked=previous)
    else:
        run = ran(world, made, read)
        run.via = "trigger"
        run.reason = f"Triggered by {source.hrid}"
        run.imported = {
            "from": "Lab A",
            "hrid": run.hrid,
            "linked": {
                "batch": None,
                "workflow": None,
                "reused_from": None,
                "reproduces": None,
                "follows": None,
            },
            "inputs": [{"name": "protein", "position": 0, "entity": str(source.pk), "revision": 1}],
        }
        run.save(update_fields=["via", "reason", "imported"])
    path = tmp_path / "results.tar.gz"
    complete = export.write(
        world.project, [made], path, by=admin, reason="Review", selection=made.hrid
    )
    assert source.pk in complete.references
    grant.delete()
    with pytest.raises(export.ExportError, match="read"):
        export.write(
            world.project,
            [made],
            tmp_path / "new.tar.gz",
            by=admin,
            reason="Review",
            selection=made.hrid,
        )
    assert not (tmp_path / "new.tar.gz").exists()


def test_a_run_that_parked_brings_each_attempts_output(world: World, tmp_path: Path) -> None:
    """A run that parked on an outside API's job and resumed (ADR 0130): each attempt's
    output comes as its command sent it, and the run's is still its last attempt's."""
    from decimal import Decimal

    from iki_server.runs.models import ActionRun, ApiCall, CostRecord, Job, RunOutput

    parking = {"apiVersion": "iki/v1", "kind": "RunOutput", "park": {"api": "fold", "job": "j-1"}}

    def elsewhere() -> list[Any]:
        read = protein(world, "MKPARKED", name="read")
        made = protein(world, "MKRESUME", name="made")
        run = ran(world, made, read, parked=parking)
        job = Job.objects.get(run=run, attempt=1)
        assert job.started_at is not None
        for path, cost, currency in (
            ("/quoted", Decimal("0.001234"), "EUR"),
            ("/unpriced", None, ""),
        ):
            ApiCall.objects.create(
                run=run,
                job=job,
                api="acme/protein.fold",
                host="fold.example.org",
                kind="poll",
                method="GET",
                path=path,
                started_at=job.started_at,
                duration_ms=1,
                cost=cost,
                currency=currency,
            )
        return [made]

    path = bundle_of(world, tmp_path, elsewhere)
    (line,) = reading_runs(path)  # checked against bundle/v2 as it's read
    assert [(a["attempt"], a["state"], a["output"]["document"]) for a in line["attempts"]] == [
        (1, "parked", parking),
        (2, "succeeded", {"creates": []}),
    ]
    priced, unpriced = line["api_calls"]
    assert priced["cost"] == {"amount": "0.001234", "currency": "EUR"}
    assert "cost" not in unpriced
    api = Api(world.browser("admin"))
    done = applied(api, upload(api, world.project, path))
    assert done["state"] == "applied", done
    run = ActionRun.objects.get(pk=line["id"])
    kept = RunOutput.objects.filter(run=run).select_related("job")
    assert {o.job.attempt: o.document for o in kept} == {1: parking, 2: {"creates": []}}
    assert kept.final().get().job.attempt == 2

    calls = list(ApiCall.objects.filter(run=run).order_by("id").values_list("cost", "currency"))
    assert calls == [(Decimal("0.001234"), "EUR"), (None, "")]
    assert not CostRecord.objects.filter(run=run).exists()
    page = api.get(f"/runs/{run.hrid}/api-calls").json()
    assert [(c["cost"], c["currency"]) for c in page["items"]] == [
        ("0.001234", "EUR"),
        (None, None),
    ]


def reading_runs(path: Path) -> list[dict[str, Any]]:
    from iki_spec.bundles import reading

    return list(reading.read(path, {}, limit=1024**3).lines("runs.ndjson"))


def test_a_run_whose_input_isnt_coming_keeps_it_on_record(world: World, tmp_path: Path) -> None:
    from iki_server.runs.models import ActionRun, RunInput

    other = Project.objects.create(team=world.team, name="Screens 3")
    ProjectMembership.objects.create(
        project=other, user=world.users["admin"], role=ProjectRole.ADMIN
    )

    def elsewhere() -> list[Any]:
        read = services.create(
            world.users["admin"], "acme/protein.Protein", other, {"sequence": "MKOTHER"}
        ).entity
        made = protein(world, "MKMADEHERE")
        ran(world, made, read, hrid="RUN-009002")
        return [made]

    path = bundle_of(world, tmp_path, elsewhere)
    (line,) = reading_runs(path)
    mine = protein(world, "MKMINEHERE")
    ran(world, mine, mine, hrid="RUN-009002")  # its HRID is another run's here
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]
    assert made["plan"]["outside"]["first"][0]["why"] == "run"
    assert made["plan"]["counts"]["runs_renumbered"] == 1
    done = applied(api, made)
    assert done["state"] == "applied", done
    run = ActionRun.objects.get(pk=line["id"])
    assert run.hrid != "RUN-009002" and run.imported["hrid"] == "RUN-009002"
    assert not RunInput.objects.filter(run=run).exists()
    elsewhere_inputs = api.get(f"/runs/{run.hrid}").json()["imported"]["inputs_elsewhere"]
    assert [i["name"] for i in elsewhere_inputs] == ["protein"]


def test_an_unexpected_error_imports_nothing_and_says_so(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.bundles import applying

    path = bundle_of(world, tmp_path, lambda: [protein(world, "MKCRASH")])
    (line,) = registry_lines(path)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)

    def crash(self: Any) -> dict[str, int]:
        raise RuntimeError("boom")

    monkeypatch.setattr(applying._Writer, "write", crash)
    done = applied(api, made)
    for _ in range(2):
        assert done["state"] == "applying"
        assert not Entity.objects.filter(pk=line["id"]).exists()
        done = retried(api, made)
    assert done["state"] == "failed"
    assert done["error"] == applying.UNEXPECTED
    assert not Entity.objects.filter(pk=line["id"]).exists()
    assert AuditEvent.objects.filter(action="bundle.import_failed").exists()


def test_an_apps_viewer_names_a_renumbered_entity_by_its_hrid_here(
    world: World, tmp_path: Path
) -> None:
    admin = world.users["admin"]

    def elsewhere() -> list[Any]:
        shown = protein(world, "MKSHOWN", name="shown")
        spec = {
            "version": 1,
            "panels": [
                {
                    "id": "shown",
                    "component": "iki.viewer",
                    "props": {"entity": shown.hrid, "viewer": "sequence"},
                }
            ],
        }
        app = services.create(
            admin, "iki/core.App", world.project, {"name": "Kinase", "spec": spec}
        ).entity
        return [Entity.objects.get(pk=app.pk), shown]

    path = bundle_of(world, tmp_path, elsewhere)
    lines = {e["type"]: e for e in registry_lines(path)}
    source_hrid = lines["acme/protein.Protein"]["hrid"]
    taken = protein(world, "MKTAKENHERE")
    # Its registry entry's HRID (ADR 0115), which its record has too.
    Entity.objects.filter(pk__in=[taken.pk, taken.entry_id]).update(hrid=source_hrid)
    api = Api(world.browser("admin"))
    done = applied(api, upload(api, world.project, path))
    assert done["state"] == "applied", done
    shown = Entity.objects.get(pk=lines["acme/protein.Protein"]["id"])
    assert shown.hrid != source_hrid
    app = Entity.objects.get(pk=lines["iki/core.App"]["id"])
    body = api.get(f"/entities/{app.hrid}").json()
    assert body["values"]["spec"]["panels"][0]["props"]["entity"] == shown.hrid
    assert body["revision"] == 2
    latest = app.revisions.order_by("-number").first()
    assert latest is not None and latest.user_id == admin.pk
    assert (
        latest.reason
        == f"Imported from {identity.label()}: its viewers name {source_hrid} as {shown.hrid}, "
        "its HRID here."
    )
    assert AuditEvent.objects.get(action="bundle.imported").data["apps_renamed"] == 1
    # What refers to it says what it was called there, so files made there still find it.
    referrer = protein(world, "MKREFERS", source=str(shown.pk))
    refs = api.get(f"/entities/{referrer.hrid}").json()["refs"]
    # It refers to the registry entry (ADR 0115), which had that HRID there too.
    assert refs[str(shown.entry_id)]["hrid"] == shown.hrid
    assert refs[str(shown.entry_id)]["formerly"] == [source_hrid]


def test_hrid_sequences_move_past_kept_hrids_as_the_app_role() -> None:
    """The app's role has only USAGE on sequences (ADR 0025): moving one past an HRID an
    import kept works with that, and never moves it back."""
    from io import StringIO

    from django.core.management import call_command
    from django.db import connection

    from iki_server.entities import hrids
    from iki_server.runs.models import HRID_SEQUENCE

    role = "iki_test_bundle_app"
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {role} NOLOGIN")
    call_command("grant_app_privileges", "--operator", "Ada", "--role", role, stdout=StringIO())
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL ROLE {role}")
        cursor.execute("SELECT iki_hrid_draw(%s)", [HRID_SEQUENCE])
        start = cursor.fetchone()[0]
        # However far off, at once: a bundle can't make it draw numbers one by one.
        hrids.settle(HRID_SEQUENCE, start + 10**12)
        hrids.settle(HRID_SEQUENCE, start + 10)  # behind it already: only draws one
        cursor.execute("SELECT iki_hrid_draw(%s)", [HRID_SEQUENCE])
        assert cursor.fetchone()[0] == start + 10**12 + 2
        # It moves HRID sequences and nothing else, and the app can't setval itself.
        with pytest.raises(ProgrammingError, match="not an HRID sequence"), transaction.atomic():
            cursor.execute("SELECT iki_hrid_advance(%s, %s)", ["iki_audit_event_id_seq", 10])
        with pytest.raises(ProgrammingError, match="permission denied"), transaction.atomic():
            cursor.execute("SELECT setval(%s::regclass, 10)", [HRID_SEQUENCE])
        cursor.execute("RESET ROLE")


def _number(hrid: str) -> int:
    return int(hrid.rpartition("-")[2])


def _frontier_bundle(world: World, tmp_path: Path) -> tuple[Path, str, str]:
    """A bundle of two runs: one whose HRID a run here has, so it's renumbered, and one
    whose HRID is the next this deployment's run sequence would hand out, which it keeps.
    Returns the bundle, the taken HRID and the kept one."""
    from iki_server.runs import services as run_services

    with transaction.atomic():
        taken = run_services._next_hrid()
    kept = f"RUN-{_number(taken) + 1:06d}"

    def elsewhere() -> list[Any]:
        first, second = protein(world, "MKFRONTA"), protein(world, "MKFRONTB")
        ran(world, first, first, hrid=taken, advance=False)
        ran(world, second, second, hrid=kept, advance=False)
        return [first, second]

    path = bundle_of(world, tmp_path, elsewhere)
    mine = protein(world, "MKTAKENHERE")
    ran(world, mine, mine, hrid=taken, advance=False)  # as it was launched here
    return path, taken, kept


def test_a_run_launched_while_an_import_is_applied_is_never_given_a_number_it_keeps(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The import moves the run sequence past the bundle's numbers before it decides what it
    keeps, so neither a run launched here meanwhile nor one it renumbers is given an HRID
    it keeps, and nobody's launch or import fails on a duplicate."""
    from iki_server.bundles import applying
    from iki_server.runs import services as run_services
    from iki_server.runs.models import ActionRun

    path, taken, kept = _frontier_bundle(world, tmp_path)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["counts"]["runs_renumbered"] == 1, made["plan"]
    launched: list[str] = []
    people = applying._Writer._people

    def launching(writer: Any) -> None:
        people(writer)
        # A lab's run, launched while the import is being written.
        mine = protein(world, "MKLAUNCHED")
        launched.append(ran(world, mine, mine, hrid=run_services._next_hrid()).hrid)

    monkeypatch.setattr(applying._Writer, "_people", launching)
    done = applied(api, made)
    assert done["state"] == "applied", done
    hrids_here = set(
        ActionRun.objects.filter(imported__import=made["id"]).values_list("hrid", flat=True)
    )
    assert kept in hrids_here and taken not in hrids_here
    (renumbered,) = hrids_here - {kept}
    assert _number(renumbered) > _number(kept)
    (theirs,) = launched
    assert _number(theirs) > _number(kept)


@pytest.mark.django_db(transaction=True)
def test_an_import_waits_for_a_run_being_launched_before_it_decides_what_it_keeps(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run here that drew the number a bundle's run has, and hasn't been recorded yet:
    the import waits for it, then finds the number taken, and asks for the plan to be
    reviewed again rather than fail on a duplicate. Applied again, it renumbers its run."""
    import threading

    from django.db import connection

    from iki_server.entities import hrids
    from iki_server.runs import services as run_services
    from iki_server.runs.models import ActionRun

    path, _, kept = _frontier_bundle(world, tmp_path)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["counts"]["runs"] == 2, made["plan"]
    mine = protein(world, "MKINFLIGHT")
    drew, may_record = threading.Event(), threading.Event()
    theirs: dict[str, str] = {}

    def lab() -> None:
        try:
            with transaction.atomic():
                theirs["hrid"] = run_services._next_hrid()
                drew.set()
                may_record.wait(30)
                ran(world, mine, mine, hrid=theirs["hrid"], advance=False)
        finally:
            connection.close()

    launching = threading.Thread(target=lab)
    launching.start()
    assert drew.wait(30)
    assert theirs["hrid"] == kept
    waited: list[float] = []

    def pause(seconds: float) -> None:
        # The import is waiting for the launch: let it be recorded.
        waited.append(seconds)
        may_record.set()
        launching.join(30)

    monkeypatch.setattr(hrids, "_pause", pause)
    first = applied(api, made)
    assert waited, "The import didn't wait for the run being launched."
    assert first["state"] == "planned", first
    assert f"How the import handles run {kept} and its HRID changed." in first["error"]
    assert ActionRun.objects.get(hrid=kept).imported == {}
    again = applied(api, first)
    assert again["state"] == "applied", again
    (run,) = ActionRun.objects.filter(imported__import=made["id"], imported__hrid=kept)
    assert _number(run.hrid) > _number(kept)


@pytest.mark.django_db(transaction=True)
def test_two_imports_keeping_the_same_number_take_turns(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two projects import runs that had the same HRID where they were made, at once: the
    second waits for the first's records, then finds the number taken and asks for its plan
    to be reviewed again, rather than fail on a duplicate."""
    import threading

    from django.db import connection

    from iki_server.bundles import applying
    from iki_server.org.models import Registry
    from iki_server.runs import services as run_services
    from iki_server.runs.models import ActionRun

    with transaction.atomic():
        kept = f"RUN-{_number(run_services._next_hrid()) + 1:06d}"

    def a_run(sequence: str) -> Callable[[], list[Any]]:
        def elsewhere() -> list[Any]:
            made = protein(world, sequence)
            ran(world, made, made, hrid=kept, advance=False)
            return [made]

        return elsewhere

    # In another registry, so their records' identities don't make them take turns.
    partner = Registry.objects.create(name="Partner registry", all_teams=False)
    partner.teams.add(world.team)
    other = Project.objects.create(team=world.team, name="Screens 4", registry=partner)
    ProjectMembership.objects.create(
        project=other, user=world.users["admin"], role=ProjectRole.ADMIN
    )
    api = Api(world.browser("admin"))
    ours = upload(api, world.project, bundle_of(world, tmp_path, a_run("MKOURS")))
    theirs = upload(api, other, bundle_of(world, tmp_path, a_run("MKTHEIRS")))
    assert ours["plan"]["counts"]["runs"] == theirs["plan"]["counts"]["runs"] == 1
    outcome: dict[str, Any] = {}
    people = applying._Writer._people

    def second() -> None:
        try:
            outcome["second"] = applied(api, theirs)
        finally:
            connection.close()

    following = threading.Thread(target=second)

    def first_writing(writer: Any) -> None:
        people(writer)
        if writer.made.pk == uuid.UUID(ours["id"]):
            # The other import is applied while this one writes, and waits for it.
            following.start()
            with connection.cursor() as cursor:
                for _ in range(3000):
                    cursor.execute(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'"
                        " AND database = (SELECT oid FROM pg_database"
                        "  WHERE datname = current_database())"
                        " AND NOT granted AND pid <> pg_backend_pid()"
                    )
                    if cursor.fetchone()[0]:
                        break
                    following.join(0.01)
                else:
                    raise AssertionError("The second import didn't wait for the first.")

    monkeypatch.setattr(applying._Writer, "_people", first_writing)
    assert applied(api, ours)["state"] == "applied"
    following.join(60)
    done = outcome["second"]
    assert done["state"] == "planned", done
    assert f"How the import handles run {kept} and its HRID changed." in done["error"]
    (run,) = ActionRun.objects.filter(hrid=kept)
    assert run.imported["import"] == ours["id"]


def test_an_import_moves_on_every_sequence_whose_numbers_its_hrids_have() -> None:
    """Whatever the type they're of here: an HRID is kept as it was there, so it's another
    type's number when that type here numbers with its prefix."""
    from iki_server.bundles import applying
    from iki_server.entities import hrids

    protein_prefix = registry.types()["acme/protein.Protein"].numbering_prefix
    assert protein_prefix is not None

    class Lines:
        def lines(self, name: str) -> list[dict[str, Any]]:
            return {
                "entries.ndjson": [{"hrid": f"{protein_prefix}-000012"}],
                "entities.ndjson": [
                    {"hrid": f"{protein_prefix}-000007"},
                    {"hrid": "NOSUCHPREFIX-000001"},
                    {"hrid": f"{protein_prefix}-{2**63}"},  # past any sequence's numbers
                ],
                "runs.ndjson": [{"hrid": "RUN-000003"}, {"hrid": "RUN-000002"}],
            }[name]

    assert applying._numbers(cast(Any, Lines())) == {
        hrids.sequence_name(protein_prefix): 12,
        "iki_hrid_run": 3,
    }


def test_a_sequence_made_after_an_import_kept_hrids_like_its_starts_past_them(
    world: World,
) -> None:
    """An import keeps an HRID with a prefix no type here numbers with (ADR 0096). A type
    deployed later that does starts its sequence past it, rather than hand it out again."""
    from django.db import connection

    from iki_server.entities import hrids
    from iki_server.plugins import sync

    prefix = registry.types()["acme/protein.Protein"].numbering_prefix
    assert prefix is not None
    made = protein(world, "MKKEPTEARLIER")
    far = f"{prefix}-{_number(made.hrid) + 500:06d}"
    Entity.objects.filter(pk__in=[made.pk, made.entry_id]).update(hrid=far)
    with connection.cursor() as cursor:
        cursor.execute(f"DROP SEQUENCE {hrids.sequence_name(prefix)}")
    sync.sync()
    assert _number(protein(world, "MKMADELATER").hrid) > _number(far)


def test_a_bundles_computed_values_are_worked_out_again_by_this_deployments_expressions(
    world: World, tmp_path: Path
) -> None:
    """A record brings the values the other deployment's expressions gave (ADR 0297); here,
    they're what this deployment's give, each change a revision of its own."""
    import datetime as dt

    from iki_server.entities.models import Revision
    from iki_server.entities.values import shape

    def elsewhere() -> list[Any]:
        made = services.create(
            world.users["admin"],
            "acme/protein.Batch",
            world.project,
            {"name": "L-7", "made_on": "2026-11-27", "shelf_life_days": 30},
        ).entity
        # As a shelf life counted another way there gave it. History is append-only, so
        # its trigger is off for this transaction alone, which bundle_of rolls back.
        part = shape("acme/protein.Batch").part_of("use_by")
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
        for table in (part.model, part.history):
            table._default_manager.filter(entity_id=made.pk).update(use_by=dt.date(2026, 12, 1))
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = origin")
        return [Entity.objects.get(pk=made.pk)]

    path = bundle_of(world, tmp_path, elsewhere)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]
    assert applied(api, made)["state"] == "applied"
    batch = Entity.objects.get(type="acme/protein.Batch")
    assert services.current_values_of([batch])[batch.pk]["use_by"] == dt.date(2026, 12, 27)
    latest = Revision.objects.get(entity=batch, number=batch.revision)
    assert (latest.kind, latest.via, latest.user_id) == ("migrated", "system", None)
    assert latest.changed_fields == ["use_by"]
    assert f"imported from {identity.label()}" in latest.reason


def test_imported_history_stays_as_recorded_and_future_changes_follow_the_destination(
    world: World, tmp_path: Path
) -> None:
    from iki_server.entities.states import CorrectionReason
    from iki_server.org.services import set_project_regulated

    admin = world.users["admin"]

    def elsewhere() -> list[Entity]:
        row = services.create(
            admin,
            "acme/protein.Protein",
            world.project,
            {"sequence": "MKTAYIAKQR", "name": "First label"},
        ).entity
        record = Entity.objects.get(pk=row.pk)
        services.update(admin, record, {"name": "Second label"}, expected_revision=1)
        return [Entity.objects.get(pk=row.pk)]

    path = bundle_of(world, tmp_path, elsewhere)
    set_project_regulated(world.project, True, by=admin, reason="Reference lab")
    api = Api(world.browser("admin"))
    made = applied(api, upload(api, world.project, path))
    assert made["state"] == "applied", made
    record = Entity.objects.get(owner_project=world.project, type="acme/protein.Protein")
    assert not record.revisions.get(number=2).reason
    assert list(record.revisions.values_list("project_id", flat=True)) == [world.project.pk] * 2
    with pytest.raises(CorrectionReason):
        services.update(admin, record, {"name": "Third label"}, expected_revision=2)
    services.update(
        admin, record, {"name": "Third label"}, expected_revision=2, reason="Match the vial"
    )
    assert record.revisions.get(number=3).reason == "Match the vial"
