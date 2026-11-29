"""Lab lists (ADR 0270): dropdowns a lab curates itself. A list's options are registry
entries every project in the registry picks from; its registrars and the list's curators
add, relabel, reorder, archive and supersede them, each with a reason, audited; a record
keeps an option archived since; a plugin's starting options seed each registry, and an
upgrade never undoes what a lab did to them."""

import dataclasses
from csv import reader as csv_rows
from typing import Any

import pytest
from api_client import Api, problem
from django.db import connection
from django.test.utils import CaptureQueriesContext
from org_world import World, build_world, post
from test_oauth import bearer, signed_in_token
from test_states import QA

from iki_server.audit.models import AuditEvent
from iki_server.entities import checking, constraints, entries, lists, registry, services
from iki_server.entities.models import Entity, Revision, RuleHold
from iki_server.entities.values import Invalid, shape
from iki_server.notifications.models import Notification
from iki_server.org.models import (
    Project,
    ProjectMembership,
    ProjectRole,
    Registry,
    RegistryRole,
)
from iki_spec.model import LIST_CODE, LIST_HRID_PREFIX, LIST_POSITION, ListSpec, Rule

pytestmark = pytest.mark.django_db

METHOD = "acme/protein.PurificationMethod"
CATEGORY = "acme/protein.MethodCategory"
PREP = "acme/protein.Prep"
OPTIONS = f"/lists/{METHOD}/options"


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def rival(world: World) -> Project:
    """Another project in the Kinase Atlas's registry, where only the outsider is."""
    project = Project.objects.create(team=world.team, name="Rival Screens")
    ProjectMembership.objects.create(
        project=project, user=world.users["outsider"], role=ProjectRole.ADMIN
    )
    return project


def api_as(world: World, principal: str) -> Api:
    return Api(world.browser(principal))


def registrar(world: World, principal: str = "auditor") -> Api:
    admin = api_as(world, "org_admin")
    user = world.users[principal]
    granted = admin.post(
        f"/registries/{Registry.default().pk}/roles", {"role": "registrar", "user": str(user.pk)}
    )
    assert granted.status_code in (200, 201), granted.content
    return api_as(world, principal)


def curator(world: World, principal: str = "auditor", type_name: str = METHOD) -> Api:
    admin = api_as(world, "org_admin")
    user = world.users[principal]
    granted = admin.post(
        f"/registries/{Registry.default().pk}/roles",
        {"role": "list_curator", "list": type_name, "user": str(user.pk)},
    )
    assert granted.status_code in (200, 201), granted.content
    return api_as(world, principal)


def options(api: Api, project: Project | None, **query: Any) -> list[dict[str, Any]]:
    """A list's options as a project's member reads them, or with no project as its
    registry's curators do."""
    at = {"project": str(project.pk)} if project is not None else scope()
    response = api.get(OPTIONS, **at, **query)
    assert response.status_code == 200, response.content
    found: list[dict[str, Any]] = response.json()["items"]
    return found


def option(api: Api, project: Project | None, code: str) -> dict[str, Any]:
    return next(o for o in options(api, project, archived=True) if o["code"] == code)


def read_at(api: Api, code: str) -> dict[str, str]:
    """If-Match: the option's revision as its curator reads it now (ADR 0289)."""
    return {"If-Match": f'"{option(api, None, code)["revision"]}"'}


def order(api: Api) -> dict[str, int]:
    """Each option's revision as a curator reads the list now: what a new order names."""
    return {o["code"]: o["revision"] for o in options(api, None, archived=True)}


def prep(api: Api, project: Project, values: dict[str, Any]) -> Any:
    return api.post("/entities", {"type": PREP, "project": str(project.pk), "values": values})


def scope(world: World | None = None) -> dict[str, str]:
    return {"registry": str(Registry.default().pk)}


# --- Starting options and reading ------------------------------------------------------------


def test_a_registry_starts_with_the_plugins_options_in_order(world: World) -> None:
    editor = api_as(world, "editor")
    listed = editor.get("/lists", project=str(world.project.pk))
    assert listed.status_code == 200, listed.content
    by_type = {item["type"]: item for item in listed.json()["items"]}
    assert by_type[METHOD]["options"] == 3 and by_type[CATEGORY]["options"] == 1
    assert by_type[METHOD]["label_plural"] == "Purification methods"
    assert not by_type[METHOD]["can"]["curate"]
    found = options(editor, world.project)
    assert [(o["code"], o["label"], o["position"]) for o in found] == [
        ("protein_a", "Protein A affinity", 1),
        ("sec", "Size exclusion", 2),
        ("dialysis", "Dialysis", 3),
    ]
    assert found[0]["description"].startswith("Captured on a Protein A column")
    # A starting option's reference to another list names that list's option by its ID.
    category = editor.every(f"/lists/{CATEGORY}/options", project=str(world.project.pk))
    assert found[0]["values"]["category"] == category[0]["id"]
    assert found[2]["values"].get("category") is None
    # Members don't see how often each is used: that's for its curators.
    assert all(o["uses"] is None for o in found)
    # The entity types say it's a list, for forms to show a dropdown.
    types = {t["name"]: t for t in editor.every("/entity-types")}
    assert types[METHOD]["lab_list"] and not types[PREP]["lab_list"]
    # A list spends no HRID prefix: its options are numbered in the sequence every list's
    # options share, which only gives their pages an address (ADR 0295).
    assert types[METHOD]["hrid_prefix"] is None and types[CATEGORY]["hrid_prefix"] is None
    numbered = [o["hrid"] for o in found] + [category[0]["hrid"]]
    assert all(h.startswith(f"{LIST_HRID_PREFIX}-") for h in numbered), numbered
    assert len(set(numbered)) == len(numbered)
    # Each starting option's first revision says where it came from.
    first = editor.get(f"/entries/{found[0]['id']}/revisions").json()["items"][-1]
    assert first["kind"] == "created" and first["user"] is None
    assert first["reason"] == "A starting option of acme/protein 3.0.0."


def test_a_lists_options_page_in_order_and_are_found_by_code_or_label(world: World) -> None:
    editor = api_as(world, "editor")
    at = {"project": str(world.project.pk)}
    first = editor.get(OPTIONS, **at, limit=2).json()
    assert [o["code"] for o in first["items"]] == ["protein_a", "sec"]
    rest = editor.get(OPTIONS, **at, limit=2, cursor=first["next_cursor"]).json()
    assert ([o["code"] for o in rest["items"]], rest["next_cursor"]) == (["dialysis"], None)
    assert [o["code"] for o in options(editor, world.project, q="EXCLU")] == ["sec"]
    assert [o["code"] for o in options(editor, world.project, q="dialy")] == ["dialysis"]
    # A project is named by its ID: a slug is the web app's.
    body = problem(editor.get(OPTIONS, project=world.project.slug), 422, "validation_failed")
    assert [e["parameter"] for e in body["errors"]] == ["project"]


