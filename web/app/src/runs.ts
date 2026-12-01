/**
 * Action runs, as the app reads them: a project's runs, one run, its
 * attempts and their logs, batches of runs, and live updates about a run or
 * a batch while it's going.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, queryOptions, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { everyPage, iki, isSignedOut, markSignedOut } from "./api";
import { searchEntities, type FieldDef } from "./entities";
import { HIDDEN_GRACE_MS, REFUSED_RETRY_MS } from "./events";
import { isLeaving, whileHere } from "./page-reads";

export type Run = Schemas["RunOut"];
export type RunStatus = Run["status"];
export type Attempt = Schemas["RunAttemptOut"];
export type AttemptState = Attempt["state"];
export type Action = Schemas["ActionOut"];
export type ActionInput = Action["inputs"][number];
export type Batch = Schemas["BatchOut"];
export type Workflow = Schemas["WorkflowOut"];
export type WorkflowRun = Schemas["WorkflowRunOut"];
export type WorkflowStatus = WorkflowRun["status"];
export type StepState = WorkflowRun["steps"][number]["state"];
export type ProjectTrigger = Schemas["ProjectTriggerOut"];
export type Firing = Schemas["FiringOut"];
export type ProjectCalculation = Schemas["ProjectCalculationOut"];

export const RUNS = ["runs"] as const;

/** How a run, a batch or a consent was asked for, after who asked: "in the web app". */
export const VIA: Record<string, string> = {
  web: "in the web app",
  api: "through the API",
  mcp: "by an AI assistant (MCP)",
  cli: "from the command line",
  trigger: "by a trigger",
  calculation: "by a calculation, from their change",
  system: "by Iki",
};

export const STATUS: Record<RunStatus, string> = {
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

export const ATTEMPT_STATE: Record<AttemptState, string> = {
  awaiting_approval: "Awaiting approval",
  queued: "Queued",
  leased: "Starting",
  staging: "Staging inputs",
  pending: "Waiting in the cluster’s queue",
  running: "Running",
  uploading: "Uploading results",
  committing: "Committing results",
  parked: "Waiting on an outside API",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
  timed_out: "Timed out",
  rejected: "Rejected",
  interrupted: "Interrupted",
};

/** How a status reads at a glance: its badge's tone. */
export function tone(status: RunStatus | AttemptState): "good" | "bad" | "busy" | "quiet" {
  switch (status) {
    case "succeeded":
      return "good";
    case "failed":
    case "timed_out":
    case "rejected":
      return "bad";
    case "cancelled":
    case "declined":
    case "interrupted":
      return "quiet";
    default:
      return "busy";
  }
}

export function finished(status: RunStatus): boolean {
  return !(
    status === "awaiting_approval" ||
    status === "queued" ||
    status === "running" ||
    status === "parked"
  );
}

/** The actions installed here, for their labels. */
export const actionsQuery = queryOptions({
  queryKey: ["actions"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(await iki.GET("/api/v1/actions", { params: { query: page }, signal })),
    ),
  staleTime: 5 * 60_000,
});

/** The actions with an input that takes entities of every one of `types`. */
export function actionsTakingQuery(types: string[]) {
  const sorted = [...types].sort();
  return queryOptions({
    queryKey: ["actions", "taking", ...sorted],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/actions", {
            params: { query: { takes: sorted, ...page } },
            signal,
          }),
        ),
      ),
    staleTime: 5 * 60_000,
  });
}

/**
 * The most entities one launch here takes. The API takes up to 1000 in a batch, but the
 * app names them in the new run's address, which proxies may refuse past about 8 KB.
 */
export const MAX_BATCH = 200;

/** Every entity the person can read with one of `hrids`, in `project` if it's given. */
async function searchHrids(
  hrids: string[],
  signal: AbortSignal,
  project?: string,
): Promise<Schemas["EntityOut"][]> {
  return everyPage(async (page) =>
    unwrap(
      await searchEntities(
        {
          where: { field: "hrid", op: "in", value: hrids },
          ...(project ? { project } : {}),
          exact_type: false,
          ...page,
        },
        signal,
      ),
    ),
  );
}

