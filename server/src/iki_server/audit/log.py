"""Recording audit events.

Call :func:`record` in the same transaction as the change it describes, so
the event exists exactly when the change does. Once the transaction
commits, the event is also written to the ``iki.audit`` log stream for a
SIEM.

Where a change came from (web, command line, ...), the client address and
the request ID are taken from the current context, which
:class:`AuditContextMiddleware` sets for web requests and :func:`cli` for
management commands.
"""

import contextlib
import dataclasses
import hashlib
import json
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import structlog
from asgiref.sync import iscoroutinefunction, markcoroutinefunction
from django.db import models, transaction
from django.http import HttpRequest, HttpResponseBase

from iki_server.audit.models import Agent, AuditEvent, Via
from iki_server.org.models import Project, Team
from iki_spec.bundles import reconcile

logger = structlog.get_logger("iki.audit")

#: Every action Iki records, with how the audit page describes it.
ACTIONS: dict[str, str] = {
    "deployment.read_only_enabled": "Turned on read-only mode",
    "deployment.read_only_disabled": "Turned off read-only mode",
    "deployment.database_cutover_sealed": "Sealed the database for cutover",
    "deployment.recovery_mode_enabled": "Turned on recovery mode",
    "deployment.recovery_mode_disabled": "Turned off recovery mode",
    "deployment.recovery_evidence_checked": "Checked outside evidence for recovery",
    "deployment.recovery_item_settled": "Settled work during recovery",
    "deployment.recovery_replay_held": "Held work from replay after recovery",
    "setup.link_created": "Created a setup link",
    "setup.bootstrap_invited": "Invited the first administrator through operator bootstrap",
    "setup.completed": "Finished setup",
    "setup.sso_switch_invited": "Invited the owner to switch sign-in to SSO",
    "setup.sso_switched": "Switched from personal passkey sign-in to SSO",
    "setup.owner_reset_invited": "Invited the owner to replace their passkey",
    "setup.owner_passkey_replaced": "Replaced the owner’s passkey",
    "deployment.privileges_granted": "Granted the application database privileges",
    "deployment.plugins_synced": "Synchronized plugin guards and views",
    "identity_provider.changed": "Saved identity provider settings",
    "identity_provider.enabled": "Turned on an identity provider",
    "identity_provider.signing_assurance_changed": "Changed signing assurance",
    "user.signed_in": "Signed in",
    "user.signed_out": "Signed out",
    "user.sign_in_refused": "Sign-in refused",
    "user.created": "Account created on first sign-in",
    "user.provisioned": "Provisioned a person",
    "user.placeholder_claimed": "Signed in as the person a bundle’s records named",
    "user.placeholder_claimable": "Named who takes over a placeholder, as an import’s mapping said",
    "user.updated": "Changed a person’s profile",
    "user.deprovisioned": "Deprovisioned a person",
    "user.identity_linked": "Linked a first sign-in to a provisioned account",
    "user.identity_added": "Added a sign-in identity to an account outside sign-in",
    "user.provisioning_refused": "Refused to provision a person over an existing account",
    "user.deactivated": "Deactivated a person",
    "user.activated": "Reactivated a person",
    "user.sessions_revoked": "Ended someone’s sessions",
    "service_account.created": "Created a service account",
    "service_account.updated": "Changed a service account",
    "samples.started": "Started loading sample data into a project of its own",
    "samples.loaded": "Loaded sample data",
    "org_role.granted": "Granted an org role",
    "org_role.revoked": "Revoked an org role",
    "team.created": "Created a team",
    "team.updated": "Changed a team",
    "team.archived": "Archived a team",
    "team.restored": "Restored a team",
    "team.member_added": "Added a team member",
    "team.member_removed": "Removed a team member",
    "team.admin_granted": "Appointed a Team Admin",
    "team.admin_revoked": "Removed a Team Admin",
    "deployment.time_zone_changed": "Changed the deployment time zone",
    "project.regulated_changed": "Changed the project’s correction rules",
    "project.time_zone_changed": "Changed the project time zone",
    "project.notification_policy_changed": "Turned a plugin’s notification on or off in a project",
    "run.import_stopped": "Stopped importing records after three attempts without progress",
    "run.import_date_rules_checked": "Checked date rules on imported records",
    "entity.date_rules_checked": "Checked date rules on a saved record",
    "project.created": "Created a project",
    "project.updated": "Changed a project",
    "project.archived": "Archived a project",
    "project.restored": "Restored a project",
    "legal_hold.placed": "Put a project on legal hold",
    "legal_hold.released": "Released a legal hold",
    "project.dashboard_set": "Chose a project’s dashboard",
    "project.dashboard_cleared": "Removed a project’s dashboard",
    "project.sharing_allowed": "Allowed sharing a project’s entities",
    "project.sharing_restricted": "Restricted sharing a project’s entities",
    "project.role_granted": "Granted a project role",
    "project.member_removed": "Removed a project member",
    "project.lab_role_granted": "Gave someone a lab role",
    "project.lab_role_revoked": "Took away someone’s lab role",
    "project.intake_changed": "Changed what a project takes as a service",
    "starter.applied": "Applied a project starter",
    "review.assigned": "Named a reviewer",
    "review.assignment_changed": "Changed a review assignment",
    "review.assignment_ready": "Opened an assigned review",
    "review.assignment_invalidated": "Flagged a reviewer for substitution",
    "review.assignment_returned": "Returned an assigned review for correction",
    "review.assignment_completed": "Completed an assigned review",
    "review.procedure_chosen": "Chose a type’s review procedure for a project",
    "review.choice_cleared": "Cleared a project’s review procedure for a type",
    "review.default_set": "Set the deployment’s review procedure for a type",
    "review.default_cleared": "Cleared the deployment’s review procedure for a type",
    "review.procedure_composed": "Composed a new version of a type’s review stages",
    "recovery.point_prepared": "Prepared a marker for a deployment recovery point",
    "recovery.drill_passed": "Verified a deployment restore drill",
    "recovery.drill_failed": "Recorded a failed restore test",
    "backup.configured": "Changed where and how often the installer backs Iki up",
    "backup_health.alerted": "Told Org Admins of backup health conditions that lasted",
    "backup_health.cleared": "Told Org Admins that backup health conditions ended",
    "deployment.migration_started": "Began deployment migrations from a verified recovery point",
    "deployment.recovery_overridden": "Overrode the recovery point requirement for a deployment",
    "deployment.schema_migrated": "Migrated the database schema without a deployment image",
    "deployment.migration_finished": "Finished deployment migrations",
    "deployment.unchanged": "Redeployed the deployed build, with nothing to migrate or recover",
    "deployment.rollback_verified": "Verified a database restored to an upgrade’s recovery point",
    "recovery.file_versions_restored": "Made earlier file versions current for a rollback",
    "deployment.upgraded": "Upgraded Iki on its machine from a verified recovery point",
    "deployment.upgrade_rolled_back": "Rolled a failed upgrade back to its verified recovery point",
    "deployment.upgrade_stopped": "Stopped an upgrade before it changed Iki",
    "deployment.settings_changed": "Changed how Iki reaches its external services",
    "deployment.settings_change_rolled_back": "Put Iki's earlier external service settings back",
    "plugin.installed": "Installed a plugin",
    "plugin.updated": "Updated a plugin",
    "plugin.preflight": "Checked a proposed plugin against existing records",
    "plugin.rules_checked": "Checked records against a plugin’s changed rules",
    "plugin.computed_worked_out": "Worked out records’ computed values by changed expressions",
    "plugin.detached": "Detached a plugin",
    "plugin.reattached": "Reattached a plugin",
    "plugin.purge_requested": "Asked for a plugin’s data to be purged",
    "plugin.purge_cancelled": "Cancelled a plugin’s purge",
    "plugin.purge_tombstoned": "Purged a plugin’s entities, leaving tombstones",
    "plugin.purged": "Dropped a purged plugin’s tables",
    "registry.identities_recomputed": "Recomputed a type’s registry entries’ identities",
    "inspection.export_requested": "Asked for inspection evidence",
    "inspection.exported": "Wrote inspection evidence",
    "inspection.downloaded": "Downloaded inspection evidence",
    "bundle.export_requested": "Asked for a bundle of entities for another deployment",
    "bundle.exported": "Exported a bundle of entities for another deployment",
    "bundle.downloaded": "Downloaded a bundle of entities",
    "bundle.key_rotated": "Signed with a new bundle signing key, retiring the one before",
    "bundle.import_planned": "Checked a bundle from another deployment, and planned importing it",
    "bundle.import_refused": "Refused a bundle from another deployment",
    "bundle.import_people_mapped": "Said who a bundle’s people are here, in an email mapping",
    "bundle.import_discarded": "Discarded a bundle from another deployment, unimported",
    "bundle.import_confirmed": "Confirmed a bundle import",
    "bundle.imported": "Imported a bundle’s entities, with their history, from another deployment",
    "import.statistics": "Checked database statistics after an import",
    "bundle.import_failed": "Tried to import a bundle from another deployment, and nothing changed",
    "bundle.signing_key_trusted": "Trusted another deployment’s signing key that a bundle brought",
    "move.retried": "Retried importing a move",
    "move.started": "Started moving this deployment’s work to another, read-only until it ends",
    "move.ready": "Wrote every bundle of a move and signed its manifest",
    "move.failed": "Couldn’t write a bundle of a move",
    "move.ended": "Ended a move once the other deployment had it all",
    "move.abandoned": "Abandoned a move, keeping the work here",
    "move.import_started": "Started importing another deployment’s work",
    "move.people_mapped": "Said who a move’s people are here, in one email mapping",
    "move.project_applied": "Applied a project of a move from another deployment",
    "move.project_failed": "Tried to apply a project of a move, and nothing of it changed",
    "move.confirmed": "Confirmed a move",
    "move.completed": "Applied every project of a move from another deployment",
    "move.import_abandoned": "Stopped importing a move, discarding what wasn’t applied",
    "collection.rule_configured": "Configured an instrument collection rule",
    "collection.rule_approve": "Approved an instrument collection rule",
    "collection.rule_preview": "Requested an instrument collection dry run",
    "collection.rule_start": "Started an instrument collection rule",
    "collection.rule_stop": "Stopped an instrument collection rule",
    "collection.source_flagged": "Flagged a changed or missing instrument file",
    "collection.collected": "Collected an instrument file",
    "collection.linked": "Linked a collected instrument file",
    "file.added": "Added a file",
    "file.download_link_issued": "Issued a file download link",
    "file.quarantined": "Quarantined content after a malware finding",
    "file.not_scanned": "Recorded an incomplete malware inspection and its policy decision",
    "file.scan_rechecked": "Recorded a clean scan after rechecking a file’s size decision",
    "file.quarantine_released": "Released a quarantined malware finding",
    "spreadsheet.confirmed": "Confirmed a spreadsheet import",
    "spreadsheet.imported": "Imported a spreadsheet’s rows as records",
    "entities.sheet_saved": "Changed and added records in a sheet, all at once, with a reason",
    "spreadsheet_mapping.saved": "Saved a mapping of a spreadsheet’s columns",
    "spreadsheet_mapping.changed": "Changed a saved mapping of a spreadsheet’s columns",
    "spreadsheet_mapping.deleted": "Deleted a saved mapping of a spreadsheet’s columns",
    "file.registered": "Registered a file in place",
    "file.draft_discarded": "Marked a draft file unused",
    "file.draft_kept": "Kept a draft file",
    "file.draft_pruned": "Removed an unused draft file from Files",
    "entity.linked": "Shared an entity into a project",
    "entity.exported": "Downloaded a record as a file, such as GenBank",
    "entities.export_requested": "Asked for records as one file, such as FASTA or SDF",
    "entities.exported": "Downloaded records as one file, such as FASTA or SDF",
    "comment.opened": "Opened a comment thread",
    "comment.replied": "Replied to a comment thread",
    "comment.edited": "Edited a comment",
    "comment.deleted": "Deleted a comment",
    "comment.resolved": "Resolved a comment thread",
    "comment.reopened": "Reopened a comment thread",
    "entity.trail_exported": "Downloaded a record’s audit trail as CSV, for inspection",
    "audit.export_requested": "Requested the organization audit log as CSV",
    "audit.export_ready": "Prepared the organization audit log as CSV",
    "audit.exported": "Downloaded the organization audit log as CSV",
    "lineage.exported": "Downloaded record lineage as CSV",
    "search.exported": "Downloaded a search’s results as CSV",
    "run.ended": "Recorded the final outcome of a run",
    "run.launched": "Launched an action",
    "run.cancelled": "Cancelled a run",
    "run.cancel_requested": "Asked a running action to stop",
    "run.artifacts_deleted": "Deleted a run’s artifacts, their retention over",
    "run.batch_launched": "Launched an action on several entities",
    "run.batch_cancelled": "Cancelled a batch of runs",
    "workflow.ended": "Recorded the final outcome of a workflow",
    "workflow.started": "Started a workflow",
    "workflow.cancelled": "Cancelled a workflow",
    "workflow.approval_requested": "A workflow step asked for approval",
    "workflow.step_approved": "Approved a workflow step",
    "workflow.step_declined": "Declined a workflow step",
    "workflow.approval_expired": "A workflow step’s approval expired",
    "run.preauthorisation_set": "Set a monthly budget for automatic runs",
    "run.preauthorisation_changed": "Changed a monthly budget for automatic runs",
    "run.preauthorisation_revoked": "Revoked a monthly budget for automatic runs",
    "run.approval_requested": "Asked, through an app or a trigger, for runs that need approval",
    "trigger.authority_imported": "Imported a trigger’s authorisation",
    "trigger.enabled": "Turned on a trigger",
    "trigger.disabled": "Turned off a trigger",
    "calculation.disabled": "Turned off a calculation",
    "calculation.enabled": "Turned a calculation on again",
    "run.approved": "Approved runs an app or a trigger asked for",
    "run.declined": "Declined runs an app or a trigger asked for",
    "run.approval_expired": "Runs an app or a trigger asked for weren’t approved in time",
    "outside_api.approved": "Approved an outside API for a project",
    "outside_api.revoked": "Revoked an outside API’s approval for a project",
    "outside_api.consented": "Agreed to send data to outside APIs",
    "run.parked": "A run parked, waiting on an outside API’s job",
    "run.resumed": "A parked run’s outside API job ended",
    "run.waiting_for_scan": "A run waited for the files it reads to be scanned",
    "run.scan_wait_ended": "The files a waiting run reads were scanned",
    "worker_federation.created": "Trusted a workload identity for workers",
    "worker_federation.revoked": "Revoked a worker federation",
    "worker_fleet.limit_changed": "Changed the self-hosted worker limit",
    "worker_registration.created": "Created a worker registration token",
    "worker_registration.revoked": "Revoked a worker registration token",
    "worker.registered": "A worker registered",
    "worker.approved": "Approved a worker",
    "worker.rejected": "Rejected a worker",
    "worker.quarantined": "Quarantined a silent worker",
    "worker.released": "Released a worker from quarantine",
    "worker.key_rotated": "A worker rotated its key",
    "worker.key_seen_on_two_hosts": "A worker key was seen on two hosts",
    "worker.updated": "A worker changed what it runs",
    "worker.changed": "Changed a self-hosted worker’s labels or teams",
    "worker.revoked": "Revoked a worker",
    "worker.launched": "Started a machine for runs",
    "usage.reconciled": "An operator reconciled a usage observation",
    "worker.launch_ended": "A machine started for runs ended",
    "worker.machine_started": "A cloud machine started for runs",
    "setup.requested": "Asked for an environment setup build",
    "setup.approved": "Approved an environment setup build",
    "setup.cancelled": "Cancelled an environment setup build",
    "setup.finished": "An environment setup build ended",
    "setup.retired": "Retired a version of an environment’s volumes",
    "quota.created": "Set a run quota",
    "quota.updated": "Changed a run quota",
    "quota.removed": "Removed a run quota",
    "slurm_account.changed": "Changed the Slurm account a project’s runs are charged to",
    "budget.created": "Set a budget",
    "budget.updated": "Changed a budget",
    "budget.removed": "Removed a budget",
    "budget.threshold_reached": "A budget’s spending passed a threshold",
    "entity.unlinked": "Took an entity out of a project",
    "entity.moved": "Moved a project’s record to the entry that superseded its own",
    "entity.assigned": "Assigned a record to someone, or took them off it",
    "entity.verification_failed": "Found a record that needs review against its history",
    "entity.verification_unavailable": "Couldn’t check a record because its type isn’t installed",
    "entity.migrated": "Migrated a record’s values",
    "entity.state_changed": "Set a record’s state",
    "entity.put_on_hold": "Put a record on hold",
    "entity.hold_lifted": "Lifted a record’s hold",
    "entity.guard_lapsed": "A record’s standing guard lapsed: a record referring to it changed",
    "entity.guard_holds": "A record’s standing guard was met again, or the record left its state",
    "request.submitted": "Sent a request to another project’s service",
    "request.received": "A request came from another project",
    "request.result_released": "Released a request’s result back to the project that asked",
    "entity.amount_moved": "Drew, transferred, split or adjusted a record’s amount",
    "storage.moved": "Put a record away, moved it, took it out of storage, or checked it out or in",
    "entity.labelled": "Prepared a record’s label for printing",
    "request.receipt_started": "Started a receipt for a request",
    "request.receipt_completed": "Received a request’s material against what it expected",
    "request.lines_changed": "Set where a request’s samples are",
    "storage.observation_recorded": "Recorded a receiving or reconciliation observation",
    "storage.reconciliation_started": "Started reconciling a container",
    "storage.reconciled": "Reconciled a container’s contents with what’s recorded in it",
    "signature.requested": "Started signing a record, and was sent to sign in again",
    "signature.signed": "Signed a record electronically",
    "signature.failed": "Tried to sign a record, and it didn’t sign",
    "signature.withdrawn": "Withdrew their signature before its state was set",
    "signature.acknowledged": "Agreed, before their first signature, that it binds them",
    "signature.locked": "Locked someone’s signing after failed attempts to sign as them",
    "signature.unlocked": "Unlocked someone’s signing",
    "signature.certified": "Recorded the organization’s certification of its electronic signatures",
    "signature.key_made": "Made a new signing key for the deployment’s signatures",
    "signature.key_rotated": "Retired the deployment’s signing key for a new one",
    "entity.held": "Saved a record that breaks a rule, so it needs review",
    "entity.hold_reviewed": "Reviewed a record that broke a rule",
    "entry.superseded": "Superseded a registry entry with another",
    "registry.facts_changed": "Changed a registry entry’s facts",
    "registry.created": "Added a registry",
    "registry.updated": "Changed a registry",
    "registry.role_granted": "Made someone a registrar, or a lab list’s curator",
    "registry.role_removed": "Removed a registrar, or a lab list’s curator",
    "list.option_added": "Added an option to a lab list",
    "list.option_changed": "Changed a lab list’s option",
    "list.reordered": "Reordered a lab list",
    "list.option_archived": "Archived a lab list’s option",
    "list.option_restored": "Restored a lab list’s option",
    "list.references_moved": "Moved a project’s records to a superseded option’s replacement",
    "project.registry_changed": "Moved a project to another registry",
    "encryption.rotated": "Re-encrypted stored secrets",
    "oauth.client_registered": "An app registered itself",
    "oauth.client_registration_changed": "An app changed its registration",
    "oauth.client_registration_deleted": "An app deleted its registration",
    "oauth.client_approval_requested": "Asked an Org Admin to approve an app",
    "notifications.preferences_changed": "Changed how they’re told of notifications",
    "notifications.watch_changed": "Watched a record, muted it, or stopped",
    "notifications.email_details_changed": "Changed what notification emails say",
    "notification.sent": "A record’s change told people, as its type declares",
    "notification.emailed": "Emailed someone a type’s notification",
    "oauth.client_approved": "Approved an app",
    "oauth.client_blocked": "Blocked an app",
    "oauth.approval_policy_changed": "Changed whether apps need approval",
    "oauth.consent_granted": "Allowed an app to act for them",
    "oauth.consent_revoked": "Revoked an app’s access",
    "oauth.device_approved": "Signed in a device",
    "oauth.credential_created": "Created service-account credentials",
    "oauth.credential_revoked": "Revoked service-account credentials",
    "oauth.credential_updated": "Changed service-account credentials",
    "oauth.delegation_granted": "Let an agent act for them",
    "oauth.delegation_revoked": "Stopped an agent acting for them",
    "saved_search.shared": "Shared a search with a project",
    "saved_search.updated": "Changed a shared search",
    "saved_search.unshared": "Stopped sharing a search",
    "saved_search.removed": "Removed a shared search",
    "webhook.created": "Added a webhook",
    "webhook.updated": "Changed a webhook",
    "webhook.deleted": "Deleted a webhook",
    "webhook.secret_rotated": "Rotated a webhook’s secret",
    "webhook.disabled": "Iki turned off a failing webhook",
    "webhook.redelivered": "Sent a webhook delivery again",
    "webhooks.project_policy_changed": "Changed whether project Admins may add webhooks",
    "scim.token_created": "Created a SCIM token",
    "scim.token_approved": "Approved a SCIM token",
    "scim.token_revoked": "Revoked a SCIM token",
    "scim.token_rotated": "Scheduled a SCIM token to expire during rotation",
    "scim.group_created": "Identity provider pushed a group",
    "scim.group_updated": "Identity provider changed a group",
    "folder.created": "Created a project folder",
    "folder.renamed": "Renamed a project folder",
    "folder.moved": "Moved or reordered a project folder",
    "folder.deleted": "Deleted a project folder",
    "folder.entity_added": "Added a record to a project folder",
    "folder.entity_removed": "Removed a record from a project folder",
    "folder.entity_moved": "Moved a record between project folders",
    "folder.path_changed": "Changed the path of a folder holding a record",
    "notebook.protocol_step_recorded": "Recorded a notebook protocol step",
    "notebook.results_submitted": "Submitted a notebook result table",
    "notebook.step_work_recorded": "Recorded work done from a notebook step",
    "notebook.autosaved": "Autosaved a notebook draft",
    "notebook.amendment_started": "Started an amendment to a signed notebook entry",
    "notebook.amendment_released": "Released a signed notebook amendment",
    "scim.group_deleted": "Identity provider removed a group",
    "scim.group_linked": "Linked a group to a team",
    "scim.group_unlinked": "Unlinked a group from a team",
}