def test_an_option_is_found_exactly_by_its_label_or_code_behind_its_partial_matches(
    world: World,
) -> None:
    """A sheet's cell opened on an option asks for it exactly: a search for its label
    gives the first of the options whose labels have it in them, in the list's order, and
    in a long list those may all come before it."""
    admin = registrar(world)
    user, registry = world.users["auditor"], Registry.default()
    for n in range(1, 61):
        lists.add(
            user, registry, METHOD, {"code": f"ni_nta_{n}", "label": f"Ni-NTA affinity, {n} mL"}
        )
    added = admin.post(OPTIONS, {"code": "imac", "label": "Ni-NTA affinity"}, **scope(world))
    assert added.status_code == 201, added.content
    editor = api_as(world, "editor")
    at = {"project": str(world.project.pk)}
    searched = editor.get(OPTIONS, **at, q="Ni-NTA affinity", limit=50).json()
    assert len(searched["items"]) == 50 and searched["next_cursor"]
    assert "imac" not in [o["code"] for o in searched["items"]]
    for text in ("Ni-NTA affinity", "ni-nta AFFINITY ", "IMAC"):
        found = editor.get(OPTIONS, **at, exact=text).json()
        assert [o["code"] for o in found["items"]] == ["imac"], text
        assert found["next_cursor"] is None
    assert editor.get(OPTIONS, **at, exact="Ni-NTA").json()["items"] == []
    # A dropdown's: what's archived isn't offered, unless asked for.
    archived = admin.post(
        f"{OPTIONS}/imac/archive",
        {"reason": "Column retired"},
        headers={"If-Match": f'"{added.json()["revision"]}"'},
        **scope(world),
    )
    assert archived.status_code == 200, archived.content
    assert editor.get(OPTIONS, **at, exact="IMAC").json()["items"] == []
    every = editor.get(OPTIONS, **at, exact="IMAC", archived=True).json()["items"]
    assert [o["code"] for o in every] == ["imac"]


def test_asking_for_no_ones_lists_names_the_parameter_to_give(world: World) -> None:
    refused = problem(api_as(world, "editor").get("/lists"), 422, "validation_failed")
    # `project` is a query parameter, named as one (ADR 0027), not a body field's pointer.
    assert refused["errors"] == [
        {"parameter": "project", "detail": "Give `project` or `registry`."}
    ]


def test_seeding_again_adds_only_what_a_registry_lacks(world: World) -> None:
    """An upgrade's new starting options are added at the end; a relabel, a reorder or an
    archive the lab made stays as it is, and what the lab added keeps its label."""
    admin = registrar(world)
    sec = option(admin, None, "sec")
    relabelled = admin.patch(
        f"{OPTIONS}/sec",
        {"label": "SEC (Superdex 200)", "reason": "The column we use"},
        headers={"If-Match": f'"{sec["revision"]}"'},
        **scope(world),
    )
    assert relabelled.status_code == 200, relabelled.content
    archived = admin.post(
        f"{OPTIONS}/dialysis/archive",
        {"reason": "We desalt instead"},
        headers=read_at(admin, "dialysis"),
        **scope(world),
    )
    assert archived.status_code == 200, archived.content
    ours = admin.post(OPTIONS, {"code": "imac", "label": "Ni-NTA"}, **scope(world))
    assert ours.status_code == 201, ours.content
    method = registry.types()[METHOD]
    assert method.list_spec is not None
    upgraded = dataclasses.replace(
        method,
        list_spec=ListSpec(
            options=(
                *method.list_spec.options,
                {"code": "hic", "label": "Hydrophobic interaction", "category": "chromatography"},
                {"code": "nickel", "label": "ni-nta"},
            )
        ),
    )
    every = dict(registry.types())
    every[METHOD] = upgraded
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(registry, "types", lambda: every)
        report = lists.seed()
    assert report == [f"{METHOD} in {Registry.default().name}: hic"]
    found = options(admin, None, archived=True)
    assert [(o["code"], o["label"], o["archived"]) for o in found] == [
        ("protein_a", "Protein A affinity", False),
        ("sec", "SEC (Superdex 200)", False),
        ("dialysis", "Dialysis", True),
        ("imac", "Ni-NTA", False),
        ("hic", "Hydrophobic interaction", False),
    ]
    assert found[-1]["position"] == 5
    assert lists.seed() == []


def test_every_project_in_the_registry_reads_its_lists_and_no_other(
    world: World, rival: Project
) -> None:
    outsider = api_as(world, "outsider")
    mine = options(api_as(world, "editor"), world.project)
    theirs = options(outsider, rival)
    assert [o["id"] for o in theirs] == [o["id"] for o in mine]
    # Reading an option as an entry works for any project in the registry.
    assert outsider.get(f"/entries/{mine[0]['id']}").status_code == 200
    # Another registry has options of its own, which the first's projects don't see.
    other = Registry.objects.create(name="Partner registry", all_teams=False)
    other.teams.add(world.team)
    partner = Project.objects.create(team=world.team, name="Partner work", registry=other)
    ProjectMembership.objects.create(
        project=partner, user=world.users["team_member"], role=ProjectRole.EDITOR
    )
    separate = options(api_as(world, "team_member"), partner)
    assert [o["code"] for o in separate] == ["protein_a", "sec", "dialysis"]
    assert {o["id"] for o in separate}.isdisjoint(o["id"] for o in mine)
    problem(outsider.get(OPTIONS, project=str(partner.pk)), 404, "not_found")
    problem(outsider.get(OPTIONS, registry=str(other.pk)), 404, "not_found")
    problem(outsider.get(f"/entries/{separate[0]['id']}"), 404, "not_found")
    problem(api_as(world, "editor").get(OPTIONS), 422, "validation_failed")
    problem(
        api_as(world, "editor").get(f"/lists/{PREP}/options", project=str(world.project.pk)),
        404,
        "not_found",
    )


# --- Picking --------------------------------------------------------------------------------


def test_a_record_picks_an_option_and_shows_its_code_and_label(world: World) -> None:
    editor = api_as(world, "editor")
    found = {o["code"]: o for o in options(editor, world.project)}
    made = prep(
        editor,
        world.project,
        {
            "name": "Anti-HER2 prep 12",
            "method": found["protein_a"]["id"],
            "polishing": [found["sec"]["id"]],
            "steps": [{"method": found["dialysis"]["id"], "note": "Overnight, 4 °C"}],
        },
    )
    assert made.status_code == 201, made.content
    body = made.json()
    assert body["values"]["method"] == found["protein_a"]["id"]
    ref = body["refs"][found["protein_a"]["id"]]
    assert ref["code"] == "protein_a" and ref["title"] == "Protein A affinity"
    assert not ref["superseded"]
    # An option is nobody's record: it isn't made through /entities.
    problem(
        editor.post(
            "/entities",
            {"type": METHOD, "project": str(world.project.pk), "values": {"code": "x"}},
        ),
        422,
        "validation_failed",
    )
    # Nor does a member curate the list.
    problem(
        editor.post(OPTIONS, {"code": "hplc", "label": "HPLC"}, project=str(world.project.pk)),
        403,
        "forbidden",
    )