/** Entities by HRID, as a plugin's component picks them. */
export function entitiesByHridQuery(hrids: string[]) {
  return queryOptions({
    queryKey: ["entities", "by-hrid", ...hrids],
    queryFn: ({ signal }) => searchHrids(hrids, signal),
  });
}

/**
 * What a new run in `projectId` runs on, as its address names them by HRID: one record
 * for each. Projects hold their own records of a registry's entries, under the entry's
 * HRID, so an HRID can name several. The project's own record (or one linked into it)
 * is the one; only an HRID it doesn't hold is looked for in other projects, where a run
 * would add it first (ADR 0066). One held by several of those is `ambiguous`: which
 * project's record to add is the person's choice, so it isn't guessed.
 */
export function runEntitiesQuery(hrids: string[], projectId: string) {
  return queryOptions({
    queryKey: ["entities", "for-run", projectId, ...hrids],
    queryFn: async ({ signal }) => {
      // Its own record first, before one another project shares with it.
      const own = (await searchHrids(hrids, signal, projectId)).sort(
        (a, b) =>
          Number(b.owner_project?.id === projectId) - Number(a.owner_project?.id === projectId),
      );
      const here = new Map<string, Schemas["EntityOut"]>();
      for (const e of own) if (!here.has(e.hrid)) here.set(e.hrid, e);
      const rest = hrids.filter((h) => !here.has(h));
      const elsewhere = rest.length ? await searchHrids(rest, signal) : [];
      const holders = new Map<string, number>();
      for (const e of elsewhere) holders.set(e.hrid, (holders.get(e.hrid) ?? 0) + 1);
      const ambiguous = rest.filter((h) => (holders.get(h) ?? 0) > 1);
      const entities = [
        ...here.values(),
        ...elsewhere.filter((e) => holders.get(e.hrid) === 1),
      ].sort((a, b) => hrids.indexOf(a.hrid) - hrids.indexOf(b.hrid));
      return { entities, ambiguous };
    },
  });
}

/** A label for an action's qualified name, or the name while they load (or if it's gone). */
export function actionLabel(actions: Action[] | undefined, name: string): string {
  return actions?.find((a) => a.name === name)?.label ?? name;
}

/** The plugin a qualified name is of: `iki/protein` for `iki/protein.compute_properties`. */
export function pluginOf(qualified: string): string {
  const dot = qualified.lastIndexOf(".");
  return dot < 0 ? "" : qualified.slice(0, dot);
}

/** “, from the iki/protein plugin” for an action a trigger or workflow of another plugin
 * runs (ADR 0298); nothing for its own plugin's. */
export function fromPlugin(action: string, caller: string): string {
  const plugin = pluginOf(action);
  return plugin && plugin !== caller ? `, from the ${plugin} plugin` : "";
}

/** A list of runs' address (ADR 0176): `?status=`, and across projects, `?project=`, a
 * project's slug. */
export interface RunsSearch {
  status?: RunStatus | undefined;
  project?: string | undefined;
}

export function validateRunsSearch(search: Record<string, unknown>): RunsSearch {
  const out: RunsSearch = {};
  if (typeof search["status"] === "string" && search["status"] in STATUS) {
    out.status = search["status"] as RunStatus;
  }
  if (
    typeof search["project"] === "string" &&
    /^[a-z0-9_][a-z0-9_-]{0,99}$/.test(search["project"])
  ) {
    out.project = search["project"];
  }
  return out;
}

/** A project's runs, or without one every run its reader can read, newest first, a page at
 * a time ("Show older"). */
