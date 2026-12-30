"""Sample data (iki_server.samples): one project of its own, in a registry no team is
offered, written by a service account, and loaded once however often a load runs."""

import hashlib
import json
from io import StringIO
from typing import Any

import pytest
from api_client import Api
from django.core.management import call_command
from org_world import World, build_world

from iki_server.accounts.models import Kind, User
from iki_server.audit.models import AuditEvent
from iki_server.entities import notebooks, registry, services
from iki_server.entities.models import Entity, Revision
from iki_server.files.models import File
from iki_server.org import services as org
from iki_server.org.models import Project, ProjectMembership, ProjectRole, Registry
from iki_server.org.services import Refused
from iki_server.reviews import pins
from iki_server.samples import add_owner, load, loading, tox21

pytestmark = pytest.mark.django_db

TITLE = "Apigenin and daidzein inhibit firefly luciferase (Tox21 qHTS, PubChem AID 1224835)"


@pytest.fixture
def world(s3: Any) -> World:
    return build_world()


def counts() -> dict[str, int]:
    return {
        "projects": Project.objects.count(),
        "registries": Registry.objects.count(),
        "entities": Entity.objects.count(),
        "revisions": Revision.objects.count(),
        "files": File.objects.count(),
        "users": User.objects.count(),
        "memberships": ProjectMembership.objects.count(),
    }


def entries(project: Project) -> dict[str, Any]:
    ours = Entity.objects.filter(owner_project=project, type=notebooks.ENTRY)
    model = registry.model(notebooks.ENTRY)._default_manager
    return {e.title: e for e in model.filter(pk__in=ours.values("pk"))}  # type: ignore[attr-defined]


def organism(project: Project) -> Entity:
    return Entity.objects.get(owner_project=project, type="iki/core.Organism", entry__isnull=False)