def test_an_archived_option_stays_on_the_records_that_have_it(world: World) -> None:
    editor, admin = api_as(world, "editor"), registrar(world)
    dialysis = option(editor, world.project, "dialysis")
    made = prep(editor, world.project, {"name": "Prep 7", "method": dialysis["id"]}).json()
    archived = admin.post(
        f"{OPTIONS}/dialysis/archive",
        {"reason": "Replaced by desalting"},
        headers=read_at(admin, "dialysis"),
        **scope(world),
    )
    assert archived.status_code == 200 and archived.json()["archived"], archived.content
    assert "dialysis" not in [o["code"] for o in options(editor, world.project)]
    # The list says how many it offers and how many it doesn't, as its page counts them.
    listed = editor.get(f"/lists/{METHOD}", project=str(world.project.pk)).json()
    assert (listed["options"], listed["retired"]) == (2, 1)
    # A record's option, or a filter's, is read by its ID or HRID, whatever became of it,
    # without reading the list: a list may have thousands.
    sec = option(editor, world.project, "sec")
    for named in ({"id": [dialysis["id"], sec["id"]]}, {"hrid": [dialysis["hrid"], sec["hrid"]]}):
        found = options(editor, world.project, **named)
        assert [(o["code"], o["archived"]) for o in found] == [
            ("sec", False),
            ("dialysis", True),
        ], named
    too_many = editor.get(OPTIONS, project=str(world.project.pk), hrid=["OPTION-000001"] * 101)
    problem(too_many, 422, "validation_failed")
    # A new record can't pick it.
    refused = problem(
        prep(editor, world.project, {"name": "Prep 8", "method": dialysis["id"]}),
        422,
        "validation_failed",
    )
    assert "archived" in str(refused["errors"])
    # A record that has it keeps it through an edit of something else.
    entity = editor.get(f"/entities/{made['id']}")
    edited = editor.patch(
        f"/entities/{made['id']}",
        {"values": {"name": "Prep 7 (re-run)"}, "reason": "Renamed"},
        headers={"If-Match": entity["ETag"]},
    )
    assert edited.status_code == 200, edited.content
    assert edited.json()["values"]["method"] == dialysis["id"]
    # Search still finds records by it.
    searched = editor.post(
        "/entities/search",
        {"type": PREP, "where": {"field": "method", "op": "eq", "value": dialysis["id"]}},
    )
    assert searched.status_code == 200, searched.content
    assert [e["id"] for e in searched.json()["items"]] == [made["id"]]
    restored = admin.post(
        f"{OPTIONS}/dialysis/restore",
        {"reason": "Back in use"},
        headers=read_at(admin, "dialysis"),
        **scope(world),
    )
    assert restored.status_code == 200 and not restored.json()["archived"]
    assert [o["code"] for o in options(editor, world.project)][-1] == "dialysis"
    actions = list(
        AuditEvent.objects.filter(action__startswith="list.option_").values_list(
            "action", "data__reason"
        )
    )
    assert ("list.option_archived", "Replaced by desalting") in actions
    assert ("list.option_restored", "Back in use") in actions


# --- Curating -------------------------------------------------------------------------------


def test_registrars_and_the_lists_curators_curate_it(world: World) -> None:
    # An Org Admin appoints curators, but isn't one by being an Org Admin.
    org_admin = api_as(world, "org_admin")
    problem(
        org_admin.post(OPTIONS, {"code": "hplc", "label": "HPLC"}, **scope(world)), 403, "forbidden"
    )
    lead = curator(world, "team_member")
    added = lead.post(
        OPTIONS,
        {
            "code": "hplc",
            "label": "Reversed-phase HPLC",
            "values": {"sop": "https://sop.example/12"},
        },
        **scope(world),
    )
    assert added.status_code == 201, added.content
    body = added.json()
    assert (body["position"], body["values"]["sop"]) == (4, "https://sop.example/12")
    # They see how often each option is used, and curate only their own list.
    assert all(o["uses"] == 0 for o in lead.every(OPTIONS, **scope(world)))
    problem(
        lead.post(f"/lists/{CATEGORY}/options", {"code": "x", "label": "X"}, **scope(world)),
        403,
        "forbidden",
    )
    listed = lead.every("/lists", **scope(world))
    assert {i["type"]: i["can"]["curate"] for i in listed} == {METHOD: True, CATEGORY: False}
    roles = f"/registries/{Registry.default().pk}/roles"
    curators = org_admin.get(roles, role="list_curator").json()["items"]
    assert [(c["list"], c["user"]["id"]) for c in curators] == [
        (METHOD, str(world.users["team_member"].pk))
    ]
    # Removed, they don't.
    gone = org_admin.delete(f"{roles}/{curators[0]['id']}")
    assert gone.status_code == 204, gone.content
    problem(
        lead.post(OPTIONS, {"code": "uf", "label": "Ultrafiltration"}, **scope(world)),
        403,
        "forbidden",
    )
    expected = {
        "role": "list_curator",
        "list": METHOD,
        "user": str(world.users["team_member"].pk),
        "email": world.users["team_member"].email,
    }
    assert AuditEvent.objects.get(action="registry.role_granted").data == expected
    assert AuditEvent.objects.get(action="registry.role_removed").data == expected
    assert AuditEvent.objects.get(action="list.option_added").data["code"] == "hplc"


@pytest.mark.parametrize("appointed", [registrar, curator])
def test_a_curators_token_curates_only_with_the_admin_scope_and_every_project(
    world: World, appointed: Any
) -> None:
    """ADR 0270: a list's options are every project's in the registry, so a registrar's or
    a curator's token curates them only with the admin scope, as a registry's curation
    needs, and only when it was given every project; their browser session curates."""
    appointed(world, "editor")
    at = f"{OPTIONS}?registry={Registry.default().pk}"

    def add(code: str, token: str | None = None) -> Any:
        body = {"code": code, "label": code.upper()}
        if token is None:
            return api_as(world, "editor").post(OPTIONS, body, **scope(world))
        return bearer(token, "POST", at, body)

    def token(scopes: str, **choice: Any) -> str:
        _, tokens = signed_in_token(world, "editor", scope=scopes, **choice)
        given: str = tokens["access_token"]
        return given

    assert add("hplc").status_code == 201
    assert add("iex", token("read write admin")).status_code == 201
    problem(add("hic", token("read write")), 403, "insufficient_scope")
    limited = add("tff", token("read write admin", projects=[world.project]))
    assert limited.status_code == 403, limited.content
    # A token that can't curate changes nothing, and reading still works with it.
    codes = {o["code"] for o in options(api_as(world, "editor"), None)}
    assert {"hplc", "iex"} <= codes and not {"hic", "tff"} & codes
    listed = bearer(token("read"), "GET", at)
    assert listed.status_code == 200, listed.content
    # Archiving needs the same.
    archive = f"/lists/{METHOD}/options/iex/archive?registry={Registry.default().pk}"
    read = read_at(api_as(world, "editor"), "iex")
    refused = bearer(token("read write"), "POST", archive, {"reason": "x"}, read)
    problem(refused, 403, "insufficient_scope")
    done = bearer(token("read write admin"), "POST", archive, {"reason": "Not used here"}, read)
    assert done.status_code == 200, done.content