export function projectRunsQuery(projectId: string | undefined, status: RunStatus | undefined) {
  return infiniteQueryOptions({
    queryKey: [...RUNS, "list", projectId ?? "all", status ?? "all"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/runs", {
          params: {
            query: {
              ...(projectId ? { project: projectId } : {}),
              limit: 25,
              ...(status ? { status } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** The workflows installed plugins provide (ADR 0079). */
export const workflowsQuery = queryOptions({
  queryKey: ["workflows"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(await iki.GET("/api/v1/workflows", { params: { query: page }, signal })),
    ),
  staleTime: 5 * 60_000,
});

/** Every installed trigger, and whether it's on in the project, as whom (ADR 0080). */
export function projectTriggersQuery(projectId: string) {
  return queryOptions({
    queryKey: [...RUNS, "triggers", projectId],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/projects/{project_id}/triggers", {
            params: { path: { project_id: projectId }, query: page },
            signal,
          }),
        ),
      ),
  });
}

/** What a project's triggers fired, newest first, a page at a time. */
/** A project's calculations (ADR 0310): whether each is on there, and how many of its
 * records wait to be worked out again. */
export function projectCalculationsQuery(projectId: string) {
  return queryOptions({
    queryKey: [...RUNS, "calculations", projectId],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/projects/{project_id}/calculations", {
            params: { path: { project_id: projectId }, query: page },
            signal,
          }),
        ),
      ),
  });
}

