"""The API's conventions: problems, auth and CSRF, rate limits, pagination, audit."""

from typing import Any, NotRequired, get_args, get_origin, get_type_hints

import pytest
from api_client import Api, problem
from org_world import World, build_world

from iki_server.audit.models import AuditEvent
from iki_server.core.postgresql.patterns import starts_with_text
from iki_server.org.models import Project, ProjectRole, Team, TeamMembership

pytestmark = pytest.mark.django_db


@pytest.fixture
def world() -> World:
    return build_world()


def api_as(world: World, principal: str) -> Api:
    return Api(world.browser(principal))


# --- Problems ------------------------------------------------------------------


def test_signing_in_is_required_and_said_how() -> None:
    response = Api().get("/me")
    problem(response, 401, "not_authenticated")
    assert response["WWW-Authenticate"] == (
        'Bearer realm="iki", resource_metadata="https://testserver/.well-known/oauth-protected-resource"'
    )


def test_unknown_paths_and_methods_are_problems_too(world: World) -> None:
    api = api_as(world, "viewer")
    missing = api.get("/nothing-here")
    problem(missing, 404, "not_found")
    assert "Content-Security-Policy" in missing and missing["Cache-Control"] == "no-store"
    response = api.delete("/me")
    problem(response, 405, "method_not_allowed")
    assert "GET" in response["Allow"]


def test_invalid_fields_point_at_themselves(world: World) -> None:
    api = api_as(world, "team_member")
    body = problem(api.post("/projects", {"team": str(world.team.pk)}), 422, "validation_failed")
    assert body["errors"] == [{"pointer": "#/name", "detail": "Field required"}]
    body = problem(api.get("/projects", limit=0), 422, "validation_failed")
    assert [e["parameter"] for e in body["errors"]] == ["limit"]
    problem(api.post("/projects", raw="{not json"), 400, "invalid_json")


def test_unknown_query_keys_name_the_filter_even_when_a_required_one_is_missing(
    world: World,
) -> None:
    api = api_as(world, "editor")
    for path in ("/entities", "/notebook-templates"):
        result = api.get(path, project_id=str(world.project.pk), limt=1)
        errors = problem(result, 422, "validation_failed")["errors"]
        details = {e["parameter"]: e["detail"] for e in errors}
        assert set(details) == {"project_id", "limt"}
        assert "project?" in details["project_id"]
        assert "limit?" in details["limt"]

    errors = problem(api.get("/entities", types="a", search="b"), 422, "validation_failed")[
        "errors"
    ]
    assert "type?" in errors[0]["detail"]
    assert "q?" in errors[1]["detail"]
    errors = problem(api.get("/me", project=1), 422, "validation_failed")["errors"]
    assert errors == [{"parameter": "project", "detail": "Unknown query parameter."}]


def test_unknown_inputs_stop_a_write_before_it_runs(world: World) -> None:
    api = api_as(world, "team_member")
    payload = {"team": str(world.team.pk), "name": "Kinases"}
    body = problem(api.post("/projects", payload, extra=1), 422, "validation_failed")
    assert body["errors"][0]["parameter"] == "extra"
    body = problem(api.post("/projects", {**payload, "typo/~": 1}), 422, "validation_failed")
    assert body["errors"][0]["pointer"] == "#/typo~1~0"
    assert not Project.objects.filter(name="Kinases").exists()


def test_strict_nested_objects_and_open_plugin_values(world: World) -> None:
    from iki_server.api.entities import EntityIn

    api = api_as(world, "editor")
    payload = {"where": {"field": "name", "op": "eq", "valu": "A"}}
    body = problem(api.post("/entities/search", payload), 422, "validation_failed")
    assert body["errors"][0]["pointer"] == "#/where/valu"
    values = {"plugin_field": {"key": "value"}}
    entity = EntityIn.model_validate(
        {"type": "acme/protein.Protein", "project": world.project.pk, "values": values}
    )
    assert entity.values == values