#: Actions whose event can concern records of several projects. Such an event has no one
#: ``project``; its data lists each in ``projects``, and filtering the log by a project
#: finds it too.
SPANNING_PROJECTS = frozenset({"entities.export_requested", "entities.exported"})


@dataclass(frozen=True)
class AgentInfo:
    """The agent a request comes through (ADR 0072): what ``Agent`` stores."""

    client_id: str
    client_name: str
    grant: UUID | None = None
    session: str = ""
    #: What the agent says it is.
    software: str = ""
    model: str = ""

    def label(self) -> str:
        """The client’s display label: "Name (client ID)"."""
        return f"{self.client_name} ({self.client_id[:40]})"[:254]

    def key(self) -> str:
        parts = (
            self.client_id,
            self.client_name,
            str(self.grant or ""),
            self.session,
            self.software,
            self.model,
        )
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


@dataclass(frozen=True)
class Context:
    via: str
    client_ip: str | None = None
    #: Names who acted when no person did, e.g. which SCIM token.
    actor_label: str = ""
    #: The OAuth client the request came through, if any.
    oauth_client: str = ""
    #: The agent acting for the request's person, if one is.
    agent: AgentInfo | None = None
    #: Server-side reference to the credential for later workflow steps and calculations.
    credential: str = ""
    #: The stored agent, once a change needed it: a batch's thousand runs look it up once.
    stored: dict[str, Agent] = dataclasses.field(default_factory=dict, compare=False)


