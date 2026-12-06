"""The entry template library issues signed, controlled blank forms."""

from pathlib import Path
from typing import Any

import pytest
from api_client import Api, problem, seen
from django.core.exceptions import PermissionDenied
from org_world import World, build_world
from test_notebook_entries import choose, prose, response, section
from test_notebook_protocols import approve, date_in, draft, family, publish, run_url, step
from test_plugin_migrations import database as database
from test_plugin_migrations import migrate, orm
from test_signatures import begin, ready, second_factor_provider, signed, standing
from test_states import put, roles

from iki_plugin_iki__core.models import NotebookTemplate
from iki_server.entities import notebook_templates, services
from iki_server.entities.models import Entity
from iki_server.org.services import Refused
from iki_server.reviews import choices

pytestmark = pytest.mark.django_db

MANAGER = "iki/core.template_manager"
APPROVER = "iki/core.template_approver"


def choose_template(world: World, flow: str = "research") -> None:
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=notebook_templates.TYPE,
        procedure=notebook_templates.REVIEW_PROCEDURE,
        flow=flow,
        binding={"author": MANAGER, "approver": APPROVER},
    )


def publish_template(world: World, ref: str) -> int:
    signed(world, "editor", ref, "signed", field="review")
    return Entity.objects.get(pk=ref).revision


@pytest.fixture
def world() -> World:
    return build_world()


def prompt(label: str = "Setting") -> dict[str, Any]:
    return {"kind": "prompt", "prompt_label": label, "prompt_hint": "Enter the instrument setting."}


def test_templates_have_review_history_and_require_a_manager(world: World) -> None:
    ready(world)
    choose(world, "author_signed")
    choose_template(world)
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
    other = Api(world.browser("via_team"))
    assert other.patch(ref, {"title": "Cannot edit"}, headers=seen(2)).status_code == 404
    assert other.get(ref).status_code == 404
    assert other.get(f"/entities/{template.pk}").status_code == 404
    generic = Api(world.browser("via_team")).patch(
        f"/entities/{template.pk}", {"values": {"title": "Cannot bypass"}}, headers=seen(2)
    )
    assert generic.status_code == 404
    log = response(client.get(f"{ref}/revisions"))["items"]
    assert [(item["number"], item["kind"]) for item in log] == [(2, "edited"), (1, "created")]
    assert response(client.get(f"{ref}/revisions/1"))["title"] == payload["title"]
    assert services.current_values(services.specific(template))["review"] == "recorded"

    params = {"project_id": str(world.project.pk)}
    own_library = response(client.get("/notebook-templates", **params))["items"]
    assert [item["id"] for item in own_library] == [row["id"]]
    assert own_library[0]["approved_revision"] is None and not own_library[0]["can_start"]
    assert response(other.get("/notebook-templates", **params))["items"] == []
    assert (
        response(client.get("/entities", project=str(world.project.pk), q="Display setup"))["items"]
        == []
    )
    assert (
        response(client.post("/entities/search", {"type": notebook_templates.TYPE}))["items"] == []
    )
    assert response(client.get(f"/projects/{world.project.pk}/notebook/entries"))["items"] == []
    assert client.get(f"/notebook-entries/{template.pk}/draft").status_code == 404
    for answered in (
        {**prompt(), "prompt_answer": "Value"},
        {"kind": "checklist", "steps": [{"text": "Instrument log reviewed", "checked": True}]},
    ):
        problem(client.patch(ref, {"body": [answered]}, headers=seen(2)), 422, "validation_failed")


def test_shared_template_starts_an_entry_and_keeps_its_pin_when_retired(world: World) -> None:
    receiver = build_world("receiver-")
    another = build_world("another-")
    for w in (world, receiver, another):
        choose(w, "author_signed")
    ready(world)
    choose_template(world)
    roles(world, editor=(MANAGER,))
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
    assert response(open_target.get("/notebook-templates", **params))["items"] == []
    approved = publish_template(world, created["id"])
    assert (
        response(open_target.get("/notebook-templates", **params))["items"][0]["id"]
        == created["id"]
    )
    shared = response(open_target.get(route, **params))
    assert shared["sharing"] is None and not shared["can_manage"]
    assert open_target.get(f"{route}/revisions").status_code == 404
    assert open_target.get(f"{route}/editions").status_code == 404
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
    assert entry["template_start"] == {"record_id": created["id"], "record_revision": approved}
    assert entry["values"]["body"][0]["date"] == "2026-12-05"
    assert entry["values"]["body"][1]["block_id"] != created["body"][1]["block_id"]
    assert entry["values"]["body"][1].get("prompt_answer") is None

    problem(
        put(world, "editor", created["id"], "availability", "retired"), 422, "validation_failed"
    )
    response(put(world, "editor", created["id"], "availability", "retired", "Form replaced."))
    assert open_target.post(f"{route}/start-from", payload).status_code == 404
    assert response(open_target.get("/notebook-templates", **params))["items"] == []
    run = response(open_target.get(run_url(entry)))
    assert run["template_start"] == entry["template_start"]
    exact = response(open_target.get(f"{route}/revisions/{approved}", **params))
    assert exact["body"] == shared["body"] and exact["sharing"] is None
    # The edition it was started from, and that none is current once it's retired.
    assert (exact["hrid"], exact["edition"], exact["current"]) == (created["hrid"], 1, None)
    assert open_target.get(f"{route}/revisions/1", **params).status_code == 404
    assert (
        blocked_target.get(
            f"{route}/revisions/{approved}", project_id=str(another.project.pk)
        ).status_code
        == 404
    )


