/**
 * What each change refreshes: for every write the app makes, the cached reads it can make
 * stale, which are read again wherever they show once it succeeds. What the app watches end
 * (an import, a run) is in refreshed-when.ts.
 *
 * One typed map, so a change and the views it affects are declared together, once, and a
 * page that shows something never waits for whoever wrote it to remember it. The app's
 * client reads it for every write (api.ts), loading it beside the app rather than with it:
 * its keys come from domain modules. refreshes.test.ts checks that every write the
 * app makes is in it.
 */

import type { paths } from "@ikisci/sdk";
import type { QueryKey } from "@tanstack/react-query";

import { NOTIFICATIONS, TEAMS, WEBHOOKS } from "./api";
import { dashboardKey } from "./apps";
import { DEPLOYMENT_CALENDAR } from "./calendar";
import { COMMENTS } from "./comments";
import { COMPUTE } from "./compute";
import { ENTITIES, NOTEBOOK, RECORD_PAGES, SAVED_SEARCHES } from "./entities";
import { FILES } from "./files";
import { FOLDERS } from "./folders";
import { IMPORTS } from "./imports";
import { INSPECTIONS } from "./inspection";
import { INSTRUMENT_COLLECTION } from "./instrument-collection";
import { LAB_LISTS } from "./lab-lists";
import { OUTSIDE_APIS } from "./outside-apis";
import { WORK } from "./people";
import { PROJECT_OVERVIEWS, PROJECT_PAGES, PROJECT_RECORDS, projectOverviewQuery } from "./project";
import { QUARANTINE } from "./quarantine";
import { COMPOSITIONS } from "./review-compositions";
import { REGISTRIES } from "./registries";
import { intakeQuery } from "./requests";
import { RUNS } from "./runs";
import { SPREADSHEETS } from "./spreadsheets";
import { STARTERS } from "./starters";
import { historyKey, STORAGE } from "./storage";
import { VOLUMES } from "./volumes";

type Method = "post" | "put" | "patch" | "delete";

/** A write the API takes, as "METHOD /api/v1/path": `POST /api/v1/entities`. */
export type Write = {
  [P in keyof paths]: {
    [M in Method]: paths[P][M] extends undefined ? never : `${Uppercase<M>} ${P & string}`;
  }[Method];
}[keyof paths];

/** A write's path parameters, as the request named them. */
type PathOf<W extends Write> = W extends `${infer M} ${infer P}`
  ? P extends keyof paths
    ? paths[P][Lowercase<M> & Method] extends { parameters: { path: infer Given } }
      ? Given extends Record<string, unknown>
        ? Given
        : Record<string, never>
      : Record<string, never>
    : never
  : never;

/** What a write refreshes, worked out from its path parameters when it's made. A function,
 * so the keys modules declare are read once they're all loaded. */
type Refreshes<W extends Write> = (path: PathOf<W>) => readonly QueryKey[];

/** Reads nothing it changes: a check, a preview, a search sent as a POST, a step of an
 * upload whose end refreshes what it adds. */
const NOTHING = () => [] as const;

const PROJECTS = ["projects"] as const;
const ME = ["me"] as const;
const VIEWS = ["views"] as const;
const EXPORTS = ["entity-exports"] as const;
const COSTS = ["costs"] as const;
const CONTRIBUTORS = [...ENTITIES, "contributors"] as const;

/**
 * Every write the app makes, and what it refreshes. Keys are prefixes: `ENTITIES` refreshes
 * every read kept under it (a record, its counts, a project's dashboard choices, its
 * lab lists).
 */