_SYSTEM = Context(via=Via.SYSTEM)
_context: ContextVar[Context] = ContextVar("iki_audit_context")


@contextlib.contextmanager
def using(context: Context) -> Iterator[None]:
    token = _context.set(context)
    try:
        yield
    finally:
        _context.reset(token)


@contextlib.contextmanager
def via(how: str) -> Iterator[None]:
    """The changes made inside are made ``how``, by the same person, client and agent as
    the rest of the request's."""
    context = _context.get(_SYSTEM)
    with using(dataclasses.replace(context, via=how)):
        yield


def resume(
    *, via: str, client: str, agent: Agent | None, credential: str
) -> contextlib.AbstractContextManager[None]:
    """Restore the stored identity of deferred work, independent of its executor (ADR 0072).
    Reuse the original agent even when its stored display fields were truncated."""
    context = Context(via=via, oauth_client=client, credential=credential)
    if agent is not None:
        info = AgentInfo(
            client_id=agent.client_id,
            client_name=agent.client_name,
            grant=agent.grant,
            session=agent.session,
            software=agent.software,
            model=agent.model,
        )
        context = dataclasses.replace(context, agent=info, stored={info.key(): agent})
    return using(context)


def confirmed(
    event: AuditEvent | None, person_id: UUID | None
) -> contextlib.AbstractContextManager[None]:
    """A retry or a scan can enqueue the work again. The confirmation stays with the plan."""
    if event is None or person_id is None or event.actor_id != person_id:
        raise ValueError("The plan needs its confirmation before it can be applied.")
    return resume(via=event.via, client=event.oauth_client, agent=event.agent, credential="")


