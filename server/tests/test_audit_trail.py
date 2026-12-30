"""A record's audit trail (ADR 0176): narrowed by person and field, who changed it, and the
whole trail as CSV for inspection, which tells nobody more than reading the record's
revisions does, and writes no cell a spreadsheet would run."""

import csv
import io
from datetime import UTC, datetime
from typing import Any

import pytest
from activity_csv import exported_csv
from api_client import Api, problem
from live_scim import live_token
from org_world import World
from test_api_entities import api_as, create, patch
from test_registries import PROTEIN, SEQUENCE, registrar
from test_signatures import lab, lot, signed, world

from iki_server.audit.models import AuditEvent
from iki_server.entities.models import ProjectLink
from iki_server.org.models import Project, ProjectMembership, ProjectRole

pytestmark = pytest.mark.django_db

__all__ = ["lab", "world"]  # fixtures, from test_signatures


def trail(api: Api, ref: str, **params: Any) -> list[dict[str, str]]:
    response = api.get(f"/entities/{ref}/revisions.csv", **params)
    assert response.status_code == 200, response.content
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    header, *rows = list(csv.reader(io.StringIO(response.getvalue().decode())))
    return [dict(zip(header, row, strict=True)) for row in rows]


def edited(world: World) -> str:
    """A sequence the editor made, then the admin renamed: two people, three fields."""
    ref: str = create(api_as(world), world.project, {"bases": "ACGT", "name": "a"}).json()["id"]
    done = patch(
        api_as(world, "admin"),
        ref,
        {"values": {"name": "b", "topology": "circular"}, "reason": "Rename"},
        '"1"',
    )
    assert done.status_code == 200, done.content
    return ref


def test_the_trail_narrows_to_a_person_or_a_field(world: World) -> None:
    ref = edited(world)
    api = api_as(world, "viewer")
    editor, admin = (str(world.users[p].pk) for p in ("editor", "admin"))

    def numbers(**query: Any) -> list[int]:
        found = api.get(f"/entities/{ref}/revisions", **query)
        assert found.status_code == 200, found.content
        return [r["number"] for r in found.json()["items"]]

    assert numbers() == [2, 1]
    assert numbers(person=editor) == [1]
    assert numbers(person=admin) == [2]
    assert numbers(field="topology") == [2, 1]
    assert numbers(field="topology", person=admin) == [2]
    assert numbers(field="topology", person=editor) == [1]
    # Its bases are its registry entry's (ADR 0115): no revision of the record set them.
    assert numbers(field="bases") == []
    problem(api.get(f"/entities/{ref}/revisions", person="nobody"), 422, "validation_failed")


def test_who_changed_it_is_everyone_who_made_a_revision(world: World) -> None:
    ref = edited(world)
    people = api_as(world, "viewer").every(f"/entities/{ref}/contributors")
    assert [p["email"] for p in people] == ["admin@example.com", "editor@example.com"]
    problem(api_as(world, "outsider").get(f"/entities/{ref}/contributors"), 404, "not_found")


def test_the_trail_downloads_a_row_for_each_value_each_revision_set(world: World) -> None:
    ref = edited(world)
    rows = trail(api_as(world, "viewer"), ref)
    assert [(r["Of"], r["Revision"], r["Field"], r["Before"], r["After"]) for r in rows] == [
        ("Record", "1", "Name", "", "a"),
        ("Record", "1", "Topology", "", "linear"),
        ("Record", "2", "Name", "a", "b"),
        ("Record", "2", "Topology", "linear", "circular"),
        # A sequence's bases are its registry entry's (ADR 0115): its revisions follow.
        ("Registry entry", "1", "Bases", "", "ACGT"),
    ]
    renamed = rows[2]
    assert renamed["Who"] == "Admin" and renamed["Email"] == "admin@example.com"
    assert renamed["How"] == "Web app" and renamed["Reason"] == "Rename"
    assert renamed["What"] == "Edited" and renamed["Record"] == rows[4]["Record"]
    assert rows[4]["Who"] == "Editor" and rows[4]["What"] == "Created"
    assert renamed["Project"] == world.project.name
    # In UTC, as the record's page says it.
    assert len(renamed["When (UTC)"]) == len("2026-11-21 09:14:52")
    event = AuditEvent.objects.get(action="entity.trail_exported")
    assert event.actor == world.users["viewer"] and event.target_id == ref
    assert event.project == world.project
    assert event.data["revision"] == 2 and event.data["file"].endswith(" audit trail.csv")


def test_only_someone_who_can_read_it_downloads_its_trail(world: World) -> None:
    ref = edited(world)
    problem(api_as(world, "outsider").get(f"/entities/{ref}/revisions.csv"), 404, "not_found")
    assert not AuditEvent.objects.filter(action="entity.trail_exported").exists()


