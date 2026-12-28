"""The identity returned by each create or launch and how its caller reads it.

Use the ordinary GET wherever there is one. For results made up of several
resources, check each of them with today's permissions before presenting it.
"""

from typing import Any

from iki_server.amounts.models import Movement
from iki_server.api import (
    amounts,
    apps,
    bundles,
    comments,
    compute,
    costs,
    entities,
    files,
    inspection,
    instrument_collection,
    lists,
    moves,
    notebook_templates,
    notebooks,
    outside_apis,
    projects,
    protocols,
    record_exports,
    registries,
    runs,
    searches,
    service_accounts,
    setups,
    sheets,
    signatures,
    spreadsheets,
    storage,
    teams,
    webhooks,
    workflows,
)
from iki_server.api.common import caller, project, require
from iki_server.api.idempotency import Creation, Replay
from iki_server.api.problems import Problem
from iki_server.bundles import moves as move_services
from iki_server.bundles.models import BundleImport, ImportState, Move
from iki_server.entities import access, folders, resolve, services
from iki_server.files import services as file_services
from iki_server.files.collection_models import CollectionLink
from iki_server.files.models import UploadState
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_server.runs import services as run_services
from iki_server.runs.models import WorkerFederation
from iki_server.signatures.models import Certification
from iki_server.spreadsheets.models import SavedMapping
from iki_server.spreadsheets.sheets import Outcome
from iki_server.storage.models import Event


def _entity(r: Replay) -> dict[str, Any]:
    user = caller(r.request)
    entity = resolve.find(user, str(r.id))
    saved = services.Saved(
        entity, reused=r.status == 200, registered=r.resources[0][0] == "registration"
    )
    result: dict[str, Any] = entities._created(user, saved, r.response).value
    return result


def _notebook(r: Replay) -> dict[str, Any]:
    user = caller(r.request)
    saved = services.Saved(services.specific(resolve.find(user, str(r.id))))
    result: dict[str, Any] = notebooks._started(user, saved, r.response).value
    return result


def _batch(r: Replay) -> dict[str, Any]:
    user = caller(r.request)
    batch = runs.get_batch(r.request, str(r.id))
    found = list(
        run_services.visible_runs(user)
        .filter(batch_id=r.id)
        .select_related("project__team", "requested_by", "agent")
        .order_by("created_at", "pk")
    )
    return {"batch": batch, "runs": runs._runs_out(user, found)}


def _movement(r: Replay) -> dict[str, Any]:
    user = caller(r.request)
    entity = amounts._record(user, r.arguments["ref"], edit=False)
    movement = Movement.objects.select_related("user", "agent").get(entity=entity, pk=r.id)
    result = amounts._moved(user, entity, movement)
    if len(r.resources) > 1:
        ids = [pk for _, pk in r.resources[1:]]
        refs = amounts._refs_out(user, set(ids))
        if any(str(pk) not in refs for pk in ids):
            raise Problem(404)
        result.update(ids=ids, aliquots=[refs[str(pk)] for pk in ids])
    return result


def _sheet(r: Replay) -> dict[str, Any]:
    user = caller(r.request)
    payload = r.arguments["payload"]
    project(user, r.arguments["project_id"], Action.PROJECT_READ)
    visible = {e.pk: e for e in access.visible(user).filter(pk__in=[pk for _, pk in r.resources])}
    resources = iter(r.resources)
    outcomes = []
    for row in sheets._submitted_rows(user, r.arguments["project_id"], payload):
        if row.blank:
            outcomes.append(Outcome(row.key, "blank"))
        else:
            kind, pk = next(resources)
            if pk not in visible:
                raise Problem(404)
            outcomes.append(Outcome(row.key, kind, visible[pk]))
    return sheets._saved(outcomes)


def _message(r: Replay) -> dict[str, Any]:
    thread = comments._thread(caller(r.request), r.resources[1][1])
    message = comments._with_mentions(comments._messages(thread)).get(pk=r.id)
    return comments._message_out(message)


