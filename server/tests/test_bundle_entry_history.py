"""A bundle's registry entries carry their history (ADR 0378, amending ADR 0115): an entry
the importing registry doesn't have arrives with every revision, by its authors, at its
times, for its reasons; one it has keeps its own, and the bundle's copy is only checked
against it."""

import json
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.db import connection
from django.utils import timezone
from org_world import World
from test_bundle_imports import SOURCE, applied, bundle_of, entities_of, upload
from test_bundle_imports import world as world  # a fixture

from iki_server.accounts.models import User
from iki_server.bundles import export
from iki_server.core.ids import uuid7
from iki_server.entities import entries, services
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid, shape
from iki_server.org import registries
from iki_server.org.models import Project, ProjectMembership, ProjectRole, RegistryRole
from iki_server.signatures import services as signature_services
from iki_server.signatures import signing_keys
from iki_server.signatures.models import Signature
from iki_spec.bundles import proof, reading

pytestmark = pytest.mark.django_db

COMPOUND = "acme/protein.Compound"
#: Imatinib mesylate (Gleevec): the mesylate salt's structure and InChIKey.
IMATINIB_MESYLATE = {
    "smiles": "CC1=C(C=C(C=C1)NC(=O)C2=CC=C(C=C2)CN3CCN(CC3)C)NC4=NC=CC(=N4)C5=CN=CC=C5"
    ".CS(=O)(=O)O",
    "inchikey": "YLMAHDNUQAMNNX-UHFFFAOYSA-N",
    "vendor": "Selleck Chemicals",
    "catalogue_number": "S1026",
}
#: PubChem's CIDs for imatinib: the free base the chemist first gave, and the mesylate
#: salt the registrar corrected it to.
FREE_BASE_CID, MESYLATE_CID = 5291, 123596
HRID = "CPD-000042"
REGISTERED = "Registered from Selleck's certificate of analysis, lot S102601"
CORRECTED = "CID 5291 is imatinib free base; this compound is the mesylate salt (CID 123596)"


def imatinib(world: World) -> Entity:
    """At the source: a chemist registers imatinib mesylate through the project, as
    CPD-000042, from the vendor's certificate; a registrar corrects its PubChem CID, the free
    base's, to the mesylate salt's; and the project's record of it is a kinase assay hit."""
    chemist = User.objects.create_user("priya.shah@lab-a.example", "Priya Shah")
    ProjectMembership.objects.create(project=world.project, user=chemist, role=ProjectRole.EDITOR)
    registrar = User.objects.create_user("tomas.berg@lab-a.example", "Tomas Berg")
    RegistryRole.objects.create(registry=world.project.registry, user=registrar, role="registrar")
    made = services.create(
        chemist,
        COMPOUND,
        world.project,
        {
            **IMATINIB_MESYLATE,
            "name": "Kinase assay plate 7 hit: imatinib",
            "pubchem_cid": FREE_BASE_CID,
        },
        reason=REGISTERED,
    ).entity
    record = Entity.objects.get(pk=made.pk)
    Entity.objects.filter(pk__in=[record.pk, record.entry_id]).update(hrid=HRID)
    entry = record.entry
    assert entry is not None
    entries.curate(
        registrar,
        entry,
        {"pubchem_cid": MESYLATE_CID},
        reason=CORRECTED,
        expected_revision=entry.revision,
    )
    return Entity.objects.get(pk=record.pk)


def entry_line(path: Path) -> dict[str, Any]:
    (line,) = reading.read(path, {}, limit=1024**3).records("entries.ndjson")
    return line


def trail(entry: Entity) -> list[tuple[int, str, str, str, str]]:
    """Each revision of the entry: its number, kind, author's email (where they're from, for a
    placeholder), reason and time."""
    return [
        (
            r.number,
            r.kind,
            r.user.imported_identity.get("email", r.user.email) if r.user else "",
            r.reason,
            r.created_at.isoformat(),
        )
        for r in Revision.objects.filter(entity=entry).select_related("user").order_by("number")
    ]


def elsewhere(world: World, pubchem_cid: int) -> Entity:
    """Here: the medicinal chemistry project registered imatinib mesylate already, in the
    same registry, with this PubChem CID."""
    project = Project.objects.create(team=world.team, name="Medicinal chemistry")
    admin = world.users["admin"]
    ProjectMembership.objects.create(project=project, user=admin, role=ProjectRole.ADMIN)
    made = services.create(
        admin,
        COMPOUND,
        project,
        {**IMATINIB_MESYLATE, "name": "Imatinib reference stock", "pubchem_cid": pubchem_cid},
        reason="Reference standard for the ABL1 panel",
    ).entity
    entry = Entity.objects.get(pk=made.pk).entry
    assert entry is not None
    return entry


