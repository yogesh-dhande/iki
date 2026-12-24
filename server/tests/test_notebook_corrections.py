"""The same notebook edits and checkpoints over REST and MCP (ADR 0392)."""

import json
from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from api_client import Api, problem, seen
from asgiref.sync import sync_to_async
from org_world import World
from test_mcp import data, error, mcp_running, token_for, tool
from test_notebook_capture import row, table
from test_notebook_entries import (
    choose,
    draft_path,
    fixture_file,
    make,
    prose,
    response,
    section,
    world,
)
from test_signatures import ready, second_factor_provider

from iki_server.audit.models import AuditEvent
from iki_server.entities import notebook_corrections
from iki_server.entities.models import Entity, NotebookEdit, Revision

pytestmark = pytest.mark.django_db(transaction=True)
__all__ = ["mcp_running", "world"]

WHY = "Corrected the transcribed reading"
type Draft = dict[str, Any]
type Body = list[dict[str, Any]]


@dataclass
class Editor:
    api: Api
    token: str | None

    async def write(
        self,
        draft: Draft,
        body: Body | None = None,
        *,
        reason: str = "",
        refused: dict[str, list[str]] | None = None,
        stale: bool = False,
    ) -> Draft:
        """A body means autosave. A checkpoint asks to file what is already there."""
        ref, revision = draft["id"], draft["revision"]
        payload: Draft = {"edit": draft["edit"], "reason": reason}
        if body is None:
            payload["kind"] = "idle"
        else:
            payload["body"] = body
        if self.token:
            name, key = (
                ("checkpoint_notebook", "checkpoint")
                if body is None
                else ("save_notebook_draft", "draft")
            )
            result = await tool(self.token, name, ref=ref, revision=revision, **{key: payload})
            if stale:
                assert "409" in error(result)
            elif refused:
                message = error(result)
                assert "#/reason" in message and "422, notebook_reason_required" in message
                causes = json.loads(message.split("- causes: ")[1].splitlines()[0])
                assert {c["cause"]: c["block_ids"] for c in causes} == refused
            else:
                return dict(data(result))
        else:
            write = self.api.post if body is None else self.api.put
            path = draft_path(draft) + ("/checkpoints" if body is None else "/draft")
            answer = await sync_to_async(write)(path, payload, headers=seen(revision))
            if stale:
                problem(answer, 409, "stale_notebook_draft")
            elif refused:
                failure = problem(answer, 422, "notebook_reason_required")
                assert failure["errors"][0]["pointer"] == "#/reason"
                assert {c["cause"]: c["block_ids"] for c in failure["causes"]} == refused
            else:
                return response(answer)
        return draft


@pytest.fixture(params=["rest", "mcp"])
async def editor(world: World, request: pytest.FixtureRequest) -> Editor:
    def prepare() -> Api:
        ready(world, second_factor_provider())
        choose(world, "regulated_qc")
        return Api(world.browser("editor"))

    api = await sync_to_async(prepare)()
    token = await token_for(world, scope="read write") if request.param == "mcp" else None
    return Editor(api, token)


@sync_to_async
def initial(world: World, body: Body) -> Draft:
    entry = make(world, title="Readings", body=body)
    return response(Api(world.browser("editor")).get(draft_path(entry) + "/draft"))


async def test_first_values_and_moves_are_ordinary_edits(world: World, editor: Editor) -> None:
    draft = await initial(
        world,
        [
            section(),
            {"kind": "prose", "prose": []},
            {"kind": "table", "table": table(row(0, "A", None, None, None))},
        ],
    )
    heading, paragraph, readings = deepcopy(draft["body"])
    paragraph.update(prose("First observation"))
    readings["table"]["rows"][0]["cells"][3] = 98
    saved = await editor.write(draft, [paragraph, heading, readings, prose("New paragraph")])
    assert saved["pending"]
    edit = await NotebookEdit.objects.aget(entity_id=draft["id"], sequence=saved["edit"])
    assert {"kind": "moved", "block_id": heading["block_id"]} in edit.changes
    stored = await editor.write(saved)
    assert not stored["pending"] and stored["revision"] == draft["revision"] + 1
    assert stored["body"] == saved["body"]


