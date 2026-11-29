"""Check product seed results in the deployed Django shell before CI runs fixture actions."""

import os
import sys

from django.db.models import F

from iki_server.entities.models import Entity, Revision, RevisionKind
from iki_server.org.models import Project
from iki_server.runs.models import ActionRun, RunStatus


def check_seed(atlas: Project) -> None:
    missing = []
    # The seed supplies the exact project it created, including on repeated runs.
    records = Entity.objects.filter(
        owner_project__team_id=atlas.team_id, archived_at__isnull=True, purged_at__isnull=True
    )

    def require(
        kind: str,
        count: int = 1,
        *,
        signature: str = "",
        returned_from: str = "",
        returned_to: str = "",
    ) -> None:
        project = returned_from or atlas.name
        rows = records.filter(type=kind)
        if signature:
            rows = rows.filter(signatures__state=signature)
        if returned_from:
            rows = rows.filter(
                owner_project__name=returned_from,
                links__project__team_id=atlas.team_id,
                links__project__name=returned_to or atlas.name,
                links__via_request__owner_project=F("links__project"),
            )
        else:
            rows = rows.filter(owner_project=atlas)
        found = rows.distinct().count()
        if found < count:
            details = f" with a {signature!r} signature" if signature else ""
            if returned_from:
                details += f" returned to {returned_to or atlas.name}"
            missing.append(f"{project}: expected at least {count} {kind}{details}, found {found}")

    # Results of the eleven scenarios previously reached only through the example connector.
    require("iki/equipment.Booking", 3)
    require("iki/samples.ReviewedSample", signature="reviewed")
    require("iki/stability.Measurement", signature="signed_off")
    # Release testing's specification and stability's shelf-life one, both iki/qc's, and
    # the signed investigation of the study's result out of specification.
    require("iki/qc.SpecificationVersion", 2)
    require("iki/stability.StabilityOOSInvestigation", signature="signed_off")
    require("iki/plate_assays.AssayResult", 2, signature="signed_off")
    require("iki/reagents.StockLot", 2)
    require("iki/qc_release.ReleaseCertificate", signature="signed_off")
    require("iki/qc_release.CertificateOfAnalysis", signature="signed_off")
    require("iki/sequencing.FASTQSummary", signature="signed_off")
    require("iki/sequencing_analysis.SequencingAnalysisResult")
    require("iki/proteomics.ProteomicsResult")
    require("iki/plasmid_sequencing.WholePlasmidAlignment", 2)

    # The assay cores each return both fits. The analytical core also returns the
    # requested protein and sequencing evidence. A private, signed result alone cannot pass.
    require(
        "iki/plate_assays.RequestedAssayResult",
        2,
        signature="signed_off",
        returned_from="Research plate assays",
        returned_to="Research plate assay requester",
    )
    require(
        "iki/plate_assays.RequestedAssayResult",
        2,
        signature="released",
        returned_from="QC plate assays",
        returned_to="QC plate assay requester",
    )
    require("iki/requests.Deliverable", signature="signed_off", returned_from="Analytical Core")
    require("iki/requests.Deliverable", 2, signature="released", returned_from="Analytical Core")
    require("iki/plasmid.PlasmidVerification", signature="signed_off")

    # The plasmid scenario banks its transformed strain as a physical isolate stock.
    require("iki/strains.GlycerolStock")

    # An oligo lot under an OOS investigation, and an instrument out of tolerance, are on
    # hold (ADR 0321).
    for kind in ("iki/oligo.OligoLot", "iki/equipment.Instrument"):
        held = Revision.objects.filter(
            entity__in=records.filter(owner_project=atlas, type=kind), kind=RevisionKind.HELD
        )
        if not held.exists():
            missing.append(f"{atlas.name}: no {kind} put on hold")

    # The original product scenarios still execute, including the protein operations
    # that followed the fake hosted prediction. Several produce a shared core type, so
    # check their successful runs rather than count generic alignments and structures.
    expected_actions = {
        # The antibody plugin's own methods, and the optional structure provider apart.
        "iki/antibody_3d.predict_structure_with_immunebuilder",
        "iki/antibody.assemble",
        "iki/antibody.find_liabilities",
        "iki/antibody.number_chains",
        "iki/conjugate.describe_carrier",
        "iki/dna.align_reads",
        "iki/dna.compute_composition",
        "iki/dna.consensus",
        "iki/oligo.compute_oligo_lot",
        "iki/mouse_strains.register_mgi_strain",
        "iki/plasmid.annotate_dna_sequence",
        "iki/plasmid.assemble",
        "iki/plasmid.register_plasmid",
        "iki/polymer.inspect_bigsmiles",
        "iki/protein.align_multiple",
        "iki/protein.align_pair",
        "iki/protein.align_reads",
        "iki/protein.assign_secondary_structure",
        "iki/protein.compute_properties",
        "iki/protein.fetch_structures_from_alphafold_db",
        "iki/protein.import_structure",
        "iki/protein.translate",
        "iki/small_molecule.substructure_search",
    }
    completed = ActionRun.objects.filter(project=atlas, status=RunStatus.SUCCEEDED)
    missing.extend(
        f"{atlas.name}: no successful run for {name}"
        for name in sorted(expected_actions.difference(completed.values_list("action", flat=True)))
    )
    # The conjugate and lot scenarios also register oligos. Only this scenario
    # registers nusinersen, then reuses its record from another representation.
    registrations = completed.filter(action="iki/oligo.register_oligonucleotide")
    nusinersen = registrations.filter(
        params__name="nusinersen", effects__entity__type="iki/oligo.Oligonucleotide"
    ).values("effects__entity_id")
    if not registrations.filter(effects__kind="reused", effects__entity_id__in=nusinersen).exists():
        missing.append(f"{atlas.name}: no reused nusinersen oligonucleotide")
    if missing:
        sys.exit("Missing dev seed evidence:\n" + "\n".join(missing))
    sys.stdout.write(f"Verified the domain seed and signed use cases for {atlas.slug}.\n")


check_seed(Project.objects.get(pk=os.environ["IKI_SEED_PROJECT"]))
