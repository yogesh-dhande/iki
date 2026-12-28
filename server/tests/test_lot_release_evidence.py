"""A lot under release testing is released on its final certificate of analysis, and never
while an out-of-specification investigation of it is open (ADR 0320): iki/qc_release's
extension of iki/lots.Lot, its guards reading the records referring to the lot from every
project, and standing while it's released."""

import dataclasses
import datetime as dt
import hashlib
import importlib
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock
from uuid import UUID, uuid4

import pytest
from api_client import Api
from django.db import transaction
from django.utils import timezone
from first_party_dependencies import PLUGINS, ROOT, build_order
from iki_test_plugins import run_output
from org_world import World, build_world
from scan_fixtures import clean_blob
from service_reviews import serve
from test_plugin_migrations import database, django, iki, migrate, sync
from test_signatures import begin, ready, signed

from iki_server.audit.models import AuditEvent
from iki_server.entities import referrers, registry, services, standing, states
from iki_server.entities.models import Entity, GuardLapse
from iki_server.files.models import File
from iki_server.notifications.models import Notification
from iki_server.notifications.tasks import message
from iki_server.org.models import LabRoleGrant, Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.runs import catalog, queue, results
from iki_server.runs import services as runs
from iki_server.runs.models import ActionRun, EffectKind, Job, RunEffect
from iki_server.signatures import services as signing
from iki_server.signatures.models import Signature
from iki_spec.compute import Binding

__all__ = ["database"]

PLUGIN = PLUGINS / "qc_release"
PREFIX = "iki/qc_release."
SPEC = "iki/qc."
LAB = "iki/lab_roles."
#: The heavy-chain variable domain of trastuzumab, standing in for the illustrative mAb-07.
VH = (
    "EVQLVESGGGLVQPGGSLRLSCAASGFNIKDTYIHWVRQAPGKGLEWVARIYPTNGYTRYADSVKGRFTISADTSKNTAYLQ"
    "MNSLRAEDTAVYYCSRWGGDGFYAMDYWGQGTLVTVSS"
)
#: A monoclonal antibody drug substance's release specification (ICH Q6B), as the stability
#: plugin's tests have it: illustrative methods and limits.
CRITERIA = [
    {
        "test": "Purity (SEC)",
        "method": "SEC-HPLC, ATM-0031 rev 4",
        "unit": "%",
        "lower": "95.0",
    },
    {
        "test": "pH",
        "method": "Potentiometry, USP <791>, ATM-0002 rev 6",
        "unit": "[pH]",
        "lower": "5.7",
        "upper": "6.3",
    },
]