def test_template_selects_the_protocol_that_is_effective_when_the_entry_starts(
    world: World,
) -> None:
    from test_notebook_capture import row, table

    from iki_server.entities import protocols

    ready(world)
    choose(world, "author_signed")
    choose_template(world)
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
    publish_template(world, template["id"])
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
    choose_template(world)
    roles(world, editor=(MANAGER,))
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
    approved = publish_template(world, template["id"])
    entry = response(author.post(f"{library}/{template['id']}/start-from", specification), 201)
    assert entry["type"] == "iki/core.NotebookEntry"
    assert entry["hrid"].startswith("NBK-") and entry["values"]["entry_kind"] == "experiment"
    assert entry["template_start"] == {"record_id": template["id"], "record_revision": approved}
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


def test_research_author_publishes_and_a_successor_supersedes_the_edition(world: World) -> None:
    ready(world)
    choose(world, "author_signed")
    choose_template(world)
    roles(world, editor=(MANAGER,), admin=(MANAGER,))
    author = Api(world.browser("editor"))
    reader = Api(world.browser("via_team"))
    library = "/notebook-templates"
    project = str(world.project.pk)
    parameters = {"project_id": project}
    payload = {"project": project, "title": "Run form", "section_date": date_in()}
    first = response(
        author.post(library, {"project": project, "title": "Original blank form"}), 201
    )
    original = first["id"]
    ref = f"{library}/{original}"
    with pytest.raises(Refused, match="Only the author"):
        begin(world, "admin", original, "signed", field="review")
    initial_approval = publish_template(world, original)
    assert standing(world, original)[0]["meaning"] == "authorship"
    assert response(author.get(ref))["approved_revision"] == initial_approval
    entry = response(reader.post(f"{ref}/start-from", payload), 201)

    another_draft = response(
        author.post(f"{ref}/editions", {}, headers=seen(initial_approval)),
        201,
    )
    successor = response(
        author.post(
            f"{ref}/editions", {"title": "Revised blank form"}, headers=seen(initial_approval)
        ),
        201,
    )
    replace_ref = f"{library}/{successor['id']}"
    assert successor["family_id"] == original and successor["review"] == "recorded"
    assert [r["id"] for r in response(reader.get(library, **parameters))["items"]] == [original]
    assert [r["id"] for r in response(author.get(library, **parameters))["items"]] == [
        original,
        another_draft["id"],
        successor["id"],
    ]
    assert reader.get(replace_ref).status_code == 404

    latest = publish_template(world, successor["id"])
    with pytest.raises(Refused, match="A newer edition is already published"):
        begin(world, "editor", another_draft["id"], "signed", field="review")
    assert [r["id"] for r in response(reader.get(library, **parameters))["items"]] == [
        successor["id"],
    ]
    assert author.post(f"{ref}/start-from", payload).status_code == 409
    current = response(reader.post(f"{replace_ref}/start-from", payload), 201)
    assert current["template_start"] == {"record_id": successor["id"], "record_revision": latest}
    assert response(reader.get(run_url(entry)))["template_start"] == {
        "record_id": original,
        "record_revision": initial_approval,
    }
    response(put(world, "editor", successor["id"], "availability", "retired", "Obsolete."))
    assert response(reader.get(library, **parameters))["items"] == []
    assert author.post(f"{replace_ref}/start-from", payload).status_code == 409
    assert author.post(f"{ref}/start-from", payload).status_code == 409


