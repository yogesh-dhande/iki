"""Each project chooses its prep verification (ADR 0240), and its release testing,
stability and omics results' review from their plugins' starters (ADR 0303).

The recipe is checked against its plugin's own manifest. The installed plugins then show
that a project's choice reaches its runs and records, that a Research project issues its
certificate on one reviewer's sign-off, and that a release case opened under one choice
finishes under it after the project changes.
"""

import datetime as dt
import importlib
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from api_client import Api
from django.db import transaction
from django.utils import timezone
from first_party_dependencies import FIRST_PARTY, PLUGINS, ROOT, build_order
from iki_test_plugins import run_output
from org_world import build_world
from scan_fixtures import clean_blob
from test_plugin_migrations import database, django, iki, migrate, sync
from test_signatures import ready, signed

from iki_server.api.entities import _flow_field
from iki_server.entities import services, states
from iki_server.entities.models import Entity
from iki_server.files.models import File
from iki_server.org.models import LabRoleGrant, Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.reviews import pins
from iki_server.runs import catalog, queue, results
from iki_server.runs import services as runs
from iki_server.runs.models import ActionRun, EffectKind, Job, RunEffect
from iki_server.setup import declared_starters, starters
from iki_server.signatures.services import verify
from iki_spec.compute import Binding
from iki_spec.validate import load_plugin

__all__ = ["database"]

PROCEDURES = (starters.PREP_VERIFICATION,)
QC = "iki/qc_release."
SPECIFICATIONS = "iki/qc."
LAB = "iki/lab_roles."
CORE = "iki/core.result_review@1"


@pytest.mark.parametrize("recipe", PROCEDURES, ids=lambda r: r.id)
def test_each_recipe_is_its_plugins_own(recipe: starters.Starter) -> None:
    """Its setting, types and states are declared by the plugin that offers it, its roles
    by that plugin or one it depends on, as lot QA releases a prep's verification (ADR
    0317), and each flow asks for exactly the roles that sign its route."""
    directory = PLUGINS / recipe.plugin.removeprefix("iki/")
    loaded = load_plugin(directory, dependencies=list(FIRST_PARTY[directory]))
    assert loaded.problems == [] and loaded.plugin is not None
    plugin = loaded.plugin
    assert plugin.recipes == {recipe.id: recipe.version}
    assert set(plugin.settings[recipe.setting].values or ()) == set(recipe.flows)
    declared = {
        r.qualified_name
        for d in (directory, *FIRST_PARTY[directory])
        if (other := load_plugin(d, dependencies=list(FIRST_PARTY[d])).plugin) is not None
        and (d == directory or other.name in plugin.dependencies)
        for r in other.roles.values()
    }
    assert recipe.roles.keys() <= declared
    assert recipe.pinned_by is not None and recipe.pinned_by in plugin.types
    for flow, type_name in recipe.flows.items():
        spec = plugin.types[type_name]
        [field] = [_flow_field(f) for f in spec.fields.values() if f.type == "state"]
        route = recipe.flow_states.get(flow) or [s["name"] for s in field["states"]]
        assert set(route) <= {s["name"] for s in field["states"]}
        signers = {
            role
            for state in field["states"]
            if state["name"] in route
            for signature in state["signatures"]
            for role in signature["roles"]
        }
        required = set(recipe.required_roles[flow])
        assert signers <= required, (flow, signers - required)
        assert set(recipe.independent_roles.get(flow, ())) <= required
        # Research is the simpler route: no analyst's submission, nothing to keep
        # independent.
        if flow == "research":
            assert flow not in recipe.independent_roles
            assert required < set(recipe.required_roles["regulated_qc"])
            assert not [r for r in required if r.endswith("analyst")]
        # Record only stays where records start: no state to sign, no one to name.
        if flow == "record_only":
            assert list(route) == [field["initial"]]
            assert required == set() and flow not in recipe.independent_roles