def test_org_admins_appoint_a_lists_curators_on_its_registrys_page(world: World) -> None:
    admin = world.browser("org_admin")
    page = f"/admin/registries/{Registry.default().pk}/"
    shown = admin.get(page).content.decode()
    assert 'id="list-curators-title"' in shown
    # Each installed list, by its label, linked to its page in this registry.
    assert f'href="/types/{METHOD}/?registry={Registry.default().pk}"' in shown
    assert "No curators of its own: its registrars curate it." in shown
    lead = world.users["team_member"]
    appointed = post(
        admin,
        page,
        {"action": "appoint_curator", "curator-list_type": METHOD, "curator-person": lead.email},
    )
    assert appointed.status_code == 302, appointed.content.decode()[:2000]
    assert appointed["Location"].endswith("#list-curators-title")
    grant = RegistryRole.objects.get(role="list_curator", list_type=METHOD, user=lead)
    shown = admin.get(page).content.decode()
    assert "Remove Team Member as a curator of Purification methods" in shown
    # A deactivated person is refused, at the field, and the page says why.
    refused = post(
        admin,
        page,
        {
            "action": "appoint_curator",
            "curator-list_type": CATEGORY,
            "curator-person": world.users["inactive"].email,
        },
    )
    assert refused.status_code == 200
    assert "is deactivated" in refused.content.decode()
    # Only a list's a choice.
    bogus = post(
        admin,
        page,
        {"action": "appoint_curator", "curator-list_type": PREP, "curator-person": lead.email},
    )
    assert bogus.status_code == 200 and "Select a valid choice" in bogus.content.decode()
    dismissed = post(admin, page, {"action": "remove", "role": str(grant.pk)})
    assert dismissed.status_code == 302
    assert dismissed["Location"].endswith("#list-curators-title")
    assert not RegistryRole.objects.filter(pk=grant.pk).exists()
    assert AuditEvent.objects.get(action="registry.role_removed").data["list"] == METHOD
    # It's an Org Admin's page: nobody else's.
    assert world.browser("team_member").get(page).status_code in (302, 403)


def test_a_code_is_once_a_lists_and_a_label_once_in_any_case(world: World) -> None:
    admin = registrar(world)
    again = problem(
        admin.post(OPTIONS, {"code": "sec", "label": "Gel filtration"}, **scope(world)),
        422,
        "validation_failed",
    )
    assert "in the list already" in str(again["errors"])
    same = problem(
        admin.post(OPTIONS, {"code": "gf", "label": "size EXCLUSION"}, **scope(world)),
        422,
        "validation_failed",
    )
    assert "`sec`'s label" in str(same["errors"])
    bad = problem(
        admin.post(OPTIONS, {"code": "two words", "label": "Two words"}, **scope(world)),
        422,
        "validation_failed",
    )
    assert bad["errors"]
    # Another list may use the same code.
    other = admin.post(
        f"/lists/{CATEGORY}/options", {"code": "sec", "label": "Separation"}, **scope(world)
    )
    assert other.status_code == 201, other.content


def test_a_relabel_needs_a_reason_and_keeps_the_code(world: World) -> None:
    editor, admin = api_as(world, "editor"), registrar(world)
    sec = option(admin, None, "sec")
    made = prep(editor, world.project, {"name": "Prep 3", "method": sec["id"]}).json()
    problem(
        admin.patch(
            f"{OPTIONS}/sec",
            {"label": "SEC", "reason": ""},
            headers={"If-Match": f'"{sec["revision"]}"'},
            **scope(world),
        ),
        422,
        "validation_failed",
    )
    stale = admin.patch(
        f"{OPTIONS}/sec",
        {"label": "SEC", "reason": "Shorter"},
        headers={"If-Match": '"99"'},
        **scope(world),
    )
    problem(stale, 412, "stale")
    code = problem(
        admin.patch(
            f"{OPTIONS}/sec",
            {"values": {"code": "gf"}, "reason": "Rename"},
            headers={"If-Match": f'"{sec["revision"]}"'},
            **scope(world),
        ),
        422,
        "validation_failed",
    )
    assert "supersede" in str(code["errors"])
    done = admin.patch(
        f"{OPTIONS}/sec",
        {"label": "SEC (Superdex 200)", "reason": "Name the column"},
        headers={"If-Match": f'"{sec["revision"]}"'},
        **scope(world),
    )
    assert done.status_code == 200, done.content
    assert (done.json()["code"], done.json()["label"]) == ("sec", "SEC (Superdex 200)")
    # The record shows what it's called now; the option's history says what it was.
    seen = editor.get(f"/entities/{made['id']}").json()
    assert seen["refs"][sec["id"]]["title"] == "SEC (Superdex 200)"
    revisions = editor.get(f"/entries/{sec['id']}/revisions").json()["items"]
    assert revisions[0]["kind"] == "curated" and revisions[0]["reason"] == "Name the column"
    event = AuditEvent.objects.get(action="list.option_changed")
    assert event.data["list"] == METHOD and event.data["reason"] == "Name the column"


def test_reordering_names_every_option_once(world: World) -> None:
    admin, editor = registrar(world), api_as(world, "editor")
    admin.post(
        f"{OPTIONS}/dialysis/archive",
        {"reason": "Not used"},
        headers=read_at(admin, "dialysis"),
        **scope(world),
    )
    path = f"/lists/{METHOD}/order"
    read = order(admin)
    left_out = {"codes": ["sec", "protein_a"], "expected_revisions": read, "reason": "x"}
    problem(admin.put(path, left_out, **scope(world)), 422, "validation_failed")
    # It names each option's revision as read (ADR 0289).
    unnamed = {"codes": ["sec", "dialysis", "protein_a"], "reason": "Most used first"}
    problem(admin.put(path, unnamed, **scope(world)), 428, "precondition_required")
    done = admin.put(path, {**unnamed, "expected_revisions": read}, **scope(world))
    assert done.status_code == 200, done.content
    assert [o["code"] for o in done.json()] == ["sec", "dialysis", "protein_a"]
    assert [o["code"] for o in options(editor, world.project)] == ["sec", "protein_a"]
    event = AuditEvent.objects.get(action="list.reordered")
    assert event.data["changes"]["order"]["before"] == ["protein_a", "sec", "dialysis"]
    assert event.data["changes"]["order"]["after"] == ["sec", "dialysis", "protein_a"]