def test_an_entry_arrives_with_its_history(world: World, tmp_path: Path) -> None:
    path = bundle_of(world, tmp_path, lambda: [imatinib(world)], source=SOURCE)
    line = entry_line(path)
    assert line["hrid"] == HRID and line["values"]["pubchem_cid"] == MESYLATE_CID
    assert [(r["number"], r["kind"], r["reason"]) for r in line["revisions"]] == [
        (1, "created", REGISTERED),
        (2, "curated", CORRECTED),
    ]
    assert [(h["revision"], h["values"]["pubchem_cid"]) for h in line["history"]] == [
        (1, FREE_BASE_CID),
        (2, MESYLATE_CID),
    ]

    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]
    (row,) = entities_of(api, made)
    assert row["action"] == "new" and row["hrid_here"] == HRID
    assert row["why"] == "Its registry entry is registered here, with its history (2 revisions)."
    done = applied(api, made)
    assert done["state"] == "applied", done

    # Both revisions, by the chemist and the registrar (placeholders here), at their times,
    # for their reasons; the registrar's through no project, the chemist's through this one.
    entry = Entity.objects.get(pk=line["id"])
    assert entry.hrid == HRID and entry.registry_id == world.project.registry_id
    times = [r["created_at"] for r in line["revisions"]]
    assert trail(entry) == [
        (1, "created", "priya.shah@lab-a.example", REGISTERED, times[0]),
        (2, "curated", "tomas.berg@lab-a.example", CORRECTED, times[1]),
    ]
    chemist = User.objects.get(imported_identity__email="priya.shah@lab-a.example")
    assert chemist.is_placeholder and entry.created_by_id == chemist.pk
    first, second = Revision.objects.filter(entity=entry).order_by("number")
    assert (first.project_id, second.project_id) == (world.project.pk, None)
    record = Entity.objects.get(owner_project=world.project, entry=entry)
    assert record.hrid == HRID
    # The project's readers are told who made each and when, as at the source.
    shown = api.get(f"/entries/{HRID}/revisions").json()["items"]
    assert [(r["number"], r["user"]["name"], r["reason"]) for r in shown] == [
        (2, "Tomas Berg", CORRECTED),
        (1, "Priya Shah", REGISTERED),
    ]
    value = api.get(f"/entries/{HRID}/revisions/1").json()["values"]["pubchem_cid"]
    assert value == FREE_BASE_CID

    # It's registered as registering it would have: its identity is found, and its unique
    # PubChem CID is taken in the registry.
    found = services.registered(
        world.users["admin"], world.project, COMPOUND, {"inchikey": IMATINIB_MESYLATE["inchikey"]}
    )
    assert found.pk == entry.pk
    with pytest.raises(Invalid) as refused:
        services.create(
            world.users["admin"],
            COMPOUND,
            world.project,
            {
                "smiles": "CC(=O)OC1=CC=CC=C1C(=O)O",
                "inchikey": "BSYNRYMUTXBXSQ-UHFFFAOYSA-N",
                "name": "Aspirin control",
                "pubchem_cid": MESYLATE_CID,
            },
        )
    assert refused.value.errors["pubchem_cid"] == [
        f"is {HRID}’s already: no two entries in the registry share it."
    ]


def test_an_entry_here_keeps_its_own_history(world: World, tmp_path: Path) -> None:
    path = bundle_of(world, tmp_path, lambda: [imatinib(world)], source=SOURCE)
    here = elsewhere(world, MESYLATE_CID)
    before = trail(here)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    (row,) = entities_of(api, made)
    assert row["action"] == "new"
    assert row["why"] == (
        f"Its registry entry here is {here.hrid}. It keeps its own history: the bundle's "
        "isn't merged into it."
    )
    assert applied(api, made)["state"] == "applied"
    assert trail(here) == before
    assert len(before) == 1
    assert Entity.objects.get(owner_project=world.project, type=COMPOUND).entry_id == here.pk


