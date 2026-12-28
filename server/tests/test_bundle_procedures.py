"""The review procedure a record is pinned to moves with it in its bundle (ADR 0378): one the
lab composed in the app goes whole, with who composed it, when and why, and the project's
choices of it; a plugin's goes by name, for its plugin installs it.

The QC lab's stability study measures each pull's purity by SEC. Its Admin composed the
study's release in the app: the analyst submits, then QA approves, with no separate
review step (SOP-QC-044). A purity check of the 6-month pull, submitted but not yet
approved, moves to the institute's Iki and is approved there under the same procedure.
"""

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from org_world import World
from test_api_entities import api_as, create
from test_bundle_imports import SOURCE, applied, bundle_of, upload, world
from test_review_compositions import read, regulated, save
from test_review_pins import BINDING, CORE, LAB, PURITY, chosen, pin
from test_signatures import ready, second_factor_provider, signed
from test_states import ANALYST, QA, REVIEWER, roles

from iki_server.audit.models import AuditEvent
from iki_server.bundles import members
from iki_server.entities import states
from iki_server.entities.models import Entity
from iki_server.org import permissions
from iki_server.org import services as org
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.reviews import choices, pins, sync
from iki_server.reviews.models import Choice, Composition, Flow, FlowState, Procedure
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db
__all__ = ["world"]

SOP = "SOP-QC-044 rev B: stability pulls are approved by QA straight after the analyst submits"
#: The 6-month pull at 25 °C / 60% RH, by SEC.
PULL = {"purity": 97.4}


def stability_release(world: World) -> str:
    """The study's release, composed in the app from core's Regulated QC: the analyst
    submits, then QA approves. Returns its qualified name."""
    regulated(world)
    draft = read(world)["draft"]
    steps = [dict(s) for s in draft["steps"] if s["key"] != "reviewed"]
    steps[-1]["apart_from"] = ["submitted"]
    saved = save(world, {**draft, "label": "Stability release", "steps": steps}, reason=SOP)
    assert saved.status_code == 200, saved.content
    qualified: str = saved.json()["current"]["procedure"]
    return qualified


def submitted_pull(world: World, values: dict[str, Any] | None = None) -> Entity:
    """A purity check of a stability pull, signed and submitted by its analyst."""
    answer = create(api_as(world, "editor"), world.project, values or PULL, PURITY)
    assert answer.status_code == 201, answer.content
    ref = answer.json()["id"]
    signed(world, "editor", ref, "submitted", field="review")
    return Entity.objects.get(pk=ref)


def site_b(world: World, name: str = "Stability QC, Site B") -> Project:
    """The institute's project the study moves to: the analyst and QA hold their roles."""
    target = Project.objects.create(team=world.team, name=name)
    for principal, role, held in (
        ("admin", ProjectRole.ADMIN, {QA}),
        ("editor", ProjectRole.EDITOR, {ANALYST}),
        ("viewer", ProjectRole.VIEWER, {REVIEWER}),
    ):
        grant = ProjectMembership.objects.create(
            project=target, user=world.users[principal], role=role
        )
        org.set_lab_roles(grant, held, by=world.users["admin"])
        permissions.forget(world.users[principal])
    ready(world, second_factor_provider())
    return target


def review_of(entity_id: Any) -> str:
    return str(states.values_of(Entity.objects.get(pk=entity_id))["review"])


@contextlib.contextmanager
def before_procedures() -> Iterator[None]:
    """Bundles made inside are as Iki made them before they carried review procedures."""
    registered = members.registered
    members.registered = lambda: [m for m in registered() if m.name != "procedures"]
    try:
        yield
    finally:
        members.registered = registered