def test_no_cell_of_the_trail_runs_as_a_formula(world: World) -> None:
    api = api_as(world)
    ref = create(api, world.project, {"bases": "ACGT", "name": "a"}).json()["id"]
    formula = '=HYPERLINK("https://example.com","x")'
    done = patch(api, ref, {"values": {"name": "@SUM(A1)"}, "reason": formula}, '"1"')
    assert done.status_code == 200, done.content
    [renamed] = [r for r in trail(api, ref) if r["Of"] == "Record" and r["Revision"] == "2"]
    assert renamed["Reason"] == "'" + formula
    assert renamed["After"] == "'@SUM(A1)"


def test_a_signed_state_says_who_signed_what_it_means_and_why(lab: World) -> None:
    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review", reason="Ready")
    [state] = [
        r
        for r in trail(api_as(lab, "viewer"), made["id"])
        if r["Of"] == "Record" and r["Revision"] == "2"
    ]
    assert state["What"] == "Status set to In review, from Open"
    assert state["Field"] == "Status" and state["After"] == "In review"
    assert state["Signatures"].startswith("Authored by Editor on ")
    assert state["Signatures"].endswith(" UTC. Meaning: Authorship. Reason: “Ready”.")


def test_a_records_trail_has_its_entrys_revisions_as_its_reader_is_told_them(
    world: World,
) -> None:
    rival = Project.objects.create(team=world.team, name="Rival Screens")
    ProjectMembership.objects.create(
        project=rival, user=world.users["outsider"], role=ProjectRole.ADMIN
    )
    editor, outsider = api_as(world, "editor"), api_as(world, "outsider")
    mine = create(editor, world.project, {"sequence": SEQUENCE, "name": "Secret lead"}, PROTEIN)
    assert mine.status_code == 201, mine.content
    theirs = create(outsider, rival, {"sequence": SEQUENCE}, PROTEIN).json()

    # The Atlas's editor registered it: the Atlas is told so, in full.
    ours = [r for r in trail(editor, mine.json()["id"]) if r["Of"] == "Registry entry"]
    assert ours and {r["Email"] for r in ours} == {"editor@example.com"}
    # The rival is told what the entry's first revision set, never who, how or when.
    told = trail(outsider, theirs["id"])
    entry = [r for r in told if r["Of"] == "Registry entry"]
    assert entry and {r["Who"] for r in entry} == {"Made through a project you can’t read"}
    assert all(
        not r[k]
        for r in entry
        for k in (
            "Person ID",
            "Current name",
            "Current email",
            "Project",
            "Current project",
            "Agent",
        )
    )
    assert {r["When (UTC)"] for r in entry} == {""} and {r["How"] for r in entry} == {""}
    assert any(r["After"] == SEQUENCE for r in entry)
    download = outsider.get(f"/entities/{theirs['id']}/revisions.csv").getvalue().decode()
    assert "editor@example.com" not in download and "Secret lead" not in download
    # Nor does narrowing by person, or listing who changed it, say who made it.
    editor_id = str(world.users["editor"].pk)
    entry_id = theirs["entry"]["id"]
    narrowed = outsider.get(f"/entries/{entry_id}/revisions", person=editor_id).json()
    assert narrowed["items"] == []
    path = f"/entries/{entry_id}/revisions"
    [original] = editor.get(path, person=editor_id).json()["items"]
    assert original["project_id"] == str(world.project.pk)
    assert editor.get(f"{path}/1").json()["project_id"] == original["project_id"]
    for hidden in [outsider.every(path)[0], outsider.get(f"{path}/1").json()]:
        assert "project_id" not in hidden and hidden.get("recorded_project_name") is None
    # A registrar may know who made a change without access to that person's project.
    curator = registrar(world)
    for change in [curator.every(path)[0], curator.get(f"{path}/1").json()]:
        assert change["user"]["id"] == editor_id
        assert "project_id" not in change and change.get("recorded_project_name") is None
    people = outsider.every(f"/entities/{theirs['id']}/contributors")
    assert [p["email"] for p in people] == ["outsider@example.com"]


def test_who_finds_the_address_at_the_change_after_a_rename(world: World) -> None:
    from django.http import QueryDict

    from iki_server.accounts.models import User
    from iki_server.audit.filters import FilterForm, filtered
    from iki_server.entities import services
    from iki_server.entities.models import Entity

    ref = edited(world)
    editor = world.users["editor"]
    User.objects.filter(pk=editor.pk).update(email="new@example.com")

    def numbers(**filters: str) -> list[int]:
        query = QueryDict(mutable=True)
        query.update({"target": ref, "project": str(world.project.pk), **filters})
        _, changes = filtered(FilterForm(query, zone=UTC))
        return list(changes.values_list("number", flat=True))

    assert numbers(person=editor.email) == [1]
    assert numbers(person="EDITOR@EX") == [1]
    assert numbers(person="new@example.com") == []
    assert numbers(actor=str(editor.pk)) == [1]
    assert numbers(actor=editor.email) == [1]
    assert numbers(actor="new@example.com") == []

    # A revision with an author but no recorded address follows the current account.
    author = User.objects.get(pk=editor.pk)
    author.email = ""
    services.update(author, Entity.objects.get(pk=ref), {"name": "c"}, expected_revision=2)
    assert numbers(person="new@EX") == [3]
    assert numbers(actor="new@example.com") == [3]
    assert numbers(person=editor.email) == [1]
    assert sorted(numbers(actor=str(editor.pk))) == [1, 3]