@pytest.mark.parametrize("change", ["text", "clear", "remove", "cell", "clear_cell", "file"])
async def test_recorded_corrections_carry_the_reason_to_idle(
    world: World, editor: Editor, change: str
) -> None:
    first = await sync_to_async(fixture_file)(world, "text/plain", "a")
    second = await sync_to_async(fixture_file)(world, "text/plain", "b")
    draft = await initial(
        world,
        [
            prose("Reading"),
            {"kind": "table", "table": table(row(False, "A", None, 0, None))},
            {"kind": "file", "caption": "Trace", "file": str(first.pk)},
        ],
    )
    body = deepcopy(draft["body"])
    index = 0
    if change == "remove":
        body.pop(0)
    elif change == "file":
        index = 2
        body[index]["file"] = str(second.pk)
    elif change in ("cell", "clear_cell"):
        index = 1
        cells = body[index]["table"]["rows"][0]["cells"]
        if change == "cell":
            cells[0] = 0
        else:
            cells[3] = None
    else:
        body[0]["prose"] = [] if change == "clear" else prose("Updated")["prose"]
    affected = draft["body"][index]["block_id"]
    await editor.write(draft, body, reason="  ", refused={"recorded_content": [affected]})
    saved = await editor.write(draft, body, reason=WHY)
    saved = await editor.write(saved, [*saved["body"], prose("Another observation")])
    stored = await editor.write(saved)
    revision = await Revision.objects.aget(entity_id=draft["id"], number=stored["revision"])
    assert revision.reason == WHY
    assert stored["body"] == saved["body"] and not stored["pending"]


@pytest.mark.parametrize("offset", [-1, 0, 1])
async def test_draft_value_age_uses_its_own_edit_time(
    world: World, editor: Editor, monkeypatch: pytest.MonkeyPatch, offset: int
) -> None:
    draft = await initial(world, [section()])
    saved = await editor.write(draft, [*draft["body"], prose("First")])
    first = await NotebookEdit.objects.aget(entity_id=draft["id"], sequence=saved["edit"])
    later = await editor.write(saved, [*saved["body"], prose("Later")])
    when = first.created_at + timedelta(hours=24, microseconds=offset)
    monkeypatch.setattr(notebook_corrections, "now", lambda: when)
    body = deepcopy(later["body"])
    body[1].update(prose("Revised"))
    reason = ""
    if offset >= 0:
        await editor.write(later, body, refused={"draft_age": [body[1]["block_id"]]})
        reason = WHY
    saved = await editor.write(later, body, reason=reason)
    stored = await editor.write(saved)
    assert stored["body"] == saved["body"]
    revision = await Revision.objects.aget(entity_id=draft["id"], number=stored["revision"])
    assert revision.reason == reason


@pytest.mark.parametrize("remove", [True, False])
async def test_draft_authorship_survives_another_save(
    world: World, editor: Editor, remove: bool
) -> None:
    draft = await initial(world, [section()])
    other = Editor(await sync_to_async(lambda: Api(world.browser("via_team")))(), None)
    saved = await other.write(draft, [*draft["body"], prose("Other writer")])
    saved = await editor.write(saved, [*saved["body"], prose("My note")])
    body = deepcopy(saved["body"])
    affected = body[1]["block_id"]
    if remove:
        body.pop(1)
    else:
        body[1].update(prose("Revised"))
    await editor.write(saved, body, refused={"other_author": [affected]})
    saved = await editor.write(saved, body, reason=WHY)
    stored = await editor.write(saved)
    assert not stored["pending"] and stored["body"] == saved["body"]


async def test_refusal_and_retry_after_another_save(world: World, editor: Editor) -> None:
    draft = await initial(world, [prose("First")])
    other = Editor(await sync_to_async(lambda: Api(world.browser("via_team")))(), None)
    saved = await other.write(draft, [*draft["body"], prose("Other")])
    a, b = saved["body"]
    history = NotebookEdit.objects.filter(entity_id=draft["id"])
    events = AuditEvent.objects.filter(target_id=draft["id"])
    count = await events.acount()
    await editor.write(
        saved, [], refused={"recorded_content": [a["block_id"]], "other_author": [b["block_id"]]}
    )
    assert await events.acount() == count
    assert await history.acount() == saved["edit"]
    assert (await history.alatest("sequence")).sequence == saved["edit"]
    assert (await Entity.objects.aget(pk=draft["id"])).revision == saved["revision"]
    current = await other.write(saved, [a, b, prose("New")])
    await editor.write(saved, [], reason=WHY, stale=True)
    latest = await history.alatest("sequence")
    assert latest.sequence == current["edit"]
    assert (await editor.write(current))["body"] == current["body"]


