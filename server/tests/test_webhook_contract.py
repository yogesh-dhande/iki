"""Every registered event has an executable contract, including the test message."""

import json
from typing import Any

from jsonschema import Draft202012Validator

from iki_server.api.v1 import api
from iki_server.webhooks import events, services
from iki_server.webhooks.models import Delivery

PRIVATE = "private text of the reason or description"
ADDRESS = "private@example.com"


def examples() -> dict[str, dict[str, Any]]:
    """Independent inputs for every typed builder, including realistic private fields."""
    ref = {"id": "01900000-0000-7000-8000-000000000001"}
    actor = {**ref, "name": "Lin", "email": ADDRESS}
    user = {**actor, "kind": "person", "active": True}
    team = {**ref, "name": "Core", "slug": "core", "description": PRIVATE, "archived": False}
    project = {**team, "team": team, "allow_sharing": False, "created_at": None}
    p = {"project": project}
    t = {"team": team}
    u = {"user": user}
    rec = {**ref, "hrid": "T-1"}
    entity = {
        **rec,
        "type": "sample.Tube",
        "revision": 2,
        "entry": ref,
        "owner_project": ref,
        "archived": False,
    }
    e = {"entity": entity}
    r = {"kind": "edited", "number": 2, "changed_fields": ["label"], "reason": PRIVATE}
    revision = {**e, "revision": {**r, "via": "api"}}
    entry = {"entry": {**entity, "registry": ref, "superseded": False}, "revision": r}
    member = {**p, "member": {"type": "user", **u}}
    added = {**member, "role": "editor"}
    label = {"name": "qa", "label": "QA"}
    alert = {"code": "overdue", "severity": "warning", "message": "The check is overdue."}
    hold = {
        **e,
        "hold": {
            **ref,
            "rule": "qc",
            "label": "QC",
            "reviewed_by": ["qa"],
            "revision": 2,
            "held_at": None,
            "reviewed_at": None,
            "review_reason": PRIVATE,
        },
    }
    request = {**e, **p, "service": project}
    changed = {
        "changed_fields": ["description"],
        "changes": {"description": {"from": PRIVATE, "to": PRIVATE}},
    }
    cases: dict[str, dict[str, Any]] = {}

    def add(keys: str, data: dict[str, Any]) -> None:
        for key in keys.split():
            cases[key] = {
                **data,
                "actor": actor,
                "agent": None,
                "reason": PRIVATE,
                "description": PRIVATE,
                "email": ADDRESS,
            }

    add("ping", {"webhook": {**ref, "events": ["project.updated"]}, **p})
    add(
        "project.created project.archived project.restored "
        "project.sharing_allowed project.sharing_restricted",
        p,
    )
    end = {**p, "status": "failed", "error_code": "failed", "error": {"message": PRIVATE}}
    add("run.ended", {**end, "run": {**rec, "action": "summarize", "params": PRIVATE}})
    add("workflow.ended", {**end, "workflow_run": {**rec, "workflow": "weigh_and_align"}})
    add("project.updated project.intake_changed", {**p, **changed})
    add("project.member_added", added)
    add("project.member_role_changed", {**added, "previous_role": "viewer"})
    add("project.member_removed", {**added, "lab_roles": ["qa"]})
    add("project.lab_role_granted project.lab_role_revoked", {**member, "lab_role": label})
    add(
        "entity.created entity.updated entity.archived entity.restored "
        "entity.put_on_hold entity.hold_lifted",
        revision,
    )
    add("entity.state_changed", {**revision, "state": {"field": label, "from": None, "to": label}})
    add("entry.updated", entry)
    add("entry.superseded", {**entry, "replacement": rec})
    add("entity.linked entity.unlinked", {**e, **p})
    add("entity.held", {**hold, "occurrence": {**ref, "revision": 2, "entry_revision": 1}})
    add("entity.hold_reviewed", hold)
    add(
        "entity.assigned",
        {
            **e,
            **p,
            "field": "reviewer",
            "label": "Reviewer",
            "added": [user],
            "removed": [],
            "group": None,
            "revision": 2,
        },
    )
    add(
        "entity.amount_moved",
        {**e, "kind": "drawn", "purpose": "routine", "given": {"value": "1", "unit": "mL"}},
    )
    add(
        "storage.moved",
        {**e, "kind": "moved", "from": None, "to": None, "location_event": ref["id"]},
    )
    add(
        "storage.reconciled",
        {
            **e,
            "reconciliation": ref["id"],
            "findings": {"missing": 1},
            "moved": 0,
            "operation": ref["id"],
        },
    )
    add("request.submitted request.received", {**request, "asking_project": project, "sent": [ref]})
    add("request.result_released", {**request, "request": rec})
    add("request.receipt_completed", {**request, "receipt": ref, "outcomes": {"matched": 1}})
    add("team.created team.archived team.restored", t)
    add("team.updated", {**t, **changed})
    add("team.member_added team.member_removed", {**t, **u})
    add("user.created user.deactivated user.activated", u)
    add("org_role.granted org_role.revoked", {**u, "role": "auditor"})
    add(
        "entity.imported",
        {
            **p,
            "run": {**rec, "action": "summarize"},
            "created": 1,
            "updated": 0,
            "reused": 0,
            "registered": 0,
        },
    )
    add(
        "bundle.imported",
        {
            **p,
            "import": ref["id"],
            "bundle": ref["id"],
            "sha256": "d" * 64,
            "source_deployment": "production",
            "members": {},
            "waiting": {},
            **dict.fromkeys(
                [
                    "created",
                    "registered",
                    "updated",
                    "revisions",
                    "entry_revisions",
                    "files",
                    "placeholders",
                    "runs",
                    "apps_renamed",
                    "signatures",
                    "breaking",
                    "held",
                ],
                0,
            ),
        },
    )
    add(
        "budget.threshold_reached",
        {
            "budget": {**ref, "scope": {"kind": "project", **p}},
            "threshold": 80,
            "month": "2026-12-01",
            "spent": "80",
            "amount": "100",
            "currency": "USD",
            "enforce": True,
        },
    )
    add("backup_health.alerted backup_health.cleared", {"conditions": [alert], "active": []})
    return cases