def test_linked_record_revisions_keep_the_owner_project_private(world: World) -> None:
    ref = edited(world)
    other = Project.objects.create(team=world.team, name="Other lab")
    ProjectMembership.objects.create(
        project=other, user=world.users["outsider"], role=ProjectRole.ADMIN
    )
    ProjectLink.objects.create(entity_id=ref, project=other)
    reader = api_as(world, "outsider")
    path = f"/entities/{ref}"
    revisions = reader.every(f"{path}/revisions")
    assert len(revisions) == 2
    changes = reader.every(f"/projects/{other.pk}/changes")
    assert any(r["entity"]["id"] == ref for r in changes)
    provenance = reader.get(f"{path}/provenance").json()
    assert provenance["name"]["number"] == 2
    detail = reader.get(f"{path}/revisions/1").json()
    assert detail["number"] == 1
    for row in [*revisions, *changes, *provenance.values(), detail]:
        assert "project_id" not in row and row.get("recorded_project_name") is None
    rows = trail(reader, ref)
    assert rows and all(not r["Project"] and not r["Current project"] for r in rows)


def test_the_trail_holds_the_revisions_its_export_event_records(world: World) -> None:
    """The file is the trail as its download recorded it (ADR 0207): the record's and its
    entry's revisions up to those in ``entity.trail_exported``, however late its body is
    read. Edits made after the download started are in the next one."""
    editor = api_as(world, "editor")
    made = create(editor, world.project, {"sequence": SEQUENCE, "name": "Lead"}, PROTEIN).json()
    curator = registrar(world)
    seen = curator.get(f"/entries/{made['hrid']}")
    response = api_as(world, "viewer").get(f"/entities/{made['id']}/revisions.csv")
    assert response.status_code == 200, response.content
    # Before its body is read, the record is renamed and its entry's facts change.
    renamed = patch(editor, made["id"], {"values": {"name": "Renamed"}, "reason": "Rename"}, '"1"')
    assert renamed.status_code == 200, renamed.content
    curated = curator.patch(
        f"/entries/{made['hrid']}",
        {"values": {"hazard": "bsl2"}, "reason": "Biosafety committee, 2026-11-24"},
        headers={"If-Match": seen["ETag"]},
    )
    assert curated.status_code == 200, curated.content
    # Even an event referring to the frozen revision belongs to the next export.
    late = AuditEvent.objects.create(
        action="entity.date_rules_checked",
        target_type="entity",
        target_id=made["id"],
        project=world.project,
        actor=world.users["editor"],
        via="api",
        data={"revision": 1, "date_rules": []},
    )
    header, *rows = list(csv.reader(io.StringIO(response.getvalue().decode())))
    held = {(r[header.index("Of")], r[header.index("Revision")]) for r in rows}
    assert held == {("Record", "1"), ("Registry entry", "1")}
    assert "Renamed" not in response.getvalue().decode()
    event = AuditEvent.objects.get(action="entity.trail_exported")
    assert event.data["revision"] == 1 and event.data["entry_revision"] == 1
    # The next download holds both edits, and says so.
    again = trail(api_as(world, "viewer"), made["id"])
    assert {(r["Of"], r["Revision"]) for r in again} >= {("Record", "2"), ("Registry entry", "2")}
    (later,) = [r for r in again if r["Event ID"] == str(late.pk)]
    assert later["Who"] == later["Email"] == later["Project"] == ""
    assert later["Person ID"] == str(world.users["editor"].pk)
    assert later["Current name"] == world.users["editor"].name
    latest = AuditEvent.objects.filter(action="entity.trail_exported").latest("occurred_at")
    assert latest.data["revision"] == 2 and latest.data["entry_revision"] == 2


