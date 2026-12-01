/**
 * What each change refreshes: for every write the app makes, the cached reads it can make
 * stale, which are read again wherever they show once it succeeds; and for each thing the
 * app watches end (an import, a run), what that end changed.
 *
 * One typed map, so a change and the views it affects are declared together, once, and a
 * page that shows something never waits for whoever wrote it to remember it. The app's
 * client reads it for every write (api.ts); refreshes.test.ts checks that every write the
 * app makes is in it.
 */

import type { paths } from "@ikisci/sdk";
import type { QueryKey } from "@tanstack/react-query";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef } from "react";

import { declareRefreshes, NOTIFICATIONS, WEBHOOKS } from "./api";
import { dashboardKey } from "./apps";
import { COMPUTE } from "./compute";
import { ENTITIES, SAVED_SEARCHES } from "./entities";
import { FILES } from "./files";
import { LAB_LISTS } from "./lab-lists";
import { OUTSIDE_APIS } from "./outside-apis";
import { IMPORTS } from "./pages/project-imports";
import { WORK } from "./people";
import { QUARANTINE } from "./quarantine";
import { REGISTRIES } from "./registries";
import { intakeQuery } from "./requests";
import { artifactsQuery, attemptsQuery, RUNS } from "./runs";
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

const RUN_LISTS = [...RUNS, "list"] as const;
const PROJECTS = ["projects"] as const;
const ME = ["me"] as const;
const VIEWS = ["views"] as const;
const EXPORTS = ["entity-exports"] as const;
const COSTS = ["costs"] as const;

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
  "POST /api/v1/entities/assign": () => [WORK, ENTITIES],
  "POST /api/v1/entities/{ref}/take": () => [WORK, ENTITIES],
  "POST /api/v1/entities/{ref}/aliquots": () => [ENTITIES, STORAGE],
  "POST /api/v1/entities/{ref}/amount/adjust": () => [ENTITIES],
  "POST /api/v1/entities/{ref}/amount/draw": () => [ENTITIES],
  "POST /api/v1/entities/{ref}/amount/transfer": () => [ENTITIES],
  // A hold, set or lifted, shows on every record derived from it too (ADR 0321).
  "POST /api/v1/entities/{ref}/hold": () => [ENTITIES, WORK],
  "POST /api/v1/entities/{ref}/hold/lift": () => [ENTITIES, WORK],
  "POST /api/v1/entities/{ref}/holds/{hold_id}/review": () => [ENTITIES, WORK],
  "POST /api/v1/entities/{ref}/states/{field}": () => [ENTITIES, WORK],
  "POST /api/v1/entities/{ref}/move": () => [ENTITIES],
  "POST /api/v1/entities/{ref}/receipts": () => [STORAGE],
  "POST /api/v1/entities/{ref}/signatures": () => [ENTITIES],
  "POST /api/v1/signatures/{signature_id}/withdrawal": () => [ENTITIES],
  // A request sent shows in the project it's sent to as well as its own.
  "POST /api/v1/entities/{ref}/submit": () => [ENTITIES, PROJECTS],
  "PUT /api/v1/entities/{ref}/watch": ({ ref }) => [[...NOTIFICATIONS, "watch", ref]],
  "POST /api/v1/entity-exports": () => [EXPORTS],
  "POST /api/v1/collections": () => [ENTITIES],
  "POST /api/v1/collections/{ref}/freeze": () => [ENTITIES],
  "POST /api/v1/components/{name}/entities": NOTHING,
  "POST /api/v1/apps/check": NOTHING,
  "POST /api/v1/projects/{project_id}/sheet-edits": () => [ENTITIES],
  "POST /api/v1/projects/{project_id}/sheet-edits/check": NOTHING,

  // Registries and lab lists
  "PATCH /api/v1/entries/{ref}": () => [ENTITIES, REGISTRIES],
  "POST /api/v1/entries/{ref}/records": () => [ENTITIES, REGISTRIES],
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
  "POST /api/v1/projects": () => [PROJECTS, ME],
  "PATCH /api/v1/projects/{project_id}": () => [PROJECTS],
  "PUT /api/v1/projects/{project_id}/members/users/{user_id}": () => [PROJECTS, ME],
  "PUT /api/v1/projects/{project_id}/members/teams/{team_id}": () => [PROJECTS, ME],
  "DELETE /api/v1/projects/{project_id}/members/{membership_id}": () => [PROJECTS, ME],
  "PUT /api/v1/projects/{project_id}/members/{membership_id}/lab-roles": () => [PROJECTS, ME],
  "PUT /api/v1/projects/{project_id}/dashboard": ({ project_id }) => [dashboardKey(project_id)],
  "DELETE /api/v1/projects/{project_id}/dashboard": ({ project_id }) => [dashboardKey(project_id)],
  "PUT /api/v1/projects/{project_id}/intake": ({ project_id }) => [
    intakeQuery(project_id).queryKey,
  ],
  "POST /api/v1/projects/{project_id}/bundles": ({ project_id }) => [
    [...PROJECTS, project_id, "bundles"],
  ],
  // Turned off or on, a project's records say so where they'd show what it makes.
  "POST /api/v1/projects/{project_id}/calculations/{name}/disable": () => [RUNS, ENTITIES],
  "POST /api/v1/projects/{project_id}/calculations/{name}/enable": () => [RUNS, ENTITIES],
  "POST /api/v1/projects/{project_id}/triggers/{name}/disable": () => [RUNS],
  "POST /api/v1/projects/{project_id}/triggers/{name}/enable": () => [RUNS],
  // Applied, a starter sets the project's people's roles as well as its procedures.
  "POST /api/v1/starters/{name}/apply": () => [STARTERS, PROJECTS, ME],
  "POST /api/v1/starters/{name}/preview": NOTHING,
  "POST /api/v1/starters/{name}/default": () => [STARTERS],
  "POST /api/v1/starters/{name}/default/clear": () => [STARTERS],

  // Imports and exports
  "POST /api/v1/projects/{project_id}/imports": () => [[IMPORTS]],
  "POST /api/v1/imports/{import_id}/parts": NOTHING,
  "POST /api/v1/imports/{import_id}/complete": () => [[IMPORTS]],
  "POST /api/v1/imports/{import_id}/apply": () => [[IMPORTS]],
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
  "POST /api/v1/quarantine-decisions/{decision_id}/release": () => [QUARANTINE, FILES],

  // Runs and workflows
  "POST /api/v1/actions/{name}/runs": () => [RUNS],
  "POST /api/v1/actions/{name}/runs/batch": () => [RUNS],
  "POST /api/v1/batches/{ref}/cancel": () => [RUNS],
  "POST /api/v1/runs/{ref}/cancel": () => [RUNS],
  "POST /api/v1/runs/{ref}/reproduce": () => [RUNS],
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
  "POST /api/v1/compute/budgets": () => [COSTS],
  "PATCH /api/v1/compute/budgets/{budget_id}": () => [COSTS],
  "DELETE /api/v1/compute/budgets/{budget_id}": () => [COSTS],
  "POST /api/v1/compute/quotas": () => [COMPUTE],
  "PATCH /api/v1/compute/quotas/{quota_id}": () => [COMPUTE],
  "DELETE /api/v1/compute/quotas/{quota_id}": () => [COMPUTE],
  "PUT /api/v1/compute/slurm-clusters/{cluster}/accounts/{project_id}": () => [COMPUTE],
  "DELETE /api/v1/compute/slurm-clusters/{cluster}/accounts/{project_id}": () => [COMPUTE],
  "PATCH /api/v1/compute/workers/{worker_id}": () => [COMPUTE],
  "POST /api/v1/compute/workers/{worker_id}/revoke": () => [COMPUTE],
  "POST /api/v1/compute/registration-tokens": () => [COMPUTE],
  "POST /api/v1/compute/registration-tokens/{token_id}/revoke": () => [COMPUTE],
  "POST /api/v1/compute/setups": () => [VOLUMES],
  "POST /api/v1/compute/setups/{ref}/approve": () => [VOLUMES],
  "POST /api/v1/compute/setups/{ref}/cancel": () => [VOLUMES],
  "POST /api/v1/compute/setups/{ref}/retire": () => [VOLUMES],
  "POST /api/v1/outside-apis/{name}/approvals": () => [OUTSIDE_APIS],
  "DELETE /api/v1/outside-apis/{name}/approvals/{project_id}": () => [OUTSIDE_APIS],

  // Notifications, webhooks, searches
  "PATCH /api/v1/notifications/{notification_id}": () => [NOTIFICATIONS],
  "POST /api/v1/notifications/read": () => [NOTIFICATIONS],
  "PATCH /api/v1/me/notification-settings": () => [[...NOTIFICATIONS, "settings"]],
  "POST /api/v1/webhooks": () => [WEBHOOKS],
  "POST /api/v1/projects/{project_id}/webhooks": () => [WEBHOOKS],
  "PATCH /api/v1/webhooks/{webhook_id}": () => [WEBHOOKS],
  "DELETE /api/v1/webhooks/{webhook_id}": () => [WEBHOOKS],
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
  "POST /api/v1/saved-searches": () => [SAVED_SEARCHES],
  "DELETE /api/v1/saved-searches/{saved_id}": () => [SAVED_SEARCHES],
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

