"""The entry template library shares reusable documents without sharing experiments."""

from typing import Any

import pytest
from api_client import Api, problem, seen
from org_world import World, build_world
from test_notebook_entries import choose, prose, response, section
from test_notebook_protocols import approve, date_in, draft, family, publish, run_url, step
from test_signatures import begin, ready
from test_states import roles

from iki_server.entities import notebook_templates, services
from iki_server.entities.models import Entity
from iki_server.org.services import Refused

pytestmark = pytest.mark.django_db


@pytest.fixture
def world() -> World:
    return build_world()


def prompt(label: str = "Setting") -> dict[str, Any]:
    return {"kind": "prompt", "prompt_label": label, "prompt_hint": "Enter the instrument setting."}


def test_templates_have_plain_history_and_require_a_manager(world: World) -> None:
    ready(world)
    choose(world, "author_signed")
    client = Api(world.browser("editor"))
    payload = {
        "project": str(world.project.pk),
        "title": "Instrument setup template",
        "body": [section("Setup"), prompt(), prose("Check the instrument log.")],
    }
    assert client.post("/notebook-templates", payload).status_code == 403
    roles(world, editor=("iki/core.template_manager",))
    row = response(client.post("/notebook-templates", payload), 201)
    assert row["revision"] == 1 and row["can_manage"]
    assert row["body"][1]["prompt_hint"] == prompt()["prompt_hint"]
    template = Entity.objects.get(pk=row["id"])
    assert template.type == notebook_templates.TYPE
    ref = f"/notebook-templates/{row['id']}"
    manager_edit = response(client.patch(ref, {"title": "Display setup template"}, headers=seen(1)))
    assert manager_edit["revision"] == 2
    assert (
        Api(world.browser("via_team"))
        .patch(ref, {"title": "Cannot edit"}, headers=seen(2))
        .status_code
        == 403
    )
    generic = Api(world.browser("via_team")).patch(
        f"/entities/{template.pk}", {"values": {"title": "Cannot bypass"}}, headers=seen(2)
    )
    assert generic.status_code == 403
    log = response(client.get(f"{ref}/revisions"))["items"]
    assert [(item["number"], item["kind"]) for item in log] == [(2, "edited"), (1, "created")]
    assert response(client.get(f"{ref}/revisions/1"))["title"] == payload["title"]
    with pytest.raises(Refused):
        begin(world, "editor", str(template.pk), "signed", field="review")
    assert "review" not in services.current_values(services.specific(template))

    params = {"project_id": str(world.project.pk)}
    assert response(client.get("/notebook-templates", **params))["items"][0]["id"] == row["id"]
    assert (
        response(client.get("/entities", project=str(world.project.pk), q="Display setup"))["items"]
        == []
    )
    assert (
        response(client.post("/entities/search", {"type": notebook_templates.TYPE}))["items"] == []
    )
    assert response(client.get(f"/projects/{world.project.pk}/notebook/entries"))["items"] == []
    assert client.get(f"/notebook-entries/{template.pk}/draft").status_code == 404
    problem(
        client.patch(ref, {"body": [{**prompt(), "prompt_answer": "Value"}]}, headers=seen(2)),
        422,
        "validation_failed",
    )


def test_shared_template_starts_an_entry_and_can_be_revoked(world: World) -> None:
    receiver = build_world("receiver-")
    another = build_world("another-")
    for w in (world, receiver, another):
        choose(w, "author_signed")
    roles(world, editor=("iki/core.template_manager",))
    source = Api(world.browser("editor"))
    open_target = Api(receiver.browser("editor"))
    blocked_target = Api(another.browser("editor"))
    created = response(
        source.post(
            "/notebook-templates",
            {
                "project": str(world.project.pk),
                "title": "Shared outline",
                "body": [section("Day"), prompt()],
                "sharing": {"scope": "projects", "projects": [str(receiver.project.pk)]},
            },
        ),
        201,
    )
    route = f"/notebook-templates/{created['id']}"
    params = {"project_id": str(receiver.project.pk)}
    assert (
        response(open_target.get("/notebook-templates", **params))["items"][0]["id"]
        == created["id"]
    )
    shared = response(open_target.get(route, **params))
    assert shared["sharing"] is None and not shared["can_manage"]
    assert open_target.get(f"{route}/revisions").status_code == 404
    assert (
        response(blocked_target.get("/notebook-templates", project_id=str(another.project.pk)))[
            "items"
        ]
        == []
    )
    folder = response(
        open_target.post(f"/projects/{receiver.project.pk}/folders", {"name": "Setup"}),
        201,
    )
    payload = {
        "project": str(receiver.project.pk),
        "title": "From the template",
        "section_date": "2026-12-05",
        "folder": folder["id"],
    }
    entry = response(open_target.post(f"{route}/start-from", payload), 201)
    assert entry["values"]["review"] == "recorded" and entry["protocol_start"] is None
    placed = response(open_target.get(f"/entities/{entry['id']}/folders"))["items"]
    assert [location["breadcrumb"][-1]["id"] for location in placed] == [folder["id"]]
    assert entry["revision"] == 1
    assert entry["template_start"] == {"record_id": created["id"], "record_revision": 1}
    assert entry["values"]["body"][0]["date"] == "2026-12-05"
    assert entry["values"]["body"][1]["block_id"] != created["body"][1]["block_id"]
    assert entry["values"]["body"][1].get("prompt_answer") is None

    global_share = response(
        source.patch(route, {"sharing": {"scope": "deployment"}}, headers=seen(1))
    )
    response(blocked_target.get(route, project_id=str(another.project.pk)))
    response(source.patch(route, {"archived": True}, headers=seen(global_share["revision"])))
    assert open_target.post(f"{route}/start-from", payload).status_code == 404
    run = response(open_target.get(run_url(entry)))
    assert run["template_start"] == entry["template_start"]