def test_editions_are_numbered_listed_to_who_may_read_them_and_name_the_current_one(
    world: World,
) -> None:
    ready(world)
    choose(world, "author_signed")
    choose_template(world)
    roles(world, editor=(MANAGER,))
    author = Api(world.browser("editor"))
    reader = Api(world.browser("via_team"))
    outsider = Api(build_world("outside-").browser("editor"))
    project = str(world.project.pk)
    first = response(
        author.post(
            "/notebook-templates",
            {"project": project, "title": "Western blot", "body": [section("Transfer")]},
        ),
        201,
    )
    ref = f"/notebook-templates/{first['id']}"
    assert first["edition"] == 1
    approval = publish_template(world, first["id"])

    def editions(api: Api, edition: str) -> list[tuple[int, str, bool, bool]]:
        rows = response(api.get(f"/notebook-templates/{edition}/editions"))["items"]
        return [
            (row["edition"], row["review"], row["current"], row["approved_at"] is not None)
            for row in rows
        ]

    assert editions(author, first["id"]) == [(1, "signed", True, True)]
    second = response(
        author.post(f"{ref}/editions", {"title": "Western blot, PVDF"}, headers=seen(approval)),
        201,
    )
    assert second["edition"] == 2 and second["family_id"] == first["id"]
    # Its managers see the draft beside the edition in use; a reader sees only what's
    # published, and can't open the draft's editions at all.
    assert editions(author, second["id"]) == [
        (2, "recorded", False, False),
        (1, "signed", True, True),
    ]
    assert editions(reader, first["id"]) == [(1, "signed", True, True)]
    assert reader.get(f"/notebook-templates/{second['id']}/editions").status_code == 404
    # Another project's people never see a project's editions.
    assert outsider.get(f"{ref}/editions").status_code == 404

    publish_template(world, second["id"])
    assert editions(reader, first["id"]) == [
        (2, "signed", True, True),
        (1, "signed", False, True),
    ]
    [listed] = response(author.get("/notebook-templates", project_id=project))["items"]
    assert (listed["id"], listed["edition"]) == (second["id"], 2)
    old = response(author.get(f"{ref}/revisions/{approval}"))
    assert (old["edition"], old["current"]) == (
        1,
        {"id": second["id"], "hrid": second["hrid"], "edition": 2},
    )


def test_regulated_template_requires_independent_approval_and_supports_signed_returns(
    world: World,
) -> None:
    ready(world, second_factor_provider())
    choose(world, "author_signed")
    choose_template(world, "regulated_qc")
    roles(world, editor=(MANAGER, APPROVER), admin=(APPROVER,))
    author = Api(world.browser("editor"))
    reviewer = Api(world.browser("admin"))
    project = str(world.project.pk)
    library = "/notebook-templates"
    draft = response(author.post(library, {"project": project, "title": "Assay form"}), 201)
    template = draft["id"]
    ref = f"{library}/{template}"
    payload = {"project": project, "title": "Assay", "section_date": date_in()}
    assert author.post(f"{ref}/start-from", payload).status_code == 409
    assert reviewer.get(ref).status_code == 404

    signed(world, "editor", template, "submitted", field="review")
    assert response(reviewer.get(ref))["review"] == "submitted"
    assert reviewer.get(f"/entities/{template}").status_code == 200
    assert author.post(f"{ref}/start-from", payload).status_code == 409
    with pytest.raises((PermissionDenied, Refused), match="someone other than"):
        begin(world, "editor", template, "approved", field="review")
    with pytest.raises((PermissionDenied, Refused), match="someone other than"):
        begin(world, "editor", template, "recorded", field="review", reason="Change my form.")
    signed(world, "admin", template, "recorded", field="review", reason="Clarify the instructions.")
    returned = response(author.get(ref))
    assert returned["review"] == "recorded" and not returned["can_start"]
    assert returned["edit_reason_required"] and not draft["edit_reason_required"]
    # A signed return isn't an approval: its editions and the library list say so too.
    [row] = response(author.get(f"{ref}/editions"))["items"]
    assert (row["approved_revision"], row["approved_at"], row["current"]) == (None, None, False)
    [listed] = response(author.get(library, project_id=project))["items"]
    assert (listed["approved_revision"], listed["can_start"]) == (None, False)
    assert (
        author.patch(
            ref, {"body": [prompt("Analyst")]}, headers=seen(returned["revision"])
        ).status_code
        == 422
    )
    fixed = response(
        author.patch(
            ref,
            {"body": [prompt("Analyst")], "reason": "Clarified what to record."},
            headers=seen(returned["revision"]),
        )
    )
    assert fixed["body"][0]["prompt_label"] == "Analyst"
    signed(world, "editor", template, "submitted", field="review")
    signed(world, "admin", template, "approved", field="review")
    approved = response(author.get(ref))
    assert approved["review"] == "approved" and approved["can_start"]
    assert not approved["edit_reason_required"]
    entry = response(author.post(f"{ref}/start-from", payload), 201)
    assert entry["template_start"] == {
        "record_id": template,
        "record_revision": approved["approved_revision"],
    }
    assert {signature["meaning"] for signature in standing(world, template)} == {
        "authorship",
        "correction_return",
        "approval",
    }
    assert (
        author.patch(
            ref, {"title": "Edit signed content"}, headers=seen(approved["revision"])
        ).status_code
        == 409
    )