def test_an_entry_here_with_another_fact_is_a_conflict(world: World, tmp_path: Path) -> None:
    path = bundle_of(world, tmp_path, lambda: [imatinib(world)], source=SOURCE)
    # Registered here with the free base's CID, which its registrars haven't corrected.
    here = elsewhere(world, FREE_BASE_CID)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    (row,) = entities_of(api, made)
    assert row["action"] == "conflict"
    assert row["why"] == (
        f"Its PubChem CID isn't {here.hrid}'s here: a registry fact only its registrars change."
    )
    assert not made["plan"]["applicable"]


def test_a_remapped_entry_comes_with_its_history(world: World, tmp_path: Path) -> None:
    """The source's ABL1 selectivity panel holds imatinib too, and its bundle went to a
    partner CRO's registry here first: the entry's ID is the partner's entry's. The kinase
    screen's bundle registers it in this registry under a new ID and HRID, with its
    history, each revision under a new ID too."""
    admin = world.users["admin"]
    panel_bundle = tmp_path / "panel.tar.gz"

    def both() -> list[Entity]:
        record = imatinib(world)
        panel = Project.objects.create(team=world.team, name="ABL1 selectivity panel")
        ProjectMembership.objects.create(project=panel, user=admin, role=ProjectRole.ADMIN)
        held = services.create(
            admin,
            COMPOUND,
            panel,
            {**IMATINIB_MESYLATE, "name": "Panel control: imatinib", "pubchem_cid": MESYLATE_CID},
        ).entity
        export.write(
            panel,
            [Entity.objects.get(pk=held.pk)],
            panel_bundle,
            by=admin,
            reason="r",
            selection="s",
        )
        return [record]

    path = bundle_of(world, tmp_path, both, source=SOURCE)
    line = entry_line(path)
    # The panel isn't told who registered imatinib, or who corrected it: no history.
    assert entry_line(panel_bundle)["id"] == line["id"]
    assert "revisions" not in entry_line(panel_bundle)
    partner = registries.create_registry("Partner", "", all_teams=True, teams=(), by=admin)
    contract = Project.objects.create(team=world.team, name="Partner screening", registry=partner)
    ProjectMembership.objects.create(project=contract, user=admin, role=ProjectRole.ADMIN)
    api = Api(world.browser("admin"))
    assert applied(api, upload(api, contract, panel_bundle))["state"] == "applied"
    theirs = Entity.objects.get(pk=line["id"])
    assert theirs.registry_id == partner.pk and theirs.hrid == HRID

    made = upload(api, world.project, path)
    (row,) = entities_of(api, made)
    assert row["action"] == "new" and row["hrid_here"] == ""
    assert row["why"] == (
        f"{HRID} is another entity's HRID here: it's registered with a new one, with its "
        "history (2 revisions)."
    )
    assert applied(api, made)["state"] == "applied"
    record = Entity.objects.get(owner_project=world.project, type=COMPOUND)
    mine = record.entry
    assert mine is not None
    assert mine.pk != theirs.pk and mine.registry_id == world.project.registry_id
    assert mine.hrid != HRID and record.hrid == mine.hrid
    times = [r["created_at"] for r in line["revisions"]]
    assert trail(mine) == [
        (1, "created", "priya.shah@lab-a.example", REGISTERED, times[0]),
        (2, "curated", "tomas.berg@lab-a.example", CORRECTED, times[1]),
    ]
    ids = {str(i) for i in Revision.objects.filter(entity=mine).values_list("pk", flat=True)}
    assert not ids & {r["id"] for r in line["revisions"]}


