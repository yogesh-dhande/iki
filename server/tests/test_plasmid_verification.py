"""A physical prep's archived evidence and signed decision through the installed plugin, under
the review procedure its project chose when it was recorded (ADR 0302)."""

import runpy
import shutil
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied
from first_party_dependencies import FIRST_PARTY, PLUGINS, ROOT, build_order, withs
from org_world import build_world
from test_api_entities import api_as
from test_plugin_migrations import database, git, iki, migrate, orm, sync, upgrade
from test_signatures import begin, ready, second_factor_provider, signed, standing
from test_states import roles

from iki_server.audit.models import AuditEvent
from iki_server.entities import access, checking, pipeline, services, states
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import shape, to_json
from iki_server.files.models import Blob, File
from iki_server.org.services import Refused
from iki_server.reviews import choices, pins
from iki_server.runs import calculations, catalog
from iki_server.runs.models import ActionRun, Recalculation
from iki_spec import rules as cel

__all__ = ["database"]

PLASMID = PLUGINS / "plasmid"
TYPE = "iki/plasmid.PlasmidVerification"
CORE = "iki/core.result_review@1"


def verification_archive() -> Any:
    """The verification script's archive, imported as the worker runs it: from its
    scripts directory, beside the action helper."""
    scripts = str(PLASMID / "scripts")
    sys.path.insert(0, scripts)
    try:
        return runpy.run_path(str(PLASMID / "scripts" / "verification.py"))["archive"]
    finally:
        sys.path.remove(scripts)


def test_pinned_subtype_fields_stay_with_their_own_evidence() -> None:
    base = {"type": "object", "label": "Alignment", "fields": {"verdict": {"type": "string"}}}
    variables = cel.rule_variables(
        {"type": "object", "label": "Verification", "fields": {"alignment": base}}
    )
    when = '"agreement" in dyn(record.alignment) && dyn(record.alignment).agreement == "differs"'
    contexts = [
        {"record": {"alignment": {"verdict": None, **extra}}}
        for extra in (
            {"agreement": "differs"},
            {},
            {"agreement": "matches"},
            {"agreement": "differs"},
        )
    ]
    evaluated = checking.evaluate_pinned(
        variables, [(when, cel.CONDITION)], contexts, (("alignment", "alignment_revision"),)
    )
    assert [row[0].value for row in evaluated] == [True, False, False, True]
    ordinary = checking.evaluate_pinned(variables, [(when, cel.CONDITION)], contexts, ())
    assert [row[0].value for row in ordinary] == [False] * len(contexts)


def test_marked_plasmid_samples_upgrade_from_the_initial_schema(
    tmp_path: Path, _postgres_url: str
) -> None:
    source = ROOT / "plugins" / "plasmid_sequencing"
    plugin = tmp_path / "plasmid_sequencing"
    shutil.copytree(source, plugin)
    dependencies = [
        shutil.copytree(directory, tmp_path / directory.name) for directory in FIRST_PARTY[source]
    ]
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "Initial schema")
    checked = upgrade(plugin, _postgres_url, *withs(tuple(dependencies)), "-k", "none")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "Using fixtures marked upgrade in the earlier plugin" in checked.stdout
    assert "rolled back: the samples have their values" in checked.stdout


def test_prep_evidence_is_pinned_and_signed_under_its_recorded_flow(
    tmp_path: Path, database: str
) -> None:
    build = tmp_path / "build"
    sequencing = ROOT / "plugins" / "plasmid_sequencing"
    compiled = iki(
        "plugin", "build", *build_order(PLASMID, sequencing), "--output", build, cwd=ROOT
    )
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    migrate(build, database)
    sync(build, database)
    orm(
        build,
        database,
        """
        from test_plasmid_verification import exercise_review
        exercise_review(blob)
        result = {}
        """,
    )