declareRefreshes(refreshesOf);

// --- When something the app watches ends ------------------------------------------------

/**
 * What each end the app watches for changed, which is read again wherever it shows: a run
 * ending, an import applied. Each takes what ended.
 */
export const REFRESHED_WHEN = {
  /** A run ended: what it changed, its attempts and artifacts, and the lists it's in. */
  "run ended": (ref: string) => [
    ENTITIES,
    attemptsQuery(ref).queryKey,
    artifactsQuery(ref).queryKey,
    RUN_LISTS,
  ],
  /** A run in a list ended: what it changed, and the project's counts. */
  "run in a list ended": () => [ENTITIES],
  "batch ended": () => [ENTITIES, RUN_LISTS],
  "workflow run ended": () => [ENTITIES, RUN_LISTS],
  /** A bundle's records, files and runs, once it's applied. */
  "import applied": () => [ENTITIES, FILES, RUN_LISTS],
  /** A spreadsheet's rows, once they're written: its records and the runs they start. */
  "spreadsheet imported": () => [ENTITIES, RUN_LISTS],
  /** Files sent and checked, each ready to list or refused. */
  "files uploaded": () => [FILES],
  /** Signed at the identity provider: the record's signatures and state. */
  "signing signed": () => [ENTITIES],
} satisfies Record<string, (...args: never[]) => readonly QueryKey[]>;