def test_an_order_made_before_another_curators_change_is_refused(world: World) -> None:
    """Two curators reorder at once: the second's, made from the order before the first's,
    would undo it, so it's refused, naming what changed, and nothing moves."""
    first, second = registrar(world), curator(world, "team_member")
    path = f"/lists/{METHOD}/order"
    read = order(second)
    done = first.put(
        path,
        {
            "codes": ["sec", "protein_a", "dialysis"],
            "expected_revisions": order(first),
            "reason": "Most used first",
        },
        **scope(world),
    )
    assert done.status_code == 200, done.content
    moved = order(first)
    later = {
        "codes": ["dialysis", "protein_a", "sec"],
        "expected_revisions": read,
        "reason": "Alphabetical",
    }
    stale = problem(second.put(path, later, **scope(world)), 412, "stale")
    assert stale["stale"] == [
        {"code": c, "expected_revision": read[c], "current_revision": moved[c]}
        for c in sorted(read)
        if read[c] != moved[c]
    ]
    # Several options are named: no one ETag is the current one.
    assert stale["stale"] and "ETag" not in second.put(path, later, **scope(world))
    assert [o["code"] for o in options(second, None, archived=True)] == [
        o["code"] for o in done.json()
    ]
    # An option added since is one the order doesn't name.
    added = first.post(OPTIONS, {"code": "hplc", "label": "HPLC"}, **scope(world))
    assert added.status_code == 201, added.content
    named = {**later, "expected_revisions": moved}
    stale = problem(second.put(path, named, **scope(world)), 412, "stale")
    assert stale["stale"] == [
        {"code": "hplc", "expected_revision": None, "current_revision": added.json()["revision"]}
    ]
    assert AuditEvent.objects.filter(action="list.reordered").count() == 1


def test_a_long_lists_last_option_moved_to_the_top_is_saved_at_once(world: World) -> None:
    """A core's resin catalogue: its most used resin, last of 150, moved to the top moves
    every option a place down, each with its revision, the reason and its history row, in
    as few queries as moving the last of 15 does: a list may have 10,000 options."""
    admin = registrar(world)
    user, registry = world.users["auditor"], Registry.default()
    path = f"/lists/{METHOD}/order"

    def add(numbers: range) -> None:
        for n in numbers:
            lists.add(user, registry, METHOD, {"code": f"resin_{n}", "label": f"Resin {n:03d}"})

    def read() -> dict[str, tuple[str, int]]:
        """Each option's ID and revision, in the list's order: more than a page of them."""
        found = lists.options(registry.pk, METHOD, archived=True)
        return {o.code: (str(o.entry.pk), o.entry.revision) for o in found}

    def last_to_top() -> tuple[int, list[str], dict[str, tuple[str, int]]]:
        was = read()
        codes = list(was)
        moved = [codes[-1], *codes[:-1]]
        revisions = {code: revision for code, (_, revision) in was.items()}
        body = {"codes": moved, "expected_revisions": revisions, "reason": "Most used first"}
        with CaptureQueriesContext(connection) as queries:
            done = admin.put(path, body, **scope(world))
        assert done.status_code == 200, done.content
        assert [o["code"] for o in done.json()] == moved
        return len(queries.captured_queries), moved, was

    add(range(1, 13))
    last_to_top()  # what a first save reads once
    few, _, _ = last_to_top()
    add(range(13, 148))
    many, moved, was = last_to_top()
    assert len(moved) == 150
    assert many == few
    now = read()
    assert now == {code: (id_, revision + 1) for code, (id_, revision) in was.items()}
    ids = [id_ for id_, _ in now.values()]
    revisions = (
        Revision.objects.filter(entity_id__in=ids)
        .order_by("entity_id", "-number")
        .distinct("entity_id")
    )
    assert sorted((str(r.entity_id), r.number) for r in revisions) == sorted(now.values())
    assert {(r.kind, tuple(r.changed_fields), r.reason, r.user_id) for r in revisions} == {
        ("curated", (LIST_POSITION,), "Most used first", user.pk)
    }
    history = shape(METHOD).part_of(LIST_POSITION).history._default_manager
    kept = {
        (str(entity), revision): (position, code)
        for entity, revision, position, code in history.filter(entity_id__in=ids).values_list(
            "entity_id", "revision", LIST_POSITION, LIST_CODE
        )
    }
    assert [kept[now[code]] for code in moved] == [
        (place, code) for place, code in enumerate(moved, start=1)
    ]


def test_archiving_restoring_and_superseding_name_the_option_revision_read(
    world: World,
) -> None:
    admin = registrar(world)
    read = option(admin, None, "dialysis")
    for action, body in (
        ("archive", {"reason": "Not used"}),
        ("restore", {"reason": "Used again"}),
        ("supersede", {"replacement": "sec", "reason": "Same column"}),
    ):
        path = f"{OPTIONS}/dialysis/{action}"
        problem(admin.post(path, body, **scope(world)), 428, "precondition_required")
        stale = admin.post(path, body, headers={"If-Match": '"99"'}, **scope(world))
        problem(stale, 412, "stale")
        assert stale["ETag"] == f'"{option(admin, None, "dialysis")["revision"]}"'
        done = admin.post(path, body, headers=read_at(admin, "dialysis"), **scope(world))
        assert done.status_code == 200, (action, done.content)
        assert done["ETag"] == f'"{done.json()["revision"]}"'
    assert read["revision"] < option(admin, None, "dialysis")["revision"]