def test_an_older_bundle_registers_its_entries_as_the_applier(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A bundle made before ADR 0378, whose entries have their values only.
    with monkeypatch.context() as before:
        before.setattr(export, "_entry_histories", lambda project, found: {})
        path = bundle_of(world, tmp_path, lambda: [imatinib(world)], source=SOURCE)
    assert "revisions" not in entry_line(path)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    (row,) = entities_of(api, made)
    assert row["action"] == "new" and row["why"] == ""
    assert applied(api, made, reason="Moving the kinase screen here")["state"] == "applied"
    entry = Entity.objects.get(pk=entry_line(path)["id"])
    ((number, kind, email, reason, _),) = trail(entry)
    assert (number, kind, email) == (1, "created", world.users["admin"].email)
    assert reason == f"Imported from {SOURCE}: Moving the kinase screen here"
    assert services.current_values(services.specific(entry))["pubchem_cid"] == MESYLATE_CID


def test_an_entry_filled_through_another_project_goes_without_its_history(
    world: World, tmp_path: Path
) -> None:
    """Who filled in an entry's fact through another project, and when, is told only to that
    project (ADR 0115): the bundle doesn't tell it either."""
    admin = world.users["admin"]
    record = services.create(admin, COMPOUND, world.project, {**IMATINIB_MESYLATE}).entity
    other = Project.objects.create(team=world.team, name="Medicinal chemistry")
    ProjectMembership.objects.create(project=other, user=admin, role=ProjectRole.ADMIN)
    services.create(admin, COMPOUND, other, {**IMATINIB_MESYLATE, "pubchem_cid": MESYLATE_CID})
    record = Entity.objects.get(pk=record.pk)
    entry = record.entry
    assert entry is not None
    assert list(entry.revisions.order_by("number").values_list("project_id", flat=True)) == [
        world.project.pk,
        other.pk,
    ]
    out = tmp_path / "bundle.tar.gz"
    export.write(world.project, [record], out, by=admin, reason="r", selection="s")
    line = entry_line(out)
    assert line["values"]["pubchem_cid"] == MESYLATE_CID
    assert not {"revisions", "history", "created_at", "created_by"} & line.keys()


def signed(record: Entity, signer: User) -> Signature:
    """An approval of the record, pinning its entry's revision, signed as
    ``signatures.services.finish`` signs one: the fixture plugins have no type with an
    identity whose states are signed for."""
    record = Entity.objects.get(pk=record.pk)
    entry_revision = services.entry_revision(record)
    content = signature_services.canonical_content(record, record.revision, entry_revision)
    key, private = signing_keys.current()
    signed_at = timezone.now()
    signature_id = uuid7()
    document = {
        "format": proof.DOCUMENT_FORMAT,
        "id": str(signature_id),
        "deployment": signature_services.deployment(),
        "record": {
            "id": str(record.pk),
            "type": record.type,
            "hrid": record.hrid,
            "revision": record.revision,
            "entry": {"id": str(record.entry_id), "revision": entry_revision},
            "content_sha256": proof.sha256(content),
        },
        "change": {"field": "status", "from": "open", "to": "approved"},
        "signature": {"index": 0, "of": 1, "meaning": "approval"},
        "signer": {"id": str(signer.pk), "name": signer.name, "email": signer.email},
        "reason": "Hit confirmed against the mesylate reference standard",
        "signed_at": signed_at.isoformat(),
        "key": key.public,
    }
    text = proof.canonical(document)
    return Signature.objects.create(
        id=signature_id,
        entity=record,
        revision=record.revision,
        entry_revision=entry_revision,
        field="status",
        state="approved",
        index=0,
        meaning="approval",
        signer=signer,
        signer_ref=str(signer.pk),
        signed_at=signed_at,
        document=text,
        signature=private.sign(text.encode()),
        key=key.public,
        content=content,
        deployment=signature_services.deployment(),
        history_seen=signature_services.history_seen(),
    )


def record_check(signature: Signature) -> proof.Check:
    (check,) = [c for c in signature_services.verify(signature) if c.name == "record"]
    return check


def test_a_signature_pinning_an_entry_revision_verifies_its_entrys_values(
    world: World, tmp_path: Path
) -> None:
    made: list[str] = []

    def approved() -> list[Entity]:
        record = imatinib(world)
        made.append(str(signed(record, world.users["admin"]).pk))
        return [record]

    path = bundle_of(world, tmp_path, approved, source=SOURCE)
    api = Api(world.browser("admin"))
    assert applied(api, upload(api, world.project, path))["state"] == "applied"
    signature = Signature.objects.get(pk=made[0])
    assert signature.entry_revision == 2 and signature.bundle_import_id is not None
    check = record_check(signature)
    assert check.ok, check.detail
    assert check.detail.endswith(
        "; its entry’s values signed are its revision 2’s, as its history came with the import."
    )

    # Its entry's history changed outside Iki, the signature no longer holds.
    entry = Entity.objects.get(owner_project=world.project, type=COMPOUND).entry
    assert entry is not None
    (part,) = [p for p in shape(COMPOUND).parts if p.entry and not p.extension]
    with connection.cursor() as cursor:
        cursor.execute("SET session_replication_role = replica")
        part.history._default_manager.filter(entity_id=entry.pk, revision=2).update(
            pubchem_cid=FREE_BASE_CID
        )
        cursor.execute("SET session_replication_role = DEFAULT")
    check = record_check(Signature.objects.get(pk=signature.pk))
    assert not check.ok and "`pubchem_cid`" in check.detail, check.detail
    assert json.loads(signature.content)["values"]["pubchem_cid"] == MESYLATE_CID