def current_actor_label() -> str:
    return _context.get(_SYSTEM).actor_label


def current_via() -> str:
    """How the current change is being made: web, api, mcp, cli or system."""
    return _context.get(_SYSTEM).via


def current_oauth_client() -> str:
    """The current OAuth client’s display label, if any."""
    return _context.get(_SYSTEM).oauth_client


def current_credential() -> str:
    return _context.get(_SYSTEM).credential


def note_agent(agent: AgentInfo, *, credential: str) -> None:
    """Marks the rest of this request as made by an agent: through an OAuth client, for
    the token's person."""
    _context.set(
        dataclasses.replace(
            _context.get(_SYSTEM),
            oauth_client=agent.label(),
            agent=agent,
            credential=credential,
            stored={},
        )
    )


def current_agent_info() -> AgentInfo | None:
    """The agent the current request comes through, if any, without storing it."""
    return _context.get(_SYSTEM).agent


def current_agent() -> Agent | None:
    """The stored agent the current change is made by, if any: found, or stored now."""
    context = _context.get(_SYSTEM)
    info = context.agent
    if info is None:
        return None
    key = info.key()
    if key in context.stored:
        return context.stored[key]
    found, _ = Agent.objects.get_or_create(
        key=key,
        defaults={
            "client_id": info.client_id,
            "client_name": info.client_name[:255],
            "grant": info.grant,
            "session": info.session,
            "software": info.software[:255],
            "model": info.model[:255],
        },
    )
    context.stored[key] = found
    return found