@pytest.mark.parametrize("cause", ["pending_signature", "reopened"])
async def test_a_signature_or_return_needs_a_reason_at_both_writes(
    world: World, editor: Editor, cause: str
) -> None:
    from test_bundle_entry_history import signed as sign_record
    from test_notebook_entries import checkpoint, save
    from test_signatures import signed

    def prepare() -> Draft:
        api = editor.api
        entry = make(world, title="Readings", protocol_id="SOP-7", protocol_revision="2")
        url = draft_path(entry)
        draft = response(api.get(url + "/draft"))
        saved = response(save(api, url, draft, [prose("Observed reading")]))
        checkpoint(api, url, saved, "submit")
        if cause == "reopened":
            signed(world, "editor", entry["id"], "submitted", field="review")
            signed(world, "admin", entry["id"], "recorded", field="review", reason="Check")
        else:
            sign_record(Entity.objects.get(pk=entry["id"]), world.users["admin"])
        return response(api.get(url + "/draft"))

    draft = await sync_to_async(prepare)()
    block = draft["body"][0]
    body = [{**block, **prose("Corrected reading")}]
    ids = [block["block_id"]]
    await editor.write(draft, body, refused={cause: ids, "recorded_content": ids})
    saved = await editor.write(draft, body, reason=WHY)
    await editor.write(saved, refused={cause: ids})
    assert not (await editor.write(saved, reason=WHY))["pending"]