def test_a_record_mid_review_arrives_with_its_procedure_and_goes_on(
    world: World, tmp_path: Path
) -> None:
    there: dict[str, Any] = {}

    def at_lab_a() -> list[Any]:
        qualified = stability_release(world)
        record = submitted_pull(world)
        composition = Composition.objects.get(procedure_id=qualified)
        procedure = Procedure.objects.get(qualified=qualified)
        there.update(
            qualified=qualified,
            record=str(record.pk),
            digest=procedure.digest,
            composed_at=composition.composed_at,
            chosen_at=Choice.objects.get(procedure_id=qualified).chosen_at,
            binding=composition.binding,
        )
        return [record]

    path = bundle_of(world, tmp_path, at_lab_a, source=SOURCE)
    qualified = there["qualified"]
    bundle = reading.read(path, {}, limit=1024**3)
    # The release goes whole; core's Regulated QC, which it was composed from, is core's.
    [line] = bundle.lines("procedures.ndjson")
    assert bundle.manifest["counts"]["procedures"] == 1
    assert (line["qualified"], line["digest"], line["label"]) == (
        qualified,
        there["digest"],
        "Result review",
    )
    assert line["composition"]["based_on"] == CORE and not line["composition"]["based_on_app"]
    assert line["composition"]["reason"] == SOP
    assert [c["superseded_at"] for c in line["choices"]] == [None]
    assert not Procedure.objects.filter(qualified=qualified).exists()

    target = site_b(world)
    api = Api(world.browser("admin"))
    made = upload(api, target, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    section = made["plan"]["sections"]["procedures"]
    assert [(p["procedure"], p["owner"], p["action"]) for p in section["procedures"]] == [
        (qualified, "app", "install")
    ]
    [composition] = section["compositions"]
    assert (composition["label"], composition["type_label"], composition["version"]) == (
        "Result review",
        "Purity check",
        1,
    )
    [choice] = section["choices"]
    assert (choice["type_label"], choice["flow_label"], choice["arrives"]) == (
        "Purity check",
        "Stability release",
        "current",
    )
    done = applied(api, made, reason="The stability study moves to the institute's Iki")
    assert done["state"] == "applied", done

    # The procedure as it was composed: same name, same digest.
    installed = Procedure.objects.get(qualified=qualified)
    assert installed.digest == there["digest"]
    assert list(Flow.objects.filter(procedure=installed).values_list("label", flat=True)) == [
        "Stability release"
    ]
    assert pins.installed(qualified).states.keys() >= {"submitted", "released"}
    # Its composition is the project's here, by its author there, at that time, imported.
    kept = Composition.objects.get(procedure_id=qualified)
    assert (kept.project, kept.version, kept.reason) == (target, 1, SOP)
    assert kept.composed_by == world.users["admin"]
    assert kept.composed_at == there["composed_at"]
    assert str(kept.bundle_import_id) == done["id"]
    assert kept.binding == there["binding"]
    # Its editor says so: imported from Lab A, by that import, which only its Admin opens.
    stages = f"/review-compositions/{PURITY}?project={target.pk}"
    shown = api.get(stages).json()
    [version] = shown["versions"]
    assert (version["version"], version["reason"]) == (1, SOP)
    assert version["imported_from"] == {
        "deployment": SOURCE,
        "bundle_import": done["id"],
        "project_slug": target.slug,
    }
    assert shown["current"]["composed"]["imported_from"] == version["imported_from"]
    [seen] = api_as(world, "viewer").get(stages).json()["versions"]
    assert seen["imported_from"] == {
        "deployment": SOURCE,
        "bundle_import": None,
        "project_slug": None,
    }
    # The project here had no choice, so the study's is current, as chosen there.
    current = pins.chosen(target, PURITY)
    assert current is not None and current.procedure_id == qualified
    assert (current.chosen_by, current.chosen_at) == (world.users["admin"], there["chosen_at"])
    event = AuditEvent.objects.get(action="bundle.imported")
    assert event.data["procedures"] == {
        "installed": 1,
        "compositions": 1,
        "choices": 1,
        "current": 1,
    }

    # The pull is where it was: submitted, pinned to the release, and QA approves it here.
    record = there["record"]
    assert pin(record) == (qualified, "regulated_qc")
    shown = api_as(world, "admin").get(f"/entities/{record}").json()
    assert shown["values"]["review"] == "submitted"
    signed(world, "admin", record, "released", field="review")
    assert review_of(record) == "released"
    # New purity checks here follow the release too.
    pull = create(api_as(world, "editor"), target, {**PULL, "purity": 96.9}, PURITY)
    assert pull.status_code == 201, pull.content
    assert pin(pull.json()["id"]) == (qualified, "regulated_qc")


def test_a_project_that_chose_already_keeps_its_choice(world: World, tmp_path: Path) -> None:
    there: dict[str, str] = {}

    def at_lab_a() -> list[Any]:
        there["qualified"] = stability_release(world)
        return [submitted_pull(world)]

    path = bundle_of(world, tmp_path, at_lab_a, source=SOURCE)
    target = site_b(world)
    # Site B reviews its purity checks under core's Regulated QC already.
    choices.choose(
        world.users["admin"],
        project=target,
        type_name=PURITY,
        procedure=CORE,
        flow="regulated_qc",
        binding=BINDING,
        reason="Site B's QC follows SOP-QC-031",
    )
    api = Api(world.browser("admin"))
    made = upload(api, target, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    [choice] = made["plan"]["sections"]["procedures"]["choices"]
    assert choice["was_current"] and choice["arrives"] == "superseded"
    assert choice["why"] == (
        "Stability QC, Site B chooses Result review version 1 for Purity check already, which "
        "new Purity check records here still follow: this choice arrives superseded, as of "
        "the import."
    )
    done = applied(api, made)
    assert done["state"] == "applied", done

    imported = Choice.objects.get(project=target, procedure_id=there["qualified"])
    assert imported.superseded_at is not None
    assert pins.chosen(target, PURITY).procedure_id == CORE  # type: ignore[union-attr]
    pull = create(api_as(world, "editor"), target, PULL, PURITY)
    assert pull.status_code == 201, pull.content
    assert pin(pull.json()["id"]) == (CORE, "regulated_qc")
    # The record that came keeps its procedure, played as the study's choice bound it.
    [record] = Entity.objects.filter(owner_project=target, type=PURITY).exclude(
        pk=pull.json()["id"]
    )
    assert pin(str(record.pk)) == (there["qualified"], "regulated_qc")
    assert pins.binding(target.pk, PURITY, there["qualified"]) == imported.binding
    signed(world, "admin", str(record.pk), "released", field="review")
    assert review_of(record.pk) == "released"


def test_a_version_here_by_the_same_name_with_other_stages_is_a_conflict(
    world: World, tmp_path: Path
) -> None:
    there: dict[str, str] = {}

    def at_lab_a() -> list[Any]:
        there["qualified"] = stability_release(world)
        return [submitted_pull(world)]

    path = bundle_of(world, tmp_path, at_lab_a, source=SOURCE)
    # Here, the same project composed its own first version: it renamed core's flow.
    regulated(world)
    draft = read(world)["draft"]
    saved = save(world, {**draft, "label": "Regulated QC (SOP-QC-031)"})
    assert saved.status_code == 200, saved.content
    assert saved.json()["current"]["procedure"] == there["qualified"]
    mine = Procedure.objects.get(qualified=there["qualified"])

    made = upload(Api(world.browser("admin")), world.project, path)
    assert not made["plan"]["applicable"]
    assert (
        f"The review procedure Result review version 1 ({there['qualified']}) is installed "
        "here already, with other stages than the bundle's. Records are pinned to it by that "
        "name, and an installed version never changes: import into a deployment that hasn't "
        "one by this name, or export the bundle without the records reviewed under it."
    ) in made["plan"]["problems"]
    actions = {
        p["procedure"]: p["action"] for p in made["plan"]["sections"]["procedures"]["procedures"]
    }
    assert actions[there["qualified"]] == "conflict"
    assert Procedure.objects.get(qualified=there["qualified"]).digest == mine.digest


def test_a_record_under_a_plugin_procedure_not_deployed_here_is_a_problem(
    world: World, tmp_path: Path
) -> None:
    hrid: list[str] = []

    def at_lab_a() -> list[Any]:
        # Lab A's own two-person SOP, from its release of the acme/protein plugin.
        ready(world, second_factor_provider())
        roles(world, editor=(ANALYST,), admin=(QA,))
        chosen(world, "two_person", procedure=LAB, binding={"analyst": ANALYST, "checker": QA})
        record = submitted_pull(world)
        hrid.append(record.hrid)
        return [record]

    path = bundle_of(world, tmp_path, at_lab_a, source=SOURCE)
    # This deployment runs a release of acme/protein from before the SOP was declared.
    FlowState.objects.filter(procedure_id=LAB).delete()
    Flow.objects.filter(procedure_id=LAB).delete()
    Procedure.objects.filter(qualified=LAB).delete()
    release = next(
        p["version"]
        for p in reading.read(path, {}, limit=1024**3).manifest["plugins"]
        if p["name"] == "acme/protein"
    )
    made = upload(Api(world.browser("admin")), site_b(world), path)
    assert made["state"] == "planned", made
    assert not made["plan"]["applicable"]
    assert (
        f"{hrid[0]} is reviewed under Two-person release (SOP-QC-007) version 1 ({LAB}), "
        "which isn't "
        f"installed here: deploy acme/protein {release}, then plan the import again."
    ) in made["plan"]["problems"]
    # The bundle carries the SOP's definition, to be read, never to install (ADR 0415).
    [line] = [
        line
        for line in reading.read(path, {}, limit=1024**3).lines("procedures.ndjson")
        if line["qualified"] == LAB
    ]
    assert line["definition"]["label"] == "Two-person release (SOP-QC-007)"
    assert not Procedure.objects.filter(qualified=LAB).exists()


def test_a_definition_that_isnt_its_digest_is_refused(world: World, tmp_path: Path) -> None:
    def tampered() -> list[Any]:
        qualified = stability_release(world)
        record = submitted_pull(world)
        # Edited in Lab A's database, not composed: QA's approval needn't be apart any more.
        row = Procedure.objects.get(qualified=qualified)
        definition = dict(row.definition)
        released = dict(definition["states"]["released"])
        released["independent_of"] = []
        definition["states"] = {**definition["states"], "released": released}
        Procedure.objects.filter(pk=qualified).update(definition=definition)
        return [record]

    path = bundle_of(world, tmp_path, tampered, source=SOURCE)
    made = upload(Api(world.browser("admin")), site_b(world), path)
    assert made["state"] == "refused", made
    assert "isn't the one its digest names" in made["error"]
    assert not Composition.objects.exists()


def test_a_bundle_made_before_procedures_went_still_applies(world: World, tmp_path: Path) -> None:
    def under_core() -> list[Any]:
        chosen(world, "regulated_qc")
        ready(world, second_factor_provider())
        roles(world, editor=(ANALYST,), viewer=(REVIEWER,), admin=(QA,))
        return [submitted_pull(world)]

    with before_procedures():
        path = bundle_of(world, tmp_path, under_core, source=SOURCE)
    bundle = reading.read(path, {}, limit=1024**3)
    assert "procedures" not in bundle.manifest["counts"]
    target = site_b(world)
    api = Api(world.browser("admin"))
    made = upload(api, target, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    assert made["plan"]["sections"]["procedures"]["procedures"] == []
    assert applied(api, made)["state"] == "applied"
    [record] = Entity.objects.filter(owner_project=target, type=PURITY)
    assert pin(str(record.pk)) == (CORE, "regulated_qc")
    assert review_of(record.pk) == "submitted"


def test_an_older_bundle_of_a_record_under_a_composed_procedure_says_so(
    world: World, tmp_path: Path
) -> None:
    hrid: list[str] = []
    there: dict[str, str] = {}

    def at_lab_a() -> list[Any]:
        there["qualified"] = stability_release(world)
        record = submitted_pull(world)
        hrid.append(record.hrid)
        return [record]

    with before_procedures():
        path = bundle_of(world, tmp_path, at_lab_a, source=SOURCE)
    made = upload(Api(world.browser("admin")), site_b(world), path)
    assert made["state"] == "planned", made
    assert (
        f"{hrid[0]} is reviewed under {there['qualified']}, which was composed in the app "
        "where the bundle is from, and the bundle doesn't carry it: export it again with a "
        "release of Iki that carries review procedures."
    ) in made["plan"]["problems"]


def test_a_whole_project_brings_its_choices_of_plugin_procedures_by_name(
    world: World, tmp_path: Path
) -> None:
    there: dict[str, Any] = {}

    def the_study() -> Any:
        there["qualified"] = stability_release(world)
        submitted_pull(world)
        there["core"] = Choice.objects.get(project=world.project, procedure_id=CORE)
        return None  # the whole project

    path = bundle_of(world, tmp_path, the_study, source=SOURCE)
    lines = {
        line["qualified"]: line
        for line in reading.read(path, {}, limit=1024**3).lines("procedures.ndjson")
    }
    # Core's Regulated QC, chosen before the release was composed, goes by name and digest,
    # with its definition to be read (ADR 0415): core installs it, never the bundle.
    core = lines[CORE]
    installed = Procedure.objects.get(qualified=CORE)
    assert core["definition"] == installed.definition and core["composition"] is None
    assert core["digest"] == installed.digest == sync.digest(core["definition"])
    [was] = core["choices"]
    assert was["flow"] == "regulated_qc" and was["superseded_at"] is not None

    target = site_b(world)
    api = Api(world.browser("admin"))
    made = upload(api, target, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    arrives = {
        (c["procedure"], c["arrives"]) for c in made["plan"]["sections"]["procedures"]["choices"]
    }
    assert arrives == {(CORE, "superseded"), (there["qualified"], "current")}
    assert applied(api, made)["state"] == "applied"
    kept = Choice.objects.get(project=target, procedure_id=CORE)
    assert (kept.chosen_at, kept.superseded_at) == (
        there["core"].chosen_at,
        there["core"].superseded_at,
    )
    assert pins.chosen(target, PURITY).procedure_id == there["qualified"]  # type: ignore[union-attr]