def test_template_selects_the_protocol_that_is_effective_when_the_entry_starts(
    world: World,
) -> None:
    from test_notebook_capture import row, table

    from iki_server.entities import protocols
    from iki_server.reviews import choices

    ready(world)
    choose(world, "author_signed")
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure="iki/core.notebook_protocol_review@1",
        flow="approval",
        binding={"author": "iki/core.notebook_author", "approver": "iki/core.protocol_approver"},
    )
    roles(
        world,
        editor=("iki/core.notebook_author", "iki/core.template_manager"),
        admin=("iki/core.protocol_approver", "iki/core.protocol_publisher"),
    )
    method = family(world)
    first = draft(world, method, "1", days=-1)
    approve(world, first)
    response(publish(world, first))
    client = Api(world.browser("editor"))
    columns = table()
    template = response(
        client.post(
            "/notebook-templates",
            {
                "project": str(world.project.pk),
                "title": "Run outline",
                "protocol": method,
                "body": [prompt(), {"kind": "table", "table": columns}],
            },
        ),
        201,
    )
    second = draft(world, method, "2", body=[step("Read the current display.")])
    approve(world, second)
    response(publish(world, second))
    template_url = f"/notebook-templates/{template['id']}"
    filled = table(row(1250, "Sample", "ABL1", 97, ["captured"]))
    problem(
        client.patch(
            template_url,
            {"body": [{"kind": "table", "table": filled}]},
            headers=seen(template["revision"]),
        ),
        422,
        "validation_failed",
    )
    entry = response(
        client.post(
            template_url + "/start-from",
            {
                "project": str(world.project.pk),
                "title": "Today's setup",
                "section_date": date_in(),
            },
        ),
        201,
    )
    assert entry["protocol_start"]["record_id"] == second
    run = response(client.get(run_url(entry)))
    assert run["protocol"]["id"] == second
    assert [block["kind"] for block in entry["values"]["body"]] == ["step", "prompt", "table"]
    started_table = entry["values"]["body"][-1]["table"]
    assert started_table["rows"] == [] and started_table["columns"] == columns["columns"]
    assert run["differences"]["additions"][0]["block"]["prompt_label"] == "Setting"


def test_experiment_template_creates_a_filterable_notebook_entry(world: World) -> None:
    from test_notebook_entries import make

    ready(world)
    choose(world, "author_signed")
    roles(world, editor=("iki/core.template_manager",))
    author = Api(world.browser("editor"))
    project = str(world.project.pk)
    library = "/notebook-templates"
    template = response(
        author.post(
            library, {"project": project, "title": "Experiment", "entry_kind": "experiment"}
        ),
        201,
    )
    assert template["entry_kind"] == "experiment"
    assert [b["prompt_label"] for b in template["body"]] == ["Purpose", "Method", "Observations"]
    specification = {"project": project, "title": "Assay observations", "section_date": date_in()}
    entry = response(author.post(f"{library}/{template['id']}/start-from", specification), 201)
    assert entry["type"] == "iki/core.NotebookEntry"
    assert entry["hrid"].startswith("NBK-") and entry["values"]["entry_kind"] == "experiment"
    assert entry["template_start"] == {"record_id": template["id"], "record_revision": 1}
    note = make(world, title="Meeting notes")
    listing = f"/projects/{project}/notebook/entries"
    assert [r["id"] for r in author.get(listing, entry_kind="experiment").json()["items"]] == [
        entry["id"]
    ]
    assert [r["id"] for r in author.get(listing, entry_kind="note").json()["items"]] == [note["id"]]

    copied = response(
        author.post(
            f"/notebook-entries/{entry['id']}/revisions/1/start-from",
            {**specification, "title": "Repeat observations"},
        ),
        201,
    )
    assert copied["values"]["entry_kind"] == "experiment"


def test_a_template_table_reads_its_columns_from_the_project(world: World) -> None:
    """A template has no entry to ask, so its result table's columns come from the
    project that keeps it: the same fields and units an entry's table offers."""
    ready(world)
    choose(world, "author_signed")
    editor = Api(world.browser("editor"))
    project = world.project.pk
    url = f"/projects/{project}/notebook/result-columns"
    columns = response(editor.get(url, type="acme/protein.Sample"))
    entry = make_entry(world)
    from_entry = response(
        editor.get(f"/notebook-entries/{entry}/result-tables/columns", type="acme/protein.Sample")
    )
    assert columns == from_entry
    assert columns["type"] == "acme/protein.Sample"
    assert "label" in {field["name"] for field in columns["fields"]}
    problem(editor.get(url, type="iki/core.Entity"), 422, "validation_failed")
    assert Api(world.browser("viewer")).get(url, type="acme/protein.Sample").status_code == 403


def make_entry(world: World) -> str:
    from test_notebook_entries import make

    return str(make(world, title="Plate 3 readings")["id"])