def test_a_wrong_code_is_superseded_and_each_project_moves_its_records(
    world: World, rival: Project
) -> None:
    editor, outsider, admin = api_as(world, "editor"), api_as(world, "outsider"), registrar(world)
    wrong = admin.post(OPTIONS, {"code": "protien_g", "label": "Protein G"}, **scope(world)).json()
    mine = prep(editor, world.project, {"name": "Prep 1", "method": wrong["id"]}).json()
    prep(outsider, rival, {"name": "Rival prep", "method": wrong["id"]})
    renamed = admin.patch(
        f"{OPTIONS}/protien_g",
        {"label": "Protein G (typo)", "reason": "Freeing the label"},
        headers={"If-Match": f'"{wrong["revision"]}"'},
        **scope(world),
    )
    assert renamed.status_code == 200, renamed.content
    right = admin.post(OPTIONS, {"code": "protein_g", "label": "Protein G"}, **scope(world)).json()
    # Curators see how often it's used, never by which records.
    assert option(admin, None, "protien_g")["uses"] == 2
    done = admin.post(
        f"{OPTIONS}/protien_g/supersede",
        {"replacement": "protein_g", "reason": "Typo in the code"},
        headers=read_at(admin, "protien_g"),
        **scope(world),
    )
    assert done.status_code == 200, done.content
    assert done.json()["superseded_by"]["code"] == "protein_g"
    assert "protien_g" not in [o["code"] for o in options(editor, world.project)]
    # Each referring project's Admins are told.
    told = set(
        Notification.objects.filter(kind="registry.entry_superseded").values_list(
            "recipient_id", flat=True
        )
    )
    assert {world.users["admin"].pk, world.users["outsider"].pk} <= told
    # By the options' labels, opening the option's page with the project, to move them.
    notice = Notification.objects.get(
        kind="registry.entry_superseded", recipient=world.users["admin"]
    )
    assert notice.title == "Purification method “Protein G (typo)” was superseded by “Protein G”"
    assert notice.path == f"/entries/{wrong['id']}/?project={world.project.slug}"
    # A record that names it shows it as superseded until its project moves it.
    ref = editor.get(f"/entities/{mine['id']}").json()["refs"][wrong["id"]]
    assert ref["superseded"]
    problem(
        api_as(world, "viewer").post(
            f"{OPTIONS}/protien_g/move", {"project": str(world.project.pk), "reason": "x"}
        ),
        403,
        "forbidden",
    )
    moved = editor.post(
        f"{OPTIONS}/protien_g/move",
        {"project": str(world.project.pk), "reason": "Typo in the code"},
    )
    assert moved.status_code == 200, moved.content
    assert moved.json()["moved"] == [mine["hrid"]]
    assert editor.get(f"/entities/{mine['id']}").json()["values"]["method"] == right["id"]
    # The rival's record is the rival's to move.
    assert option(admin, None, "protien_g")["uses"] == 1
    assert AuditEvent.objects.get(action="list.references_moved").data["repointed"] == [
        mine["hrid"]
    ]


