"""Examples of JSON bodies in the published reference, by operation ID (ADR 0429)."""

from typing import Any

_PROJECT = "018fcb15-74a7-7197-b8aa-901c239d3f27"
_PERSON = "018fcb15-75d1-79d0-b2ce-02c639d85d44"
_FILE = "018fcb15-76a3-7507-9a99-c6e2cf3cff80"
_PROTEIN = "018fcb15-7702-74f4-9dbc-68b2b610f875"
_TYPE = "iki/protein.Protein"

REQUESTS: dict[str, dict[str, Any]] = {
    "approve_outside_api": {"project": _PROJECT},
    "adjust": {"amount": {"value": "2.5", "unit": "mL"}, "reason": "Measured after transfer"},
    "check_app": {
        "spec": {
            "version": 1,
            "panels": [
                {"id": "instructions", "component": "iki.text", "props": {"text": "Kinase screen"}}
            ],
        }
    },
    "start_export": {"entities": ["PRT-000012"], "reason": "Archive the assay inputs"},
    "disable_calculation": {"reason": "Recalibrate the reader"},
    "create_collection": {
        "name": "Kinases",
        "project": _PROJECT,
        "keep": "search",
        "search": {"q": "kinase", "type": _TYPE},
    },
    "reply_to_comment_thread": {"body": "Confirmed the concentration in the second run."},
    "component_entities": {"entity": _PROTEIN, "limit": 20},
    "create_quota": {"project": _PROJECT, "max_running": 8},
    "create_budget": {"project": _PROJECT, "amount": "120.00", "warn_at": [80]},
    "deployment_preflight": {
        "candidate_image_digest": "sha256:" + "a" * 64,
        "candidate_plugin_lockfile_sha256": "b" * 64,
        "source": {
            "version": "1.0.0",
            "build_revision": "c" * 40,
            "image_digest": "sha256:" + "d" * 64,
            "plugin_lockfile_sha256": "b" * 64,
        },
    },
    "patch_entity": {"values": {"name": "ABL1 kinase"}, "reason": "Confirm the protein name"},
    "set_draft_discard": {"discarded": True},
    "create_folder": {"name": "Assay controls"},
    "read_helm": {"helm": ["RNA1{[dR](A)[sP].[dR](C)}$$$$V2.0"]},
    "start_inspection": {
        "kind": "pack",
        "entities": [{"entity": "PRT-000012"}],
        "reason": "Verify the assay inputs",
    },
    "link_collected_file": {"entity_id": _PROTEIN, "reason": "Match the plate label"},
    "add_option": {"code": "PBS", "label": "Phosphate-buffered saline"},
    "start_move": {"reason": "Transfer project to the receiving lab"},
    "create_notebook_template": {
        "project": _PROJECT,
        "title": "Activity assay",
        "entry_kind": "experiment",
    },
    "record_notebook_protocol_step": {"status": "done"},
    "start_notebook_from": {
        "project": _PROJECT,
        "section_date": "2026-09-18",
        "title": "Assay repeat",
    },
    "mark": {"read": True},
    "preflight": {
        "apiVersion": "iki/v1",
        "plugin": {"name": "acme/assays", "version": "1.0.0", "iki": ">=0.1,<0.3"},
    },
    "create_project": {"team": "018fcb15-7841-7468-b7e2-ee39e3372a26", "name": "Kinase screen"},
    "patch_entry": {"values": {"name": "ABL1"}, "reason": "Use the approved gene symbol"},
    "submit_request": {"service": _PROJECT},
    "put_review_assignment": {
        "assignee": _PERSON,
        "due_at": "2026-09-25T17:00:00Z",
        "version": None,
    },
    "launch_runs": {
        "project": _PROJECT,
        "each": "protein",
        "entities": ["PRT-000012", "PRT-000013"],
    },
    "create_saved_search": {
        "name": "Kinases",
        "project": _PROJECT,
        "query": {"type": _TYPE, "q": "kinase"},
    },
    "create_account": {"name": "Assay reader"},
    "check_entity_sheet": {
        "type": _TYPE,
        "rows": [{"key": "row1", "entity": "PRT-000012", "revision": 3, "cells": {"name": "ABL1"}}],
    },
    "start_spreadsheet_import": {"file": _FILE, "type": _TYPE},
    "apply_starter": {
        "project": _PROJECT,
        "flow": "research",
        "version": "1",
        "role_assignments": {},
        "plan": "e" * 64,
    },
    "move": {
        "moves": [{"entity": "TUBE-000001", "to": "BOX-000001", "position": "A1"}],
        "reason": "Store",
    },
    "create_team": {"name": "Protein science"},
    "patch_user": {"active": True},
    "create_project_webhook": {"url": "https://lab.example/iki", "events": ["run.ended"]},
    "assign": {"entities": ["PRT-000012"], "person": _PERSON, "field": "reviewer"},
    "start_workflow": {"project": _PROJECT, "inputs": {"protein": "PRT-000012"}},
}

RESPONSES: dict[str, dict[str, Any]] = {
    "list_upstream": {
        "root": {
            "id": _PROTEIN,
            "hrid": "PRT-000012",
            "type": _TYPE,
            "title": "ABL1",
            "archived": False,
            "purged": False,
        },
        "items": [],
        "depth": 1,
        "direction": "upstream",
        "hidden": 0,
        "beyond": False,
        "total": 0,
        "next_cursor": None,
    },
    "me": {
        "active": True,
        "agent": None,
        "delegation": None,
        "email": "lab@example.org",
        "id": _PERSON,
        "imported_from": "",
        "kind": "person",
        "name": "Sam Lee",
        "org_roles": [],
        "can": {
            "create_projects": True,
            "manage_compute": False,
            "manage_org": False,
            "manage_quarantine": False,
            "manage_webhooks": False,
            "read_audit": False,
            "read_costs": False,
        },
    },
    "list_step_work": {"items": [], "next_cursor": None},
    "backup_health_status": {
        "alerts": [],
        "checks": [],
        "expected_recovery_window_days": None,
        "failed_backups": None,
        "file_replication": "unknown",
        "file_replication_lag_seconds": None,
        "installer_backups": None,
        "last_restore_drill_at": None,
        "latest_restorable_at": None,
        "locked_files_lag_seconds": None,
        "observation": "never",
        "observed_at": None,
        "pitr": "unknown",
        "recovery_window_days": None,
        "restore_drill_age_seconds": None,
        "source": "gcp",
        "stale_after_seconds": 3600,
    },
    "search_everything": {
        "q": "ABL1",
        "groups": [],
        "projects_readable": 1,
        "recent": [],
        "searched_entities": True,
    },
    "list_signatures": {"current": None, "signatures": [], "missing": []},
    "project_stock": {"items": [], "next_cursor": None},
    "list_triggers": {"items": [], "next_cursor": None},
    "usage_page": {
        "schema": "iki.usage/v1",
        "deployment_id": "lab",
        "cursor": "1",
        "next_cursor": "2",
        "records": [],
    },
}