def cli(*, operator: str = "") -> contextlib.AbstractContextManager[None]:
    """Marks changes made by a management command."""
    context = _context.get(_SYSTEM)
    if not operator and context.actor_label:
        return using(context)
    return using(Context(via=Via.CLI, actor_label=operator))


class _Unset:
    pass


UNSET: Any = _Unset()


def _label(target: models.Model) -> str:
    return str(target)[:254]


def record(
    action: str,
    *,
    actor: Any = UNSET,  # noqa: ANN401 - a User, None for the system, or UNSET
    target: models.Model | None = None,
    project: Project | None = None,
    team: Team | None = None,
    data: dict[str, Any] | None = None,
    agent: Any = UNSET,  # noqa: ANN401 - an Agent, None, or UNSET for the change's own
) -> AuditEvent:
    """Records an audit event. ``actor`` defaults to nobody (the system), and ``agent``
    to the one the current change is made by. Work done later for a request, such as
    checking an upload, names the request's agent."""
    if action not in ACTIONS:
        raise ValueError(f"unknown audit action {action!r}; add it to ACTIONS")
    context = _context.get(_SYSTEM)
    user = None if actor is UNSET else actor
    if user is not None and not getattr(user, "is_authenticated", False):
        user = None
    event = AuditEvent.objects.create(
        action=action,
        actor=user,
        actor_name=user.name if user else "",
        project_name=project.name if project else "",
        team_name=team.name if team else "",
        actor_label=getattr(user, "email", "") if user is not None else context.actor_label,
        via=context.via,
        target_type=(target._meta.model_name or "") if target is not None else "",
        target_id=str(target.pk) if target is not None else "",
        target_label=_label(target)
        if target is not None and action != "identity_provider.changed"
        else "",
        project=project,
        team=team,
        data=data or {},
        request_id=str(structlog.contextvars.get_contextvars().get("request_id", "")),
        client_ip=context.client_ip,
        oauth_client=context.oauth_client if agent is UNSET else (agent.label() if agent else ""),
        agent=current_agent() if agent is UNSET else agent,
    )
    for listener in LISTENERS:
        listener(event, target)
    on_commit(event)
    return event


