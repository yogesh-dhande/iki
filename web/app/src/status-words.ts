/**
 * How every status and state the app shows reads, in one table.
 *
 * A run's, a workflow run's and its steps' status, and whether a request is sent, come with
 * their wording from the server (`status_info`, `state_info`, `submission_info`): a page
 * showing one of those reads it from there. This table names them where there's no record
 * to read from (a filter's choices, a count of runs by status), and names every other
 * status the API sends as a bare value. status-words.test.ts fails when a page spells one
 * out itself.
 */

import type { Schemas } from "@ikisci/sdk";

type RunStatus = Schemas["RunOut"]["status"];
type AttemptState = Schemas["RunAttemptOut"]["state"];
type WorkflowStatus = Schemas["WorkflowRunOut"]["status"];
type StepState = Schemas["WorkflowRunOut"]["steps"][number]["state"];

/** A run's status, as the server words it (RunStatus): for filters and counts. */
export const RUN_STATUS: Record<RunStatus, string> = {
  awaiting_approval: "Awaiting approval",
  queued: "Queued",
  running: "Running",
  parked: "Waiting on an outside API",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
  timed_out: "Timed out",
  rejected: "Rejected",
  declined: "Declined",
};

/** One attempt of a run: where it is on its way to a result. */
export const ATTEMPT_STATE: Record<AttemptState, string> = {
  awaiting_approval: RUN_STATUS.awaiting_approval,
  queued: RUN_STATUS.queued,
  leased: "Starting",
  staging: "Staging inputs",
  pending: "Waiting in the cluster’s queue",
  running: RUN_STATUS.running,
  uploading: "Uploading results",
  committing: "Committing results",
  parked: RUN_STATUS.parked,
  succeeded: RUN_STATUS.succeeded,
  failed: RUN_STATUS.failed,
  cancelled: RUN_STATUS.cancelled,
  timed_out: RUN_STATUS.timed_out,
  rejected: RUN_STATUS.rejected,
  interrupted: "Interrupted",
};

/** A workflow run's status, as the server words it (WorkflowStatus): for filters. */
export const WORKFLOW_STATUS: Record<WorkflowStatus, string> = {
  running: RUN_STATUS.running,
  succeeded: RUN_STATUS.succeeded,
  failed: RUN_STATUS.failed,
  cancelled: RUN_STATUS.cancelled,
};

/** A workflow step's state, as the server words it (StepState). */
export const STEP_STATE: Record<StepState, string> = {
  waiting: "Waiting",
  awaiting_approval: RUN_STATUS.awaiting_approval,
  running: RUN_STATUS.running,
  succeeded: RUN_STATUS.succeeded,
  failed: RUN_STATUS.failed,
  cancelled: RUN_STATUS.cancelled,
  skipped: "Skipped",
  declined: RUN_STATUS.declined,
};

/** A setup build of a volume (ADR 0218). */
export const SETUP_STATE: Record<Schemas["SetupBuildOut"]["state"], string> = {
  awaiting_approval: RUN_STATUS.awaiting_approval,
  queued: RUN_STATUS.queued,
  running: RUN_STATUS.running,
  snapshotting: "Snapshotting",
  succeeded: RUN_STATUS.succeeded,
  failed: RUN_STATUS.failed,
  timed_out: RUN_STATUS.timed_out,
  cancelled: RUN_STATUS.cancelled,
};

/** A spreadsheet's import, step by step. */
export const SPREADSHEET_IMPORT_STATE: Record<Schemas["SpreadsheetImportOut"]["state"], string> = {
  reading: "Reading the workbook",
  mapping: "Choosing what to import",
  previewing: "Checking its rows",
  previewed: "Checked",
  committing: "Starting the import",
  importing: "Importing",
  imported: "Imported",
  failed: RUN_STATUS.failed,
  cancelled: RUN_STATUS.cancelled,
  discarded: "Discarded",
};

/** A bundle's import into a project. */
export const BUNDLE_IMPORT_STATE: Record<Schemas["ImportOut"]["state"], string> = {
  uploading: "Uploading",
  scanning: "Scanning",
  quarantined: "Quarantined",
  not_scanned: "Not scanned",
  planning: "Checking…",
  planned: "Planned",
  refused: "Refused",
  applying: "Applying…",
  applied: "Applied",
  failed: RUN_STATUS.failed,
  discarded: "Discarded",
};

/** A project's bundle export. */
export const BUNDLE_EXPORT_STATE: Record<Schemas["ExportOut"]["state"], string> = {
  queued: RUN_STATUS.queued,
  writing: "Writing…",
  ready: "Ready",
  failed: RUN_STATUS.failed,
  expired: "Expired",
};

/** A move here from another deployment (ADR 0380). */
export const MOVE_IMPORT_STATE: Record<Schemas["MoveImportOut"]["state"], string> = {
  importing: "Importing",
  review: "Ready to review",
  applying: BUNDLE_IMPORT_STATE.applying,
  complete: "Complete",
  stopped: "Stopped",
  abandoned: "Abandoned",
};

/** One project of a move here. */
export const MOVE_PROJECT_STATE: Record<Schemas["MoveImportProjectOut"]["state"], string> = {
  pending: "Pending",
  applied: BUNDLE_IMPORT_STATE.applied,
  failed: MOVE_IMPORT_STATE.stopped,
};

/** This deployment's own move out. */
export const OUTGOING_MOVE_STATE: Record<Schemas["OutgoingMoveOut"]["state"], string> = {
  exporting: "Writing its bundles",
  ready: "Ready to take to the other deployment",
  failed: "A bundle couldn't be written",
  ended: "Ended",
  abandoned: MOVE_IMPORT_STATE.abandoned,
};