def test_the_installed_procedures_follow_each_projects_choice(
    tmp_path: Path, database: str
) -> None:
    build = tmp_path / "build"
    plugins = build_order(
        PLUGINS / "qc_release",
        PLUGINS / "stability",
        PLUGINS / "proteomics",
        PLUGINS / "sequencing_analysis",
        PLUGINS / "biologics_ms",
        PLUGINS / "plasmid",
        PLUGINS / "small_molecule",
    )
    built = iki("plugin", "build", *plugins, "--output", build, cwd=ROOT)
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(build, database)
    sync(build, database)
    checked = django(
        build,
        database,
        "-c",
        "import django; django.setup(); "
        "from test_review_procedures import exercise_procedures; exercise_procedures()",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def exercise_procedures() -> None:
    sys.path.insert(0, str(PLUGINS / "qc_release" / "scripts"))
    sys.path.insert(0, str(PLUGINS / "qc" / "scripts"))
    actions = importlib.import_module("qc_release")
    specifications = importlib.import_module("qc")
    world = build_world()
    ready(world)
    project, editor, admin = world.project, world.users["editor"], world.users["admin"]
    assert {r.id for r in PROCEDURES} <= starters.installed_starters().keys()
    member = {
        name: project.memberships.get(user=world.users[name]).pk
        for name in ("editor", "runner", "admin")
    }

    def choose(recipe: starters.Starter, flow: str, roles: dict[str, list[str]]) -> None:
        assignments = {role: [member[who] for who in people] for role, people in roles.items()}
        args = (project, recipe.id, recipe.version, flow, assignments)
        plan = starters.preview(*args, by=admin)
        assert starters.apply(*args, by=admin, plan=plan["plan"])["changed"]

    def setting(plugin: str, name: str, where: Project = project) -> Any:
        action = next(a for a in catalog.actions().values() if a.plugin == plugin)
        return runs.plugin_settings(action, where)[name]

    def adopt(qualified: str, flow: str, roles: dict[str, list[str]]) -> None:
        assignments = {
            LAB + role: [member[who] for who in people] for role, people in roles.items()
        }
        args = (project, qualified, "1.0.0", flow, assignments)
        plan = declared_starters.preview(*args, by=admin)
        assert declared_starters.apply(*args, by=admin, plan=plan["plan"])["changed"]

    def pin(where: Project, kind: str) -> tuple[str, str] | None:
        chosen = pins.chosen(where, kind)
        return (chosen.procedure_id, chosen.flow) if chosen is not None else None

    # The deployment's default for release testing is the stricter flow, with its reason.
    declared_starters.set_default(
        world.users["org_admin"],
        QC + "lot_release_testing",
        "1.0.0",
        "regulated_qc",
        slots=None,
        reason="Release testing is GxP work unless a project says otherwise.",
    )
    # A second project chose nothing: the deployment's defaults apply there, and a
    # stability study there has no review procedure until someone chooses one.
    elsewhere = Project.objects.create(team=world.team, name="Stability Lab")
    ProjectMembership.objects.create(project=elsewhere, user=editor, role=ProjectRole.EDITOR)
    assert pin(elsewhere, QC + "ReleaseCase") == (CORE, "regulated_qc")
    assert pin(elsewhere, "iki/stability.Study") is None
    assert setting("iki/plasmid", "verification_flow", elsewhere) == "research"

    # This project's Admin chooses Research for all three. Each asks for its reviewer and
    # no analyst. Release testing's QA approves its specifications, in either flow.
    adopt(QC + "lot_release_testing", "research", {"reviewer": ["runner"], "qa": ["admin"]})
    adopt("iki/stability.stability_study", "research", {"reviewer": ["runner"]})
    choose(
        starters.PREP_VERIFICATION, "research", {"iki/plasmid.verification_reviewer": ["runner"]}
    )
    granted = set(
        LabRoleGrant.objects.filter(membership__project=project).values_list("role", flat=True)
    )
    assert granted == {LAB + "reviewer", LAB + "qa", "iki/plasmid.verification_reviewer"}
    assert pin(project, QC + "ReleaseCase") == (CORE, "research")
    assert pin(project, "iki/stability.Study") == (CORE, "research")
    assert setting("iki/plasmid", "verification_flow") == "research"

    # Omics results follow their plugin's own starter (ADR 0303): core's result review.
    # Proteomics records its search results without sign-off: no one is named, nothing
    # granted. Mass spectrometry chooses Regulated QC, with three different signers.
    adopt("iki/proteomics.search_review", "record_only", {})
    adopt(
        "iki/biologics_ms.ms_review",
        "regulated_qc",
        {"analyst": ["editor"], "reviewer": ["runner"], "qa": ["admin"]},
    )
    adopt("iki/sequencing_analysis.analysis_review", "record_only", {})
    for kind, flow in (
        ("iki/proteomics.ProteomicsResult", "record_only"),
        ("iki/biologics_ms.MSResult", "regulated_qc"),
        ("iki/sequencing_analysis.SequencingAnalysisResult", "record_only"),
    ):
        chosen = pins.chosen(project, kind)
        assert chosen is not None and (chosen.procedure_id, chosen.flow) == (CORE, flow)
        assert pins.chosen(elsewhere, kind) is None
    # Regulated QC still needs its three independent signers.
    with pytest.raises(Refused, match="different people"):
        declared_starters.preview(
            project,
            "iki/biologics_ms.ms_review",
            "1.0.0",
            "regulated_qc",
            {LAB + r: [member["editor"]] for r in ("analyst", "reviewer", "qa")},
            by=admin,
        )

    for environment in (QC + "qc-tools", SPECIFICATIONS + "qc-tools"):
        catalog.compute().bindings[environment] = Binding(
            environment=environment, templates=(("backend-small", 0),)
        )

    def make(kind: str, **values: Any) -> Entity:
        return Entity.objects.get(pk=services.create(editor, kind, project, values).entity.pk)

    def sign(person: str, entity: Entity, state: str, *, field: str = "review") -> None:
        result = signed(world, person, str(entity.pk), state, field=field).signature
        assert result is not None and all(check.ok for check in verify(result))
        entity.refresh_from_db()
        assert states.values_of(entity)[field] == state

    def execute(name: str, entities: Mapping[str, Sequence[UUID]], **params: Any) -> ActionRun:
        # Publishing a specification is iki/qc's; the rest is release testing's.
        prefix, script = (
            (SPECIFICATIONS, specifications) if name == "publish_version" else (QC, actions)
        )
        action = catalog.action(prefix + name)
        assert action is not None
        run = runs.launch(editor, action, project, entities, params, reuse_results=False)
        job = Job.objects.get(run=run)
        job.lease_token, job.lease_expires_at = uuid4(), timezone.now() + queue.LEASE_TTL
        output = run_output(script.ACTIONS[name](queue.payload(job, run)))
        with transaction.atomic():
            results.commit(ActionRun.objects.select_for_update().get(pk=run.pk), output)
        return run

    def made(run: ActionRun, kind: str) -> Entity:
        return RunEffect.objects.get(
            run=run, kind=EffectKind.CREATED, entity__type=QC + kind
        ).entity

    def flow_of(entity: Entity) -> str:
        return str(services.current_values_of([entity])[entity.pk]["review_flow"])

    # PubChem CID 5234 identifies sodium chloride. The specification is the historical USP
    # excerpt the plugin's tests use; the lots and observations are synthetic.
    material = make(
        "iki/small_molecule.Compound",
        name="Sodium chloride",
        smiles="[Na+].[Cl-]",
        inchikey="FAPWRFPIFSIZLT-UHFFFAOYSA-M",
    )
    assert material.entry_id is not None
    schedule = make(SPECIFICATIONS + "SpecificationSchedule", material=str(material.entry_id))
    specification = json.loads(
        (PLUGINS / "qc/tests/data/sodium-chloride-specification.json").read_text()
    )
    version = make(
        SPECIFICATIONS + "SpecificationVersion", schedule=str(schedule.pk), **specification
    )
    sign("admin", version, "approved", field="approval")
    execute("publish_version", {"schedule": [schedule.pk], "version": [version.pk]})
    today = dt.datetime.now(dt.UTC).date().isoformat()
    lot = make(
        "iki/lots.GenericLot", of=str(material.entry_id), unit="mg", lot_number="Research NaCl lot"
    )
    case = made(
        execute("open_release", {"lot": [lot.pk], "schedule": [schedule.pk]}, testing_on=today),
        "ReleaseCase",
    )
    assert flow_of(case) == "research"
    assay, drying = specification["criteria"]

    def observe(criterion: dict[str, Any], value: float, **more: Sequence[UUID]) -> ActionRun:
        params = {key: criterion[key] for key in ("test", "method", "unit")}
        return execute("record_test", {"case": [case.pk], **more}, **params, value=value)

    first = observe(assay, 98.7)
    original, investigation = made(first, "ReleaseTest"), made(first, "ReleaseOOSInvestigation")
    # iki/qc's investigation follows the case its subtype narrows `found_in` to (ADR 0319):
    # it's stamped with the case's procedure and flow, and observed by who recorded the test.
    stamped = services.current_values_of([investigation])[investigation.pk]
    assert (stamped["review_procedure"], stamped["review_flow"]) == (CORE, "research")
    assert str(stamped["observed_by"]) == str(editor.pk)
    assert investigation.hrid.startswith("QOI-")
    evidence = b"Synthetic evidence: the titrant was standardized against the wrong lot."
    attachment = File.objects.create(
        blob=clean_blob(sha256="d" * 64, size=len(evidence), storage_uri="s3://iki/procedures"),
        project=project,
        name="Synthetic investigation.txt",
        media_type="text/plain",
    )
    services.update(
        editor,
        investigation,
        {
            "resolution": "invalidated",
            "findings": "Synthetic example: the titrant was standardized incorrectly.",
            "evidence": str(attachment.pk),
        },
        expected_revision=investigation.revision,
    )
    result = signed(
        world, "runner", str(investigation.pk), "signed_off", field="review", reason="Assigned"
    ).signature
    assert result is not None
    repeat = made(
        observe(assay, 99.8, repeat_of=[original.pk], investigation=[investigation.pk]),
        "ReleaseTest",
    )
    moisture = made(observe(drying, 0.3), "ReleaseTest")

    # The project now chooses Regulated QC, with three different signers. The open case
    # keeps Research: its certificate is a research certificate, not refused for the switch.
    adopt(
        QC + "lot_release_testing",
        "regulated_qc",
        {"analyst": ["editor"], "reviewer": ["runner"], "qa": ["admin"]},
    )
    assert pin(project, QC + "ReleaseCase") == (CORE, "regulated_qc")
    certificate = made(
        execute(
            "prepare_certificate",
            {
                "case": [case.pk],
                "tests": [original.pk, repeat.pk, moisture.pk],
                "investigations": [investigation.pk],
            },
        ),
        "ReleaseCertificate",
    )
    assert flow_of(certificate) == "research"
    assert certificate.hrid.startswith("QCA-")
    sign("runner", certificate, "signed_off")
    # Its certificate of analysis is issued under the research procedure too.
    coa = made(
        execute("issue_certificate", {"certificate": [certificate.pk]}), "CertificateOfAnalysis"
    )
    assert flow_of(coa) == "research"
    sign("runner", coa, "signed_off")
    issued = Api(world.browser("viewer")).get(
        f"/entities/{coa.pk}/export", format="signed-report-json"
    )
    assert issued.status_code == 200, issued.content
    assert len(issued.json()["signatures"]) == 1

    # A case opened now is regulated.
    second = make(
        "iki/lots.GenericLot", of=str(material.entry_id), unit="mg", lot_number="QC NaCl lot"
    )
    regulated = made(
        execute("open_release", {"lot": [second.pk], "schedule": [schedule.pk]}, testing_on=today),
        "ReleaseCase",
    )
    assert flow_of(regulated) == "regulated_qc"
    assert flow_of(case) == "research"
    # The other project still follows the deployment's default.
    assert pin(elsewhere, QC + "ReleaseCase") == (CORE, "regulated_qc")