def _worker_token(r: Replay) -> dict[str, Any]:
    require(caller(r.request), Action.COMPUTE_MANAGE)
    return {**compute._registration_out(compute._registration(r.id)), "token": None}


def _federation(r: Replay) -> WorkerFederation:
    user = caller(r.request)
    if not permissions.can(user, Action.ORG_MANAGE):
        require(user, Action.COMPUTE_MANAGE)
    return WorkerFederation.objects.get(pk=r.id)


def _quota(r: Replay) -> dict[str, Any]:
    require(caller(r.request), Action.COMPUTE_MANAGE)
    return compute._quota_out(compute._quota(r.id))


def _budget(r: Replay) -> dict[str, Any]:
    require(caller(r.request), Action.COSTS_READ)
    return costs._budget_out(costs._budget(r.id))


def _approval(r: Replay) -> dict[str, Any]:
    user = caller(r.request)
    target = project(user, r.arguments["payload"].project)
    outside_apis._manage(user, target, web=True)
    api = outside_apis._api(r.arguments["name"])
    found = [a for a in outside_apis._approvals([api]) if a.pk == r.id]
    if not found:
        raise Problem(404)
    result: dict[str, Any] = outside_apis._out(api, found)["approvals"][0]
    return result


def _upload(r: Replay) -> dict[str, Any]:
    user = caller(r.request)
    upload = files._upload(user, r.id)
    project(user, upload.project_id, Action.PROJECT_READ)
    status = files._job_statuses(user, [upload])[0]
    parts = file_services.parts(upload) if upload.state == UploadState.PENDING else []
    return {**status, "parts": parts}


def _move(r: Replay) -> Move:
    move = moves.get_move_import(r.request, r.id)
    uploading = list(
        BundleImport.objects.filter(move_project__move=move, state=ImportState.UPLOADING)
    )
    result: Move = moves._started(r.request, move_services.Received(move, uploading))
    return result


def _mapping(r: Replay) -> SavedMapping:
    found = SavedMapping.objects.select_related("created_by", "updated_by").get(pk=r.id)
    project(caller(r.request), found.project_id, Action.PROJECT_READ)
    return found


def _option(r: Replay) -> dict[str, Any]:
    args = r.arguments
    option = lists.get_option(
        r.request, args["name"], args["payload"].code.strip(), args["scope"], r.response
    )
    if option["id"] != r.id:
        raise Problem(404)
    result: dict[str, Any] = option
    return result


def _link(r: Replay) -> CollectionLink:
    target = project(caller(r.request), r.arguments["project_id"], instrument_collection.MANAGE)
    return CollectionLink.objects.get(pk=r.id, collection__source__rule__project=target)


def _capture(r: Replay) -> dict[str, Any]:
    result = notebooks.get_notebook_result_table(
        r.request, r.arguments["ref"], r.arguments["block_id"]
    )
    if result["submission_id"] != r.id:
        raise Problem(404)
    return result


def _certification(r: Replay) -> dict[str, Any]:
    require(caller(r.request), Action.ORG_MANAGE)
    return signatures._certification(
        Certification.objects.select_related("recorded_by").get(pk=r.id)
    )


def _storage(r: Replay) -> dict[str, Any]:
    user = caller(r.request)
    events = list(Event.objects.filter(operation=r.id).order_by("pk"))
    if not events:
        raise Problem(404)
    if r.resources[0][0] == "move":
        return storage._moved(user, events)
    records = storage._records(user, [str(event.entity_id) for event in events])
    return storage._custody_out(user, records, events)


def _scan(r: Replay) -> dict[str, Any]:
    receipt = storage.get_receipt(r.request, r.arguments["receipt_id"], r.response)
    for line in receipt["lines"]:
        if line["id"] == r.id:
            found = (
                "again" if line["expected"] else "extra" if line["entity"] else "ambiguous_extra"
            )
            return {"receipt": receipt, "line": r.id, "found": found}
    if any(line["id"] == r.id for line in receipt["removed_lines"]):
        return {"receipt": receipt, "line": r.id, "found": "removed"}
    raise Problem(404)