def test_a_whole_plasmid_verification_reads_its_alignments_verdict() -> None:
    """A whole-plasmid result's verdict is its one classification (core Alignment's), so a
    match recorded over one that differs needs a reason."""
    archive = verification_archive()
    plasmid = {"id": "record", "revision": 1, "values": {"sequence": "reference"}}
    prep = {"id": "prep", "values": {"plasmid": "entry"}, "included": {"plasmid": [plasmid]}}
    alignment = {
        "id": "alignment",
        "revision": 4,
        "type": "iki/plasmid_sequencing.WholePlasmidAlignment",
        "values": {
            "verdict": "differs",
            "reference": "reference",
            "aligned": "file",
        },
    }
    run: dict[str, Any] = {
        "inputs": {"prep": [prep], "alignment": [alignment]},
        "params": {"outcome": "match"},
        "files": {"file": {"size": 100}},
    }
    with pytest.raises(ValueError, match="Give a reason"):
        archive(run)
    run["params"]["override_reason"] = "Independent review resolved the discrepancy."
    [verification] = archive(run)["creates"]
    assert verification["values"]["alignment_revision"] == 4


def snapshot(entity: Entity) -> dict[str, Any]:
    """The action input's JSON projection at a particular record revision."""
    fields = shape(entity.type).fields()
    values = services.values_at(entity, entity.revision)
    return {
        "id": str(entity.pk),
        "hrid": entity.hrid,
        "type": entity.type,
        "revision": entity.revision,
        "values": {name: to_json(fields[name], value) for name, value in values.items()},
    }