def test_a_lot_is_released_on_its_final_certificate(tmp_path: Path, database: str) -> None:
    build = tmp_path / "build"
    # The lot's material is a protein, and a compound's lot is released too: since lots
    # stopped depending on its materials (ADR 0317), their plugins are asked for.
    plugins = build_order(PLUGIN, PLUGINS / "protein", PLUGINS / "small_molecule")
    built = iki("plugin", "build", *plugins, "--output", build, cwd=ROOT)
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(build, database)
    sync(build, database)
    checked = django(
        build,
        database,
        "-c",
        "import django; django.setup(); from test_lot_release_evidence import exercise; exercise()",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


class Lab:
    """A QC lab: its analyst (editor), reviewer (runner) and QA (admin)."""

    def __init__(self, world: World) -> None:
        sys.path.insert(0, str(PLUGIN / "scripts"))
        sys.path.insert(0, str(PLUGINS / "qc" / "scripts"))
        self.actions = importlib.import_module("qc_release")
        self.specifications = importlib.import_module("qc")
        self.world = world
        for environment in (PREFIX + "qc-tools", SPEC + "qc-tools"):
            catalog.compute().bindings[environment] = Binding(
                environment=environment, templates=(("backend-small", 0),)
            )

    def grant(self, project: Project, person: str, *roles: str) -> None:
        membership = project.memberships.get(user=self.world.users[person])
        LabRoleGrant.objects.bulk_create(
            [
                LabRoleGrant(membership=membership, role=LAB + r if "." not in r else r)
                for r in roles
            ]
        )

    def make(self, project: Project, kind: str, **values: Any) -> Entity:
        editor = self.world.users["editor"]
        return Entity.objects.get(pk=services.create(editor, kind, project, values).entity.pk)

    def sign(
        self, person: str, entity: Entity, state: str, *, field: str = "review", reason: str = ""
    ) -> None:
        signed(self.world, person, str(entity.pk), state, field=field, reason=reason)
        entity.refresh_from_db()
        assert states.values_of(entity)[field] == state

    def execute(
        self, project: Project, name: str, entities: Mapping[str, Sequence[UUID]], **params: Any
    ) -> ActionRun:
        action = catalog.action((SPEC if name == "publish_version" else PREFIX) + name)
        assert action is not None
        run = runs.launch(
            self.world.users["editor"], action, project, entities, params, reuse_results=False
        )
        job = Job.objects.get(run=run)
        job.lease_token, job.lease_expires_at = uuid4(), timezone.now() + queue.LEASE_TTL
        script = self.specifications if name == "publish_version" else self.actions
        output = run_output(script.ACTIONS[name](queue.payload(job, run)))
        try:
            with transaction.atomic():
                results.commit(ActionRun.objects.select_for_update().get(pk=run.pk), output)
        except results.InvalidOutput as error:
            raise AssertionError(error.errors) from error
        return run

    def made(self, run: ActionRun, kind: str) -> Entity:
        return RunEffect.objects.get(
            run=run, kind=EffectKind.CREATED, entity__type=PREFIX + kind
        ).entity

    def attach(self, project: Project, name: str, data: bytes, media_type: str) -> File:
        digest = hashlib.sha256(data).hexdigest()
        blob = clean_blob(sha256=digest, size=len(data), storage_uri=f"s3://iki/{digest}")
        return File.objects.create(blob=blob, project=project, name=name, media_type=media_type)

    def schedule(self, project: Project, material: Entity, *, approver: str) -> Entity:
        """A published Release specification of the material, in force since 2024."""
        assert material.entry_id is not None
        schedule = self.make(
            project, SPEC + "SpecificationSchedule", material=str(material.entry_id)
        )
        version = self.make(
            project,
            SPEC + "SpecificationVersion",
            schedule=str(schedule.pk),
            version="SPEC-DS-0107 rev 2",
            source="Illustrative mAb drug substance release specification (ICH Q6B)",
            effective_from="2024-01-02",
            criteria=CRITERIA,
        )
        self.sign(approver, version, "approved", field="approval")
        self.execute(
            project, "publish_version", {"schedule": [schedule.pk], "version": [version.pk]}
        )
        return schedule

    def test(
        self, project: Project, case: Entity, criterion: int, value: float, **inputs: Sequence[UUID]
    ) -> ActionRun:
        params = {k: CRITERIA[criterion][k] for k in ("test", "method", "unit")}
        return self.execute(
            project, "record_test", {"case": [case.pk], **inputs}, **params, value=value
        )

    def conclude(self, project: Project, investigation: Entity, findings: str) -> None:
        """The analyst records the assignable cause; the reviewer signs the decision off."""
        evidence = self.attach(
            project,
            f"{investigation.hrid} chromatogram review.txt",
            findings.encode(),
            "text/plain",
        )
        services.update(
            self.world.users["editor"],
            investigation,
            {"resolution": "invalidated", "findings": findings, "evidence": str(evidence.pk)},
            expected_revision=investigation.revision,
        )
        investigation.refresh_from_db()
        self.sign("runner", investigation, "signed_off", reason="Assignable cause confirmed")

    def certify(
        self,
        project: Project,
        case: Entity,
        tests: Sequence[Entity],
        investigations: Sequence[Entity],
    ) -> Entity:
        """The certificate record, signed off, and the certificate of analysis it issues,
        still in review."""
        record = self.made(
            self.execute(
                project,
                "prepare_certificate",
                {
                    "case": [case.pk],
                    "tests": [t.pk for t in tests],
                    "investigations": [i.pk for i in investigations],
                },
            ),
            "ReleaseCertificate",
        )
        self.sign("runner", record, "signed_off")
        return self.made(
            self.execute(project, "issue_certificate", {"certificate": [record.pk]}),
            "CertificateOfAnalysis",
        )


def refused(world: World, who: str, lot: Entity, state: str = "released") -> str:
    lot.refresh_from_db()
    with pytest.raises(Refused) as found:
        begin(world, who, str(lot.pk), state, field="disposition")
    return str(found.value)


def lapses(world: World, who: str, lot: Entity) -> list[dict[str, Any]]:
    shown = Api(world.browser(who)).get(f"/entities/{lot.pk}")
    assert shown.status_code == 200, shown.content
    found: list[dict[str, Any]] = shown.json()["lapses"]
    return found


def exercise() -> None:
    world = build_world()
    ready(world)
    lab = Lab(world)
    qc = world.project
    # The analyst tests, a second person reviews, and Lot QA releases lots.
    lab.grant(qc, "editor", "analyst")
    lab.grant(qc, "runner", "reviewer")
    lab.grant(qc, "admin", "qa", "iki/lots.qa")
    serve(world.users["admin"], qc, "research", PREFIX + "ReleaseCase")
    today = dt.datetime.now(dt.UTC).date()

    mab = lab.make(
        qc, "iki/protein.Protein", name="mAb-07 heavy chain variable domain", sequence=VH
    )
    coa_file = lab.attach(
        qc, "DS-24-0117 certificate of analysis.pdf", b"%PDF-1.7 DS-24-0117", "application/pdf"
    )
    # Released on the certificate of analysis issued for it here (ADR 0333): no printed
    # copy of it is attached.
    lot = lab.make(
        qc,
        "iki/lots.GenericLot",
        of=str(mab.entry_id),
        unit="mg",
        lot_number="DS-24-0117",
        source="made",
        made_by=str(world.users["runner"].pk),
    )
    schedule = lab.schedule(qc, mab, approver="admin")

    # A lot tested three times, each retest superseding the cycle before. Its release reads
    # every one of its cases: where they're too many to read whole, it's refused, never
    # worked out on the first few, which here are superseded.
    retested = lab.make(
        qc,
        "iki/lots.GenericLot",
        of=str(mab.entry_id),
        unit="mg",
        lot_number="DS-24-0118",
        source="made",
        made_by=str(world.users["runner"].pk),
        certificates=[str(coa_file.pk)],
    )
    cycles: list[Entity] = []
    for reason in (
        None,
        "Retest of DS-24-0118 at its retest date.",
        "Retest of DS-24-0118 after reprocessing under deviation DEV-0042.",
    ):
        cycles.append(
            lab.made(
                lab.execute(
                    qc,
                    "open_release",
                    {
                        "lot": [retested.pk],
                        "schedule": [schedule.pk],
                        **({"previous": [cycles[-1].pk]} if cycles else {}),
                    },
                    testing_on=today.isoformat(),
                    **({"reason": reason} if reason else {}),
                ),
                "ReleaseCase",
            )
        )
    with mock.patch.object(referrers, "MAX_MEMBERS", 1):
        why = refused(world, "admin", retested)
    assert "It couldn’t be checked: referrers.release_cases" in why, why
    why = refused(world, "admin", retested)
    assert f"None is issued yet for {cycles[-1].hrid}." in why, why

    # A bought lot, released on its supplier's certificate, has no release case: nothing
    # here applies to it.
    nacl = lab.make(
        qc,
        "iki/small_molecule.Compound",
        name="Sodium chloride",
        smiles="[Na+].[Cl-]",
        inchikey="FAPWRFPIFSIZLT-UHFFFAOYSA-M",
        pubchem_cid="5234",
    )
    supplier_coa = lab.attach(
        qc, "NaCl USP lot 23K1045 CoA.pdf", b"%PDF-1.7 NaCl USP", "application/pdf"
    )
    bought = lab.make(
        qc,
        "iki/lots.GenericLot",
        of=str(nacl.entry_id),
        unit="mg",
        lot_number="23K1045",
        source="bought",
        certificates=[str(supplier_coa.pk)],
    )
    lab.sign("admin", bought, "released", field="disposition")
    assert lapses(world, "admin", bought) == []

    # Release testing opens; its first SEC purity is out of specification.
    case = lab.made(
        lab.execute(
            qc,
            "open_release",
            {"lot": [lot.pk], "schedule": [schedule.pk]},
            testing_on=today.isoformat(),
        ),
        "ReleaseCase",
    )
    first = lab.test(qc, case, 0, 94.1)
    original = lab.made(first, "ReleaseTest")
    investigation = lab.made(first, "ReleaseOOSInvestigation")
    assert services.current_values_of([investigation])[investigation.pk]["lot"] == lot.pk
    # It has no certificate of analysis yet, issued or attached: that's said first, as
    # iki/lots' own guards are checked before those qc_release adds (ADR 0320).
    why = refused(world, "admin", lot)
    assert why == (
        "Issue its certificate of analysis in Iki and sign it, or attach its supplier's, "
        "before releasing it."
    ), why

    lab.conclude(
        qc,
        investigation,
        "Integration error: the high molecular weight shoulder was integrated into the main "
        "peak. Reintegrated per ATM-0031 §8.2.",
    )
    repeat = lab.made(
        lab.test(qc, case, 0, 98.9, repeat_of=[original.pk], investigation=[investigation.pk]),
        "ReleaseTest",
    )
    ph = lab.made(lab.test(qc, case, 1, 6.0), "ReleaseTest")
    # Concluded, but there's no certificate yet: iki/lots says so, and the retested lot
    # above, with a file attached, shows qc_release's guard naming the cycle it's missing.
    why = refused(world, "admin", lot)
    assert "Issue its certificate of analysis in Iki and sign it" in why, why

    coa = lab.certify(qc, case, [original, repeat, ph], [investigation])
    issued = services.current_values_of([coa])[coa.pk]
    # It names the lot and the revision it states, and not its case: what's sent names
    # nothing of the evidence.
    assert (issued["lot"], issued["lot_revision"]) == (lot.pk, 1)
    assert "case" not in issued
    why = refused(world, "admin", lot)
    assert f"Still in review: {coa.hrid}." in why, why
    # A certificate still in review isn't one it's released on, and it has no other.
    assert "Issue its certificate of analysis in Iki and sign it, or attach its supplier's" in why
    shown = Api(world.browser("admin")).get(f"/entities/{lot.pk}").json()
    (release,) = [c for c in shown["can"]["sign"] if c["to"] == "released"]
    assert release["evidence"] == [
        {
            "name": "certificate",
            "label": "Certificate of analysis",
            "description": "The certificates of analysis issued for it in Iki, finally signed.",
            "entities": [],
            "unseen": 0,
        }
    ]

    lab.sign("runner", coa, "signed_off")
    coa.refresh_from_db()
    # Lot QA's signing page names the certificate it's released on, at its revision, final.
    shown = Api(world.browser("admin")).get(f"/entities/{lot.pk}").json()
    (release,) = [c for c in shown["can"]["sign"] if c["to"] == "released"]
    ((certificate,),) = [e["entities"] for e in release["evidence"]]
    assert {k: certificate[k] for k in ("id", "hrid", "revision", "final")} == {
        "id": str(coa.pk),
        "hrid": coa.hrid,
        "revision": coa.revision,
        "final": True,
    }
    lab.sign("admin", lot, "released", field="disposition")
    assert lapses(world, "admin", lot) == []
    # Its signature names the certificate at the revision it was released on, and the
    # SHA-256 of what that revision states; checked again, it still holds it.
    released = Signature.objects.get(entity=lot, state="released")
    pinned = json.loads(released.document)["evidence"]
    assert pinned == {
        "certificate": {
            "label": "Certificate of analysis",
            "records": [
                {
                    "id": str(coa.pk),
                    "type": PREFIX + "CertificateOfAnalysis",
                    "hrid": coa.hrid,
                    "revision": coa.revision,
                    "entry_revision": None,
                    "content_sha256": hashlib.sha256(
                        signing.canonical_content(coa, coa.revision, None).encode()
                    ).hexdigest(),
                }
            ],
            "unseen": 0,
        }
    }
    checks = {c.name: c for c in signing.verify(released)}
    assert checks["evidence"].ok, checks["evidence"].detail
    assert checks["evidence"].detail == (
        f"{coa.hrid}’s revision {coa.revision} still holds what it was signed on."
    )
    listed = Api(world.browser("viewer")).get(f"/entities/{lot.pk}/signatures").json()
    assert [s["evidence"] for s in listed["signatures"]] == [
        [
            {
                "name": "certificate",
                "label": "Certificate of analysis",
                "entities": [
                    {
                        "hrid": coa.hrid,
                        "type": PREFIX + "CertificateOfAnalysis",
                        "revision": coa.revision,
                    }
                ],
                "unseen": 0,
            }
        ]
    ]
    # Were the certificate's kept revision changed outside Iki, the check says so.
    with mock.patch.object(signing, "canonical_content", return_value="{}"):
        tampered = {c.name: c for c in signing.verify(released)}["evidence"]
    assert not tampered.ok
    assert tampered.detail == (
        f"{coa.hrid}’s revision {coa.revision} no longer holds what it was signed on."
    )

    # The lot's retest date comes due early: a new release cycle opens on the released lot.
    # It isn't released on that cycle's certificate yet, so QA is told.
    retest = lab.made(
        lab.execute(
            qc,
            "open_release",
            {"lot": [lot.pk], "schedule": [schedule.pk], "previous": [case.pk]},
            testing_on=today.isoformat(),
            reason="Retest of DS-24-0117 after the cold-room excursion of 2026-11-20.",
        ),
        "ReleaseCase",
    )
    # Its release stands: what it was released on hasn't changed, and the cycle's its own.
    assert lapses(world, "admin", lot) == []
    assert not GuardLapse.objects.filter(entity=lot).exists()

    # Its SEC purity is out of specification: the open investigation flags the lot, and Lot
    # QA is told.
    oos = lab.test(qc, retest, 0, 93.8)
    second, again = lab.made(oos, "ReleaseTest"), lab.made(oos, "ReleaseOOSInvestigation")
    (lapsed,) = lapses(world, "admin", lot)
    assert (lapsed["state"], lapsed["guard"], lapsed["added_by"]) == (
        "released",
        "no_open_investigation",
        "iki/qc_release",
    )
    assert f"Still open: {again.hrid}." in lapsed["message"]
    assert {"id": str(again.pk), "hrid": again.hrid, "change": "created"} in lapsed["since"]
    told = Notification.objects.filter(
        recipient=world.users["admin"], kind="entities.guard_lapsed", entity=lot
    ).latest("pk")
    assert told.title.startswith(
        f"{lot.hrid} is Released, but a condition on it is no longer met"
    ), told.title
    assert AuditEvent.objects.filter(action="entity.guard_lapsed", target_id=str(lot.pk)).exists()
    # The paths that write around the pipeline find it as it does: a bundle brought, or a
    # registry entry changed (the records they wrote).
    GuardLapse.objects.filter(entity=lot).delete()
    with transaction.atomic():
        standing.changed([again.pk])
    assert [lapse["guard"] for lapse in lapses(world, "admin", lot)] == ["no_open_investigation"]
    # A deploy checks a type's records again only when what they're checked against changed:
    # with nothing changed since the last, it checks none.
    GuardLapse.objects.filter(entity=lot).delete()
    with transaction.atomic():
        assert standing.deployed() == 0
    assert lapses(world, "admin", lot) == []
    # A new version of the plugin whose records are in the lot's sets may have migrated
    # them: the next deploy checks the lots again, and the one after doesn't.
    installed = registry.plugins()
    spec = installed[SPEC.rstrip(".")]
    major, minor, patch = spec.version.split(".")[:3]
    bumped = {
        **installed,
        SPEC.rstrip("."): dataclasses.replace(spec, version=f"{major}.{minor}.{int(patch) + 1}"),
    }
    with mock.patch.object(registry, "plugins", lambda: bumped):
        with transaction.atomic():
            assert standing.deployed() >= 1
        assert [lapse["guard"] for lapse in lapses(world, "admin", lot)] == [
            "no_open_investigation"
        ]
        with transaction.atomic():
            assert standing.deployed() == 0

    lab.conclude(
        qc,
        again,
        "Column void at injection 14 shifted the monomer peak; replaced column per ATM-0031 §6.",
    )
    assert lapses(world, "admin", lot) == []
    assert AuditEvent.objects.filter(action="entity.guard_holds", target_id=str(lot.pk)).exists()
    repeat2 = lab.made(
        lab.test(qc, retest, 0, 98.6, repeat_of=[second.pk], investigation=[again.pk]),
        "ReleaseTest",
    )
    ph2 = lab.made(lab.test(qc, retest, 1, 6.1), "ReleaseTest")
    # Its corrected certificate is issued, and in review: the lot's flagged until it's final.
    corrected = lab.certify(qc, retest, [second, repeat2, ph2], [again])
    (lapsed,) = lapses(world, "admin", lot)
    assert lapsed["guard"] == "on_its_final_certificate"
    assert f"Still in review: {corrected.hrid}." in lapsed["message"]
    lab.sign("runner", corrected, "signed_off")
    assert lapses(world, "admin", lot) == []
    assert not GuardLapse.objects.filter(entity=lot).exists()

    # Process Development investigates the lot in its own project, which QA isn't in.
    development = Project.objects.create(team=world.team, name="Process Development")
    ProjectMembership.objects.create(
        project=development, user=world.users["editor"], role=ProjectRole.ADMIN
    )
    ProjectMembership.objects.create(
        project=development, user=world.users["runner"], role=ProjectRole.EDITOR
    )
    lab.grant(development, "editor", "analyst", "qa")
    lab.grant(development, "runner", "reviewer")
    for shared in (lot, mab):
        services.link(world.users["editor"], shared, development)
    serve(world.users["editor"], development, "research", PREFIX + "ReleaseCase")
    elsewhere = lab.schedule(development, mab, approver="editor")
    theirs = lab.made(
        lab.execute(
            development,
            "open_release",
            {"lot": [lot.pk], "schedule": [elsewhere.pk]},
            testing_on=today.isoformat(),
        ),
        "ReleaseCase",
    )
    # Their cycle leaves the release standing; their open investigation doesn't.
    assert lapses(world, "admin", lot) == []
    hidden = lab.made(lab.test(development, theirs, 0, 92.4), "ReleaseOOSInvestigation")
    secret = [theirs.hrid, hidden.hrid, str(theirs.pk), str(hidden.pk)]

    # Lot QA is told of the lot, never of the record that lapsed it: a notification is one
    # text for everyone told, and its email leaves Iki.
    told = Notification.objects.filter(
        recipient=world.users["admin"], kind="entities.guard_lapsed", entity=lot
    ).latest("pk")
    mail = message(told)
    texts = [told.title, told.body, mail.subject, mail.body]
    texts += [str(content) for content, _ in mail.alternatives]
    assert [text for text in secret if any(text in t for t in texts)] == [], texts

    # QA sees the lot flagged, and counts the records it can't open, never what they are.
    qa_view = Api(world.browser("admin")).get(f"/entities/{lot.pk}")
    assert [text for text in secret if text in qa_view.content.decode()] == []
    found = {lapse["guard"]: lapse for lapse in qa_view.json()["lapses"]}
    assert set(found) == {"no_open_investigation"}, found
    for lapse in found.values():
        assert lapse["since"] == [] and lapse["unseen"] >= 1, lapse
        assert lapse["message"].endswith(
            "Iki also counted 1 record in a project you can’t open."
        ), lapse["message"]
    # The analyst, in both projects, reads which.
    shown = {lapse["guard"]: lapse for lapse in lapses(world, "editor", lot)}
    assert f"Still open: {hidden.hrid}." in shown["no_open_investigation"]["message"]
    assert shown["no_open_investigation"]["since"][-1]["hrid"] == hidden.hrid

    # QA quarantines the lot to look into it: its flags clear as it leaves the state. It
    # isn't released again while the other project's investigation is open.
    lab.sign(
        "admin",
        lot,
        "quarantined",
        field="disposition",
        reason="Process Development opened an OOS investigation of the lot.",
    )
    assert AuditEvent.objects.filter(
        action="entity.guard_holds", target_id=str(lot.pk), data__left_the_state=True
    ).exists()
    assert lapses(world, "admin", lot) == []
    why = refused(world, "admin", lot)
    assert "before releasing it." in why and "Still open" not in why, why
    assert why.endswith("Iki also counted 1 record in a project you can’t open."), why
    assert [text for text in secret if text in why] == []
