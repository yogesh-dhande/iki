"""What a bundle moves, what an import rebuilds, and what stays (ADR 0378).

Every table that holds a project's work is here, in one of four classes, each with why:

- :data:`CARRIED`: a bundle carries it, in a member of its own or inside another's lines;
- :data:`REBUILT`: an import works it out again from what is carried;
- :data:`DEPLOYMENT`: the deployment's own, which doesn't move;
- :data:`NOT_YET`: a project's work that no bundle carries yet, for a later slice.

Which tables: each model with a foreign key or one-to-one to an entity, revision, run,
project or record export (:data:`ROOTS`), and each model with one to a model that has, and
so on. A comment's messages hang off its thread, an attempt's log off its job.
Each new table needs an explicit classification (``test_bundle_coverage`` fails until it's made).

Plugins' tables aren't here: a plugin's app holds only the tables Iki generates from its
types (their values, entries, extensions, lists and history), which ``entity-history.ndjson``
and ``entry-history.ndjson`` carry as history (:func:`iki_server.entities.values.shape`).

A table with no key to any of these isn't here, though a member may carry it: those are
in :data:`UNKEYED`, such as the content-addressed run snapshots
(``iki_entities.NotebookRunSnapshot``), which go in ``snapshots.ndjson`` with the notebook
entries that name them.

Models are named by their app label and class, as Django names them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from django.apps import apps
from django.db import models

from iki_spec import schemas
from iki_spec.naming import plugin_of_label

#: What a project's work hangs off.
ROOTS = (
    "iki_entities.Entity",
    "iki_entities.Revision",
    "iki_runs.ActionRun",
    "iki_org.Project",
    # Its projects are UUIDs in an array, so follow its children explicitly.
    "iki_entities.EntityExport",
)

CARRIED: dict[str, str] = {
    "iki_entities.Entity": "entities.ndjson: each entity of the project, by its ID",
    "iki_entities.Revision": (
        "entity-history.ndjson and entry-history.ndjson: every revision, with who, when, "
        "how and why"
    ),
    "iki_files.File": "files.ndjson, with the bytes of Iki's own files once each",
    "iki_files.Registration": "files.ndjson: a registered file's address and object version",
    "iki_runs.ActionRun": "runs.ndjson: the finished runs that made or changed its entities",
    "iki_runs.RunInput": "runs.ndjson: each run's inputs, at the revisions it read",
    "iki_runs.RunInclusion": "runs.ndjson: what each run read through its inputs' references",
    "iki_runs.RunEffect": "runs.ndjson: what each run wrote, and the revisions it made",
    "iki_runs.Lineage": "runs.ndjson: what each entity a run made was made from",
    "iki_runs.ExternalOrigin": "runs.ndjson: where a run says an entity came from",
    "iki_runs.EntityMaking": "runs.ndjson: the software each entity was made with",
    "iki_runs.RunFile": "runs.ndjson: the project's files each run read or made (ADR 0177)",
    "iki_runs.Job": "runs.ndjson: a finished run's attempts (an unfinished run doesn't go)",
    "iki_runs.JobLog": "runs.ndjson: each attempt's log",
    "iki_runs.RunOutput": "runs.ndjson: what each attempt's command reported",
    "iki_runs.ApiCall": "runs.ndjson: each outside API call's provenance and cost (ADR 0130)",
    "iki_runs.RunApproval": "runs.ndjson: the approval a carried run was launched under",
    "iki_runs.ApiConsent": "runs.ndjson: what its launcher agreed to send to outside APIs",
    "iki_signatures.Signature": "signatures.ndjson: each signature, as signed (ADR 0126)",
    "iki_signatures.Withdrawal": "signatures.ndjson: a signature taken back, with it",
    "iki_signatures.ForeignSigningKey": "bundle.json's signing_keys: the keys its signatures "
    "were signed with, by deployment",
    # The members of 62am part 3 (ADR 0378): a whole project's bundle carries them.
    "iki_audit.AuditEvent": "audit.ndjson: the events about what goes, or all of a whole project's",
    "iki_entities.CommentThread": "comments.ndjson: each thread, its pin and its anchor",
    "iki_entities.CommentMessage": "comments.ndjson: each message of a thread",
    "iki_entities.CommentVersion": "comments.ndjson: each version of a message",
    "iki_entities.CommentMention": "comments.ndjson: the people a message mentions",
    "iki_amounts.Amount": "amounts.ndjson: each entity's amount",
    "iki_amounts.Movement": "amounts.ndjson: every movement of an amount",
    "iki_storage.Container": "storage.ndjson: each container's grid",
    "iki_storage.Place": "storage.ndjson: where each entity is",
    "iki_storage.Event": "storage.ndjson: every move and handover, with its confirmation",
    "iki_entities.Folder": "folders.ndjson: the project's folder tree",
    "iki_entities.FolderPlacement": "folder-placements.ndjson: the entities placed in each "
    "folder, a line each",
    "iki_reviews.Composition": "procedures.ndjson: the app-composed procedure versions",
    "iki_reviews.Choice": "procedures.ndjson: the project's choices naming them",
    "iki_entities.NotebookEdit": "edits.ndjson: every saved edit and checkpoint of an entry",
    # Requests join two projects: both projects' bundles carry them (ADR 0378).
    "iki_entities.Request": "requests.ndjson: each request the project sent or was sent",
    "iki_entities.RequestLine": "requests.ndjson: each sample a request sent, and its state",
    "iki_entities.RequestLineEvent": "requests.ndjson: every change to a line's state",
    "iki_entities.RequestLineResult": "requests.ndjson: the released results on each line",
    "iki_storage.Receipt": "requests.ndjson: each receipt of a request's material",
    "iki_storage.ReceiptLine": "requests.ndjson: what each receipt expected or found",
    "iki_storage.ObservationEvent": "requests.ndjson: every observation of a receipt; "
    "reconciliations.ndjson: every observation of a count",
    "iki_entities.Intake": "intakes.ndjson: what the project takes as a service",
    "iki_entities.IntakeSource": "intakes.ndjson: the projects a service takes requests from",
    "iki_entities.NotebookCapture": "captures.ndjson: each result table an entry submitted",
    "iki_entities.NotebookCaptureRow": "captures.ndjson: each row, with the record it made",
    "iki_entities.NotebookStepWork": "steps.ndjson: the work done from an entry's steps, "
    "with the bundle of each project holding one of its ends",
    # A whole project's own setup (ADR 0378): what its lab configured.
    "iki_searches.SavedSearch": "searches.ndjson: a whole project's saved searches, each its "
    "owner's",
    "iki_entities.ProjectDashboard": "dashboard.ndjson: the app a whole project's page opens with",
    "iki_runs.ProjectCalculation": "calculations.ndjson: the calculations a whole project's Admin "
    "turned off, or on again (ADR 0310)",
    "iki_runs.ProjectTrigger": "triggers.ndjson: a whole project's triggers, on or off (ADR 0080)",
    "iki_runs.TriggerFiring": "trigger-firings.ndjson: each trigger's settled firings, a line "
    "each; one pending, or whose run hasn't finished, is still at work and stays with its run",
    "iki_spreadsheets.SavedMapping": "mappings.ndjson: a whole project's saved spreadsheet "
    "mappings",
    "iki_spreadsheets.SpreadsheetImport": "spreadsheets.ndjson: each committed import whose run "
    "goes; a draft, or one that failed or was discarded, wrote nothing and stays (ADR 0178)",
    "iki_files.CollectionRule": "collections.ndjson: a whole project's instrument collection rules",
    "iki_files.CollectionRuleVersion": "collections.ndjson: every edition of a rule, who saved it",
    "iki_files.CollectionSource": "collections.ndjson: each path a rule watched, as last seen",
    "iki_files.Collection": "collections.ndjson: each file a rule collected, from where and when",
    "iki_files.CollectionAcquisition": "collections.ndjson: what a rule's files are grouped in",
    "iki_files.CollectionFlag": "collections.ndjson: each collected file that changed or went",
    "iki_files.CollectionLink": "collections.ndjson: what a collected file is linked to",
    "iki_storage.Reconciliation": "reconciliations.ndjson: each count of a container, as it "
    "stands, with every observation (ADR 0180)",
    "iki_storage.ReconciliationLine": "reconciliations.ndjson: what each count found and decided",
    "iki_reviews.Assignment": "assignments.ndjson: who is to sign each review stage, by when",
}

#: What a member carries that has no key to what a project's work hangs off, so the
#: inventory doesn't reach it.
UNKEYED: dict[str, str] = {
    "iki_entities.NotebookRunSnapshot": "snapshots.ndjson: the run snapshots its entries' "
    "documents and edits name, by SHA-256",
}

REBUILT: dict[str, str] = {
    "iki_entities.ProjectLink": "applying links each record into the project it imports to; "
    "requests.ndjson carries the links a request made (ADR 0132)",
    "iki_files.FileUse": "recorded again as applying writes the revisions that name each file",
    "iki_files.BlobScan": "each file's bytes are scanned here before an import stores them",
    "iki_entities.UniqueValue": "kept by the type tables' triggers as records are written",
    "iki_entities.RangeValue": "kept by the type tables' triggers as records are written",
    "iki_graph.Edge": "the dependency graph is worked out from the carried values and runs",
    "iki_entities.NotebookFileBlock": "recorded again as applying writes each entry's edits",
    "iki_entities.NotebookLastEdit": "the entry and its edits determine its place in the notebook",
    "iki_entities.NotebookSearchDocument": "an entry's search document is indexed again",
    "iki_entities.NotebookSearchPassage": "with its entry's search document",
    "iki_entities.NotebookSearchNote": "with its entry's search document",
    "iki_entities.NotebookSearchValue": "with its entry's search document",
    "iki_entities.RuleBreach": "an import checks what it brings against the rules here",
    "iki_entities.RuleHold": "an import checks what it brings against the rules here",
    "iki_entities.RuleHoldOccurrence": "with its hold",
    "iki_entities.GuardLapse": "the standing guards are checked again after an import (ADR 0320)",
    "iki_amounts.LowStockAlert": "whom this deployment told: the hourly maintenance pass works "
    "it out from the carried ledgers, as after any draw (ADR 0190)",
    "iki_runs.Recalculation": "worked out again from the carried records (ADR 0310)",
}

DEPLOYMENT: dict[str, str] = {
    "iki_oauth.GrantRestriction": "Grant changes belong to the deployment that issued the grant.",
    "iki_org.ProjectMembership": "who may do what here; the target's admins grant their own",
    "iki_org.LabRoleGrant": "with its membership",
    "iki_org.LegalHold": "the target's admins place their own holds",
    "iki_notifications.Notification": "what was said to someone here",
    "iki_notifications.NotificationEntity": "with its notification",
    "iki_notifications.NotificationSetting": "a person's settings here",
    "iki_notifications.Watch": "a person's watches here",
    "iki_webhooks.Webhook": "where this deployment sends events",
    "iki_webhooks.Delivery": "what this deployment sent",
    "iki_files.Upload": "a file on its way in here",
    "iki_entities.AppDraft": "a preview for one person, for a day, never a record (ADR 0090): "
    "the app saved from it goes",
    "iki_files.ScanRelease": "an operator's exception to a finding here (ADR 0217)",
    "iki_files.CollectionPreviewEntry": "a dry run's listing of a folder as a worker here saw it; "
    "approving an imported rule here runs a new one",
    "iki_entities.Tombstone": "a purge here: a purged record doesn't go, and a reference to it "
    "is listed as outside the bundle",
    "iki_runs.CostRecord": "what machines and calls cost here (ADR 0070)",
    "iki_runs.Budget": "what may be spent here (ADR 0071)",
    "iki_runs.BudgetAlert": "with its budget",
    "iki_runs.RunQuota": "a compute admin's limit here (ADR 0045)",
    "iki_runs.SlurmAccount": "an account on this deployment's cluster (ADR 0133)",
    "iki_runs.SlurmJob": "a job on this deployment's cluster (ADR 0133)",
    "iki_runs.UsagePendingAttempt": "this deployment's accounting of an allocation",
    "iki_runs.JobEgress": "the hosts an attempt reached from this deployment's network",
    "iki_runs.ApiApproval": "an Org Admin's approval of an outside API here (ADR 0130)",
    "iki_runs.RunArtifact": "artifacts stay where the run took place (ADR 0068)",
    "iki_runs.RunCheckpoint": "an attempt's progress, kept here only until the run ends",
    "iki_runs.RunUpload": "what a worker here uploaded; the files a run used go as files",
    "iki_runs.RunImport": "a run's creates being staged here",
    "iki_runs.RunPark": "a run waiting here on an outside API; an unfinished run doesn't go",
    "iki_runs.RunBatch": "a carried run keeps its batch's ID and HRID (ADR 0096)",
    "iki_runs.WorkflowRun": "a carried run keeps its workflow's ID, HRID and step (ADR 0096)",
    "iki_runs.WorkflowStep": "with its workflow run",
    "iki_runs.WorkflowInput": "with its workflow run",
    "iki_audit.ActivityBatch": "local activity export selection until the writer finishes",
    "iki_bundles.InspectionBatch": "pending evidence for a local inspection export",
    "iki_spreadsheets.PreviewCleanup": "this deployment's retired preview rounds",
    "iki_bundles.BundleExport": "this deployment's exports",
    "iki_bundles.BundleImport": "this deployment's imports",
    "iki_bundles.Move": "the receiving deployment's signed manifest and confirmation of the "
    "reviewed plans across its projects (ADR 0380)",
    "iki_bundles.MoveProject": "this deployment's record of a move here (ADR 0380)",
    "iki_bundles.OutgoingMoveProject": "this deployment's record of a move from here (ADR 0380)",
    "iki_bundles.ImportEntity": "with its import",
    "iki_bundles.ImportPerson": "with its import",
    "iki_bundles.ImportedEvent": "with its import: the source's events as it kept them; a later "
    "bundle of the records carries them in audit.ndjson, naming where they happened",
    "iki_bundles.WaitingRow": "with its import: a row it left waiting for another project, "
    "which a bundle carrying it again brings again (ADR 0378)",
    "iki_signatures.Signing": "a sign-in at this deployment's identity provider, bound to a "
    "browser session here (ADR 0124): a finished one's signature goes in signatures.ndjson, and "
    "the audit log says what happened to the rest",
}

NOT_YET: dict[str, str] = {}


@dataclass(frozen=True)
class Columns:
    """How a carried table's rows are written: where in ``bundle/v2.json`` (``line``, a JSON
    pointer to the schema each row is written as, which a bundle's reader checks every line
    against, unknown properties refused), the columns written under another name there
    (``named``: the column, then the path of properties from ``line`` it's written at), and
    each column that isn't written (``left``), with why: ``rebuilt:`` when an import works
    it out again from what's carried, ``deployment:`` when it's the deployment's own. Every
    other column is written as a property of ``line`` by its own name."""

    line: str
    named: Mapping[str, str] = field(default_factory=dict)
    left: Mapping[str, str] = field(default_factory=dict)


_D = "/$defs/"
#: A row's own ID, where the line it's in says which it is.
_ROW = "rebuilt: an import gives the row an ID of its own; the line it's written in says which"
_IN = "rebuilt: the line it's written in"
_HERE = "rebuilt: the project it's imported into"
_IMPORT = "rebuilt: the import that brings it"

#: Each carried table's columns: :data:`CARRIED` and :data:`UNKEYED` alike.
COLUMNS: dict[str, Columns] = {
    "iki_amounts.Amount": Columns(_D + "amountLedger"),
    "iki_amounts.Movement": Columns(
        _D + "amountLedger/properties/movements/items", left={"entity": _IN}
    ),
    "iki_audit.AuditEvent": Columns(
        _D + "auditEvent",
        named={
            "target_type": "target/type",
            "target_id": "target/id",
            "target_label": "target/label",
        },
        left={
            "project": _HERE,
            "team": "deployment: one of this deployment's teams",
            "team_name": "deployment: which team of the deployment held the project",
            "client_ip": "deployment: an address on the source's network",
            "oauth_client": "deployment: an OAuth client registered there; `agent` names the "
            "software that acted",
        },
    ),
    "iki_entities.CommentThread": Columns(_D + "commentThread"),
    "iki_entities.CommentMessage": Columns(
        _D + "commentThread/properties/messages/items", left={"thread": _IN}
    ),
    "iki_entities.CommentVersion": Columns(
        _D + "commentThread/properties/messages/items/properties/versions/items",
        left={
            "id": _ROW,
            "message": _IN,
            "imported_event": "rebuilt: the source event `event` names, as audit.ndjson brings it",
        },
    ),
    "iki_entities.CommentMention": Columns(
        _D + "commentThread/properties/messages/items/properties/mentions",
        left={
            "id": _ROW,
            "message": _IN,
            "recipient": "rebuilt: each person the list names",
        },
    ),
    "iki_entities.Entity": Columns(
        _D + "entity",
        left={
            "owner_project": _HERE,
            "registry": "rebuilt: its type's registry here",
            "superseded_by": "deployment: a registry entry's replacement is its registry's "
            "here; a record that moved names the entry it held (a revision's `moved_from`)",
            "superseded_at": "deployment: with `superseded_by`",
            "identity_hash": "rebuilt: from its identity values, as its type has them here",
            "revision": "rebuilt: its revisions' count",
            "locked_by": "rebuilt: from its state fields' values, as its states lock it here",
            "released_review_revision": "rebuilt: from the request lines that delivered it",
            "updated_at": "rebuilt: its last revision's time",
            "purged_at": "deployment: a purged record doesn't go",
        },
    ),
    "iki_entities.Revision": Columns(
        _D + "revision",
        named={"state_field": "state/field", "state_from": "state/from", "state_to": "state/to"},
        left={
            "entity": _IN,
            "bundle_import": _IMPORT,
            "history_seen": "rebuilt: an import writes it in its fields' names now "
            "(`renamed`), as of this deployment's migrations",
            "project": "rebuilt: the destination project for records and entry changes "
            "made through the source project",
            "evaluator": "deployment: the evaluator build a deploy here recorded; an import "
            "works the records' computed values out again here, naming this deployment's",
        },
    ),
    "iki_entities.Folder": Columns(_D + "folder", left={"project": _HERE}),
    "iki_entities.FolderPlacement": Columns(
        _D + "folderPlacement",
        left={
            "id": _ROW,
            "project": _HERE,
            "membership": "rebuilt: the link to the project it's imported into of its `record`",
        },
    ),
    "iki_entities.Intake": Columns(_D + "serviceIntake", left={"project": _HERE}),
    "iki_entities.IntakeSource": Columns(
        _D + "serviceIntake/properties/sources/items",
        left={"intake": _IN, "project": "rebuilt: the project its name and slug find here"},
    ),
    "iki_entities.NotebookCapture": Columns(_D + "notebookCapture"),
    "iki_entities.NotebookCaptureRow": Columns(
        _D + "notebookCapture/properties/rows/items",
        named={"entity": "record"},
        left={"capture": _IN},
    ),
    "iki_entities.NotebookEdit": Columns(_D + "notebookEdit"),
    "iki_entities.NotebookRunSnapshot": Columns(_D + "runSnapshot"),
    "iki_entities.NotebookStepWork": Columns(
        _D + "stepWork",
        left={
            "imported": "rebuilt: what of its run or batch didn't come, kept by the import "
            "that brings it",
        },
    ),
    "iki_entities.ProjectDashboard": Columns(_D + "projectDashboard", left={"project": _HERE}),
    "iki_entities.Request": Columns(_D + "serviceRequest", named={"entity": "request"}),
    "iki_entities.RequestLine": Columns(
        _D + "serviceRequest/properties/lines/items", left={"request": _IN}
    ),
    "iki_entities.RequestLineEvent": Columns(
        _D + "serviceRequest/properties/lines/items/properties/events/items", left={"line": _IN}
    ),
    "iki_entities.RequestLineResult": Columns(
        _D + "serviceRequest/properties/lines/items/properties/results/items",
        left={"line": _IN},
    ),
    "iki_files.File": Columns(
        _D + "file",
        named={
            "blob": "sha256",
            "acquired_on": "acquired/on",
            "acquired_at": "acquired/at",
            "acquired_from": "acquired/source",
        },
        left={
            "project": _HERE,
            "stated_text": "rebuilt: from `facts` and `read_groups`, for finding the file",
        },
    ),
    "iki_files.Registration": Columns(
        _D + "file/properties/registered",
        named={"storage_uri": "uri", "object_version": "version"},
        left={
            "id": "rebuilt: the file's registration is its own row here",
            "project": _HERE,
            "created_by": "rebuilt: the file's",
            "agent": "rebuilt: the file's",
            "name": "rebuilt: the file's",
            "media_type": "rebuilt: the file's",
            "acquired_at": "rebuilt: the file's `acquired`",
            "size": "rebuilt: the file's",
            "file": _IN,
            "expected_sha256": "rebuilt: a registration that went ready held the bytes it "
            "expected, which the file's `sha256` gives",
            "checked_blob": "rebuilt: the file's bytes, checked again against `sha256`",
            "source_etag": "rebuilt: a copied registration's bytes go as Iki's own file",
            "recovery": "rebuilt: with `source_etag`",
            "recovery_warning": "deployment: what this deployment told who registered it",
            "state": "rebuilt: only a ready registration's file goes",
            "error": "rebuilt: with `state`",
            "created_at": "rebuilt: the file's",
            "expires_at": "deployment: how long this deployment would check it",
            "finished_at": "deployment: when this deployment's check of it ended",
        },
    ),
    "iki_files.CollectionRule": Columns(
        _D + "collectionRow/oneOf/0",
        left={
            "project": _HERE,
            "worker": "deployment: a collector of this deployment's (`workers` names them)",
            "heartbeat_at": "deployment: when its collector here last said it was watching",
            "backlog": "deployment: what its collector here had still to collect",
            "error": "deployment: what stopped its collector here",
            "quiet_notified": "deployment: whom this deployment told it had gone quiet",
            "approved_at": "deployment: approving an imported rule here runs a new preview",
            "started_at": "deployment: with `approved_at`",
            "preview_id": "deployment: with `approved_at`",
            "preview_at": "deployment: with `approved_at`",
            "folder_missing": "deployment: what its collector here found",
            "paused": "deployment: why it can't collect here, until an admin edits it",
        },
    ),
    "iki_files.CollectionRuleVersion": Columns(
        _D + "collectionRow/oneOf/0/properties/editions/items", left={"rule": _IN}
    ),
    "iki_files.CollectionSource": Columns(_D + "collectionRow/oneOf/2"),
    "iki_files.Collection": Columns(
        _D + "collectionRow/oneOf/3",
        left={
            "upload": "deployment: the upload here that brought its bytes",
            "registration": "deployment: the registration here that pinned it; `file` names "
            "the file",
        },
    ),
    "iki_files.CollectionAcquisition": Columns(_D + "collectionRow/oneOf/1"),
    "iki_files.CollectionFlag": Columns(_D + "collectionRow/oneOf/4"),
    "iki_files.CollectionLink": Columns(
        _D + "collectionRow/oneOf/3/properties/link", left={"collection": _IN}
    ),
    "iki_reviews.Assignment": Columns(
        _D + "reviewAssignments/properties/assignments/items", left={"entity": _IN}
    ),
    "iki_reviews.Choice": Columns(
        _D + "procedureVersion/properties/choices/items",
        left={"id": _ROW, "project": _HERE, "procedure": _IN},
    ),
    "iki_reviews.Composition": Columns(
        _D + "procedureVersion/properties/composition",
        left={"id": _ROW, "procedure": _IN, "project": _HERE, "bundle_import": _IMPORT},
    ),
    "iki_runs.ActionRun": Columns(
        _D + "run",
        named={
            "batch": "linked/batch",
            "workflow": "linked/workflow",
            "workflow_step": "linked/workflow/step",
            "reused_from": "linked/reused_from",
            "reproduces": "linked/reproduces",
            "follows": "linked/follows",
            "imported": "origin",
        },
        left={
            "project": _HERE,
            "credential": "deployment: the token or session here it was launched with; `via`, "
            "`client` and `agent` say how",
            "preauthorisation": "deployment: a service account's spending allowance here",
            "reserved_cost": "deployment: what this deployment's budget held for it",
            "environment_image_pull_secret": "deployment: a Kubernetes Secret here; "
            "`environment_image` names the image by digest",
            "labels": "deployment: which of this deployment's machines may lease it; each "
            "attempt's `worker_labels` say what its worker had",
            "volumes": "rebuilt: its last attempt's `volumes`",
            "reuse_key": "deployment: what identical runs here reuse (ADR 0057): a run that "
            "ran elsewhere is reproduced, never reused",
            "cancel_requested_at": "deployment: a stop asked of it while it ran here; "
            "audit.ndjson carries the request (`run.cancel_requested`)",
            "cancel_requested_by": "deployment: with `cancel_requested_at`",
        },
    ),
    "iki_runs.RunInput": Columns(
        _D + "runInput",
        named={"entry_revision": "entry/revision"},
        left={"id": _ROW, "run": _IN},
    ),
    "iki_runs.RunInclusion": Columns(
        _D + "runInclusion",
        named={"entry_revision": "entry/revision"},
        left={"id": _ROW, "run": _IN},
    ),
    "iki_runs.RunEffect": Columns(
        _D + "run/properties/effects/items",
        named={"entry_revisions": "entry/revisions"},
        left={"id": _ROW, "run": _IN},
    ),
    "iki_runs.Lineage": Columns(_D + "runLineage", left={"id": _ROW, "run": _IN}),
    "iki_runs.ExternalOrigin": Columns(
        _D + "run/properties/origins/items", left={"id": _ROW, "run": _IN}
    ),
    "iki_runs.EntityMaking": Columns(
        _D + "run/properties/made_with/items",
        left={
            "id": _ROW,
            "run": _IN,
            "by": "rebuilt: `made_with` is Iki's own record; a source's statements are worked "
            "out again from `origins`' `made`",
            "kind": "rebuilt: Iki's own is computational",
            "method": "rebuilt: with `by`",
            "origin": "rebuilt: with `by`",
        },
    ),
    "iki_runs.RunFile": Columns(
        _D + "run/properties/files/items",
        left={"run": _IN, "created_at": "deployment: when this deployment recorded it"},
    ),
    "iki_runs.Job": Columns(
        _D + "run/properties/attempts/items",
        left={
            "run": _IN,
            "project": _HERE,
            "priority": "deployment: its place in this deployment's queue",
            "labels": "deployment: which of this deployment's workers may lease it; "
            "`worker_labels` say what its worker had",
            "template": "deployment: a compute template of this deployment's; `resources` say "
            "what its machine had",
            "lifecycle": "deployment: with `template`",
            "lease_token": "deployment: its worker's lease here",
            "lease_expires_at": "deployment: with `lease_token`",
            "progress": "deployment: how far it had got, while it ran here",
            "progress_message": "deployment: with `progress`",
            "usage_started_at": "deployment: this deployment's accounting of its machine's time",
            "usage_ended_at": "deployment: with `usage_started_at`",
            "usage_exit_code": "deployment: with `usage_started_at`; `state` and `error` say "
            "how it ended",
            "packed_into": "deployment: the job here a worker held for a batch's runs (ADR "
            "0055); each run's own attempt says how it went",
            "input_files": "deployment: the files its worker here could download; `files` "
            "lists those the run read",
            "outside": "deployment: whether this deployment's spent budget holds it",
            "gateway": "deployment: certificates for this deployment's egress proxy",
            "scan_wait_started_at": "deployment: a wait for this deployment's file scans",
            "scan_wait_ended_at": "deployment: with `scan_wait_started_at`",
            "scan_wait_files": "deployment: with `scan_wait_started_at`",
        },
    ),
    "iki_runs.JobLog": Columns(
        _D + "run/properties/attempts/items/properties/log",
        left={
            "id": _ROW,
            "job": _IN,
            "offset": "rebuilt: an import keeps the log as one piece",
            "text": "rebuilt: the attempt's `log`, its pieces in order",
            "created_at": "rebuilt: the attempt's `finished_at`",
        },
    ),
    "iki_runs.RunOutput": Columns(
        _D + "run/properties/attempts/items/properties/output", left={"job": _IN, "run": _IN}
    ),
    "iki_runs.ApiCall": Columns(
        _D + "run/properties/api_calls/items",
        named={"currency": "cost/currency"},
        left={
            "id": _ROW,
            "run": _IN,
            "recovery_id": "deployment: how this deployment's proxy matched its record again",
            "park": "deployment: the wait here on the outside API's job",
            "created_at": "deployment: when this deployment recorded it; `started_at` says when "
            "it was made",
        },
    ),
    "iki_runs.RunApproval": Columns(
        _D + "run/properties/approval",
        left={
            "id": _ROW,
            "project": _HERE,
            "enablement": "deployment: the trigger's enabling event; audit.ndjson carries it",
            "trigger": "deployment: one of this deployment's triggers",
            "expires_at": "deployment: until when a person here could decide",
            "refer_to": "deployment: whom this deployment asked",
            "reason": "deployment: why this deployment's budget needed a person's decision",
        },
    ),
    "iki_runs.ApiConsent": Columns(
        _D + "run/properties/consent",
        left={"id": _ROW, "project": _HERE, "launched": "rebuilt: the run's action"},
    ),
    "iki_signatures.Signature": Columns(
        _D + "signature",
        named={"entity": "record", "read_through": "since"},
        left={
            "signer_ref": "rebuilt: the signer as `document` names them",
            "bundle_import": _IMPORT,
            "history_seen": "rebuilt: an import reads its record's history through what "
            "migrations did since (`since`), as of this deployment's",
        },
    ),
    "iki_signatures.Withdrawal": Columns(
        _D + "signature/properties/withdrawn",
        named={"withdrawn_at": "at"},
        left={"signature": _IN},
    ),
    "iki_signatures.ForeignSigningKey": Columns(
        "/properties/signing_keys/items",
        named={"public": "key"},
        left={
            "id": _ROW,
            "sealed": "deployment: sealed with this deployment's own encryption keys",
            "bundle_import": _IMPORT,
            "created_at": "deployment: when this deployment first trusted it",
        },
    ),
    "iki_storage.Container": Columns(
        _D + "storageLedger/properties/container", left={"entity": _IN}
    ),
    "iki_storage.Place": Columns(_D + "storageLedger/properties/place", left={"entity": _IN}),
    "iki_storage.Event": Columns(
        _D + "storageLedger/properties/events/items", left={"entity": _IN}
    ),
    "iki_storage.Receipt": Columns(
        _D + "serviceRequest/properties/receipts/items",
        left={"request": _IN, "project": "rebuilt: the request's service"},
    ),
    "iki_storage.ReceiptLine": Columns(
        _D + "serviceRequest/properties/receipts/items/properties/lines/items",
        left={"receipt": _IN},
    ),
    "iki_storage.ObservationEvent": Columns(
        _D + "reconciliation/properties/observations/items",
        left={"receipt": _IN, "reconciliation": _IN},
    ),
    "iki_storage.Reconciliation": Columns(_D + "reconciliation"),
    "iki_storage.ReconciliationLine": Columns(
        _D + "reconciliation/properties/lines/items", left={"reconciliation": _IN}
    ),
    "iki_searches.SavedSearch": Columns(_D + "savedSearch", left={"project": _HERE}),
    "iki_runs.ProjectCalculation": Columns(_D + "calculationSetting", left={"project": _HERE}),
    "iki_runs.ProjectTrigger": Columns(
        _D + "projectTrigger",
        left={
            "project": _HERE,
            "enablement": "deployment: the event that turned it on here; audit.ndjson carries it",
        },
    ),
    "iki_runs.TriggerFiring": Columns(_D + "triggerFiring"),
    "iki_spreadsheets.SavedMapping": Columns(_D + "savedMapping", left={"project": _HERE}),
    "iki_spreadsheets.SpreadsheetImport": Columns(
        _D + "spreadsheetImport",
        left={
            "project": _HERE,
            "offset": "deployment: where this deployment's check of its rows had got",
            "failures": "deployment: this deployment's tries at checking it",
            "confirmation": "deployment: the event here that confirmed it; audit.ndjson carries it",
            "task_id": "deployment: this deployment's background task",
            "rows_cleared": "deployment: whether this deployment cleared its preview's rows",
        },
    ),
}

CLASSES = {
    "carried": CARRIED,
    "rebuilt": REBUILT,
    "deployment": DEPLOYMENT,
    "not yet": NOT_YET,
}


def unaccounted() -> list[str]:
    """Each carried table's columns that ``bundle/v2.json`` doesn't write where
    :data:`COLUMNS` says, and that it doesn't say why not; and what it says that doesn't
    hold: a path the schema hasn't, a reason of neither kind, or a column the table hasn't."""
    schema = schemas.load("bundle")
    out = []
    for label in sorted({**CARRIED, **UNKEYED}):
        columns = COLUMNS.get(label)
        if columns is None:
            out.append(f"{label}: say in COLUMNS where its rows are written")
            continue
        line = _properties(schema, _pointed(schema, columns.line))
        names = {f.name for f in apps.get_model(label)._meta.concrete_fields}
        for column, path in columns.named.items():
            if not _has(schema, line, path.split("/")):
                out.append(f"{label}.{column}: bundle/v2.json has no {path} at {columns.line}")
        for column, why in columns.left.items():
            if not why.startswith(("rebuilt: ", "deployment: ")):
                out.append(f"{label}.{column}: say whether it's rebuilt or the deployment's")
            if column in line:
                out.append(f"{label}.{column}: it's written, so it isn't left")
        out.extend(
            f"{label}.{column}: the table has no such column"
            for column in sorted({*columns.named, *columns.left} - names)
        )
        out.extend(
            f"{label}.{column}: write it in its line, or say why it's rebuilt or the "
            "deployment's own"
            for column in sorted(names - set(line) - set(columns.named) - set(columns.left))
        )
    out.extend(
        f"{label}: not a carried table" for label in sorted(set(COLUMNS) - {*CARRIED, *UNKEYED})
    )
    return out


def _pointed(schema: Mapping[str, Any], pointer: str) -> Any:  # noqa: ANN401 - JSON
    node: Any = schema
    for step in pointer.strip("/").split("/"):
        node = node[int(step)] if isinstance(node, list) else node[step]
    return node


def _properties(schema: Mapping[str, Any], node: Any) -> dict[str, Any]:  # noqa: ANN401 - JSON
    """An object schema's properties, through its ``$ref`` and every branch of its
    ``anyOf`` or ``oneOf``."""
    if not isinstance(node, dict):
        return {}
    if "$ref" in node:
        return _properties(schema, _pointed(schema, node["$ref"].removeprefix("#")))
    found = dict(node.get("properties", {}))
    for branch in (*node.get("anyOf", ()), *node.get("oneOf", ())):
        found.update(_properties(schema, branch))
    return found


def _has(schema: Mapping[str, Any], properties: dict[str, Any], path: list[str]) -> bool:
    head, *rest = path
    if head not in properties:
        return False
    return not rest or _has(schema, _properties(schema, properties[head]), rest)


def unclassified() -> list[str]:
    """The tables that hold a project's work and aren't classified yet."""
    return sorted(set(tracked()) - set(classified()))


def classified() -> dict[str, str]:
    """Each classified model's class, by its label."""
    return {label: name for name, labels in CLASSES.items() for label in labels}


def tracked() -> dict[str, list[str]]:
    """Each model that holds a project's work (the module's docstring says which), by its
    label, with the path of foreign keys that reaches a root from it."""
    roots = tuple(apps.get_model(label) for label in ROOTS)
    candidates = [m for m in apps.get_models() if plugin_of_label(m._meta.app_label) is None]
    found: dict[type[models.Model], list[str]] = {}
    while True:
        added = False
        for model in candidates:
            if model in found:
                continue
            for name, target in _keys(model):
                if issubclass(target, roots):
                    found[model] = [f"{name} -> {target._meta.label}"]
                elif target in found:
                    found[model] = [f"{name} -> {target._meta.label}", *found[target]]
                else:
                    continue
                added = True
                break
        if not added:
            return {m._meta.label: path for m, path in found.items()}


def _keys(model: type[models.Model]) -> list[tuple[str, type[models.Model]]]:
    """The model's own foreign keys and one-to-ones, with the models they point to."""
    return [
        (f.name, f.related_model)
        for f in model._meta.get_fields()
        if f.concrete
        and (f.many_to_one or f.one_to_one)
        and isinstance(f.related_model, type)
        and issubclass(f.related_model, models.Model)
    ]


#: How each root reaches the project that owns it.
_OWNER = {
    "iki_org.Project": "",
    "iki_entities.Entity": "owner_project",
    "iki_entities.Revision": "entity__owner_project",
    "iki_runs.ActionRun": "project",
}


def not_carried(project: models.Model) -> dict[str, int]:
    """How many rows of each table no bundle carries yet (:data:`NOT_YET`) belong to
    ``project``, by label, leaving out those with none, and how many rows its imports left
    waiting still wait: a whole project's bundle lists them, so nobody takes a move for more
    than it was."""
    from iki_server.bundles.models import WaitingRow, WaitingState

    paths = tracked()
    found = {}
    # What its imports left waiting for other projects is here only as those rows: listed
    # too, as staying behind, until they're completed (ADR 0378).
    waiting = WaitingRow.objects.filter(
        bundle_import__project_id=project.pk, state=WaitingState.WAITING
    ).count()
    if waiting:
        found[WaitingRow._meta.label] = waiting
    for label in sorted(NOT_YET):
        steps = [step.split(" -> ") for step in paths[label]]
        names = [name for name, _ in steps]
        owner = _OWNER[steps[-1][1]]
        lookup = "__".join([*names, owner] if owner else names)
        count = apps.get_model(label)._default_manager.filter(**{lookup: project}).count()
        if count:
            found[label] = count
    return found