ENTITY = Creation(
    "entity", _entity, lambda out: [("registration" if out["registered"] else "entity", out["id"])]
)
NOTEBOOK = Creation("entity", _notebook)
DRAFT = Creation("entity", lambda r: notebooks.get_notebook_draft(r.request, str(r.id), r.response))
TEMPLATE = Creation(
    "template", lambda r: notebook_templates.get_notebook_template(r.request, str(r.id), r.response)
)
RUN = Creation("run", lambda r: runs.get_run(r.request, str(r.id)))
WORKFLOW = Creation("workflow_run", lambda r: workflows.get_workflow_run(r.request, str(r.id)))
MOVEMENT = Creation(
    "movement",
    _movement,
    lambda out: [
        ("movement", out["movement"]["id"]),
        *(("entity", pk) for pk in out.get("ids", [])),
    ],
)
MESSAGE = Creation(
    "message", _message, lambda out: [("message", out["id"]), ("thread", out["thread"])]
)
IMPORT = Creation("bundle_import", lambda r: bundles.get_bundle_import(r.request, r.id))
MOVE = Creation("move_import", _move)
SPREADSHEET = Creation(
    "spreadsheet_import", lambda r: spreadsheets.get_spreadsheet_import(r.request, r.id, r.response)
)
WEBHOOK = Creation("webhook", lambda r: webhooks.get_webhook(r.request, r.id))
DELIVERY = Creation(
    "delivery", lambda r: webhooks.get_delivery(r.request, r.arguments["webhook_id"], r.id)
)

CUSTODY = Creation("custody", _storage, lambda out: [("custody", out["operation"])])
RECEIPT = Creation("receipt", lambda r: storage.get_receipt(r.request, r.id, r.response))
RECONCILIATION = Creation(
    "reconciliation", lambda r: storage.get_reconciliation(r.request, r.id, r.response)
)
RECORD = Creation("entity", lambda r: entities.get_entity(r.request, str(r.id), r.response))