export function triggerFiringsQuery(projectId: string, trigger: string | undefined) {
  return infiniteQueryOptions({
    queryKey: [...RUNS, "list", "firings", projectId, trigger ?? "all"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/trigger-firings", {
          params: {
            path: { project_id: projectId },
            query: {
              limit: 25,
              ...(trigger ? { trigger } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** A project's workflow runs, newest first, a page at a time. */
export function projectWorkflowRunsQuery(projectId: string, status: WorkflowStatus | undefined) {
  return infiniteQueryOptions({
    queryKey: [...RUNS, "list", "workflows", projectId, status ?? "all"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/workflow-runs", {
          params: {
            query: {
              project: projectId,
              limit: 25,
              ...(status ? { status } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** By ID or HRID, as in the page's address. */
export function runQuery(ref: string) {
  return queryOptions({
    queryKey: [...RUNS, "one", ref.toUpperCase()],
    queryFn: async ({ signal }) =>
      unwrap(await iki.GET("/api/v1/runs/{ref}", { params: { path: { ref } }, signal })),
  });
}

/** A batch, by ID or HRID (BAT-000123). */
export function batchQuery(ref: string) {
  return queryOptions({
    queryKey: [...RUNS, "batch", ref.toUpperCase()],
    queryFn: async ({ signal }) =>
      unwrap(await iki.GET("/api/v1/batches/{ref}", { params: { path: { ref } }, signal })),
  });
}

/** A workflow run, by ID or HRID (WF-000123) (ADR 0079). */
export function workflowRunQuery(ref: string) {
  return queryOptions({
    queryKey: [...RUNS, "workflow", ref.toUpperCase()],
    queryFn: async ({ signal }) =>
      unwrap(await iki.GET("/api/v1/workflow-runs/{ref}", { params: { path: { ref } }, signal })),
  });
}

export const STEP_STATE: Record<StepState, string> = {
  waiting: "Waiting",
  awaiting_approval: "Awaiting approval",
  running: "Running",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
  skipped: "Skipped",
  declined: "Declined",
};

export const WORKFLOW_STATUS: Record<WorkflowStatus, string> = {
  running: "Running",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** An action's input as a field the entity form's inputs know: a reference, or a list of
 * them. */
export function inputField(input: ActionInput): FieldDef {
  return {
    role: null,
    role_label: null,
    assignment: false,
    assignment_field: null,
    assignment_states: [],
    name: input.name,
    label: input.label,
    description: input.description,
    type: input.cardinality === "many" ? "list" : "ref",
    items: input.cardinality === "many" ? "ref" : null,
    to: [input.type],
    plugin: "",
    required: !input.optional,
    immutable: false,
    computed: false,
    unique: false,
    detached: false,
    link: null,
    unit: null,
    unit_symbol: null,
    display_unit: null,
    display_unit_symbol: null,
    display_scale: null,
    display_offset: null,
    input_units: [],
    values: [],
    initial: null,
    states: [],
  };
}

/** A batch's runs, in the order it launched them, a page at a time. */
export function batchRunsQuery(ref: string, status?: RunStatus) {
  return infiniteQueryOptions({
    queryKey: [...RUNS, "list", "batch", ref.toUpperCase(), status ?? "all"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/runs", {
          params: {
            query: {
              batch: ref,
              limit: 100,
              ...(status ? { status } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** The rest of a run's effects, after those its answer lists (`effects_next_cursor`). */
export function moreEffectsQuery(ref: string, after: string) {
  return infiniteQueryOptions({
    queryKey: [...RUNS, "effects", ref.toUpperCase(), after],
    initialPageParam: after,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/runs/{ref}/effects", {
          params: { path: { ref }, query: { limit: 100, cursor: pageParam } },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function attemptsQuery(ref: string) {
  return queryOptions({
    queryKey: [...RUNS, "attempts", ref.toUpperCase()],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/runs/{ref}/attempts", {
            params: { path: { ref }, query: page },
            signal,
          }),
        ),
      ),
  });
}

export type Artifact = Schemas["RunArtifactOut"];

/** Files the run's command wrote that its action keeps (ADR 0068). */
export function artifactsQuery(ref: string) {
  return queryOptions({
    queryKey: [...RUNS, "artifacts", ref.toUpperCase()],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/runs/{ref}/artifacts", {
            params: { path: { ref }, query: page },
            signal,
          }),
        ),
      ),
  });
}

export function artifactDownloadUrl(ref: string, id: string): string {
  return `/api/v1/runs/${encodeURIComponent(ref)}/artifacts/${encodeURIComponent(id)}/content`;
}

/** Past this, the server counts a log's bytes but doesn't keep them. */
export const LOG_KEPT_BYTES = 16 * 1024 ** 2;

export async function readLog(ref: string, attempt: number, offset: number) {
  return unwrap(
    await iki.GET("/api/v1/runs/{ref}/attempts/{attempt}/log", {
      params: { path: { ref, attempt }, query: { offset } },
    }),
  );
}

export function logDownloadUrl(ref: string, attempt: number): string {
  return `/api/v1/runs/${encodeURIComponent(ref)}/attempts/${String(attempt)}/log.txt`;
}

export function runEventsUrl(ref: string): string {
  return `/api/v1/runs/${encodeURIComponent(ref)}/events`;
}

export function batchEventsUrl(ref: string): string {
  return `/api/v1/batches/${encodeURIComponent(ref)}/events`;
}

export function workflowEventsUrl(ref: string): string {
  return `/api/v1/workflow-runs/${encodeURIComponent(ref)}/events`;
}

function parse(event: MessageEvent<string>): Record<string, unknown> {
  try {
    const data: unknown = JSON.parse(event.data);
    return data && typeof data === "object" ? (data as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

/**
 * Keeps a run's page current while the run is going: one EventSource on the
 * run's events, signed in with the browser session.
 *
 * - `run` (its status, an attempt or progress changed) reads the run and its
 *   attempts again.
 * - `log` says how big an attempt's log is now; `onLog` fetches what's new.
 */
export function useRunUpdates(
  ref: string,
  enabled: boolean,
  onLog: (attempt: number, size: number) => void,
): void {
  const client = useQueryClient();
  const logged = useRef(onLog);
  useEffect(() => {
    logged.current = onLog;
  });
  useStream(
    runEventsUrl(ref),
    enabled,
    () =>
      Promise.all([
        client.invalidateQueries({ queryKey: runQuery(ref).queryKey }),
        client.invalidateQueries({ queryKey: attemptsQuery(ref).queryKey }),
      ]),
    (event, data) => {
      const attempt = data["attempt"];
      const size = data["size"];
      if (event === "log" && typeof attempt === "number" && typeof size === "number") {
        logged.current(attempt, size);
      }
    },
  );
}

/**
 * Keeps a batch's page current while its runs are going: each `run` event (one of its
 * runs started or ended) reads the batch and its runs again, at most every half second.
 */
export function useBatchUpdates(ref: string, enabled: boolean): void {
  const client = useQueryClient();
  const pending = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(
    () => () => {
      clearTimeout(pending.current);
    },
    [],
  );
  useStream(batchEventsUrl(ref), enabled, () => {
    // A pack's runs start and end together: one read for them all.
    pending.current ??= setTimeout(() => {
      pending.current = undefined;
      void Promise.all([
        client.invalidateQueries({ queryKey: batchQuery(ref).queryKey }),
        client.invalidateQueries({ queryKey: [...RUNS, "list", "batch", ref.toUpperCase()] }),
      ]);
    }, BATCH_REFRESH_MS);
    return Promise.resolve();
  });
}

/**
 * Keeps a workflow run's page current while it's going: each `workflow` event (it or one
 * of its steps changed) reads it again.
 */
export function useWorkflowUpdates(ref: string, enabled: boolean): void {
  const client = useQueryClient();
  useStream(
    workflowEventsUrl(ref),
    enabled,
    () => client.invalidateQueries({ queryKey: workflowRunQuery(ref).queryKey }),
    undefined,
    ["workflow"],
  );
}

/** How long a batch's page gathers news of its runs before reading them again. */
export const BATCH_REFRESH_MS = 500;

/**
 * One EventSource on `url` while `enabled`, signed in with the browser session.
 *
 * - `run` and `resync` call `refresh`; other events go to `onEvent`.
 * - Each `ready`, the first included, calls `refresh`. The page read what it
 *   shows before the stream listened, and a change in between comes as no
 *   event: a run that ended then would look as if it never did. Each later
 *   `ready` means the stream reconnected, and something may have been missed.
 * - Like the app's own stream, a tab hidden for a while closes it, one the
 *   server refused tries again later, and leaving the page closes it as the
 *   navigation begins, opening it again if the page stays or is back.
 */
export function useStream(
  url: string,
  enabled: boolean,
  refresh: () => Promise<unknown>,
  onEvent?: (event: string, data: Record<string, unknown>) => void,
  /** The events that call `refresh`, besides `resync`. */
  changes: readonly string[] = ["run"],
): void {
  const handlers = useRef({ refresh, onEvent });
  useEffect(() => {
    handlers.current = { refresh, onEvent };
  });
  // A string, so a new array each render doesn't open the stream again.
  const kinds = changes.join(" ");
  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") return;
    let source: EventSource | undefined;
    let hiddenTimer: ReturnType<typeof setTimeout> | undefined;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    const reread = () => void handlers.current.refresh();

    const close = () => {
      source?.close();
      source = undefined;
    };

    const open = () => {
      if (source || isSignedOut() || isLeaving()) return;
      const stream = new EventSource(url, { withCredentials: true });
      source = stream;
      stream.addEventListener("ready", reread);
      for (const change of kinds.split(" ")) stream.addEventListener(change, reread);
      stream.addEventListener("resync", reread);
      stream.addEventListener("log", (event: MessageEvent<string>) => {
        handlers.current.onEvent?.("log", parse(event));
      });
      stream.addEventListener("signed_out", () => {
        close();
        markSignedOut();
      });
      stream.addEventListener("error", () => {
        // CONNECTING: the browser is reconnecting by itself. CLOSED: it gave up.
        if (stream.readyState !== EventSource.CLOSED || source !== stream) return;
        close();
        retryTimer = setTimeout(open, REFUSED_RETRY_MS * (1 + Math.random() / 2));
      });
    };

    const onVisibility = () => {
      clearTimeout(hiddenTimer);
      if (document.visibilityState === "hidden") {
        hiddenTimer = setTimeout(close, HIDDEN_GRACE_MS);
      } else if (!source) {
        clearTimeout(retryTimer);
        open();
      }
    };

    const leave = () => {
      clearTimeout(hiddenTimer);
      clearTimeout(retryTimer);
      close();
    };
    const back = () => {
      if (document.visibilityState !== "hidden") open();
    };

    open();
    document.addEventListener("visibilitychange", onVisibility);
    const stopWatching = whileHere(leave, back);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      stopWatching();
      leave();
    };
  }, [url, enabled, kinds]);
}