def body(entry: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = services.current_values(entry)["body"]
    return found


def text(entry: Any) -> str:
    return " ".join(
        span["text"] for block in body(entry) if block["kind"] == "prose" for span in block["prose"]
    )


def test_a_load_makes_its_own_project_registry_team_and_account(world: World) -> None:
    loaded = load()

    assert loaded.created and not loaded.archived and not loaded.complete
    project, chosen = loaded.project, loaded.registry
    assert project.name == chosen.name == "Tox21 luciferase inhibition (sample)"
    assert project.team.name == "Sample data"
    assert "pubchem.ncbi.nlm.nih.gov/bioassay/1224835" in project.description
    assert "Archive this project" in project.description
    assert project.registry_id == chosen.pk
    assert not chosen.all_teams and not chosen.teams.exists() and not chosen.is_default
    assert chosen.description.startswith("Sample data only")

    account = project.created_by
    assert account is not None and account.kind == Kind.SERVICE
    assert account.name == "Sample data"
    assert ProjectMembership.objects.get(project=project, user=account).role == ProjectRole.ADMIN

    stored = {f.name: f for f in File.objects.filter(project=project)}
    assert set(stored) == {"aid-1224835-activity.csv", "aid-1224835.json"}
    for name, found in stored.items():
        assert found.created_by == account
        assert found.blob.sha256 == hashlib.sha256((tox21.DATA / name).read_bytes()).hexdigest()

    firefly = organism(project)
    assert firefly.created_by == account
    assert firefly.entry is not None and firefly.entry.registry_id == chosen.pk
    assert services.specific(firefly.entry).taxon_id == 7054  # type: ignore[attr-defined]
    # Notebook entries wait for a person to choose how they're signed (ADR 0370).
    assert not entries(project)
    assert pins.chosen(project, notebooks.ENTRY) is None

    started = AuditEvent.objects.get(action="samples.started")
    assert started.actor == account and started.project_id == project.pk
    assert started.data["sample"] == "tox21-luciferase"
    assert AuditEvent.objects.filter(action="project.created", target_id=str(project.pk)).exists()
    assert AuditEvent.objects.filter(action="registry.created", target_id=str(chosen.pk)).exists()
    assert AuditEvent.objects.filter(action="service_account.created").exists()
    assert not AuditEvent.objects.filter(action="samples.loaded").exists()


def test_no_team_is_offered_the_sample_registry_for_a_new_project(world: World) -> None:
    chosen = load().registry
    for who in ("org_admin", "team_member"):
        api = Api(world.browser(who))
        offered = api.get(f"/registries?team={world.team.pk}").json()["items"]
        assert chosen.pk not in {r["id"] for r in offered}, who
        assert str(chosen.pk) not in {str(r["id"]) for r in offered}, who
    with pytest.raises(Refused):
        org.create_project(
            world.team, "Luciferase follow-up", "", by=world.users["org_admin"], registry=chosen
        )


def test_loading_for_an_org_admin_writes_the_entries_as_the_service_account(
    world: World,
) -> None:
    admin = world.users["org_admin"]
    first = load()
    loaded = load(for_user=admin)

    assert not loaded.created and loaded.complete and loaded.finished
    project = loaded.project
    account = project.created_by
    assert account is not None
    membership = ProjectMembership.objects.get(project=project, user=admin)
    assert membership.role == ProjectRole.ADMIN
    assert set(membership.lab_roles.values_list("role", flat=True)) >= {"iki/core.notebook_author"}
    choice = pins.chosen(project, notebooks.ENTRY)
    assert choice is not None and choice.chosen_by == admin and choice.flow == "author_signed"

    found = entries(project)
    assert set(found) == {TITLE, "About this sample"}
    experiment = found[TITLE]
    assert experiment.entry_kind == "experiment"
    assert experiment.protocol_id == "PubChem AID 1224835"
    assert experiment.protocol_revision == "1"
    assert [b["heading"] for b in body(experiment) if b["kind"] == "section"] == [
        "Aim",
        "Method",
        "Results",
        "Conclusion",
    ]
    stored = {str(f.pk): f.name for f in File.objects.filter(project=project)}
    attached = [stored[str(b["file"])] for b in body(experiment) if b["kind"] == "file"]
    assert attached == ["aid-1224835-activity.csv", "aid-1224835.json"]
    assert all(b.get("caption") for b in body(experiment) if b["kind"] == "file")
    firefly = organism(project)
    mentioned = [str(b["record_id"]) for b in body(experiment) if b["kind"] == "mention"]
    assert mentioned == [str(firefly.pk)]
    said = text(experiment)
    # Exactly as deposited: each replicate's potency, and the shared concentrations.
    deposit = json.loads(tox21.DEPOSIT.read_text())
    for compound in deposit["series"].values():
        for potency in compound["potencies_uM"]:
            assert f"{potency} µM" in said
    assert "0.017, 0.038" in said and "and 115.2 µM" in said
    assert "means of 10.35 µM and 19.59 µM" in said
    assert "fit" not in said.lower()
    assert found["About this sample"].entry_kind == "note"
    assert "Archive project" in text(found["About this sample"])
    for entry in found.values():
        assert Entity.objects.get(pk=entry.pk).created_by == account

    done = AuditEvent.objects.get(action="samples.loaded")
    assert done.actor == account and done.data["for"] == str(admin.pk)
    assert first.project == project


def test_loading_again_changes_nothing(world: World) -> None:
    admin = world.users["org_admin"]
    load(for_user=admin)
    before = counts()
    events = AuditEvent.objects.count()

    again = load(for_user=admin)
    also = load()

    assert not again.created and again.complete and not again.finished
    assert not also.created and also.complete
    assert again.project == also.project
    assert counts() == before
    assert AuditEvent.objects.count() == events


def test_a_load_cut_short_is_finished_by_the_next(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = loading._record

    def cut(*args: Any) -> Any:
        raise RuntimeError("the machine went to sleep")

    monkeypatch.setattr(loading, "_record", cut)
    with pytest.raises(RuntimeError):
        load(for_user=world.users["org_admin"])
    project = Project.objects.get(name="Tox21 luciferase inhibition (sample)")
    assert File.objects.filter(project=project).count() == 2
    monkeypatch.setattr(loading, "_record", real)

    loaded = load(for_user=world.users["org_admin"])

    assert loaded.complete and loaded.finished and not loaded.created
    assert loaded.project == project
    assert File.objects.filter(project=project).count() == 2
    assert organism(project).created_by == project.created_by
    assert len(entries(project)) == 2


def test_an_archived_sample_stays_archived(world: World) -> None:
    admin = world.users["org_admin"]
    project = load(for_user=admin).project
    org.set_project_archived(project, True, by=admin)
    before = counts()

    loaded = load(for_user=admin)

    assert loaded.archived and not loaded.created
    project.refresh_from_db()
    assert project.is_archived
    assert counts() == before


def test_add_owner_finishes_each_sample_once_for_the_owner(
    world: World, django_capture_on_commit_callbacks: Any
) -> None:
    owner = world.users["org_admin"]
    before = counts()
    with django_capture_on_commit_callbacks(execute=True):
        add_owner(owner)  # nothing loaded yet: nothing to do
    assert counts() == before

    project = load().project
    for _ in range(2):
        with django_capture_on_commit_callbacks(execute=True):
            add_owner(owner)
    assert ProjectMembership.objects.get(project=project, user=owner).role == ProjectRole.ADMIN
    assert len(entries(project)) == 2
    assert AuditEvent.objects.filter(action="samples.loaded").count() == 1


def test_a_load_is_only_for_an_active_org_admin(world: World) -> None:
    with pytest.raises(Refused):
        load(for_user=world.users["editor"])
    with pytest.raises(Refused):
        load(for_user=world.users["inactive"])


def test_the_command_reports_one_line_or_json(world: World) -> None:
    out = StringIO()
    call_command("load_samples", "--operator", "Ada", "--json", stdout=out)
    first = json.loads(out.getvalue())
    out = StringIO()
    call_command("load_samples", "--operator", "Ada", "--json", stdout=out)
    second = json.loads(out.getvalue())

    assert first["created"] is True and second["created"] is False
    assert first["project_id"] == second["project_id"]
    assert first["registry"] == "Tox21 luciferase inhibition (sample)"
    assert set(first) == {
        "sample",
        "project_id",
        "project",
        "registry_id",
        "registry",
        "created",
        "archived",
        "complete",
        "finished",
    }
    assert AuditEvent.objects.get(action="samples.started").via == "cli"

    out = StringIO()
    call_command(
        "load_samples", "--operator", "Ada", "--for", world.users["org_admin"].email, stdout=out
    )
    assert out.getvalue().strip() == (
        "Finished loading the sample Tox21 luciferase inhibition in project Tox21 luciferase "
        "inhibition (sample) (registry Tox21 luciferase inhibition (sample))."
    )


def test_the_personal_owner_gets_the_sample_without_naming_them(
    world: World, django_capture_on_commit_callbacks: Any
) -> None:
    from iki_server.setup.models import Installation, PersonalPasskey

    owner = world.users["editor"]  # the personal owner needn't be named an Org Admin here
    other = world.users["org_admin"]
    project = load(for_user=other).project
    assert not ProjectMembership.objects.filter(project=project, user=owner).exists()

    PersonalPasskey.objects.create(installation=Installation.get(), owner=owner, credential=b"k")
    with django_capture_on_commit_callbacks(execute=True):
        add_owner(owner)
    assert ProjectMembership.objects.get(project=project, user=owner).role == ProjectRole.ADMIN
    # Finished once, for the first person: the owner joins, nothing is written again.
    assert len(entries(project)) == 2
    assert AuditEvent.objects.filter(action="samples.loaded").count() == 1

    out = StringIO()
    call_command("load_samples", "--operator", "Ada", stdout=out)
    assert out.getvalue().strip() == (
        "The sample Tox21 luciferase inhibition is already loaded in project Tox21 luciferase "
        "inhibition (sample) (registry Tox21 luciferase inhibition (sample))."
    )


def test_the_performance_seed_names_more_than_99999_copies_apart() -> None:
    """Copies' numbers keep five digits, and take more once they need them."""
    from django.db import connection
    from psycopg import sql

    from iki_server.samples import performance

    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("SELECT {} FROM unnest(%s::int[]) n").format(performance._numbered("PERF-3-")),
            [[1, 99_999, 100_000, 100_001, 1_000_000]],
        )
        assert [name for (name,) in cursor.fetchall()] == [
            "PERF-3-00001",
            "PERF-3-99999",
            "PERF-3-100000",
            "PERF-3-100001",
            "PERF-3-1000000",
        ]