def on_commit(event: AuditEvent, *, using: str = "default") -> None:
    """Stream an inserted event, including one written by a historical migration model."""
    transaction.on_commit(lambda: _emit(event), using=using)


#: Called with each event and its target as it's recorded, in the change's
#: transaction: what follows from a change (webhooks) exists exactly when it does.
LISTENERS: list[Callable[[AuditEvent, models.Model | None], None]] = []


def _emit(event: AuditEvent) -> None:
    """The event's line: everything :func:`reconcile.document` takes, so a copy of the
    stream can be reconciled with a bundle or the database by event ID, with the SHA-256
    it digests to (``event_sha256``, ADR 0423)."""
    logger.info(
        event.action,
        audit_id=str(event.id),
        occurred_at=event.occurred_at.isoformat(),
        actor_id=str(event.actor_id) if event.actor_id else None,
        actor=event.actor_label or None,
        actor_name=event.actor_name or None,
        via=event.via,
        target_type=event.target_type or None,
        target_id=event.target_id or None,
        target=event.target_label or None,
        project_id=str(event.project_id) if event.project_id else None,
        project_name=event.project_name or None,
        team_id=str(event.team_id) if event.team_id else None,
        data=event.data or None,
        request_id=event.request_id or None,
        client_ip=event.client_ip,
        oauth_client=event.oauth_client or None,
        agent_id=str(event.agent_id) if event.agent_id else None,
        agent=agent_data(event.agent),
        event_sha256=reconcile.digest(reconcile.document(event.id, event)),
    )


