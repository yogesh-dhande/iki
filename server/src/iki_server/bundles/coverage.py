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

from django.apps import apps
from django.db import models

from iki_spec.naming import plugin_of_label

#: What a project's work hangs off.
ROOTS = (
    "iki_entities.Entity",
    "iki_entities.Revision",
    "iki_runs.ActionRun",
    "iki_org.Project",
    # Its projects are UUIDs in an array, so follow its children explicitly.
    "iki_entities.RecordExport",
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
    "iki_entities.FolderPlacement": "folders.ndjson: the entities placed in each folder",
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
    "iki_runs.TriggerFiring": "triggers.ndjson: each trigger's settled firings; one pending, or "
    "whose run hasn't finished, is still at work and stays with its run",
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
    "iki_notifications.NotificationRecord": "with its notification",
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

CLASSES = {
    "carried": CARRIED,
    "rebuilt": REBUILT,
    "deployment": DEPLOYMENT,
    "not yet": NOT_YET,
}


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
