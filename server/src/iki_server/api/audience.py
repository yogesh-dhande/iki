"""Tell programs which operations and grants apply to them (ADR 0421)."""

from typing import Any

from django.urls import reverse

from iki_server.oauth.scopes import SCOPES
from iki_server.org.permissions import ACTION_SCOPES, Action

# These assemble Iki's web pages. The web client still uses their generated types.
INTERNAL = {
    "entity_overview",
    "entity_page",
    "project_overview",
    "project_page",
    "project_entities",
    "run_page",
}

# A bearer never acts for a person making one of these decisions, even with every scope.
SESSION_ONLY = {
    "approve_runs",
    "decline_runs",
    "approve_workflow_step",
    "decline_workflow_step",
    "enable_trigger",
    "approve_outside_api",
    "review_hold",
    "list_run_preauthorisations",
    "set_run_preauthorisation",
    "revoke_run_preauthorisation",
    "start_signing",
    "withdraw_signature",
    "certify",
    "unlock_signing",
}

# Permissions on a project or team also require seeing it. Group operations by the
# actions they need. Conditions on the object itself still belong to its service.
_READ = Action.PROJECT_READ
_EDIT = Action.PROJECT_EDIT
_GROUPS: dict[tuple[Action, ...], set[str]] = {
    (): {
        "me",
        "get_user",
        "list_types",
        "get_type",
        "list_actions",
        "get_action",
        "list_workflows",
        "get_workflow",
        "time_zones",
        "webhook_events",
        "webhook_payload_versions",
    },
    (_READ,): {
        "search_entities",
        "component_entities",
        "start_entity_export",
        "start_inspection",
        "read_helm",
        "check_app",
        "resolve_storage_scan",
        "prepare_labels",
    },
    (_EDIT,): {
        "mark",
        "change_notification_settings",
        "choose_watch",
        "update_saved_search",
        "delete_saved_search",
    },
    (_READ, _EDIT): {
        "get_notebook_result_columns",
        "get_project_result_columns",
        "preview_notebook_copy",
        "notification_policy",
        "grantable_teams",
        "list_managed_review_assignments",
        "list_collection_rules",
        "list_collection_workers",
        "get_collection_rule",
        "list_collection_rule_versions",
        "list_collected_files",
        "get_file_collection",
        "list_collection_flags",
        "list_collection_preview",
        "list_collection_acquisitions",
    },
    (Action.TEAM_VIEW, Action.PROJECT_CREATE): {"create_project"},
    (_READ, Action.RUN_BACKEND): {
        "launch_run",
        "launch_runs",
        "check_run",
        "cancel_run",
        "cancel_batch",
        "reproduce_run",
        "start_workflow",
        "cancel_workflow_run",
        "rerun_workflow_run",
    },
    (_READ, Action.APP_EDIT): {"put_dashboard", "delete_dashboard", "create_app_draft"},
    (Action.USAGE_READ,): {"usage_page"},
    (Action.ORG_MANAGE,): {
        "create_team",
        "change_deployment_calendar",
        "set_worker_fleet",
        "list_worker_federations",
        "create_worker_federation",
        "revoke_worker_federation",
        "get_org_roles",
        "put_org_roles",
        "end_sessions",
        "patch_user",
        "list_accounts",
        "get_account",
        "create_account",
        "patch_account",
        "start_move",
        "list_moves",
        "get_move",
        "move_manifest",
        "abandon_move",
        "end_move",
        "list_move_imports",
        "get_move_import",
        "move_receipt",
        "abandon_move_import",
        "apply_move_import",
        "retry_move_import",
        "set_move_people_mapping",
        "remove_move_people_mapping",
    },
    (Action.COMPUTE_MANAGE,): {
        "compute_overview",
        "list_image_bindings",
        "worker_fleet",
        "list_workers",
        "list_worker_registrations",
        "get_worker_registration",
        "create_registration",
        "revoke_registration",
        "approve_token_workers",
        "approve_worker",
        "reject_worker",
        "change_worker",
        "revoke_worker",
        "quota_scopes",
        "list_quotas",
        "get_quota",
        "create_quota",
        "update_quota",
        "delete_quota",
        "list_slurm_clusters",
        "list_slurm_accounts",
        "set_slurm_account",
        "clear_slurm_account",
        "list_volumes",
        "list_setups",
        "get_setup",
        "setup_log",
        "create_setup",
        "approve_setup",
        "cancel_setup",
        "retire_setup",
        "list_rules_to_approve",
        "create_budget",
        "delete_budget",
        "update_budget",
    },
    (_EDIT, Action.ORG_MANAGE): {"set_default", "clear_default"},
    (Action.TEAM_VIEW, Action.PROJECT_CREATE, Action.ORG_MANAGE): {"import_move"},
    (Action.LISTS_CURATE,): {
        "add_option",
        "patch_option",
        "archive_option",
        "restore_option",
        "supersede_option",
        "reorder_list",
    },
    (Action.QUARANTINE_MANAGE,): {"list_quarantine", "read_quarantine", "release_quarantine"},
    (Action.OUTSIDE_APIS_MANAGE,): {"list_outside_apis", "revoke_outside_api"},
    (Action.REGISTRIES_MANAGE,): {
        "create_registry",
        "patch_registry",
        "grant_registry_role",
        "remove_registry_role",
    },
    (Action.REGISTRY_CURATE,): {"list_registry_entries", "patch_entry", "supersede_entry"},
    (Action.PROJECT_EXPORT,): {"get_export", "download_export"},
    (Action.PROJECT_IMPORT,): {
        "get_bundle_import",
        "import_entities",
        "import_people",
        "apply_import",
        "complete_import",
        "sign_import_parts",
        "discard_bundle_import",
        "remove_people_mapping",
        "set_people_mapping",
    },
    (_READ, Action.ORG_MANAGE): {
        "preflight",
        "deployment_preflight",
        "backup_health_status",
        "qa_configuration",
    },
    (_READ, Action.TEAM_MANAGE): {
        "patch_team",
        "add_member",
        "remove_team_member",
        "set_member_role",
        "preview_member_change",
    },
    (_READ, Action.PROJECT_EXPORT): {"start_export", "list_exports"},
    (_READ, Action.PROJECT_IMPORT): {
        "start_bundle_import",
        "list_bundle_imports",
        "list_imported_history",
    },
    (Action.ORG_WEBHOOKS_MANAGE,): {
        "org_webhooks",
        "create_org_webhook",
        "change_webhook_policy",
        "inventory",
        "get_webhook",
        "patch_webhook",
        "delete_webhook",
        "rotate_secret",
        "ping",
        "deliveries",
        "get_delivery",
        "redeliver",
    },
    (_READ, Action.PROJECT_WEBHOOKS_MANAGE): {"project_webhooks", "create_project_webhook"},
}
_ACTIONS = {name: actions for actions, names in _GROUPS.items() for name in names}