def agent_data(agent: Agent | None) -> dict[str, Any] | None:
    """An agent as the log stream and webhooks give it."""
    if agent is None:
        return None
    return {
        "client_id": agent.client_id,
        "name": agent.client_name,
        "grant": str(agent.grant) if agent.grant else None,
        "mcp_session": agent.session or None,
        "reported": {"software": agent.software or None, "model": agent.model or None},
    }


GetResponse = Callable[[HttpRequest], Awaitable[HttpResponseBase]]


class AuditContextMiddleware:
    """Marks changes made during a web request with their channel and client address."""

    async_capable = True
    sync_capable = False

    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response
        if iscoroutinefunction(get_response):
            markcoroutinefunction(self)

    async def __call__(self, request: HttpRequest) -> HttpResponseBase:
        # The web app calls the API with the browser's session: that's a change made in
        # the web app. Calls with a token (a script, an integration) are the API's.
        api = request.path.startswith("/api/") and "HTTP_AUTHORIZATION" in request.META
        via = Via.API if api else Via.WEB
        if request.path.startswith("/worker/"):
            via = Via.SYSTEM  # a worker: Iki's own machinery
        # An MCP request, and the API calls its tools make: the tools mark theirs in the
        # ASGI scope, which no client can reach.
        scope = getattr(request, "scope", {})
        if request.path == "/mcp" or scope.get("iki.via") == Via.MCP:
            via = Via.MCP
        with using(Context(via=via, client_ip=request.META.get("REMOTE_ADDR") or None)):
            return await self.get_response(request)