def test_crashes_are_problems_with_the_request_id(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.org import permissions

    def broken(user: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(permissions, "visible_teams", broken)
    body = problem(api_as(world, "viewer").get("/teams"), 500, "internal_error")
    assert "boom" not in str(body)
    assert body["request_id"]


def test_refusals_are_conflicts(world: World) -> None:
    api = api_as(world, "admin")
    project = world.project
    # The only other Admin is deactivated, so the caller is the last one.
    mine = project.memberships.get(user=world.users["admin"])
    body = problem(api.delete(f"/projects/{project.pk}/members/{mine.pk}"), 409, "refused")
    assert "at least one Admin" in body["detail"]


def test_openapi_is_published_without_a_bundled_ui() -> None:
    api = Api()
    schema = api.get("/openapi.json")
    assert schema.status_code == 200
    assert "/api/v1/projects" in schema.json()["paths"]
    problem(api.get("/docs"), 404, "not_found")


# --- Preconditions (ADR 0289) ---------------------------------------------------------

#: What has a revision, by the path that addresses it, and the read that answers its ETag.
_REVISIONED = {
    "/api/v1/comment-threads/{thread_id}": "/api/v1/comment-threads/{thread_id}",
    "/api/v1/entities/{ref}": "/api/v1/entities/{ref}",
    "/api/v1/entities/{ref}/amount": "/api/v1/entities/{ref}/amount",
    "/api/v1/entries/{ref}": "/api/v1/entries/{ref}",
    "/api/v1/lists/{name}/options/{code}": "/api/v1/lists/{name}/options/{code}",
    "/api/v1/spreadsheet-imports/{import_id}": "/api/v1/spreadsheet-imports/{import_id}",
    "/api/v1/spreadsheet-mappings/{mapping_id}": None,
    "/api/v1/receipts/{receipt_id}": "/api/v1/receipts/{receipt_id}",
    "/api/v1/reconciliations/{reconciliation_id}": "/api/v1/reconciliations/{reconciliation_id}",
}
#: Changes under a revisioned path that replace nothing recorded, so name no revision: an
#: addition (two at once are two, and neither loses the other), or a change to something
#: else (a person's watch, a project's share), or one whose revisions are in its body.
_NO_PRECONDITION = {
    ("post", "/api/v1/entities/{ref}/comment-threads"),
    ("post", "/api/v1/comment-threads/{thread_id}/messages"),
    ("post", "/api/v1/entities/{ref}/aliquots"),
    ("post", "/api/v1/entities/{ref}/amount/draw"),
    ("post", "/api/v1/entities/{ref}/amount/transfer"),
    ("put", "/api/v1/entities/{ref}/projects/{project_id}"),
    ("delete", "/api/v1/entities/{ref}/projects/{project_id}"),
    ("post", "/api/v1/entities/{ref}/receipts"),
    ("post", "/api/v1/entities/{ref}/request/lines/state"),
    ("put", "/api/v1/entities/{ref}/watch"),
    ("post", "/api/v1/entries/{ref}/entities"),
    ("post", "/api/v1/lists/{name}/options/{code}/move"),
    ("post", "/api/v1/receipts/{receipt_id}/scan"),
    ("post", "/api/v1/reconciliations/{reconciliation_id}/scans"),
}


def _headers(operation: dict[str, Any]) -> set[str]:
    return {p["name"] for p in operation.get("parameters", []) if p["in"] == "header"}


def test_every_change_to_something_with_a_revision_names_it_and_says_so() -> None:
    paths = Api().get("/openapi.json").json()["paths"]
    unguarded = []
    for path, operations in paths.items():
        if not any(path == r or path.startswith(r + "/") for r in _REVISIONED):
            continue
        for method, operation in operations.items():
            if method == "get" or (method, path) in _NO_PRECONDITION:
                continue
            if not _headers(operation) & {"If-Match", "If-None-Match"}:
                unguarded.append((method, path))
    assert unguarded == []
    # An exception that's gone from the API is gone from the list too.
    assert {(m, p) for m, p in _NO_PRECONDITION if m not in paths.get(p, {})} == set()


def test_each_precondition_declares_its_refusals_and_each_revision_its_etag() -> None:
    paths = Api().get("/openapi.json").json()["paths"]
    for path, operations in paths.items():
        for method, operation in operations.items():
            headers = _headers(operation)
            responses = operation["responses"]
            # A read's If-None-Match is a conditional GET (304), not a precondition.
            checked = "If-Match" in headers or (method != "get" and "If-None-Match" in headers)
            if not checked:
                continue
            assert "ETag" in responses["412"].get("headers", {}), (method, path)
            if method != "get":
                assert "428" in responses, (method, path)
            for header in operation["parameters"]:
                if header["name"] != "If-Match":
                    continue
                paired = "If-None-Match" in headers
                first_check = operation["operationId"] == "check_line"
                required = method != "get" and not paired and not first_check
                assert header["required"] is required, (method, path)
                if required:
                    assert header["schema"]["type"] == "string"
                if paired:
                    assert "exactly one" in header["description"]
                if first_check:
                    assert "first check" in header["description"]
    for read in filter(None, _REVISIONED.values()):
        ok = paths[read]["get"]["responses"]["200"]
        assert "ETag" in ok.get("headers", {}), read


@pytest.mark.parametrize(
    ("header", "revision"),
    [('"3"', 3), (' "3" ', 3), ('"abc"', -1), ('""', -1)],
    ids=["strong", "spaced", "not-ours", "empty"],
)
def test_if_match_names_one_strong_etag(header: str, revision: int) -> None:
    from iki_server.api import preconditions

    # An ETag Iki never gave matches no revision: it's answered as stale, not refused.
    assert preconditions.expected(header) == revision


@pytest.mark.parametrize("header", [None, "*", '"1", "2"', 'W/"3"', "3", '"3'])
def test_if_match_that_names_no_one_reading_is_required(header: str | None) -> None:
    from iki_server.api import preconditions
    from iki_server.api.problems import Problem

    with pytest.raises(Problem) as refused:
        preconditions.expected(header)
    assert (refused.value.status, refused.value.code) == (428, "precondition_required")


def test_if_none_match_says_nothing_was_recorded() -> None:
    from iki_server.api import preconditions
    from iki_server.api.problems import Problem

    assert preconditions.expected_or_nothing(None, "*") is None
    assert preconditions.expected_or_nothing('"2"', None) == 2
    for if_match, if_none_match in ((None, None), ('"2"', "*"), (None, '"2"'), (None, "*, *")):
        with pytest.raises(Problem) as refused:
            preconditions.expected_or_nothing(if_match, if_none_match)
        assert refused.value.status == 428, (if_match, if_none_match)


def test_a_stale_answer_carries_the_current_etag() -> None:
    from iki_server.api import preconditions

    stale = preconditions.stale_revision(7)
    assert (stale.status, stale.code, stale.headers) == (412, "stale", {"ETag": '"7"'})
    assert not preconditions.stale(None).headers


def test_receipt_and_count_write_bodies_publish_only_the_fields_callers_must_supply() -> None:
    from iki import schema

    published = Api().get("/openapi.json").json()["components"]["schemas"]
    # The revisions they're made from are If-Match (ADR 0289), not body fields.
    for body, required in {
        "ReceiptIn": set(),
        "ReceiptLineIn": {"outcome"},
        "ScansIn": {"scans"},
        "ResolveIn": {"resolution"},
        "CompleteReceiptIn": set(),
        "CompleteReconciliationIn": set(),
        "ExtraReasonIn": {"reason"},
        "CancelReceiptIn": {"reason"},
        "CancelReconciliationIn": {"reason"},
    }.items():
        assert set(published[body].get("required", [])) == required, body
        fields = get_type_hints(getattr(schema, body), include_extras=True)
        assert {
            name for name, kind in fields.items() if get_origin(kind) is not NotRequired
        } == required, body
        for name in {"note", "reason"}.intersection(fields):
            published_field = published[body]["properties"][name]
            if name in required:
                assert published_field["type"] == "string" and fields[name] is str, (body, name)
            else:
                assert {kind["type"] for kind in published_field["anyOf"]} == {"string", "null"}
                assert get_args(fields[name]) == (str | None,), (body, name)


def test_no_two_schemas_share_a_name() -> None:
    """The OpenAPI document names schemas by class: two of a name would become one, and
    clients would get the wrong shape for one of them. (The worker API is a document of
    its own.)"""
    import importlib
    import pkgutil
    from collections import defaultdict

    from ninja import Schema

    import iki_server.api

    for module in pkgutil.iter_modules(iki_server.api.__path__):
        importlib.import_module(f"iki_server.api.{module.name}")
    found: dict[str, set[str]] = defaultdict(set)
    pending = list(Schema.__subclasses__())
    while pending:
        cls = pending.pop()
        pending.extend(cls.__subclasses__())
        if cls.__module__.startswith("iki_server.") and cls.__module__ != "iki_server.api.worker":
            found[cls.__name__].add(cls.__module__)
    assert {name: where for name, where in found.items() if len(where) > 1} == {}


# --- Sessions, CSRF and the audit channel -------------------------------------


def test_unsafe_methods_need_the_csrf_token(world: World) -> None:
    api = api_as(world, "team_member")
    body = {"team": str(world.team.pk), "name": "Fragment Screen"}
    problem(api.post("/projects", body, csrf=False), 403, "csrf_failed")
    assert not Project.objects.filter(name="Fragment Screen").exists()
    assert api.post("/projects", body).status_code == 201


def test_the_session_acts_only_for_requests_from_this_site(world: World) -> None:
    """A page on another site can send a person's browser to Iki's API, cookie and all,
    but nothing is done or recorded as them; their own navigation still works, and a
    bearer token's requests are its own."""
    from test_entity_exports import plasmid
    from test_oauth import bearer, signed_in_token

    made = plasmid(world)
    export = f"/api/v1/entities/{made['id']}/export?format=genbank"
    browser = world.browser("viewer")
    before = AuditEvent.objects.count()
    for path in (export, "/api/v1/me"):
        got = browser.get(path, headers={"Sec-Fetch-Site": "cross-site"})
        problem(got, 403, "cross_site")
    assert AuditEvent.objects.count() == before
    for site in ("same-origin", "same-site", "none"):
        assert browser.get(export, headers={"Sec-Fetch-Site": site}).status_code == 200
    assert browser.get(export).status_code == 200  # a browser that sends no Fetch Metadata
    _, tokens = signed_in_token(world, "viewer", scope="read")
    got = bearer(tokens["access_token"], "GET", "/me", headers={"Sec-Fetch-Site": "cross-site"})
    assert got.status_code == 200, got.content


def test_pages_carry_the_csrf_token_for_scripts(world: World) -> None:
    page = world.browser("viewer").get("/projects/")
    assert b'<meta name="csrf-token" content="' in page.content


def test_the_web_apps_calls_are_audited_as_the_web(world: World) -> None:
    """The browser's session calls the API for the web app; tokens are the API's own."""
    api = api_as(world, "team_member")
    created = api.post("/projects", {"team": str(world.team.pk), "name": "Fragment Screen"})
    event = AuditEvent.objects.get(action="project.created", target_id=created.json()["id"])
    assert event.via == "web"
    assert event.actor == world.users["team_member"]


def test_deactivated_people_are_not_signed_in(world: World) -> None:
    problem(api_as(world, "inactive").get("/me"), 401, "not_authenticated")


# --- Rate limits ---------------------------------------------------------------


def test_callers_are_rate_limited_per_account(world: World, settings: Any) -> None:
    settings.IKI_API_RATE_LIMIT_PER_MINUTE = 3
    api = api_as(world, "viewer")
    first = api.get("/me")
    assert first.status_code == 200
    assert first["RateLimit-Policy"] == '"api";q=3;w=60'
    assert first["RateLimit"].startswith('"api";r=2;t=')
    api.get("/me")
    api.get("/me")
    refused = api.get("/me")
    problem(refused, 429, "rate_limited")
    assert int(refused["Retry-After"]) >= 1
    assert refused["RateLimit"].startswith('"api";r=0;')
    # Someone else has their own allowance.
    assert api_as(world, "editor").get("/me").status_code == 200


def test_anonymous_callers_are_rate_limited_per_address() -> None:
    api = Api()
    for _ in range(60):
        api.get("/me")
    problem(api.get("/me"), 429, "rate_limited")


# --- Pagination ----------------------------------------------------------------


def test_lists_page_with_opaque_cursors(world: World) -> None:
    for n in range(5):
        Team.objects.create(name=f"Team {n}")
    api = api_as(world, "org_admin")
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        query: dict[str, Any] = {"limit": 3}
        if cursor:
            query["cursor"] = cursor
        page = api.get("/teams", **query).json()
        seen += [team["name"] for team in page["items"]]
        pages += 1
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert pages == 3
    assert len(seen) == len(set(seen)) == Team.objects.count() == 7


def test_forged_cursors_are_refused(world: World) -> None:
    body = problem(api_as(world, "org_admin").get("/teams", cursor="abc"), 422, "validation_failed")
    assert body["errors"] == [{"parameter": "cursor", "detail": "Not a cursor from this API."}]


#: Lists that ADR 0292's registry roles replace; until they do, the two answer arrays.
def test_every_collection_is_a_page() -> None:
    """ADR 0291: no GET answers a bare array. Every answer with ``items`` is a page: its
    ``next_cursor`` beside it, ``limit`` (1-100, 50 by default) and ``cursor`` taken. A
    page may say more about the whole list (a walk's ``root`` and ``total``)."""
    document = Api().get("/openapi.json").json()
    schemas = document["components"]["schemas"]

    def resolved(schema: dict[str, Any]) -> dict[str, Any]:
        ref = schema.get("$ref")
        return schemas[ref.rsplit("/", 1)[-1]] if ref else schema

    arrays, not_pages, pages = [], [], 0
    for path, operations in document["paths"].items():
        get = operations.get("get")
        answer = get and get["responses"].get("200", {}).get("content", {})
        schema = answer and answer.get("application/json", {}).get("schema")
        if not schema:
            continue
        schema = resolved(schema)
        if schema.get("type") == "array":
            arrays.append(path)
            continue
        if "items" not in schema.get("properties", {}):
            continue
        pages += 1
        params = {p["name"]: p["schema"] for p in get.get("parameters", []) if p["in"] == "query"}
        limit = params.get("limit", {})
        if (
            "next_cursor" in schema["properties"]
            and "cursor" in params
            and (limit.get("default"), limit.get("minimum"), limit.get("maximum")) == (50, 1, 100)
        ):
            continue
        not_pages.append(path)
    assert arrays == []
    assert not_pages == []
    assert pages > 90
    # ``items`` is a page's and nothing else's: a list inside another answer says what
    # it holds. (A field's or parameter's ``items`` declares a list's item type.)
    assert {
        name
        for name, schema in schemas.items()
        if "items" in schema.get("properties", {}) and "next_cursor" not in schema["properties"]
    } == {"FieldOut", "ParamOut"}


def test_a_list_held_in_memory_pages_by_its_sort_key(world: World) -> None:
    api = api_as(world, "viewer")
    first = api.get("/project-roles", limit=3).json()
    assert [r["name"] for r in first["items"]] == ["viewer", "editor", "runner"]
    rest = api.get("/project-roles", limit=3, cursor=first["next_cursor"]).json()
    assert ([r["name"] for r in rest["items"]], rest["next_cursor"]) == (["admin"], None)
    # A cursor names the list and order it came from.
    teams = api_as(world, "org_admin").get("/teams", limit=1).json()["next_cursor"]
    body = problem(api.get("/project-roles", cursor=teams), 422, "validation_failed")
    assert [e["parameter"] for e in body["errors"]] == ["cursor"]


def test_a_keyset_pages_newest_first_when_a_field_descends(world: World) -> None:
    from iki_server.api.pagination import PageParams, page_by

    for n in range(5):
        Team.objects.create(name=f"Assay {n}")
    teams = Team.objects.filter(starts_with_text("name", "assay "))
    seen: list[str] = []
    cursor = None
    while True:
        found = page_by(teams, PageParams(limit=2, cursor=cursor), by=("-name", "pk"))
        seen += [team.name for team in found["items"]]
        if not (cursor := found["next_cursor"]):
            break
    assert seen == [f"Assay {n}" for n in reversed(range(5))]


# --- Endpoints -----------------------------------------------------------------


def test_me_seeds_the_notification_bell(world: World) -> None:
    from iki_server.notifications.models import Notification

    for principal in ("viewer", "editor"):
        Notification.objects.create(
            recipient=world.users[principal],
            kind="project.added",
            title="Added",
            project=world.project,
        )
    api = api_as(world, "viewer")
    assert api.get("/me").json()["unread_notifications"] == 1
    assert api.get("/notifications/summary").json() == {"unread": 1}


def test_me(world: World) -> None:
    body = api_as(world, "org_admin").get("/me").json()
    # The web app's session, just signed in: the default idle timeout, then 24 hours at most.
    assert body.pop("session") == {
        "idle_timeout_seconds": 8 * 3600,
        "idle_ends_in_seconds": pytest.approx(8 * 3600, abs=60),
        "ends_in_seconds": pytest.approx(24 * 3600, abs=60),
    }
    assert body == {
        "id": str(world.users["org_admin"].pk),
        "email": "org_admin@example.com",
        "name": "Org Admin",
        "kind": "person",
        "active": True,
        "imported_from": "",
        "agent": None,  # the web app's session, not an agent
        "delegation": None,
        "org_roles": ["org_admin"],
        "unread_notifications": 0,
        "can": {
            "manage_org": True,
            "read_audit": False,
            "create_projects": False,
            "manage_webhooks": True,
            "read_costs": True,
            "manage_compute": False,
            "manage_quarantine": False,
        },
    }
    member = api_as(world, "team_member").get("/me").json()
    assert member["can"] == {
        "manage_org": False,
        "read_audit": False,
        "create_projects": True,
        "manage_webhooks": False,
        "read_costs": False,
        "manage_compute": False,
        "manage_quarantine": False,
    }


def test_projects_show_your_role_and_filter(world: World) -> None:
    api = api_as(world, "mixed")
    items = api.get("/projects").json()["items"]
    assert {p["name"]: p["my_role"] for p in items} == {
        "Kinase Atlas": "editor",
        "Old Screens": "editor",
    }
    assert [p["name"] for p in api.get("/projects", archived=False).json()["items"]] == [
        "Kinase Atlas"
    ]
    admin = api_as(world, "org_admin")
    assert {p["my_role"] for p in admin.get("/projects").json()["items"]} == {None}
    assert admin.get("/projects", member=True).json()["items"] == []


def _projects_with(world: World, count: int) -> None:
    """``count`` more projects, which "mixed" is in by their own grant and by their team's,
    with a lab role from one."""
    from iki_server.org.models import LabRoleGrant, ProjectMembership

    start = Project.objects.count()
    for n in range(start, start + count):
        p = Project.objects.create(team=world.other_team, name=f"Screen {n:03}")
        mine = ProjectMembership.objects.create(
            project=p, user=world.users["mixed"], role=ProjectRole.VIEWER
        )
        ProjectMembership.objects.create(project=p, team=world.other_team, role=ProjectRole.EDITOR)
        LabRoleGrant.objects.create(membership=mine, role="iki/example.qa")


def _queries_listing(world: World, principal: str) -> int:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    api = api_as(world, principal)
    api.get("/me")  # signs the session in before counting
    with CaptureQueriesContext(connection) as queries:
        answer = api.get("/projects", limit=100)
    assert answer.status_code == 200, answer.content
    return len(queries)


@pytest.mark.parametrize("principal", ["mixed", "org_admin"])
def test_a_page_of_projects_takes_as_many_queries_however_many_it_holds(
    world: World, principal: str
) -> None:
    """What the caller may do in each project, their role and their lab roles there, are
    decided for the whole page at once."""
    _projects_with(world, 2)
    few = _queries_listing(world, principal)
    _projects_with(world, 40)
    assert _queries_listing(world, principal) == few


def test_projects_browse_by_team_and_name_a_page_at_a_time(world: World) -> None:
    """Archived ones last, then by team and name: each page starts where the last ended."""
    for name in ("Beta", "Alpha", "Gamma"):
        Project.objects.create(team=world.other_team, name=name)
    Project.objects.create(team=world.team, name="Assays")
    api = api_as(world, "org_admin")
    seen: list[str] = []
    cursor = None
    while True:
        query: dict[str, Any] = {"sort": "name", "limit": 2}
        if cursor:
            query["cursor"] = cursor
        page = api.get("/projects", **query).json()
        seen += [f"{p['team']['name']}/{p['name']}" for p in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [
        "Chemistry/Alpha",
        "Chemistry/Beta",
        "Chemistry/Gamma",
        "Structural Biology/Assays",
        "Structural Biology/Kinase Atlas",
        "Structural Biology/Old Screens",
    ]
    # A cursor from one order doesn't continue another.
    first = api.get("/projects", limit=2).json()["next_cursor"]
    body = problem(api.get("/projects", sort="name", cursor=first), 422, "validation_failed")
    assert body["errors"] == [
        {"parameter": "cursor", "detail": "Not a cursor from this list, sorted so."}
    ]


def test_calendar_defaults_and_changes_are_scoped_and_audited(world: World) -> None:
    admin = api_as(world, "org_admin")
    project_admin = api_as(world, "admin")
    editor = api_as(world, "editor")
    settings_path = "/deployment/calendar"
    project_path = f"/projects/{world.project.pk}"
    assert editor.patch(settings_path, {"time_zone": "Asia/Tokyo"}).status_code == 403
    assert project_admin.patch(settings_path, {"time_zone": "Asia/Tokyo"}).status_code == 403
    invalid = admin.patch(settings_path, {"time_zone": "Mars/Olympus"})
    assert invalid.status_code == 422
    assert invalid.json()["errors"][0]["pointer"] == "#/time_zone"
    changed = admin.patch(settings_path, {"time_zone": "Asia/Tokyo"})
    assert changed.status_code == 200
    assert changed.json() == {"time_zone": "Asia/Tokyo"}

    created = api_as(world, "team_member").post(
        "/projects", {"team": str(world.team.pk), "name": "New calendar"}
    )
    assert created.status_code == 201, created.content
    assert created.json()["time_zone"] == "Asia/Tokyo"
    assert project_admin.get(project_path).json()["time_zone"] == "UTC"
    assert editor.patch(project_path, {"time_zone": "America/Los_Angeles"}).status_code == 403
    updated = project_admin.patch(project_path, {"time_zone": "America/Los_Angeles"})
    assert updated.status_code == 200, updated.content
    assert updated.json()["time_zone"] == "America/Los_Angeles"
    assert admin.get(settings_path).json()["time_zone"] == "Asia/Tokyo"

    assert AuditEvent.objects.get(action="deployment.time_zone_changed").data == {
        "from": "UTC",
        "to": "Asia/Tokyo",
    }
    event = AuditEvent.objects.get(action="project.time_zone_changed", project=world.project)
    assert event.actor_id == world.users["admin"].pk
    assert event.data == {"from": "UTC", "to": "America/Los_Angeles"}


def test_time_zones_offer_iana_regions_after_utc(world: World) -> None:
    zones = api_as(world, "viewer").get("/time-zones").json()["zones"]
    assert zones[0] == "UTC"
    assert zones[1:] == sorted(zones[1:])
    assert {"Asia/Tokyo", "Asia/Kolkata", "America/Los_Angeles", "Europe/Berlin"} <= set(zones)
    # Valid where a zone is set, but not offered: Etc/GMT+5 is five hours behind UTC.
    assert not {"US/Pacific", "EST5EDT", "Etc/GMT+5"} & set(zones)


def test_archived_projects_are_restored_before_changes(world: World) -> None:
    api = api_as(world, "admin")
    path = f"/projects/{world.archived.pk}"
    body = problem(api.patch(path, {"name": "New Screens"}), 409, "refused")
    assert "Restore" in body["detail"]
    world.archived.refresh_from_db()
    assert world.archived.is_archived and world.archived.name == "Old Screens"
    changed = api.patch(path, {"name": "New Screens", "archived": False}).json()
    assert changed["name"] == "New Screens" and changed["archived"] is False


def test_failed_changes_change_nothing(world: World) -> None:
    Project.objects.create(team=world.team, name="Taken")
    api = api_as(world, "admin")
    problem(
        api.patch(f"/projects/{world.archived.pk}", {"archived": False, "name": "Taken"}),
        409,
        "already_exists",
    )
    world.archived.refresh_from_db()
    assert world.archived.is_archived


def test_project_members_can_be_people_and_teams(world: World) -> None:
    api = api_as(world, "admin")
    project = world.project
    outsider = world.users["outsider"]
    granted = api.put(f"/projects/{project.pk}/members/users/{outsider.pk}", {"role": "runner"})
    assert granted.status_code == 200
    assert granted.json()["role"] == "runner" and granted.json()["user"]["id"] == str(outsider.pk)
    team = api.put(f"/projects/{project.pk}/members/teams/{world.team.pk}", {"role": "viewer"})
    assert team.json()["team"]["name"] == "Structural Biology" and team.json()["user"] is None
    members = api.get(f"/projects/{project.pk}/members").json()["items"]
    assert {(m["user"] or m["team"])["id"]: m["role"] for m in members}[
        str(outsider.pk)
    ] == "runner"
    removed = api.delete(f"/projects/{project.pk}/members/{granted.json()['id']}")
    assert removed.status_code == 204
    assert not project.memberships.filter(user=outsider).exists()
    problem(
        api.put(f"/projects/{project.pk}/members/users/{outsider.pk}", {"role": "owner"}),
        422,
        "validation_failed",
    )


def test_teams_linked_to_groups_refuse_hand_changes(world: World) -> None:
    from iki_server.scim.models import ScimGroup

    ScimGroup.objects.create(display_name="SG-Structural", team=world.team)
    api = api_as(world, "org_admin")
    assert api.get(f"/teams/{world.team.pk}").json()["linked_groups"] == ["SG-Structural"]
    body = problem(
        api.put(f"/teams/{world.team.pk}/members/{world.users['outsider'].pk}"), 409, "refused"
    )
    assert "SG-Structural" in body["detail"]


def test_team_membership_by_api(world: World) -> None:
    api = api_as(world, "org_admin")
    outsider = world.users["outsider"]
    added = api.put(f"/teams/{world.other_team.pk}/members/{outsider.pk}")
    assert added.status_code == 200 and added.json()["user"]["email"] == outsider.email
    assert TeamMembership.objects.filter(team=world.other_team, user=outsider).exists()
    assert api.delete(f"/teams/{world.other_team.pk}/members/{outsider.pk}").status_code == 204
    problem(api.delete(f"/teams/{world.other_team.pk}/members/{outsider.pk}"), 404, "not_found")


def test_looking_people_up(world: World) -> None:
    api = api_as(world, "viewer")
    problem(api.get("/users"), 403, "forbidden")
    found = api.get("/users", email="EDITOR@example.com").json()["items"]
    assert [u["email"] for u in found] == ["editor@example.com"]
    assert api_as(world, "org_admin").get("/users", active=False).json()["items"][0]["email"] == (
        "inactive@example.com"
    )


def test_org_roles_by_api(world: World) -> None:
    api = api_as(world, "org_admin")
    viewer = world.users["viewer"]
    response = api.put(f"/users/{viewer.pk}/org-roles", {"roles": ["auditor"]})
    assert response.json() == {"roles": ["auditor"]}
    assert api.get(f"/users/{viewer.pk}/org-roles").json() == {"roles": ["auditor"]}
    me = world.users["org_admin"]
    body = problem(api.put(f"/users/{me.pk}/org-roles", {"roles": []}), 409, "refused")
    assert "at least one Org Admin" in body["detail"]


def test_role_names_cover_every_project_role() -> None:
    from iki_server.api.schemas import ProjectRoleName

    assert set(ProjectRoleName.__args__) == {r.name.lower() for r in ProjectRole}  # type: ignore[attr-defined]


def test_projects_say_what_you_may_do_with_them(world: World) -> None:
    def can(principal: str) -> dict[str, bool]:
        found = api_as(world, principal).get("/projects", slug=world.project.slug).json()["items"]
        assert [p["id"] for p in found] == [str(world.project.pk)]
        result: dict[str, bool] = found[0]["can"]
        return result

    assert can("viewer") == {
        "read": True,
        "edit": False,
        "manage": False,
        "manage_members": False,
        "manage_webhooks": False,
        "export": False,
        "import_bundles": False,
        "change_regulated": False,
        "change_registry": False,
        "run": [],
    }
    assert can("editor") == {
        "read": True,
        "edit": True,
        "manage": False,
        "manage_members": False,
        "manage_webhooks": False,
        "export": False,
        "import_bundles": False,
        "change_regulated": False,
        "change_registry": False,
        "run": ["self_hosted", "backend"],
    }
    assert can("admin") == {
        "read": True,
        "edit": True,
        "manage": True,
        "manage_members": True,
        "manage_webhooks": True,
        "export": True,
        "import_bundles": False,
        "change_regulated": True,
        "change_registry": False,
        "run": ["self_hosted", "backend", "container", "vm"],
    }
    # Org Admins see the project exists and can add themselves, but not read it.
    assert can("org_admin") == {
        "read": False,
        "edit": False,
        "manage": False,
        "manage_members": True,
        "manage_webhooks": False,
        "export": False,
        "import_bundles": False,
        "change_regulated": False,
        "change_registry": True,
        "run": [],
    }


def test_teams_you_can_create_projects_in(world: World) -> None:
    names = [
        t["name"]
        for t in api_as(world, "team_member")
        .get("/teams", can_create_projects="true")
        .json()["items"]
    ]
    assert names == ["Structural Biology"]
    assert api_as(world, "org_admin").get("/teams", can_create_projects="true").json() == {
        "items": [],
        "next_cursor": None,
    }


def test_grantable_teams_leave_out_teams_with_access_and_archived_ones(world: World) -> None:
    from django.utils import timezone

    from iki_server.org.models import Team

    Team.objects.create(name="Gone", archived_at=timezone.now())
    Team.objects.create(name="Genomics")
    items = api_as(world, "admin").get(f"/projects/{world.project.pk}/grantable-teams").json()
    # Chemistry already has a grant on the project.
    assert sorted(t["name"] for t in items["items"]) == ["Genomics", "Structural Biology"]


def test_team_grants_say_how_many_people_they_cover(world: World) -> None:
    items = api_as(world, "admin").get(f"/projects/{world.project.pk}/members").json()["items"]
    sizes = {(m["team"] or {}).get("name"): m["team_size"] for m in items}
    assert sizes["Chemistry"] == 2
    assert sizes[None] is None


def test_project_roles_are_described_lowest_first(world: World) -> None:
    roles = api_as(world, "viewer").every("/project-roles")
    assert [r["name"] for r in roles] == ["viewer", "editor", "runner", "admin"]
    assert roles[0] == {
        "name": "viewer",
        "label": "Viewer",
        "description": "Reads entities, runs and views.",
    }