def exercise_review(blob: Blob) -> None:
    world = build_world()
    ready(world, second_factor_provider())
    analyst_role = "iki/plasmid.verification_analyst"
    reviewer_role = "iki/plasmid.verification_reviewer"
    qa_role = "iki/lots.qa"
    roles(
        world,
        editor=(analyst_role, reviewer_role, qa_role),
        admin=(reviewer_role, qa_role),
        viewer=(qa_role,),
    )
    analyst = world.users["editor"]
    reviewer = world.users["admin"]
    archive = verification_archive()

    def choose(flow: str) -> None:
        """The project's Admin chooses how its new verifications are reviewed, as the Plasmid
        prep verification starter binds its parts."""
        choices.choose(
            reviewer,
            project=world.project,
            type_name=TYPE,
            procedure=CORE,
            flow=flow,
            binding={"analyst": analyst_role, "reviewer": reviewer_role, "qa": qa_role},
        )

    def create(kind: str, values: dict[str, Any], *, by_run: bool = False) -> Entity:
        entity = services.create(analyst, kind, world.project, values, by_run=by_run).entity
        assert isinstance(entity, Entity)
        return entity

    def edit(entity: Entity, values: dict[str, Any], *, correction: bool = False) -> None:
        entity.refresh_from_db()
        services.update(
            analyst,
            entity,
            values,
            expected_revision=entity.revision,
            allow_correction=correction,
            reason="Corrected interpretation of the evidence" if correction else "",
        )

    # Synthetic short reference strings distinguish two registry entries.
    dna, other_dna = (
        create("iki/dna.DNASequence", {"bases": bases, "topology": "circular"})
        for bases in ("AAGGCCC", "CTTTACGA")
    )
    plasmid, other_plasmid = (
        create("iki/plasmid.Plasmid", {"sequence": str(ref.entry_id)}) for ref in (dna, other_dna)
    )
    # An external source may have no recorded route. Where several routes produced an
    # entry, the project's record can link the specific assembly its material came from.
    source = {"backbone": str(dna.pk), "method": "gibson"}
    routes = [
        create("iki/plasmid.Assembly", source | {"product": str(other_dna.pk)}) for _ in range(2)
    ]
    for route in routes:
        edit(other_plasmid, {"source_assembly": str(route.pk)})
        assert services.current_values_of([other_plasmid])[other_plasmid.pk]["source_assembly"] == (
            route.pk
        )
    for product in ({}, {"product": str(dna.pk)}):
        wrong = create("iki/plasmid.Assembly", source | product)
        with pytest.raises(services.Invalid) as mismatch:
            edit(other_plasmid, {"source_assembly": str(wrong.pk)})
        assert "source_assembly" in mismatch.value.errors

    checked = create(
        "iki/plasmid.Assembly",
        source
        | {
            "product": str(dna.pk),
            "matches_product": True,
            "simulated_length": 7,
            "simulated_topology": "circular",
        },
        by_run=True,
    )
    with patch.object(catalog, "availability", return_value=catalog.Availability(True)):
        edit(checked, {"product": str(other_dna.pk)})
    latest = services.current_values_of([checked])[checked.pk]
    assert latest["matches_product"] is None
    assert latest["simulated_length"] is None and latest["simulated_topology"] is None

    # The comparison is a calculation (ADR 0310): the edit cleared it, and it's worked out
    # again as the analyst who made the edit.
    check = "iki/plasmid.check_assembly"
    flag = Recalculation.objects.select_related("run").get(action=check, entity=checked)
    assert flag.run is not None, flag.why
    assert flag.run.requested_by == analyst and flag.run.via == "calculation"
    assert latest["verification_note"] == pipeline.RECHECK_NOTE

    # Resolve the actual pinned references under the editor's permissions.
    visible = access.visible

    def hide_evidence(user: Any) -> Any:
        assert user == analyst
        return visible(user).exclude(pk=dna.pk)

    with (
        patch.object(catalog, "availability", return_value=catalog.Availability(True)),
        patch.object(access, "visible", side_effect=hide_evidence),
    ):
        edit(checked, {"method": "gateway_bp"})
    current = services.current_values_of([checked])[checked.pk]
    assert current["matches_product"] is None
    assert current["verification_note"] == pipeline.RECHECK_NOTE
    waiting = Recalculation.objects.get(pk=flag.pk)
    assert waiting.run is None and "backbone" in waiting.why

    # On a reopened record, the recheck's clearing is the edit's own revision, with the
    # operator's explanation: nothing is written after it.
    reopened = routes[0]
    Entity.objects.filter(pk=reopened.pk).update(has_been_locked=True)
    explanation = "Correct the reference on the reopened record"
    with patch.object(catalog, "availability", return_value=catalog.Availability(True)):
        saved = services.update(
            analyst,
            reopened,
            {"product": str(dna.pk)},
            expected_revision=reopened.revision,
            reason=explanation,
            by_run=True,
        )
    assert saved.revision is not None
    assert (saved.revision.via, saved.revision.reason) == ("run", explanation)
    assert not Revision.objects.filter(entity=reopened, number__gt=saved.revision.number)
    assert Recalculation.objects.filter(entity=reopened, action=check).exists()

    with pytest.raises(PermissionDenied):
        calculations.disable(
            analyst, world.project, check, reason="Manual verification.", expected=None
        )
    with pytest.raises(Refused):
        calculations.disable(reviewer, world.project, check, reason="  ", expected=None)
    reason = "Manual review during instrument maintenance."
    calculations.disable(reviewer, world.project, check, reason=reason, expected=None)
    event = AuditEvent.objects.get(action="calculation.disabled", project=world.project)
    assert event.actor == reviewer and event.data["reason"] == reason
    checked.refresh_from_db()
    services.update(
        analyst, checked, {"matches_product": True}, by_run=True, expected_revision=checked.revision
    )
    runs = ActionRun.objects.filter(action=check).count()
    # Off, an edit still clears the comparison, and nothing runs it.
    edit(checked, {"method": "gateway_lr"})
    assert services.current_values_of([checked])[checked.pk]["matches_product"] is None
    assert ActionRun.objects.filter(action=check).count() == runs
    off = Recalculation.objects.get(pk=flag.pk)
    assert off.run is None and off.why == f"It's turned off in {world.project.name}: {reason}"

    prep = create("iki/plasmid.PlasmidPrep", {"plasmid": str(plasmid.entry_id)})
    aligned = File.objects.create(
        blob=blob, name="alignment.fa", media_type="text/plain", project=world.project
    )
    report = File.objects.create(
        blob=blob, name="review.pdf", media_type="application/pdf", project=world.project
    )
    alignment, wrong_alignment = (
        create(
            "iki/core.Alignment",
            {
                "name": "Synthetic alignment",
                "reference": str(ref.entry_id),
                "aligned": str(aligned.pk),
                "verdict": "differs",
            },
            by_run=True,
        )
        for ref in (dna, other_dna)
    )
    files = {
        str(f.pk): {"name": f.name, "media_type": f.media_type, "size": f.blob.size}
        for f in (aligned, report)
    }
    pinned_prep = snapshot(prep) | {"included": {"plasmid": [snapshot(plasmid)]}}

    def values(evidence: Entity | None, reason: str = "") -> dict[str, Any]:
        params = {"outcome": "match", "override_reason": reason}
        inputs = {"prep": [pinned_prep]}
        if evidence is None:
            params["report"] = str(report.pk)
        else:
            inputs["alignment"] = [snapshot(evidence)]
            params["notes"] = (
                "The reviewer inspected the aligned file against the pinned reference."
            )
        output = archive(
            {
                "inputs": inputs,
                "params": params,
                "files": files,
            }
        )
        [record] = output["creates"]
        assert record["type"] == TYPE
        result: dict[str, Any] = record["values"]
        return result

    research_values = values(None)
    override_reason = "Independent review of the second report resolved the discrepancy."
    qc_values = values(alignment, override_reason)
    assert research_values["report"] == str(report.pk)
    # The action records the evidence; the server pins the review procedure.
    assert not {"review_procedure", "review_flow"} & (research_values.keys() | qc_values.keys())
    assert qc_values["plasmid_record_id"] == str(plasmid.pk)
    assert qc_values["plasmid_revision"] == plasmid.revision
    assert qc_values["alignment_revision"] == alignment.revision

    imported = {
        "name": "Imported alignment",
        "reference": str(dna.entry_id),
        "aligned": str(aligned.pk),
    }
    with pytest.raises(services.Invalid) as manual_verdict:
        create("iki/core.Alignment", imported | {"verdict": "matches"})
    assert "verdict" in manual_verdict.value.errors
    assert values(create("iki/core.Alignment", imported))["outcome"] == "match"

    whole_type = "iki/plasmid_sequencing.WholePlasmidAlignment"
    consensus = File.objects.create(
        blob=blob, name="consensus.fa", media_type="chemical/seq-na-fasta", project=world.project
    )
    whole = imported | {
        "plasmid": str(plasmid.entry_id),
        "source": "consensus",
        "consensus_given": str(aligned.pk),
        "sample": str(prep.pk),
        "consensus_caller": "supplied",
    }
    with pytest.raises(services.Invalid) as manual_caller:
        create(whole_type, whole)
    assert "consensus_caller" in manual_caller.value.errors
    comparison = whole | {
        "plasmid_record_id": str(plasmid.pk),
        "plasmid_revision": plasmid.revision,
        "reference_length": 7,
        "consensus": str(consensus.pk),
        "called_percent": 0.0,
        "verdict": "incomplete",
    }
    for field in (
        "plasmid_record_id",
        "plasmid_revision",
        "reference_length",
        "consensus",
        "called_percent",
        "consensus_caller",
        "verdict",
    ):
        with pytest.raises(services.Invalid):
            create(
                whole_type,
                {name: value for name, value in comparison.items() if name != field},
                by_run=True,
            )
    # A supplied consensus can't claim the plugin's caller, or carry its read evidence.
    with pytest.raises(services.Invalid) as wrong_caller:
        create(whole_type, comparison | {"consensus_caller": "iki_majority_1"}, by_run=True)
    assert "consensus_caller" in wrong_caller.value.errors
    with pytest.raises(services.Invalid):
        create(whole_type, comparison | {"reads_total": 41}, by_run=True)
    run = create("iki/sequencing.SequencingRun", {"name": "Fixture", "instrument_model": "Fixture"})
    library = create(
        "iki/sequencing.SequencingLibrary",
        {"name": "Fixture", "sample": str(prep.pk), "strategy": "fixture"},
    )
    read_set = create(
        "iki/sequencing.ReadSet",
        {"run": str(run.pk), "library": str(library.pk), "read_1": str(aligned.pk)},
    )
    called = {
        "consensus_caller": "iki_majority_1",
        "platform": "nanopore",
        "min_depth": 10,
        "mean_depth": 35.9,
        "least_depth": 0,
        "reads_total": 41,
        "reads_aligned": 37,
        "polishing_rounds": 2,
    }
    reads = comparison | called | {"source": "reads", "read_set": str(read_set.pk)}
    reads["consensus_given"] = None
    with pytest.raises(services.Invalid) as uncalled:
        create(
            whole_type,
            reads | {"read_set_revision": read_set.revision, "polishing_rounds": None},
            by_run=True,
        )
    assert "polishing_rounds" in uncalled.value.errors
    with pytest.raises(services.Invalid) as no_revision:
        create(whole_type, reads, by_run=True)
    assert "read_set_revision" in no_revision.value.errors
    create(whole_type, reads | {"read_set_revision": read_set.revision}, by_run=True)

    whole_alignment = create(whole_type, comparison, by_run=True)
    bound = values(whole_alignment, override_reason)
    # Until the project's Admin chooses how they're reviewed, or the deployment has a
    # default, the project can't record verifications: no plugin default chooses for it.
    assert pins.chosen(world.project, TYPE) is None
    with pytest.raises(pins.ProcedureNotChosen, match="no review procedure in"):
        create(TYPE, bound, by_run=True)
    choose("regulated_qc")
    api = api_as(world)
    action = "/actions/iki/plasmid.record_plasmid_verification"
    with patch.object(catalog, "availability", return_value=catalog.Availability(True)):
        assert api.get(action).json()["has_launch_checks"] is True
        payload = {
            "project": str(world.project.pk),
            "inputs": {"prep": str(prep.pk), "alignment": str(alignment.pk)},
            "params": {"outcome": "match"},
        }
        count = ActionRun.objects.count()
        preview = api.post(f"{action}/runs/check", payload)
        assert preview.status_code == 422, preview.content
        assert preview.json()["errors"] == [
            {
                "pointer": "#/params/override_reason",
                "detail": "The alignment reports “differs”. Give a reason to record a match.",
            }
        ]
        accepted = api.post(
            f"{action}/runs/check",
            {**payload, "params": {"outcome": "match", "override_reason": override_reason}},
        )
        assert accepted.status_code == 200, accepted.content
        assert ActionRun.objects.count() == count
    # Its verdict is the one classification the verification reads: a match over an
    # incomplete one needs a reason.
    with pytest.raises(services.Invalid, match="Give a reason"):
        create(TYPE, bound | {"override_reason": None}, by_run=True)
    with pytest.raises(ValueError, match="Give a reason"):
        values(whole_alignment)
    made = create(TYPE, bound, by_run=True)
    assert pins.pin_of(made) == pins.Pin(CORE, "regulated_qc")
    other_prep = create("iki/plasmid.PlasmidPrep", {"plasmid": str(plasmid.entry_id)})
    with pytest.raises(services.Invalid, match="different physical prep"):
        create(TYPE, bound | {"prep": str(other_prep.pk)}, by_run=True)

    # Sample attribution added after a run must not change the evidence revision it pinned.
    without_sample = create(whole_type, comparison | {"sample": None}, by_run=True)
    before_attribution = values(without_sample, override_reason)
    edit(without_sample, {"sample": str(other_prep.pk)})
    create(TYPE, before_attribution, by_run=True)
    without_sample.refresh_from_db()
    with pytest.raises(services.Invalid, match="different physical prep"):
        create(
            TYPE, before_attribution | {"alignment_revision": without_sample.revision}, by_run=True
        )
    with pytest.raises(services.Invalid, match="saved revision"):
        create(
            TYPE,
            before_attribution | {"alignment_revision": without_sample.revision + 1},
            by_run=True,
        )

    # A pending verification saved before the sample rule cannot acquire a new signature.
    legacy_rules = [r for r in checking.checks_of(TYPE) if r.name != "same_physical_prep"]
    with patch.object(checking, "checks_of", return_value=legacy_rules):
        pending = create(TYPE, bound | {"prep": str(other_prep.pk)}, by_run=True)
    edit(pending, {"reviewer": str(reviewer.pk)})
    with pytest.raises(Refused, match="different physical prep"):
        begin(world, "editor", str(pending.pk), "submitted", field="review")

    # All save paths enforce the relationship, even if a worker sends mismatched evidence.
    for invalid in (
        qc_values | {"alignment": str(wrong_alignment.pk)},
        qc_values | {"plasmid": str(other_plasmid.entry_id)},
        qc_values | {"override_reason": None},
        qc_values | {"override_reason": " \t "},
    ):
        with pytest.raises(services.Invalid):
            create(TYPE, invalid, by_run=True)
    with pytest.raises(services.Invalid) as manual:
        create(TYPE, qc_values)
    assert {"plasmid_record_id", "plasmid_revision"} <= manual.value.errors.keys()
    # No writer chooses its procedure, an action's run included: the server stamps it.
    with pytest.raises(services.Invalid) as chosen_by_run:
        create(TYPE, qc_values | {"review_flow": "research"}, by_run=True)
    assert "review_flow" in chosen_by_run.value.errors
    with pytest.raises(services.Invalid) as unpinned:
        create(TYPE, {"prep": str(prep.pk), "plasmid": str(plasmid.entry_id), "outcome": "match"})
    assert "plasmid_revision" in unpinned.value.errors

    qc = create(TYPE, qc_values, by_run=True)
    choose("research")
    research = create(TYPE, research_values, by_run=True)
    # Each keeps the procedure it was recorded under, whatever the project chooses since.
    assert pins.pin_of(qc) == pins.Pin(CORE, "regulated_qc")
    assert pins.pin_of(research) == pins.Pin(CORE, "research")
    edit(research, {"reviewer": str(reviewer.pk)})
    edit(qc, {"reviewer": str(reviewer.pk)})
    with pytest.raises(services.Invalid) as missing_reason:
        edit(qc, {"override_reason": None})
    assert "override_reason" in missing_reason.value.errors
    with pytest.raises(services.Invalid):
        edit(qc, {"review_flow": "research", "plasmid_revision": 999})

    def sign(who: str, record: Entity, target: str, reason: str = "") -> None:
        signed(world, who, str(record.pk), target, field="review", reason=reason)
        assert states.values_of(record)["review"] == target

    def refused(who: str, record: Entity, target: str, reason: str = "") -> None:
        with pytest.raises((PermissionDenied, Refused)):
            begin(world, who, str(record.pk), target, field="review", reason=reason)

    # Records saved before the override rule still attest the pinned evidence at signing.
    previous = [
        rule for rule in checking.checks_of(TYPE) if rule.name != "explain_alignment_override"
    ]
    # A research sign-off is the assigned reviewer's, who didn't record or edit it; a
    # regulated submission is its analyst's.
    for flow, evidence, target, signer in (
        ("research", alignment, "signed_off", "admin"),
        ("regulated_qc", whole_alignment, "submitted", "editor"),
    ):
        choose(flow)
        unsigned = values(evidence, override_reason) | {
            "override_reason": None,
            "reviewer": str((reviewer if flow == "research" else analyst).pk),
        }
        with patch.object(checking, "checks_of", return_value=previous):
            contested = create(TYPE, unsigned, by_run=True)
        with pytest.raises(Refused, match="Give a reason"):
            begin(world, signer, str(contested.pk), target, field="review")
        with pytest.raises(services.Invalid):
            edit(contested, {"override_reason": "  \t  "})
        edit(contested, {"override_reason": override_reason})
        sign(signer, contested, target)

    choose("research")
    imported_review = create(TYPE, values(create("iki/core.Alignment", imported)), by_run=True)
    edit(imported_review, {"reviewer": str(reviewer.pk)})
    sign("admin", imported_review, "signed_off")

    refused("editor", research, "submitted")
    # Its recorder isn't independent of it, though assigned; nor is anyone not assigned.
    edit(research, {"reviewer": str(analyst.pk)})
    refused("editor", research, "signed_off")
    edit(research, {"reviewer": str(reviewer.pk)})
    refused("editor", research, "signed_off")
    sign("admin", research, "signed_off")
    [signoff] = standing(world, str(research.pk))
    assert signoff["meaning"] == "review"
    assert signoff["verification"]["valid"]

    choose("regulated_qc")
    self_review = create(TYPE, qc_values, by_run=True)
    edit(self_review, {"reviewer": str(analyst.pk)})
    sign("editor", self_review, "submitted")
    refused("editor", self_review, "reviewed")

    refused("editor", qc, "signed_off")
    refused("viewer", qc, "released")
    qc.refresh_from_db()
    with pytest.raises(states.NeedsSignatures):
        states.set_state(analyst, qc, "review", "submitted", expected_revision=qc.revision)
    sign("editor", qc, "submitted")
    refused("editor", qc, "reviewed")
    sign("admin", qc, "reviewed")
    signatures = standing(world, str(qc.pk))
    assert sorted(item["meaning"] for item in signatures) == ["authorship", "review"]
    assert all(item["verification"]["valid"] for item in signatures)

    # Before its release, a reviewer returns it for correction: QA can't undo a review.
    refused("viewer", qc, "recorded")
    sign("admin", qc, "recorded", "Reopen the evidence for correction")
    edit(qc, {"outcome": "discrepancy", "override_reason": None}, correction=True)
    assert states.values_of(qc)["review"] == "recorded"
    # Corrected, it's submitted again before anyone reviews or releases it.
    again = "Corrected outcome: the alignment shows a discrepancy."
    refused("admin", qc, "reviewed", again)
    refused("viewer", qc, "released", again)
    edit(plasmid, {"description": "Source record amended"})
    edit(alignment, {"name": "Evidence record amended"})
    plasmid.refresh_from_db()
    alignment.refresh_from_db()
    retained = services.current_values_of([qc])[qc.pk]
    assert retained["outcome"] == "discrepancy"
    assert retained["plasmid_revision"] == qc_values["plasmid_revision"] < plasmid.revision
    assert retained["alignment_revision"] == qc_values["alignment_revision"] < alignment.revision
    original = standing(world, str(qc.pk))
    assert {s["id"]: s["revision"] for s in original if s["change"]["to"] != "recorded"} == {
        s["id"]: s["revision"] for s in signatures
    }
    for signature in original:
        assert signature["verification"]["valid"]
        attested = services.values_at(qc, signature["revision"])
        assert attested["outcome"] == "match"
        assert attested["override_reason"] == override_reason
    # The corrected outcome is signed again by three different people.
    sign("editor", qc, "submitted", again)
    sign("admin", qc, "reviewed", again)
    refused("editor", qc, "released", again)
    refused("admin", qc, "released", again)
    sign("viewer", qc, "released", again)

    # The common alignment owns sample from this plugin's first migration.
    # Editing the subtype alone still reads the sample at the parent's last revision.
    late = create(whole_type, comparison | {"sample": None}, by_run=True)
    edit(late, {"sample": str(other_prep.pk)})
    edit(late, {"provider": "External review"})
    assert [services.values_at(late, n)["sample"] for n in (1, 2, 3)] == [
        None,
        other_prep.pk,
        other_prep.pk,
    ]