CREATIONS = {
    "create_entity": ENTITY,
    "hold_entity": RECORD,
    "submit_request": RECORD,
    "supersede_entry": Creation(
        "entry", lambda r: registries.get_entry(r.request, str(r.id), r.response)
    ),
    "certify": Creation("certification", _certification),
    "approve_runs": Creation("run_approval", lambda r: runs.get_run_approval(r.request, r.id)),
    "approve_workflow_step": WORKFLOW,
    "approve_setup": Creation("setup", lambda r: setups.get_setup(r.request, str(r.id))),
    "create_collection": ENTITY,
    "add_entry_entity": ENTITY,
    "start_notebook_amendment": ENTITY,
    "create_notebook_protocol_version": ENTITY,
    "create_notebook_protocol": Creation(
        "protocol",
        lambda r: {
            "protocol": protocols.get_notebook_protocol(r.request, str(r.id), r.response),
            "first_version": protocols.get_notebook_protocol_version(
                r.request, str(r.resources[1][1]), r.response
            ),
        },
        lambda out: [("protocol", out["protocol"]["id"]), ("version", out["first_version"]["id"])],
    ),
    "create_notebook_template": TEMPLATE,
    "create_notebook_template_edition": TEMPLATE,
    "start_notebook_from": NOTEBOOK,
    "start_notebook_from_template": NOTEBOOK,
    "start_notebook_from_protocol": NOTEBOOK,
    "checkpoint_notebook": DRAFT,
    "attach_notebook_file": DRAFT,
    "submit_notebook_result_table": Creation(
        "capture", _capture, lambda out: [("capture", out["submission_id"])]
    ),
    "launch_run": RUN,
    "reproduce_run": RUN,
    "launch_runs": Creation("batch", _batch, lambda out: [("batch", out["batch"]["id"])]),
    "start_workflow": WORKFLOW,
    "rerun_workflow_run": WORKFLOW,
    "start_export": Creation("bundle_export", lambda r: bundles.get_export(r.request, r.id)),
    "start_entity_export": Creation(
        "entity_export", lambda r: record_exports.get_entity_export(r.request, r.id)
    ),
    "start_inspection": Creation(
        "inspection", lambda r: inspection.get_inspection(r.request, r.id)
    ),
    "start_bundle_import": IMPORT,
    "complete_import": IMPORT,
    "apply_import": IMPORT,
    "start_move": Creation("outgoing_move", lambda r: moves.get_move(r.request, r.id)),
    "import_move": MOVE,
    "retry_move_import": MOVE,
    "apply_move_import": Creation("move_import", lambda r: moves.get_move_import(r.request, r.id)),
    "start_spreadsheet_import": SPREADSHEET,
    "preview_import": SPREADSHEET,
    "commit_import": SPREADSHEET,
    "save_mapping": Creation("mapping", _mapping),
    "save_entity_sheet": Creation(
        "entity",
        _sheet,
        lambda out: [
            (row["kind"], row["entity"]) for row in out["rows"] if row["entity"] is not None
        ],
    ),
    "draw": MOVEMENT,
    "transfer": MOVEMENT,
    "adjust": MOVEMENT,
    "create_aliquots": MOVEMENT,
    "open_comment_thread": Creation(
        "thread", lambda r: comments.get_comment_thread(r.request, r.id, r.response)
    ),
    "reply_to_comment_thread": MESSAGE,
    "reply_from_comment_notification": MESSAGE,
    "create_app_draft": Creation("app_draft", lambda r: apps.get_app_draft(r.request, r.id)),
    "create_budget": Creation("budget", _budget),
    "create_quota": Creation("quota", _quota),
    "create_registration": Creation("registration_token", _worker_token),
    "create_setup": Creation(
        "setup",
        lambda r: [setups.get_setup(r.request, str(pk)) for _, pk in r.resources],
        lambda out: [("setup", row["id"]) for row in out],
    ),
    "create_worker_federation": Creation("federation", _federation),
    "approve_outside_api": Creation("api_approval", _approval),
    "create_collection_rule": Creation(
        "collection_rule",
        lambda r: instrument_collection.get_collection_rule(
            r.request, r.arguments["project_id"], r.id
        ),
    ),
    "link_collected_file": Creation("collection_link", _link),
    "create_folder": Creation(
        "folder",
        lambda r: folders.get(
            project(caller(r.request), r.arguments["project_id"], Action.PROJECT_READ), r.id
        ),
    ),
    "start_upload": Creation("upload", _upload),
    "complete_upload": Creation("upload", lambda r: files.get_upload(r.request, r.id)),
    "register_file": Creation(
        "file_registration", lambda r: files.get_registration(r.request, r.id)
    ),
    "add_option": Creation("option", _option),
    "create_project": Creation("project", lambda r: projects.get_project(r.request, r.id)),
    "create_team": Creation("team", lambda r: teams.get_team(r.request, r.id)),
    "create_account": Creation(
        "service_account", lambda r: service_accounts.get_account(r.request, r.id)
    ),
    "create_registry": Creation("registry", lambda r: registries.get_registry(r.request, r.id)),
    "grant_registry_role": Creation(
        "registry_role",
        lambda r: registries.get_registry_role(r.request, r.arguments["registry_id"], r.id),
    ),
    "create_saved_search": Creation(
        "saved_search", lambda r: searches.get_saved_search(r.request, r.id)
    ),
    "start_signing": Creation("signing", lambda r: signatures.get_signing(r.request, r.id)),
    "move": Creation(
        "move", _storage, lambda out: [("move", out["operation"])] if out["done"] else []
    ),
    "check_in": CUSTODY,
    "check_out": CUSTODY,
    "hand_over": CUSTODY,
    "start_receipt": RECEIPT,
    "scan_receipt": Creation("receipt_line", _scan, lambda out: [("receipt_line", out["line"])]),
    "complete_receipt": RECEIPT,
    "start_reconciliation": RECONCILIATION,
    "scan_positions": RECONCILIATION,
    "complete_reconciliation": RECONCILIATION,
    "create_project_webhook": WEBHOOK,
    "create_org_webhook": WEBHOOK,
    "redeliver": DELIVERY,
    "ping": DELIVERY,
}