def test_all_builders_match_their_published_contract_and_keep_free_text_in_iki() -> None:
    document = api.get_openapi_schema()
    cases = examples()
    assert cases.keys() == events.EVENTS.keys() == document["webhooks"].keys()
    for key, kind in events.EVENTS.items():
        webhook = document["webhooks"][key]["post"]
        body = webhook["requestBody"]["content"]["application/json"]["schema"]
        assert body["properties"]["data"] == {"$ref": kind.schema_ref}
        schema = {**body, "components": document["components"]}
        message = services._message(key, services._payload(key, cases[key]), 1)
        data = message["data"]
        encoded = json.dumps(message)
        assert PRIVATE not in encoded and ADDRESS not in encoded, key
        delivery = Delivery(event=key, payload=message)
        assert json.loads(services.body(delivery)) == message
        Draft202012Validator(schema).validate(message)
        assert data["actor"] == {"id": cases[key]["actor"]["id"], "name": "Lin"}


def test_every_text_field_in_the_webhook_schemas_has_a_defined_purpose() -> None:
    """Require a decision about new text, including nested objects and list elements."""
    schemas = api.get_openapi_schema()["components"]["schemas"]
    identifiers = {
        "id",
        "hrid",
        "slug",
        "type",
        "action",
        "workflow",
        "error_code",
        "status",
        "bundle",
        "import",
        "sha256",
        "source_deployment",
        "events",
        "client_id",
        "grant",
        "mcp_session",
        "container",
        "counterpart",
        "custodian",
        "location_event",
        "operation",
        "reconciliation",
        "group",
    }
    labels = {
        "name",
        "label",
        "role",
        "previous_role",
        "lab_roles",
        "rule",
        "reviewed_by",
        "field",
        "changed_fields",
        "kind",
        "via",
        "model",
        "software",
        "purpose",
    }
    measures = {
        "balance",
        "change",
        "unit",
        "amount",
        "currency",
        "spent",
        "month",
        "position",
        "held_at",
        "reviewed_at",
        "created_at",
    }
    allowed = identifiers | labels | measures
    seen: set[str] = set()

    def check(node: dict[str, Any], owner: str, field: str) -> None:
        if "$ref" in node:
            name = node["$ref"].split("/")[-1]
            if name not in seen:
                seen.add(name)
                check(schemas[name], name, "")
        elif "properties" in node:
            for key, value in node["properties"].items():
                check(value, owner, key)
        elif "anyOf" in node:
            for variant in node["anyOf"]:
                check(variant, owner, field)
        elif "items" in node:
            check(node["items"], owner, field)
        elif "additionalProperties" in node:
            # Per-member counts have dynamic keys and only integer leaves.
            check(node["additionalProperties"], owner, "")
        elif node.get("type") == "string":
            if owner == "HookAlert":
                assert field in {"code", "severity", "message"}
            elif owner == "HookQuantity":
                assert field in {"unit", "value"}
            else:
                assert field in allowed, (owner, field)
        else:
            assert node.get("type") in {"null", "integer", "boolean"}, (owner, field)

    for event in events.EVENTS.values():
        check({"$ref": event.schema_ref}, event.key, "")