def test_regulated_destination_cannot_run_a_research_edition(world: World) -> None:
    target = build_world("regulated-")
    ready(world, second_factor_provider())
    choose(world, "author_signed")
    choose_template(world)
    choose_template(target, "regulated_qc")
    roles(world, editor=(MANAGER,))
    author = Api(world.browser("editor"))
    user = Api(target.browser("editor"))
    created = response(
        author.post(
            "/notebook-templates",
            {
                "project": str(world.project.pk),
                "title": "Shared form",
                "sharing": {"scope": "deployment"},
            },
        ),
        201,
    )
    publish_template(world, created["id"])
    project_id = str(target.project.pk)
    listing = response(user.get("/notebook-templates", project_id=project_id))["items"]
    assert len(listing) == 1 and not listing[0]["can_start"]
    refused = user.post(
        f"/notebook-templates/{created['id']}/start-from",
        {"project": project_id, "title": "Regulated run", "section_date": date_in()},
    )
    assert refused.status_code == 409 and "independent approver" in refused.json()["detail"]


def test_legacy_template_can_seed_an_edition_and_cannot_issue_an_unsigned_form(
    world: World,
) -> None:
    ready(world)
    choose(world, "author_signed")
    choose_template(world)
    roles(world, editor=(MANAGER,))
    author = Api(world.browser("editor"))
    project = str(world.project.pk)
    library = "/notebook-templates"
    legacy = response(
        author.post(library, {"project": project, "title": "Legacy form", "body": [prompt()]}),
        201,
    )
    # As on an upgraded deployment, the historical form has a migration-only flow.
    NotebookTemplate.objects.filter(pk=legacy["id"]).update(
        review=notebook_templates.LEGACY, review_flow=notebook_templates.LEGACY
    )
    ref = f"{library}/{legacy['id']}"
    assert response(author.get(ref))["review"] == notebook_templates.LEGACY
    assert choices.fitting(notebook_templates.TYPE) == {
        notebook_templates.REVIEW_PROCEDURE: ["research", "regulated_qc"]
    }
    payload = {"project": project, "title": "Record", "section_date": date_in()}
    assert author.post(f"{ref}/start-from", payload).status_code == 409

    fresh = response(author.post(f"{ref}/editions", {}, headers=seen(legacy["revision"])), 201)
    assert fresh["family_id"] == legacy["id"] and fresh["review"] == "recorded"
    assert fresh["body"][0]["prompt_label"] == legacy["body"][0]["prompt_label"]
    assert fresh["body"][0]["block_id"] != legacy["body"][0]["block_id"]
    problem(
        author.patch(
            f"/entities/{legacy['id']}",
            {"values": {"original_template": fresh["id"]}},
            headers=seen(legacy["revision"]),
        ),
        422,
        "validation_failed",
    )
    revision = publish_template(world, fresh["id"])
    entry = response(author.post(f"{library}/{fresh['id']}/start-from", payload), 201)
    assert entry["template_start"] == {"record_id": fresh["id"], "record_revision": revision}


def test_upgrading_a_template_preserves_history_and_installs_the_review_constraint(
    tmp_path: Path,
    database: str,
) -> None:
    migrate(tmp_path, database)
    result = orm(
        tmp_path,
        database,
        """
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        from iki_plugin_iki__core.models import NotebookTemplate
        from iki_server.entities import notebook_templates, services
        from iki_server.reviews import sync

        with_old_template = (
            "iki__core", "0014_notebookentry_eln_id_notebookentry_eln_revision_and_more",
        )
        executor = MigrationExecutor(connection)
        executor.migrate([with_old_template])
        old = executor.loader.project_state([with_old_template]).apps
        legacy = old.get_model("iki__core", "NotebookTemplate").objects.create(
            type="iki/core.NotebookTemplate", owner_project_id=project.pk,
            hrid="NBT-000001", title="Legacy form", entry_kind="note", revision=1,
        )
        old.get_model("iki__core", "NotebookTemplate_History").objects.create(
            entity_id=legacy.pk, revision=1, title=legacy.title, entry_kind="note", body=[],
        )

        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        sync.install_procedures()
        with connection.cursor() as cursor:
            guarded = sync.install(cursor, sync.tables())
        current = NotebookTemplate.objects.get(pk=legacy.pk)
        result = {
            "review": [current.review_procedure, current.review_flow, current.review],
            "guards_installed": current._meta.db_table in guarded,
            "history_title": services.values_at(current, 1)["title"],
            "library_count": notebook_templates.catalogue(project).count(),
        }
        """,
    )
    assert result == {
        "review": [
            notebook_templates.REVIEW_PROCEDURE,
            notebook_templates.LEGACY,
            notebook_templates.LEGACY,
        ],
        "guards_installed": True,
        "history_title": "Legacy form",
        "library_count": 0,
    }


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