def test_csv_includes_decisions_even_when_no_state_was_set(lab: World) -> None:
    from test_signatures import begin

    from iki_server.audit import log
    from iki_server.entities.models import Entity
    from iki_server.signatures import services

    ref = lot(lab)["id"]
    attempt = begin(lab, "editor", ref, "in_review")
    services.fail(attempt, services.Failure("cancelled", "Cancelled sign-in"))
    signed(lab, "editor", ref, "in_review")
    pending = signed(lab, "admin", ref, "approved")
    answer = api_as(lab, "admin").post(
        f"/signatures/{pending.signature_id}/withdrawal", {"reason": "Wrong lot"}
    )
    assert answer.status_code == 200
    record = Entity.objects.get(pk=ref)
    private = Project.objects.create(team=lab.team, name="Restricted")
    for project in [lab.project, private]:
        log.record(
            "entity.date_rules_checked",
            actor=lab.users["admin"],
            target=record,
            project=project,
            data={
                "revision": 2,
                "date_rules": [{"rule": "expiry", "on": "2026-11-21"}],
                "unrelated": "unpublished",
            },
        )
    rows = [r for r in trail(api_as(lab, "viewer"), ref) if r["Of"] == "Audit"]
    assert [r["Action"] for r in rows].count("signature.requested") == 3
    (failed,) = [r for r in rows if r["Action"] == "signature.failed"]
    assert failed["Reason"] == "Cancelled sign-in" and str(attempt.pk) in failed["After"]
    (withdrawn,) = [r for r in rows if r["Action"] == "signature.withdrawn"]
    assert withdrawn["Reason"] == "Wrong lot" and str(pending.signature_id) in withdrawn["After"]
    (checked,) = [r for r in rows if r["Action"] == "entity.date_rules_checked"]
    assert "expiry" in checked["After"] and "2026-11-21" in checked["After"]
    assert not any("Restricted" in str(row) or "unpublished" in str(row) for row in rows)
    assert all(r["Event ID"] and r["Action"] != "entity.trail_exported" for r in rows)


@pytest.mark.usefixtures("s3")
def test_recorded_and_current_identity_after_provisioning(world: World) -> None:
    from test_scim import Scim, enabled_provider, okta_user

    from iki_server.accounts.models import User
    from iki_server.audit import log
    from iki_server.entities.models import Entity, Revision

    ref = edited(world)
    editor = world.users["editor"]
    event = log.record(
        "entity.linked", actor=editor, target=Entity.objects.get(pk=ref), project=world.project
    )
    # The editor signed in before SCIM, with an address the provider verified.
    User.objects.filter(pk=editor.pk).update(email_verified_by=enabled_provider())
    scim = Scim(live_token(world.users["org_admin"]))
    assert scim.post("/Users", okta_user(editor.email)).status_code == 201
    assert (
        scim.patch(
            f"/Users/{editor.pk}",
            {"op": "Replace", "path": 'emails[type eq "work"].value', "value": "ada@example.com"},
        ).status_code
        == 200
    )
    Project.objects.filter(pk=world.project.pk).update(name="New project")
    viewer = api_as(world, "viewer")
    first = viewer.get(f"/entities/{ref}/revisions").json()["items"][-1]
    assert first["user"]["id"] == str(editor.pk)
    assert first["user"]["email"] == "ada@example.com"
    assert first["recorded_user_email"] == editor.email
    assert first["recorded_user_name"] == editor.name
    assert first["recorded_project_name"] == world.project.name
    assert first["project_id"] == str(world.project.pk)
    detail = viewer.get(f"/entities/{ref}/revisions/1").json()
    assert detail["project_id"] == first["project_id"]
    assert detail["recorded_project_name"] == first["recorded_project_name"]
    changes = viewer.every(f"/projects/{world.project.pk}/changes")
    assert any(r["entity"]["id"] == ref and r["project_id"] == first["project_id"] for r in changes)
    rows = [r for r in trail(viewer, ref) if r["Person ID"] == str(editor.pk)]
    assert {r["Of"] for r in rows} == {"Record", "Registry entry", "Audit"}
    for row in rows:
        assert (row["Who"], row["Email"], row["Project"]) == (
            editor.name,
            editor.email,
            world.project.name,
        )
        assert (row["Current name"], row["Current email"], row["Current project"]) == (
            "Ada Lovelace",
            "ada@example.com",
            "New project",
        )
    result = exported_csv(world.browser("auditor"), {"target": ref, "actor": editor.email})
    exported = list(csv.DictReader(io.StringIO(result.decode())))
    assert {r["Action"] for r in exported} == {"entity.linked", "revision.created"}
    creation = Revision.objects.get(entity_id=ref, number=1)
    assert creation.project_id == world.project.pk
    assert {r["Event ID"]: datetime.fromisoformat(r["Time (UTC)"]) for r in exported} == {
        str(event.pk): event.occurred_at,
        str(creation.pk): creation.created_at,
    }
    for row in exported:
        assert (row["Actor ID"], row["Actor"], row["Actor name"]) == (
            str(editor.pk),
            editor.email,
            editor.name,
        )
        assert row["Project"] == world.project.name and row["Current project"] == "New project"
        assert row["Current actor name"] == "Ada Lovelace"
        assert row["Current actor email"] == "ada@example.com"