export const REFRESHES = {
  // Records
  "POST /api/v1/entities": () => [ENTITIES, VIEWS],
  "PATCH /api/v1/entities/{ref}": () => [ENTITIES, VIEWS],
  "POST /api/v1/entities/search": NOTHING,
  // A notebook entry's draft (ADR 0335): an autosave is in its history and changes how
  // its project's notebook lists it; a checkpoint makes a revision.
  "PUT /api/v1/notebook-entries/{ref}/draft": ({ ref }) => [
    [...NOTEBOOK, "edits", ref],
    [...NOTEBOOK, "entries"],
  ],
  "POST /api/v1/notebook-entries/{ref}/checkpoints": () => [ENTITIES],
  "POST /api/v1/notebook-entries/{ref}/revisions/{number}/start-from": () => [ENTITIES, VIEWS],
  // An addendum to a signed entry (ADR 0361): a new entry, and both versions' links.
  "POST /api/v1/notebook-entries/{ref}/amendments": () => [ENTITIES],
  // A protocol run's outcomes each make a revision of the entry (ADR 0335).
  "PUT /api/v1/notebook-entries/{ref}/protocol-run/steps/{block_id}": () => [ENTITIES],
  "POST /api/v1/notebook-entries/{ref}/protocol-run/finish-steps": () => [ENTITIES],
  // A result table's rows checked as they're typed, and submitted as records.
  "POST /api/v1/notebook-entries/{ref}/result-tables/check": NOTHING,
  "POST /api/v1/notebook-entries/{ref}/result-tables/{block_id}/submit": () => [ENTITIES, VIEWS],
  // A working table calculated as it's typed: the editor puts the answer in the draft.
  "POST /api/v1/notebook-entries/{ref}/working-tables/preview": NOTHING,
  // The notebook library: protocols, their versions, and templates.
  "POST /api/v1/notebook-protocols": () => [ENTITIES],
  "PATCH /api/v1/notebook-protocols/{ref}": () => [ENTITIES],
  "POST /api/v1/notebook-protocols/{ref}/versions": () => [ENTITIES],
  "PATCH /api/v1/notebook-protocol-versions/{ref}": () => [ENTITIES],
  "POST /api/v1/notebook-protocol-versions/{ref}/start-from": () => [ENTITIES, VIEWS],
  "POST /api/v1/notebook-templates": () => [ENTITIES],
  "PATCH /api/v1/notebook-templates/{ref}": () => [ENTITIES],
  "POST /api/v1/notebook-templates/{ref}/editions": () => [ENTITIES],
  "POST /api/v1/notebook-templates/{ref}/start-from": () => [ENTITIES, VIEWS],
  "POST /api/v1/entities/assign": () => [WORK, ENTITIES],
  "POST /api/v1/entities/{ref}/take": () => [WORK, ENTITIES],
  // Who reviews a stage (ADR 0340): the record's page and My work's reviews.
  "PUT /api/v1/entities/{ref}/review-assignments/{stage}": () => [ENTITIES, WORK],
  // Storage shows how much is left in each thing it keeps, and whether it's held.
  "POST /api/v1/entities/{ref}/aliquots": () => [ENTITIES, STORAGE],
  "POST /api/v1/entities/{ref}/amount/adjust": () => [ENTITIES, STORAGE],
  "POST /api/v1/entities/{ref}/amount/draw": () => [ENTITIES, STORAGE],
  "POST /api/v1/entities/{ref}/amount/transfer": () => [ENTITIES, STORAGE],
  // A hold, set or lifted, shows on every record derived from it too (ADR 0321).
  "POST /api/v1/entities/{ref}/hold": () => [ENTITIES, WORK, STORAGE],
  "POST /api/v1/entities/{ref}/hold/lift": () => [ENTITIES, WORK, STORAGE],
  "POST /api/v1/entities/{ref}/holds/{hold_id}/review": () => [ENTITIES, WORK, STORAGE],
  "POST /api/v1/entities/{ref}/states/{field}": () => [ENTITIES, WORK, STORAGE],
  // Read again once the page is the moved record's ("record moved"): reading this one
  // first would ask the project for an ID it no longer has.
  "POST /api/v1/entities/{ref}/move": NOTHING,
  "POST /api/v1/entities/{ref}/receipts": () => [STORAGE],
  "POST /api/v1/entities/{ref}/signatures": () => [ENTITIES],
  "POST /api/v1/signatures/{signature_id}/withdrawal": () => [ENTITIES],
  // A request sent shows in the project it's sent to as well as its own.
  "POST /api/v1/entities/{ref}/submit": () => [ENTITIES, PROJECTS],
  "POST /api/v1/entities/{ref}/request/lines/state": () => [ENTITIES],
  "PUT /api/v1/entities/{ref}/watch": ({ ref }) => [[...NOTIFICATIONS, "watch", ref], RECORD_PAGES],
  "POST /api/v1/entity-exports": () => [EXPORTS],
  "POST /api/v1/collections": () => [ENTITIES],
  "POST /api/v1/collections/{ref}/freeze": () => [ENTITIES],
  "POST /api/v1/components/{name}/entities": NOTHING,
  "POST /api/v1/apps/check": NOTHING,
  "POST /api/v1/projects/{project_id}/sheet-edits": () => [ENTITIES],
  "POST /api/v1/projects/{project_id}/sheet-edits/check": NOTHING,

  // Folders (ADR 0337): the tree, the record header's paths, and its audit trail.
  "POST /api/v1/projects/{project_id}/folders": () => [FOLDERS],
  "PATCH /api/v1/projects/{project_id}/folders/{folder_id}": () => [
    FOLDERS,
    RECORD_PAGES,
    CONTRIBUTORS,
  ],
  "DELETE /api/v1/projects/{project_id}/folders/{folder_id}": () => [
    FOLDERS,
    RECORD_PAGES,
    CONTRIBUTORS,
  ],
  "POST /api/v1/projects/{project_id}/folder-moves": () => [FOLDERS, RECORD_PAGES, CONTRIBUTORS],
  "POST /api/v1/projects/{project_id}/folder-placements": () => [
    FOLDERS,
    RECORD_PAGES,
    CONTRIBUTORS,
  ],

  // Registries and lab lists
  "PATCH /api/v1/entries/{ref}": () => [ENTITIES, REGISTRIES],
  "POST /api/v1/entries/{ref}/entities": () => [ENTITIES, REGISTRIES],
  "POST /api/v1/entries/{ref}/supersede": () => [ENTITIES, REGISTRIES],
  "POST /api/v1/lists/{name}/options": () => [LAB_LISTS],
  "PATCH /api/v1/lists/{name}/options/{code}": () => [LAB_LISTS],
  "POST /api/v1/lists/{name}/options/{code}/archive": () => [LAB_LISTS],
  "POST /api/v1/lists/{name}/options/{code}/restore": () => [LAB_LISTS],
  "POST /api/v1/lists/{name}/options/{code}/supersede": () => [LAB_LISTS],
  // Moved to another list: the records that name it read it from there.
  "POST /api/v1/lists/{name}/options/{code}/move": () => [ENTITIES, REGISTRIES],
  "PUT /api/v1/lists/{name}/order": () => [LAB_LISTS],

  // Projects
  // Teams and their rosters (ADR 0341): a roster change changes its person's projects.
  "POST /api/v1/teams": () => [TEAMS, ME],
  "PATCH /api/v1/teams/{team_id}": () => [TEAMS, PROJECTS, ME],
  "POST /api/v1/teams/{team_id}/members/{user_id}/preview": NOTHING,
  "PUT /api/v1/teams/{team_id}/members/{user_id}": () => [TEAMS, PROJECTS, ME, WORK],
  "DELETE /api/v1/teams/{team_id}/members/{user_id}": () => [TEAMS, PROJECTS, ME, WORK],
  "PUT /api/v1/teams/{team_id}/members/{user_id}/role": () => [TEAMS],
  "POST /api/v1/projects": () => [PROJECTS, ME],
  "PATCH /api/v1/projects/{project_id}": () => [ENTITIES, PROJECTS],
  // The zone new projects start in (DA-S-5): no project's own changes.
  "PATCH /api/v1/deployment/calendar": () => [DEPLOYMENT_CALENDAR],
  "PUT /api/v1/projects/{project_id}/members/users/{user_id}": () => [ENTITIES, PROJECTS, ME],
  "PUT /api/v1/projects/{project_id}/members/teams/{team_id}": () => [ENTITIES, PROJECTS, ME],
  "DELETE /api/v1/projects/{project_id}/members/{membership_id}": () => [ENTITIES, PROJECTS, ME],
  "PUT /api/v1/projects/{project_id}/members/{membership_id}/lab-roles": () => [
    ENTITIES,
    PROJECTS,
    ME,
  ],
  "PUT /api/v1/projects/{project_id}/dashboard": ({ project_id }) => [
    dashboardKey(project_id),
    projectOverviewQuery(project_id).queryKey,
  ],
  "DELETE /api/v1/projects/{project_id}/dashboard": ({ project_id }) => [
    dashboardKey(project_id),
    projectOverviewQuery(project_id).queryKey,
  ],
  "PUT /api/v1/projects/{project_id}/intake": ({ project_id }) => [
    intakeQuery(project_id).queryKey,
    PROJECT_PAGES,
  ],
  "POST /api/v1/projects/{project_id}/bundles": ({ project_id }) => [
    [...PROJECTS, project_id, "bundles"],
  ],
  // An inspection export joins its project's list; its own page reads it as it's written.
  "POST /api/v1/projects/{project_id}/inspection-exports": ({ project_id }) => [
    [...INSPECTIONS, "project", project_id],
  ],
  // Turned off or on, a project's records say so where they'd show what it makes.
  "POST /api/v1/projects/{project_id}/calculations/{name}/disable": () => [RUNS, ENTITIES],
  "POST /api/v1/projects/{project_id}/calculations/{name}/enable": () => [RUNS, ENTITIES],
  "POST /api/v1/projects/{project_id}/triggers/{name}/disable": ({ project_id }) => [
    RUNS,
    projectOverviewQuery(project_id).queryKey,
  ],
  "POST /api/v1/projects/{project_id}/triggers/{name}/enable": ({ project_id }) => [
    RUNS,
    projectOverviewQuery(project_id).queryKey,
  ],
  // Applied, a starter sets the project's people's roles as well as its procedures.
  "POST /api/v1/starters/{name}/apply": () => [STARTERS, PROJECTS, PROJECT_PAGES, ME],
  "POST /api/v1/starters/{name}/preview": NOTHING,
  "POST /api/v1/starters/{name}/default": () => [STARTERS],
  "POST /api/v1/starters/{name}/default/clear": () => [STARTERS],
  // A new version of a type's review stages (ADR 0370): what new records follow, as the
  // starters, the type's flows and its stages' own page say.
  "POST /api/v1/review-compositions/{name}/check": NOTHING,
  "PUT /api/v1/review-compositions/{name}": ({ name }) => [
    COMPOSITIONS,
    STARTERS,
    ["entity-types", name, "flow"],
  ],

  // Imports and exports
  "POST /api/v1/projects/{project_id}/imports": () => [[IMPORTS]],
  "POST /api/v1/imports/{import_id}/parts": NOTHING,
  "POST /api/v1/imports/{import_id}/complete": () => [[IMPORTS]],
  "POST /api/v1/imports/{import_id}/apply": () => [[IMPORTS]],
  // Not the plan's pages: the page shows the import planning again, from the answer, and
  // reads the new plan's pages once it's planned (reading the old ones is a stale_plan).
  "PUT /api/v1/imports/{import_id}/people-mapping": () => [[IMPORTS, "project"]],
  "DELETE /api/v1/imports/{import_id}/people-mapping": () => [[IMPORTS, "project"]],
  "DELETE /api/v1/imports/{import_id}": () => [[IMPORTS]],
  "POST /api/v1/projects/{project_id}/spreadsheet-imports": NOTHING,
  "PATCH /api/v1/spreadsheet-imports/{import_id}": ({ import_id }) => [[SPREADSHEETS, import_id]],
  "DELETE /api/v1/spreadsheet-imports/{import_id}": ({ import_id }) => [[SPREADSHEETS, import_id]],
  "POST /api/v1/spreadsheet-imports/{import_id}/commit": ({ import_id }) => [
    [SPREADSHEETS, import_id],
  ],
  "POST /api/v1/spreadsheet-imports/{import_id}/mappings": ({ import_id }) => [
    [SPREADSHEETS, import_id],
  ],
  "POST /api/v1/spreadsheet-imports/{import_id}/preview": NOTHING,
  // A mapping is saved for its import, whichever that is.
  "PUT /api/v1/spreadsheet-mappings/{mapping_id}": () => [[SPREADSHEETS]],

  // Files
  "POST /api/v1/uploads": NOTHING,
  "POST /api/v1/uploads/{upload_id}/parts": NOTHING,
  // Sent, a file is checked before it's listed: "files uploaded", below, refreshes it.
  "POST /api/v1/uploads/{upload_id}/complete": NOTHING,
  "DELETE /api/v1/uploads/{upload_id}": NOTHING,
  // A draft attachment taken out again: Files lists it as unused (ADR 0342).
  "PUT /api/v1/files/{file_id}/draft-discard": () => [FILES],
  "POST /api/v1/quarantine-decisions/{decision_id}/release": () => [QUARANTINE, FILES],

  // Runs and workflows
  "POST /api/v1/actions/{name}/runs": () => [RUNS],
  "POST /api/v1/actions/{name}/runs/batch": () => [RUNS],
  // A read sent as a POST: the launch checks' preview queues nothing.
  "POST /api/v1/actions/{name}/runs/check": NOTHING,
  "POST /api/v1/batches/{ref}/cancel": () => [RUNS],
  "POST /api/v1/runs/{ref}/cancel": () => [RUNS],
  "POST /api/v1/runs/{ref}/reproduce": () => [RUNS],
  // A run budget shows where it's set, and on the runs it covers.
  "PUT /api/v1/run-preauthorisations/{credential}": () => [RUNS],
  "DELETE /api/v1/run-preauthorisations/{credential}": () => [RUNS],
  "POST /api/v1/run-approvals/{approval_id}/approve": () => [RUNS],
  "POST /api/v1/run-approvals/{approval_id}/decline": () => [RUNS],
  "POST /api/v1/workflows/{name}/runs": () => [RUNS],
  "POST /api/v1/workflow-runs/{ref}/cancel": () => [RUNS],
  "POST /api/v1/workflow-runs/{ref}/rerun": () => [RUNS],
  "POST /api/v1/workflow-runs/{ref}/steps/{step}/approve": () => [RUNS],
  "POST /api/v1/workflow-runs/{ref}/steps/{step}/decline": () => [RUNS],
  "POST /api/v1/plugins/{name}/preflight": NOTHING,

  // Storage
  "POST /api/v1/storage/check-in": () => [STORAGE, ENTITIES],
  "POST /api/v1/storage/check-out": () => [STORAGE, ENTITIES],
  "POST /api/v1/storage/hand-over": () => [STORAGE, ENTITIES],
  "POST /api/v1/storage/moves": () => [STORAGE, ENTITIES],
  "POST /api/v1/storage/labels": NOTHING,
  "POST /api/v1/storage/scan/resolve": NOTHING,
  "POST /api/v1/storage/containers/{ref}/reconciliations": () => [STORAGE],
  "PATCH /api/v1/receipts/{receipt_id}": ({ receipt_id }) => receipt(receipt_id),
  "POST /api/v1/receipts/{receipt_id}/scan": ({ receipt_id }) => receipt(receipt_id),
  "PATCH /api/v1/receipts/{receipt_id}/lines/{line_id}": ({ receipt_id }) => receipt(receipt_id),
  "DELETE /api/v1/receipts/{receipt_id}/lines/{line_id}": ({ receipt_id }) => receipt(receipt_id),
  "POST /api/v1/receipts/{receipt_id}/lines/{line_id}/restore": ({ receipt_id }) =>
    receipt(receipt_id),
  "POST /api/v1/receipts/{receipt_id}/put-away/placeable": NOTHING,
  "POST /api/v1/receipts/{receipt_id}/put-away/preview": NOTHING,
  // Put away or cancelled, what it received is where it now is.
  "POST /api/v1/receipts/{receipt_id}/complete": () => [STORAGE, ENTITIES],
  "POST /api/v1/receipts/{receipt_id}/cancel": () => [STORAGE],
  "POST /api/v1/reconciliations/{reconciliation_id}/scans": ({ reconciliation_id }) => [
    historyKey("reconciliations", reconciliation_id),
  ],
  "PATCH /api/v1/reconciliations/{reconciliation_id}/lines/{line_id}": ({ reconciliation_id }) => [
    historyKey("reconciliations", reconciliation_id),
  ],
  "POST /api/v1/reconciliations/{reconciliation_id}/complete": () => [STORAGE, ENTITIES],
  "POST /api/v1/reconciliations/{reconciliation_id}/cancel": () => [STORAGE],

  // Compute
  "POST /api/v1/compute/budgets": () => [COSTS, PROJECT_OVERVIEWS],
  "PATCH /api/v1/compute/budgets/{budget_id}": () => [COSTS, PROJECT_OVERVIEWS],
  "DELETE /api/v1/compute/budgets/{budget_id}": () => [COSTS, PROJECT_OVERVIEWS],
  "POST /api/v1/compute/quotas": () => [COMPUTE],
  "PATCH /api/v1/compute/quotas/{quota_id}": () => [COMPUTE],
  "DELETE /api/v1/compute/quotas/{quota_id}": () => [COMPUTE],
  "PUT /api/v1/compute/slurm-clusters/{cluster}/accounts/{project_id}": () => [COMPUTE],
  "DELETE /api/v1/compute/slurm-clusters/{cluster}/accounts/{project_id}": () => [COMPUTE],
  "PATCH /api/v1/compute/workers/{worker_id}": () => [COMPUTE],
  "POST /api/v1/compute/workers/{worker_id}/revoke": () => [COMPUTE],
  "POST /api/v1/compute/workers/{worker_id}/approve": () => [COMPUTE],
  "POST /api/v1/compute/workers/{worker_id}/reject": () => [COMPUTE],
  "POST /api/v1/compute/registration-tokens/{token_id}/approve-workers": () => [COMPUTE],
  "PUT /api/v1/compute/worker-fleet": () => [COMPUTE],
  // A rule's editions, approval, dry run and state, and its collected files' links (62ak).
  "POST /api/v1/projects/{project_id}/collection-rules": () => [INSTRUMENT_COLLECTION],
  "PUT /api/v1/projects/{project_id}/collection-rules/{rule_id}": () => [INSTRUMENT_COLLECTION],
  "POST /api/v1/projects/{project_id}/collection-rules/{rule_id}/control": () => [
    INSTRUMENT_COLLECTION,
  ],
  "POST /api/v1/projects/{project_id}/collected-files/{item_id}/link": () => [
    INSTRUMENT_COLLECTION,
  ],
  "POST /api/v1/compute/registration-tokens": () => [COMPUTE],
  "POST /api/v1/compute/registration-tokens/{token_id}/revoke": () => [COMPUTE],
  "POST /api/v1/compute/setups": () => [VOLUMES],
  "POST /api/v1/compute/setups/{ref}/approve": () => [VOLUMES],
  "POST /api/v1/compute/setups/{ref}/cancel": () => [VOLUMES],
  "POST /api/v1/compute/setups/{ref}/retire": () => [VOLUMES],
  "POST /api/v1/outside-apis/{name}/approvals": () => [OUTSIDE_APIS],
  "DELETE /api/v1/outside-apis/{name}/approvals/{project_id}": () => [OUTSIDE_APIS],

  // Discussion (ADR 0362): its threads, messages and audit events, and, for a new message,
  // who the record's trail can be narrowed to.
  "POST /api/v1/entities/{ref}/comment-threads": () => [COMMENTS, CONTRIBUTORS],
  "PATCH /api/v1/comment-threads/{thread_id}": () => [COMMENTS],
  "POST /api/v1/comment-threads/{thread_id}/messages": () => [COMMENTS, CONTRIBUTORS],
  "PATCH /api/v1/comment-threads/{thread_id}/messages/{message_id}": () => [COMMENTS],
  "DELETE /api/v1/comment-threads/{thread_id}/messages/{message_id}": () => [COMMENTS],
  "POST /api/v1/notifications/{notification_id}/reply": () => [
    COMMENTS,
    CONTRIBUTORS,
    NOTIFICATIONS,
  ],

  // Notifications, webhooks, searches
  "PATCH /api/v1/notifications/{notification_id}": () => [NOTIFICATIONS],
  "POST /api/v1/notifications/read": () => [NOTIFICATIONS],
  "PATCH /api/v1/me/notification-settings": () => [[...NOTIFICATIONS, "settings"]],
  "POST /api/v1/webhooks": () => [WEBHOOKS],
  "POST /api/v1/projects/{project_id}/webhooks": () => [WEBHOOKS, PROJECT_OVERVIEWS],
  "PATCH /api/v1/webhooks/{webhook_id}": () => [WEBHOOKS],
  "DELETE /api/v1/webhooks/{webhook_id}": () => [WEBHOOKS, PROJECT_OVERVIEWS],
  "POST /api/v1/webhooks/{webhook_id}/rotate-secret": () => [WEBHOOKS],
  "POST /api/v1/webhooks/{webhook_id}/ping": ({ webhook_id }) => [
    [...WEBHOOKS, "deliveries", webhook_id],
  ],
  "POST /api/v1/webhooks/{webhook_id}/deliveries/{delivery_id}/redeliver": ({
    webhook_id,
    delivery_id,
  }) => [
    [...WEBHOOKS, "deliveries", webhook_id],
    [...WEBHOOKS, "delivery", delivery_id],
  ],
  "PATCH /api/v1/webhook-policy": () => [WEBHOOKS],
  "POST /api/v1/saved-searches": () => [SAVED_SEARCHES, PROJECT_RECORDS],
  "DELETE /api/v1/saved-searches/{saved_id}": () => [SAVED_SEARCHES, PROJECT_RECORDS],
} satisfies { readonly [W in Write]?: Refreshes<W> };

/** A receipt changed: the receipts awaiting it, and its history. */
function receipt(id: string): readonly QueryKey[] {
  return [[...STORAGE, "receipts"], historyKey("receipts", id)];
}

/** What a write refreshes: undefined for one the map doesn't name. */
export function refreshesOf(
  method: string,
  schemaPath: string,
  path: Record<string, unknown>,
): readonly QueryKey[] | undefined {
  // The request named its path's parameters as its write declares them.
  const declared = REFRESHES as unknown as Partial<
    Record<string, (path: Record<string, unknown>) => readonly QueryKey[]>
  >;
  return declared[`${method} ${schemaPath}`]?.(path);
}