export type Ending = keyof typeof REFRESHED_WHEN;

/** Reads again what an end changed, wherever it shows: for an end found out other than by
 * watching one thing turn done, such as a transfer of files finishing. */
export function refreshFor<E extends Ending>(
  client: QueryClient,
  ending: E,
  ...of: Parameters<(typeof REFRESHED_WHEN)[E]>
): void {
  const keys = (REFRESHED_WHEN[ending] as (...args: unknown[]) => readonly QueryKey[])(...of);
  for (const queryKey of keys) void client.invalidateQueries({ queryKey });
}

/**
 * When `done` turns true as the page watches, as when an import or a run it's showing ends,
 * what that end changed is read again wherever it shows. Undefined while it isn't known yet,
 * so a page that opens on something already done reads nothing again.
 */
export function useRefreshWhenDone<E extends Ending>(
  done: boolean | undefined,
  ending: E,
  ...of: Parameters<(typeof REFRESHED_WHEN)[E]>
): void {
  const client = useQueryClient();
  const was = useRef(done);
  // What ended, as the page last showed it: read when it ends, not each time it's drawn.
  const ended = useRef(() =>
    (REFRESHED_WHEN[ending] as (...args: unknown[]) => readonly QueryKey[])(...of),
  );
  useLayoutEffect(() => {
    ended.current = () =>
      (REFRESHED_WHEN[ending] as (...args: unknown[]) => readonly QueryKey[])(...of);
  });
  useEffect(() => {
    if (done === true && was.current === false) {
      for (const queryKey of ended.current()) void client.invalidateQueries({ queryKey });
    }
    if (done !== undefined) was.current = done;
  }, [done, client]);
}