@pytest.mark.parametrize("held", [True, False], ids=["holds", "refuses"])
def test_moving_records_to_the_replacement_keeps_the_types_rules(
    world: World, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    """A move is a save like any other (ADR 0127): a rule that holds holds the record with
    the move's reason, and one that refuses keeps every record as it was."""
    editor, admin = api_as(world, "editor"), registrar(world)
    old = admin.post(OPTIONS, {"code": "ion_x", "label": "Ion exchange"}, **scope(world)).json()
    first = prep(editor, world.project, {"name": "Prep 1", "method": old["id"]}).json()
    second = prep(
        editor, world.project, {"name": "Prep 2", "steps": [{"method": old["id"], "note": "Q"}]}
    ).json()
    new = admin.post(OPTIONS, {"code": "aex", "label": "Anion exchange"}, **scope(world)).json()
    superseded = admin.post(
        f"{OPTIONS}/ion_x/supersede",
        {"replacement": "aex", "reason": "Say which exchange"},
        headers=read_at(admin, "ion_x"),
        **scope(world),
    )
    assert superseded.status_code == 200, superseded.content
    rule = Rule(
        name="not_anion_exchange",
        label="Not anion exchange",
        plugin="acme/protein",
        check='record.method == null || record.method.code != "aex"',
        message="Anion exchange preps need QA's review.",
        hold=(QA,) if held else (),
        reads=("method",),
        fields=("method",),
    )
    checks = checking.checks_of
    monkeypatch.setattr(
        checking, "checks_of", lambda t: (*checks(t), rule) if t == PREP else checks(t)
    )
    moved = editor.post(
        f"{OPTIONS}/ion_x/move", {"project": str(world.project.pk), "reason": "The new code"}
    )
    values = {
        made["hrid"]: editor.get(f"/entities/{made['id']}").json()["values"]
        for made in (first, second)
    }
    if held:
        assert moved.status_code == 200, moved.content
        assert moved.json()["moved"] == sorted([first["hrid"], second["hrid"]])
        assert values[first["hrid"]]["method"] == new["id"]
        assert values[second["hrid"]]["steps"][0]["method"] == new["id"]
        hold = RuleHold.objects.get(entity_id=first["id"])
        assert hold.reason == "The new code" and hold.reviewed_at is None
        assert not RuleHold.objects.filter(entity_id=second["id"]).exists()
    else:
        body = problem(moved, 409, "refused")
        assert first["hrid"] in body["detail"] and "Anion exchange preps" in body["detail"]
        assert values[first["hrid"]]["method"] == old["id"]
        assert values[second["hrid"]]["steps"][0]["method"] == old["id"]
        assert not AuditEvent.objects.filter(action="list.references_moved").exists()


def test_a_download_names_an_option_by_its_code(world: World) -> None:
    """A relabel changes what people see, not what a download says: its code."""
    editor, admin = api_as(world, "editor"), registrar(world)
    sec = option(editor, world.project, "sec")
    prep(editor, world.project, {"name": "Prep 5", "method": sec["id"]})
    admin.patch(
        f"{OPTIONS}/sec",
        {"label": "Gel filtration", "reason": "What the lab calls it"},
        headers={"If-Match": f'"{sec["revision"]}"'},
        **scope(world),
    )
    csv = (
        editor.get("/entities/search.csv", type=PREP, columns=["hrid", "name", "method"])
        .getvalue()
        .decode()
    )
    rows = list(csv_rows(csv.splitlines()))
    assert (rows[0][2], rows[1][2]) == ("Method", "sec"), csv
    assert lists.codes_of([sec["id"]]) == {Entity.objects.get(pk=sec["id"]).pk: "sec"}


def test_a_sheet_names_an_option_by_its_code_or_label(world: World) -> None:
    from iki_server.entities.values import shape
    from iki_server.spreadsheets.services import Resolver

    admin = registrar(world)
    admin.post(
        f"{OPTIONS}/dialysis/archive",
        {"reason": "Not used"},
        headers=read_at(admin, "dialysis"),
        **scope(world),
    )
    found = {
        o["code"]: o["id"] for o in options(api_as(world, "editor"), world.project, archived=True)
    }
    method = shape(PREP).fields()["method"]
    resolved = Resolver(world.users["editor"], world.project).find(
        method, {"sec", "PROTEIN A AFFINITY", "dialysis", "hplc"}
    )
    assert str(resolved["sec"]) == found["sec"]
    assert str(resolved["PROTEIN A AFFINITY"]) == found["protein_a"]
    # An archived one is found, and refused as it's saved unless the record has it already.
    assert str(resolved["dialysis"]) == found["dialysis"]
    assert resolved["hplc"] == "is no option of Purification methods: give its code or its label."


def test_a_sheets_cell_shows_an_option_by_its_label(world: World) -> None:
    """The sheet's cell, and what its check says it read, are the option's label: what
    people pick, which the sheet reads back as it reads the option's code."""
    editor = api_as(world, "editor")
    made = prep(editor, world.project, {"name": "Prep 9"}).json()
    answer = editor.post(
        f"/projects/{world.project.pk}/sheet-edits/check",
        {
            "type": PREP,
            "rows": [
                {
                    "key": made["id"],
                    "entity": made["id"],
                    "revision": made["revision"],
                    "cells": {"method": "sec", "polishing": "dialysis; PROTEIN A AFFINITY"},
                }
            ],
        },
    )
    assert answer.status_code == 200, answer.content
    row = answer.json()["rows"][0]
    assert row["problems"] == [], row
    assert row["shown"]["method"] == "Size exclusion"
    assert row["shown"]["polishing"] == "Dialysis; Protein A affinity"


# --- One route for each change, and each name once ------------------------------------------


def test_an_option_is_changed_on_its_list_not_as_a_registry_entry(world: World) -> None:
    """Its list's endpoints change an option, under the list's checks; the registry's entry
    endpoints read it, and send a change to them."""
    admin = registrar(world)
    sec, dialysis = option(admin, None, "sec"), option(admin, None, "dialysis")
    relabel = problem(
        admin.patch(
            f"/entries/{sec['id']}",
            {"values": {"label": "Gel filtration"}, "reason": "What the lab calls it"},
            headers={"If-Match": f'"{sec["revision"]}"'},
        ),
        409,
        "refused",
    )
    assert f"/lists/{METHOD}/options/sec" in relabel["detail"]
    superseded = problem(
        admin.post(
            f"/entries/{sec['id']}/supersede",
            {"replacement": dialysis["id"], "reason": "Wrong code"},
            headers={"If-Match": f'"{sec["revision"]}"'},
        ),
        409,
        "refused",
    )
    assert f"/lists/{METHOD}/options/sec/supersede" in superseded["detail"]
    # Nor is it registered as another type in its place (ADR 0165), with or without values.
    bodies: list[dict[str, Any]] = [{"type": CATEGORY}, {"type": PREP, "values": {"name": "P"}}]
    for body in bodies:
        retyped = problem(
            admin.post(
                f"/entries/{sec['id']}/supersede",
                {**body, "reason": "Wrong type"},
                headers={"If-Match": f'"{sec["revision"]}"'},
            ),
            409,
            "refused",
        )
        assert f"/lists/{METHOD}/options/sec/supersede" in retyped["detail"]
    # Past the endpoint, the registry's own retyping refuses an option, and to make one.
    auditor = world.users["auditor"]
    with pytest.raises(Invalid, match="add or supersede it on its list"):
        entries.supersede_as(
            auditor,
            Entity.objects.get(pk=sec["id"]),
            CATEGORY,
            expected_revision=sec["revision"],
            reason="Wrong",
        )
    kinase = services.create(
        world.users["admin"], "acme/protein.Protein", world.project, {"sequence": "MKVLAT"}
    ).entity
    entry = Entity.objects.get(pk=kinase.pk).entry
    assert entry is not None
    with pytest.raises(Invalid, match="add or supersede it on its list"):
        entries.supersede_as(
            auditor, entry, METHOD, expected_revision=entry.revision, reason="Wrong"
        )
    assert option(admin, None, "sec")["label"] == "Size exclusion"
    assert option(admin, None, "sec")["superseded_by"] is None
    assert api_as(world, "editor").get(f"/entries/{sec['id']}").status_code == 200


def test_the_database_holds_a_label_once_in_its_list_in_any_case(world: World) -> None:
    """Whatever writes a label, past the list's own checks, the database refuses a second
    of it in the list in another case, and a list in another registry may have it."""
    from django.db import IntegrityError, transaction

    from iki_server.entities.values import shape

    # Its fields are the list's, which the type checker doesn't know.
    model: Any = shape(METHOD).entry_model
    assert model is not None
    dialysis = option(registrar(world), None, "dialysis")
    with pytest.raises(IntegrityError), transaction.atomic():
        model._default_manager.filter(pk=dialysis["id"]).update(label="SIZE EXCLUSION")
    # Another list's options, and another registry's, have their own labels.
    other = Registry.objects.create(name="Partner registry", all_teams=False)
    theirs = lists.find(other.pk, METHOD, "sec")
    assert theirs is not None and theirs.label == "Size exclusion"


def test_deploying_stops_while_a_list_has_a_label_twice_in_any_case(world: World) -> None:
    from django.db import connection

    from iki_server.entities.values import shape

    # Its fields are the list's, which the type checker doesn't know.
    model: Any = shape(METHOD).entry_model
    assert model is not None
    dialysis = option(registrar(world), None, "dialysis")
    with connection.cursor() as cursor:
        dropped = lists.install_label_indexes(cursor, wanted=[])
        assert dropped == []
        model._default_manager.filter(pk=dialysis["id"]).update(label="size exclusion")
        with pytest.raises(constraints.Clash) as stopped:
            lists.install_label_indexes(cursor)
    assert "“size exclusion”" in str(stopped.value) and METHOD in str(stopped.value)


def test_an_option_is_named_once_by_its_code_and_label_in_any_case(world: World) -> None:
    """A sheet names an option by its code or its label, in any case, so no other option
    of the list may have either as its code or label."""
    admin = registrar(world)
    added = admin.post(OPTIONS, {"code": "bca", "label": "BCA assay"}, **scope(world))
    assert added.status_code == 201, added.content
    # Its own code as its label, in another case, is still the one option.
    own = admin.post(OPTIONS, {"code": "uf", "label": "UF"}, **scope(world))
    assert own.status_code == 201, own.content
    label_is_a_code = problem(
        admin.post(OPTIONS, {"code": "bca_micro", "label": "BCA"}, **scope(world)),
        422,
        "validation_failed",
    )
    assert "`bca`'s code" in str(label_is_a_code["errors"]), label_is_a_code
    code_is_a_label = problem(
        admin.post(OPTIONS, {"code": "dialysis", "label": "Dialysis again"}, **scope(world)),
        422,
        "validation_failed",
    )
    assert "in the list already" in str(code_is_a_label["errors"])
    micro = admin.post(OPTIONS, {"code": "mbca", "label": "MicroBCA"}, **scope(world))
    assert micro.status_code == 201, micro.content
    code_is_a_label = problem(
        admin.post(OPTIONS, {"code": "microbca", "label": "Micro BCA kit"}, **scope(world)),
        422,
        "validation_failed",
    )
    assert "`mbca`'s label" in str(code_is_a_label["errors"]), code_is_a_label
    code_in_another_case = problem(
        admin.post(OPTIONS, {"code": "SEC", "label": "Gel filtration"}, **scope(world)),
        422,
        "validation_failed",
    )
    assert "`sec`'s code" in str(code_in_another_case["errors"]), code_in_another_case
    # Nor may a relabel give an option another's code.
    sec = option(admin, None, "sec")
    relabelled = problem(
        admin.patch(
            f"{OPTIONS}/sec",
            {"label": "Protein_A", "reason": "Mixed up"},
            headers={"If-Match": f'"{sec["revision"]}"'},
            **scope(world),
        ),
        422,
        "validation_failed",
    )
    assert "`protein_a`'s code" in str(relabelled["errors"]), relabelled


def test_a_sheet_refuses_a_value_that_names_two_options(world: World) -> None:
    """Options written past the list's checks, one's label another's code: a cell that
    names both names neither, and says which it could be."""
    from iki_server.entities.values import shape
    from iki_server.spreadsheets.services import Resolver

    # Its fields are the list's, which the type checker doesn't know.
    model: Any = shape(METHOD).entry_model
    assert model is not None
    found = {o["code"]: o["id"] for o in options(registrar(world), None)}
    model._default_manager.filter(pk=found["dialysis"]).update(label="SEC")
    method = shape(PREP).fields()["method"]
    resolved = Resolver(world.users["editor"], world.project).find(
        method, {"sec", "Sec", "SEC", "Protein A affinity"}
    )
    # Its exact code is its identity, as a download gives it; in another case, it's either.
    assert str(resolved["sec"]) == found["sec"]
    for text in ("Sec", "SEC"):
        assert resolved[text] == (
            "names more than one option of Purification methods: `dialysis` by its label and "
            "`sec` by its code. Give the one you mean by its code, exactly."
        ), resolved
    assert str(resolved["Protein A affinity"]) == found["protein_a"]


def test_an_archived_option_replaces_none(world: World) -> None:
    """A replacement is what dropdowns offer instead, so it's one they offer."""
    admin = registrar(world)
    archived = admin.post(
        f"{OPTIONS}/dialysis/archive",
        {"reason": "We desalt instead"},
        headers=read_at(admin, "dialysis"),
        **scope(world),
    )
    assert archived.status_code == 200, archived.content
    refused = problem(
        admin.post(
            f"{OPTIONS}/sec/supersede",
            {"replacement": "dialysis", "reason": "Wrong code"},
            headers=read_at(admin, "sec"),
            **scope(world),
        ),
        422,
        "validation_failed",
    )
    assert "archived: restore it first" in str(refused["errors"]), refused
    assert option(admin, None, "sec")["superseded_by"] is None
    restored = admin.post(
        f"{OPTIONS}/dialysis/restore",
        {"reason": "Back in use"},
        headers=read_at(admin, "dialysis"),
        **scope(world),
    )
    assert restored.status_code == 200, restored.content
    done = admin.post(
        f"{OPTIONS}/sec/supersede",
        {"replacement": "dialysis", "reason": "Wrong code"},
        headers=read_at(admin, "sec"),
        **scope(world),
    )
    assert done.status_code == 200, done.content


def test_what_a_record_names_from_a_list_is_upstream_of_it_and_readable(world: World) -> None:
    """Every project in the registry reads its lists' options, so a walk upstream from a
    record reaches the options it names, and counts none as hidden."""
    editor = api_as(world, "editor")
    found = {o["code"]: o for o in options(editor, world.project)}
    made = prep(
        editor,
        world.project,
        {"name": "Prep 4", "method": found["protein_a"]["id"], "polishing": [found["sec"]["id"]]},
    ).json()
    up = editor.get(f"/entities/{made['hrid']}/upstream", depth=3)
    assert up.status_code == 200, up.content
    assert up.json()["hidden"] == 0, up.json()
    drawn = editor.get(f"/entities/{made['hrid']}/graph", up=3, down=0)
    assert drawn.status_code == 200, drawn.content
    assert drawn.json()["hidden"] == 0
    shown = {e["id"]: e for e in drawn.json()["entities"]}
    # The method, and the category the method names, as they read.
    category = editor.get(f"/lists/{CATEGORY}/options", project=str(world.project.pk)).json()[
        "items"
    ][0]
    assert {found["protein_a"]["id"], found["sec"]["id"], category["id"]} <= set(shown)
    assert shown[found["protein_a"]["id"]]["title"] == "Protein A affinity"
    # Whoever reads only another registry's project reads its options, and not these.
    from django.db import connection

    from iki_server.graph import queries

    other = Registry.objects.create(name="Partner registry", all_teams=False)
    other.teams.add(world.team)
    partner = Project.objects.create(team=world.team, name="Partner work", registry=other)
    ProjectMembership.objects.create(
        project=partner, user=world.users["outsider"], role=ProjectRole.EDITOR
    )
    theirs = lists.find(other.pk, METHOD, "sec")
    assert theirs is not None
    reader = queries.reader(world.users["outsider"])
    with connection.cursor() as cursor:
        for entry, readable in ((found["sec"]["id"], False), (theirs.entry.pk, True)):
            cursor.execute(f"SELECT {reader.readable(queries._uuid(entry))}")
            assert cursor.fetchone()[0] is readable, entry


@pytest.mark.django_db(transaction=True)
def test_two_curators_at_once_cant_give_two_options_one_label(world: World) -> None:
    """The second relabel waits for the first, then finds the label taken, whichever way
    the change comes."""
    import time
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connection, transaction

    from iki_server.entities import entries
    from iki_server.entities.values import Invalid

    registrar(world)
    user = world.users["auditor"]
    sec = Entity.objects.get(pk=option(api_as(world, "auditor"), None, "sec")["id"])
    dialysis = Entity.objects.get(pk=option(api_as(world, "auditor"), None, "dialysis")["id"])

    def second() -> Any:
        try:
            entries.curate(
                user,
                dialysis,
                {"label": "gel FILTRATION"},
                reason="What we call it",
                expected_revision=dialysis.revision,
            )
            return None
        except Invalid as error:
            return error.errors
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            entries.curate(
                user,
                sec,
                {"label": "Gel filtration"},
                reason="What we call it",
                expected_revision=sec.revision,
            )
            waiting = pool.submit(second)
            deadline = time.monotonic() + 15
            with connection.cursor() as cursor:
                while True:
                    cursor.execute(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
                    )
                    if cursor.fetchone()[0]:
                        break
                    assert not waiting.done(), "The second relabel didn't wait for the first."
                    assert time.monotonic() < deadline, "The second relabel didn't wait."
                    time.sleep(0.01)
        errors = waiting.result(timeout=15)
    assert errors is not None and "`sec`'s label" in str(errors["label"]), errors
    labels = {o.code: o.label for o in lists.options(Registry.default().pk, METHOD)}
    assert (labels["sec"], labels["dialysis"]) == ("Gel filtration", "Dialysis")