/** A webhook's delivery. */
export const DELIVERY_STATUS: Record<Schemas["DeliverySummary"]["status"], string> = {
  pending: "Sending",
  succeeded: "Delivered",
  failed: RUN_STATUS.failed,
};

/** A trigger's firing. */
export const FIRING_STATE: Record<Schemas["FiringOut"]["state"], string> = {
  pending: "Firing",
  launched: "Launched",
  failed: RUN_STATUS.failed,
  skipped: STEP_STATE.skipped,
};

/** A signature on a record. */
export const SIGNATURE_STATUS: Record<Schemas["SignatureOut"]["status"], string> = {
  carried: "Carried",
  pending: "Waiting for others",
  withdrawn: "Withdrawn",
  lapsed: "Lapsed",
};

/** A self-hosted machine. */
export const WORKER_STATUS: Record<Schemas["WorkerOut"]["status"], string> = {
  online: "Online",
  offline: "Offline",
  revoked: "Revoked",
  pending: "Pending approval",
  rejected: "Rejected",
  quarantined: "Quarantined",
};

/** An instrument collection rule's (row 62ak): whether its collector reports in, with a
 * two-minute grace for its heartbeat. */
export const COLLECTION_RULE_STATUS: Record<Schemas["CollectionRuleOut"]["status"], string> = {
  starting: "Starting",
  online: WORKER_STATUS.online,
  unresponsive: "Unresponsive",
  folder_not_found: "Folder not found",
  stopped: "Stopped",
  paused: "Paused",
};

/** A person's approval of a run an agent asked for. */
export const APPROVAL_STATE: Record<Schemas["RunApprovalOut"]["state"], string> = {
  pending: STEP_STATE.waiting,
  approved: "Approved",
  declined: RUN_STATUS.declined,
  expired: BUNDLE_EXPORT_STATE.expired,
};

/** A run's artifact, from its upload to the end of its retention. */
export const ARTIFACT_STATE: Record<Schemas["RunArtifactOut"]["state"], string> = {
  uploading: "Uploading…",
  scanning: "Scanning…",
  quarantined: BUNDLE_IMPORT_STATE.quarantined,
  not_scanned: BUNDLE_IMPORT_STATE.not_scanned,
  kept: "Kept",
  failed: "Didn’t finish uploading",
  deleted: "Deleted",
};

/** A file's malware scan, where a list or a picker names the file. */
export const FILE_SCAN_STATE: Record<Schemas["FileScanOut"]["state"], string> = {
  pending: BUNDLE_IMPORT_STATE.scanning,
  clean: "Clean",
  infected: BUNDLE_IMPORT_STATE.quarantined,
  not_scanned: "Held: not scanned",
};

/** Bytes held by the scanner: malware found, or not scanned in full. */
export const QUARANTINE_STATE: Record<Schemas["QuarantineOut"]["state"], string> = {
  infected: BUNDLE_IMPORT_STATE.quarantined,
  not_scanned: "Held",
};

/** A count of a place's contents, a receipt or an observation: started, then completed or
 * cancelled. */
export const COUNT_STATUS: Record<Schemas["ReconciliationOut"]["status"], string> = {
  open: "Started",
  completed: "Completed",
  cancelled: RUN_STATUS.cancelled,
};

/** A required step of a protocol an entry runs: its outcome (ADR 0335). */
export const PROTOCOL_STEP_STATUS: Record<Schemas["ProtocolStepOut"]["status"], string> = {
  pending: "Not recorded yet",
  done: "Done",
  done_with_deviation: "Done with a deviation",
  skipped: STEP_STATE.skipped,
};

/** A protocol version's publication: a field of its own, set by ProtocolPublicationIn's
 * state, so not among the API's statuses below. */
export const PROTOCOL_PUBLICATION: Record<
  Schemas["ProtocolVersionSummary"]["publication"],
  string
> = {
  unpublished: "Not published",
  published: "Published",
  withdrawn: SIGNATURE_STATUS.withdrawn,
};

/** Every table above, by what it names: what status-words.test.ts checks pages against. */
/** A backup health check's state (ADR 0366): "unknown" is one Iki can't read. */
export const BACKUP_CHECK_STATE: Record<Schemas["BackupCheckOut"]["state"], string> = {
  good: "Good",
  warning: "Warning",
  failing: "Failing",
  unknown: "Can’t be read",
  pending: "Not yet",
};

/** Where a sample a request sent is (ADR 0335): its line's state. */
export const REQUEST_LINE_STATE: Record<Schemas["RequestLineOut"]["state"], string> = {
  expected: "Expected",
  received: "Received",
  rejected: "Rejected",
  in_progress: "In progress",
  failed: RUN_STATUS.failed,
  released: "Released",
  withdrawn: PROTOCOL_PUBLICATION.withdrawn,
};

export const STATUS_WORDS = {
  run: RUN_STATUS,
  attempt: ATTEMPT_STATE,
  workflow: WORKFLOW_STATUS,
  step: STEP_STATE,
  setup: SETUP_STATE,
  spreadsheetImport: SPREADSHEET_IMPORT_STATE,
  bundleImport: BUNDLE_IMPORT_STATE,
  bundleExport: BUNDLE_EXPORT_STATE,
  delivery: DELIVERY_STATUS,
  firing: FIRING_STATE,
  signature: SIGNATURE_STATUS,
  worker: WORKER_STATUS,
  collectionRule: COLLECTION_RULE_STATUS,
  approval: APPROVAL_STATE,
  artifact: ARTIFACT_STATE,
  fileScan: FILE_SCAN_STATE,
  quarantine: QUARANTINE_STATE,
  count: COUNT_STATUS,
  protocolStep: PROTOCOL_STEP_STATUS,
  backupCheck: BACKUP_CHECK_STATE,
  requestLine: REQUEST_LINE_STATE,
} as const;