def _grants(method: str, name: str) -> list[dict[str, list[str]]]:
    """Ordinary reads need read, changes to a readable record also need write."""
    actions = _ACTIONS.get(name, (_READ,) if method == "get" else (_READ, _EDIT))
    grants = [{"OAuth2": [ACTION_SCOPES[action] for action in actions]}]
    if name in {"create_entity", "patch_entity"}:
        # An App or View is authored with the apps scope.
        grants.append({"OAuth2": [ACTION_SCOPES[_READ], ACTION_SCOPES[Action.APP_EDIT]]})
    elif name == "control_collection_rule":
        grants.append({"OAuth2": [ACTION_SCOPES[Action.COMPUTE_MANAGE]]})
    elif name == "qa_configuration":
        grants.append({"OAuth2": [ACTION_SCOPES[Action.AUDIT_READ]]})
    elif name in {"put_choice", "clear_choice", "check_composition", "put_composition"}:
        grants.append({"OAuth2": [ACTION_SCOPES[_EDIT], ACTION_SCOPES[Action.ORG_MANAGE]]})
    return grants


def document(schema: dict[str, Any]) -> None:
    schemes = schema["components"].get("securitySchemes", {})
    if "BearerAuth" not in schemes:
        return
    token = {"tokenUrl": reverse("oauth2_provider:token"), "scopes": SCOPES}
    schemes.pop("BearerAuth")
    schemes["OAuth2"] = {
        "type": "oauth2",
        "description": "Use authorization code with PKCE for people or client credentials "
        "for service accounts. "
        "A token also needs the caller's roles and access to the projects involved. "
        "An empty scope list allows any Iki scope.",
        "flows": {
            "authorizationCode": {
                **token,
                "authorizationUrl": reverse("oauth2_provider:authorize"),
            },
            "clientCredentials": token,
        },
    }
    for operations in schema["paths"].values():
        for method, operation in operations.items():
            name = operation["operationId"]
            if name in INTERNAL:
                operation["x-iki-internal"] = True
            if not any("BearerAuth" in entry for entry in operation.get("security", [])):
                continue
            security = [entry for entry in operation["security"] if "BearerAuth" not in entry]
            if name not in SESSION_ONLY:
                security = [*_grants(method, name), *security]
            operation["security"] = security