async def test_value_authorship_and_age_are_independent_within_one_table(
    world: World, editor: Editor, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = await initial(
        world, [{"kind": "table", "table": table(row(None, "A", None, None, None))}]
    )
    other = Editor(await sync_to_async(lambda: Api(world.browser("via_team")))(), None)
    body = deepcopy(draft["body"])
    body[0]["table"]["rows"][0]["cells"][0] = 0
    saved = await other.write(draft, body)
    first = await NotebookEdit.objects.aget(entity_id=draft["id"], sequence=saved["edit"])
    body[0]["table"]["rows"][0]["cells"][3] = 99
    saved = await editor.write(saved, body)
    body[0]["table"]["rows"][0]["cells"][3] = 98
    saved = await editor.write(saved, body)
    monkeypatch.setattr(notebook_corrections, "now", lambda: first.created_at + timedelta(days=1))
    ids = [body[0]["block_id"]]
    body[0]["table"]["rows"][0]["cells"][0] = None
    await editor.write(saved, body, refused={"other_author": ids, "draft_age": ids})
    saved = await editor.write(saved, body, reason=WHY)
    assert not (await editor.write(saved))["pending"]


def test_compact_save_retries_the_same_edit_and_etag(world: World) -> None:
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    api = Api(world.browser("editor"))
    url = draft_path(make(world, title="Readings", body=[prose("First")])) + "/draft"
    original = api.get(url)
    draft = response(original)
    headers = {"If-Match": original.headers["ETag"]}
    payload = {"edit": draft["edit"], "body": []}
    refused = api.put(url + "?changes_only=true", payload, headers=headers)
    assert problem(refused, 422, "notebook_reason_required")["causes"] == [
        {"cause": "recorded_content", "block_ids": [draft["body"][0]["block_id"]]}
    ]
    reread = api.get(url)
    assert reread.headers["ETag"] == original.headers["ETag"] and response(reread) == draft
    retried = api.put(url + "?changes_only=true", {**payload, "reason": WHY}, headers=headers)
    compact = response(retried)
    assert compact["block_count"] == 0 and compact["edit"] == draft["edit"] + 1


async def test_even_a_reason_keeps_submitted_cells_intact(world: World, editor: Editor) -> None:
    from test_notebook_capture import submit

    draft = await initial(world, [section()])
    block = {
        "kind": "table",
        "table": {
            "type": "acme/protein.Sample",
            "columns": [{"field": "label"}, {"field": "concentration", "unit": "ug/mL"}],
            "rows": [row("S-1", 1250)],
        },
    }
    saved = await editor.write(draft, [*draft["body"], block])
    url = draft_path(saved)
    target = f"{url}/result-tables/{saved['body'][1]['block_id']}"
    submitted = await sync_to_async(submit)(editor.api, target, saved, str(uuid4()))
    assert response(submitted)["complete"]
    payload = {"edit": saved["edit"], "body": [saved["body"][0]], "reason": WHY}
    if editor.token:
        result = await tool(
            editor.token,
            "save_notebook_draft",
            ref=saved["id"],
            revision=saved["revision"],
            draft=payload,
        )
        assert "409, refused" in error(result)
    else:
        refused = await sync_to_async(editor.api.put)(
            url + "/draft", payload, headers=seen(saved["revision"])
        )
        problem(refused, 409, "refused")
    assert (await editor.write(saved))["body"] == saved["body"]


@pytest.mark.parametrize("supplied", ["", WHY])
async def test_pending_reason_follows_the_reader_and_ends_at_checkpoint(
    world: World, editor: Editor, supplied: str
) -> None:
    draft = await initial(world, [prose("Recorded text")])
    assert draft["pending_reason"] == "" and "correction_reason_required" not in draft["can"]
    saved = await editor.write(draft, [section()], reason=WHY)
    assert saved["pending_reason"] == WHY
    other = Editor(await sync_to_async(lambda: Api(world.browser("via_team")))(), None)
    path = draft_path(saved) + "/draft"
    assert response(await sync_to_async(other.api.get)(path))["pending_reason"] == ""
    saved = await other.write(saved, [*saved["body"], prose("New note")], reason="Another reason")
    assert saved["pending_reason"] == "Another reason"
    browser = response(await sync_to_async(editor.api.get)(path))
    if editor.token:
        assert browser["pending_reason"] == ""
        reloaded = data(await tool(editor.token, "get_notebook_draft", ref=draft["id"]))
    else:
        reloaded = browser
    assert reloaded["pending_reason"] == WHY
    stored = await editor.write(reloaded, reason=supplied)
    assert stored["pending_reason"] == ""
    assert response(await sync_to_async(other.api.get)(path))["pending_reason"] == ""
    revision = await Revision.objects.aget(entity_id=draft["id"], number=stored["revision"])
    assert revision.reason.splitlines() == [WHY, "Another reason"]
    checkpoint = await NotebookEdit.objects.aget(entity_id=draft["id"], revision=stored["revision"])
    assert checkpoint.supplied_reason == supplied and checkpoint.reason == revision.reason


async def test_mcp_protocol_outcomes_are_recorded_at_once(world: World) -> None:
    from test_notebook_entries import regulated_run
    from test_notebook_protocols import run_url

    entry, _ = await sync_to_async(regulated_run)(world)
    api = await sync_to_async(lambda: Api(world.browser("editor")))()
    run = response(await sync_to_async(api.get)(run_url(entry)))
    first = run["steps"][0]
    token = await token_for(world, scope="read write")
    ref = entry["id"]
    record = "record_notebook_protocol_step"
    arguments = {"ref": ref, "block_id": first["block_id"]}
    saved = data(
        await tool(token, record, **arguments, revision=run["revision"], outcome={"status": "done"})
    )
    finished = data(
        await tool(token, "finish_notebook_protocol_steps", ref=ref, revision=saved["revision"])
    )
    assert [step["status"] for step in finished["steps"]] == ["done", "done"]
    skipped = data(
        await tool(
            token,
            record,
            **arguments,
            revision=finished["revision"],
            outcome={"status": "skipped", "reason": "Probe failed"},
        )
    )
    refused = error(
        await tool(
            token, record, **arguments, revision=skipped["revision"], outcome={"status": "done"}
        )
    )
    assert "422, notebook_reason_required" in refused and "#/reason" in refused
    assert json.loads(refused.split("- causes: ")[1].splitlines()[0]) == [
        {"cause": "recorded_content", "block_ids": [first["entry_block_id"]]}
    ]
    corrected = data(
        await tool(
            token,
            record,
            **arguments,
            revision=skipped["revision"],
            outcome={"status": "done", "reason": WHY},
        )
    )
    assert corrected["steps"][0]["status"] == "done"
    revision = await Revision.objects.aget(entity_id=ref, number=corrected["revision"])
    assert revision.reason == WHY
    event = await AuditEvent.objects.aget(
        action="notebook.protocol_step_recorded", target_id=ref, data__revision=revision.number
    )
    assert "reason" not in event.data
