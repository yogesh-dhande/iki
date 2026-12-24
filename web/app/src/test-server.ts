/**
 * A fake Iki API for component tests: answers by method and path, and records
 * what the app sent, so tests check the calls the pages make.
 */

import type { Schemas } from "@ikisci/sdk";
import { entityTabs } from "./components";
import core from "../../../server/src/iki_plugin_iki__core/manifest.json";

/** The test deployment uses the same generated declarations that ship with the server. */
export const CORE_FORMATS: Schemas["InstalledFormatOut"][] = Object.values(core.plugin.formats).map(
  (format) => {
    const [canonical] = format.media_types;
    if (!canonical) throw new Error(`Missing canonical media type for ${format.id}.`);
    return { ...format, canonical, parsers: [] };
  },
);

/** The chart's defaults: 100 GiB uploads, a 100 MiB scan limit, larger files refused, so
 * uploads are limited to what's scanned. */
export const UPLOAD_LIMITS: Schemas["UploadLimitsOut"] = {
  max_upload_bytes: 100 * 1024 * 1024,
  max_scan_bytes: 100 * 1024 * 1024,
  oversize_policy: "refuse",
};

/** JSON to answer with, a Response, or a function of the request giving either. */
type Answer = unknown;

export interface Sent {
  method: string;
  path: string;
  query: URLSearchParams;
  body: unknown;
  headers: Headers;
  /** Whether it's sent even if the page is left before it's answered. */
  keepalive: boolean;
  /** Aborted when the page gives up on it: an answer can refuse then, as fetch does. */
  signal: AbortSignal;
}

let routes = new Map<string, Answer>();
const recordsById = new Map<string, Schemas["EntityOut"]>();
export let sent: Sent[] = [];

/** Answers `METHOD /api/v1/path` with JSON (or a `respond()` for other statuses). */
export function answer(route: string, value: Answer): void {
  routes.set(route, value);
}

export function respond(status: number, body?: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": status >= 400 ? "application/problem+json" : "application/json",
    },
  });
}

export function problem(
  status: number,
  code: string,
  detail: string,
  errors?: { pointer?: string; parameter?: string; detail: string }[],
  /** More members, as RFC 9457 extensions. */
  extensions: Record<string, unknown> = {},
): Response {
  const title =
    { 409: "Conflict", 412: "Precondition Failed", 428: "Precondition Required" }[status] ??
    "Error";
  return respond(status, {
    type: "about:blank",
    title,
    status,
    code,
    detail,
    errors,
    ...extensions,
  });
}

/** Iki's answer to a change sent with an old revision in If-Match (ADR 0035): 412, "stale",
 * with the revision it's at now as its ETag. */
export function stale(current: number): Response {
  const response = problem(
    412,
    "stale",
    `Someone changed it since you read it: it’s at revision ${String(current)} now. ` +
      "Read it again, then make your change.",
  );
  response.headers.set("ETag", `"${String(current)}"`);
  return response;
}

export function resetApi(): void {
  routes = new Map();
  recordsById.clear();
  sent = [];
}

export function calls(method: string, path?: string): Sent[] {
  return sent.filter((s) => s.method === method && (path === undefined || s.path === path));
}

/** What a change sent: its body, with the If-Match it was made from, if any (ADR 0289). */
export function made(call: Sent): unknown {
  const tag = call.headers.get("If-Match");
  if (tag === null) return call.body;
  return { "If-Match": tag, ...(call.body as object | undefined) };
}

/** Existing component fixtures declare resource documents independently. Compose those
 * same fixtures for the page reads without recording extra HTTP requests. A test can
 * answer either page endpoint directly when it needs to control that response. */
async function fixture(call: Sent): Promise<unknown> {
  const route = routes.get(`${call.method} ${call.path}`);
  const value = typeof route === "function" ? await (route as (r: Sent) => unknown)(call) : route;
  if (value instanceof Response && value.ok) return value.clone().json();
  return value;
}

async function recordPageFixture(call: Sent, path: string): Promise<unknown> {
  const get = <T>(path: string, query = new URLSearchParams()) =>
    fixture({ ...call, path, query }) as Promise<T | undefined>;
  const project = call.query.get("project_slug");
  const selected = project
    ? await get<{ items: { id: string }[] }>(
        "/api/v1/projects",
        new URLSearchParams({ slug: project }),
      )
    : undefined;
  const query = new URLSearchParams();
  if (selected?.items[0]) query.set("project", selected.items[0].id);
  const record = await get<Schemas["EntityOut"] | Response>(path, query);
  if (!record || record instanceof Response) return record;
  recordsById.set(record.id, record);
  const ref = record.entry ? record.id : record.hrid;
  const related = `/api/v1/entities/${ref}`;
  const defaultLimit = new URLSearchParams({ limit: "100" });
  const [types, components, apps, watch, lineage, signatures, placements, projects, reviews] =
    await Promise.all([
      get<{ items: Schemas["EntityTypeOut"][] }>("/api/v1/entity-types", defaultLimit),
      get<{ items: Schemas["ComponentOut"][] }>("/api/v1/components", defaultLimit),
      get<{ items: Schemas["EntityAppOut"][] }>(
        `${related}/apps`,
        new URLSearchParams({ limit: "20" }),
      ),
      get<Schemas["WatchOut"]>(`/api/v1/entities/${record.id}/watch`),
      get<Schemas["GraphOut"]>(`${related}/graph`, new URLSearchParams({ up: "1", down: "1" })),
      get<Schemas["SignaturesOut"]>(
        `${related}/signatures`,
        new URLSearchParams({ verify: "false" }),
      ),
      get<{ items: Schemas["FolderMembership"][] }>(`${related}/folders`, defaultLimit),
      record.projects?.length
        ? get<{ items: Schemas["ProjectOut"][] }>("/api/v1/projects", defaultLimit)
        : undefined,
      get<Schemas["ReviewAssignmentsOut"]>(`/api/v1/entities/${record.id}/review-assignments`),
    ]);
  // A reviewed record's flow, as `GET …/flow` draws it for its pin.
  const procedure = record.values["review_procedure"];
  const flow = record.values["review_flow"];
  const reviewFlow =
    typeof procedure === "string" && typeof flow === "string"
      ? await get<Schemas["TypeFlowOut"]>(
          `/api/v1/entity-types/${record.type}/flow`,
          new URLSearchParams({
            ...(record.owner_project ? { project: record.owner_project.id } : {}),
            procedure,
            flow,
          }),
        )
      : undefined;
  const tabs = await Promise.all(
    entityTabs(record.type, types?.items ?? [], components?.items ?? []).map(async (tab) => {
      if (tab.slot.type === "iki/core.Entity") {
        const result = (await fixture({
          ...call,
          method: "POST",
          path: `/api/v1/components/${tab.component.name}/entities`,
          body: { home: false, entity: record.id, limit: 1 },
        })) as { items?: unknown[] } | undefined;
        if (result?.items?.length === 0) return null;
      }
      return { name: tab.component.name, label: tab.label };
    }),
  );
  return {
    record,
    type: types?.items.find((type) => type.name === record.type) ?? null,
    watch: watch ?? null,
    apps: apps?.items ?? [],
    components: tabs.filter((tab) => tab !== null),
    linked_count: lineage?.entities
      ? new Set(
          lineage.entities
            .filter((node) => node.at)
            .map((node) => `${node.hrid}|${String(node.at)}`),
        ).size
      : null,
    audit_count: record.revision + (record.entry?.revision ?? 0),
    lineage_preview: lineage?.entities
      ? {
          ...lineage,
          edges: lineage.edges.filter((edge) => edge.kind === "reference" && edge.field),
        }
      : null,
    signatures:
      signatures && !(signatures instanceof Response)
        ? signatures
        : { signatures: [], missing: [] },
    review_flow: reviewFlow && !(reviewFlow instanceof Response) ? reviewFlow : null,
    review_assignments:
      reviews && !(reviews instanceof Response) && reviews.stages.length ? reviews : null,
    filing: {
      placements: placements?.items ?? [],
      projects: (record.projects ?? []).filter((ref) =>
        projects?.items.some(
          (project) => project.id === ref.id && project.can.edit && !project.archived,
        ),
      ),
    },
  } satisfies Schemas["RecordPageOut"];
}

async function recordOverviewFixture(
  call: Sent,
  id: string,
): Promise<Schemas["RecordOverviewOut"]> {
  const record = recordsById.get(id);
  const ref = record?.entry ? record.id : (record?.hrid ?? id);
  const lookup = (suffix: string) =>
    fixture({ ...call, path: `/api/v1/entities/${ref}/${suffix}` });
  type Overview = Schemas["RecordOverviewOut"];
  const collection = async <K extends "projects" | "origins" | "makings" | "bundles">(
    suffix: K,
  ): Promise<Overview[K]> => {
    type Item = Overview[K]["items"][number];
    const found = (await lookup(suffix)) as
      { items: Item[]; next_cursor: string | null } | Item[] | undefined;
    return (Array.isArray(found) ? page(found) : found?.items ? found : page([])) as Overview[K];
  };
  const entry = record?.entry
    ? ((await fixture({ ...call, path: `/api/v1/entries/${record.entry.id}` })) as
        Schemas["EntryOut"] | undefined)
    : undefined;
  const provenance = (await lookup("provenance")) as
    Schemas["RecordOverviewOut"]["provenance"] | Response | undefined;
  return {
    provenance: provenance && !(provenance instanceof Response) ? provenance : {},
    projects: await collection("projects"),
    origins: await collection("origins"),
    makings: await collection("makings"),
    bundles: await collection("bundles"),
    entry_records: entry?.records ?? [],
    // As the record's own list answers, where a test gives one.
    mentioned_in: await (async () => {
      const found = (await fixture({
        ...call,
        path: `/api/v1/notebook-references/${record?.id ?? id}/mentioned-in`,
      })) as Overview["mentioned_in"] | Overview["mentioned_in"]["items"] | undefined;
      return Array.isArray(found) ? page(found) : found?.items ? found : page([]);
    })(),
    sent_in: await (async () => {
      const found = (await lookup("request-lines")) as Overview["sent_in"] | undefined;
      return found?.items ? found : { ...page([]), refs: {} };
    })(),
  };
}

function resourceFixture(call: Sent) {
  return <T>(path: string, query = new URLSearchParams()) =>
    fixture({ ...call, path, query }) as Promise<T | undefined>;
}

async function projectPageFixture(call: Sent, slug: string): Promise<unknown> {
  const get = resourceFixture(call);
  const found = await get<{ items: Schemas["ProjectOut"][] }>(
    "/api/v1/projects",
    new URLSearchParams({ slug }),
  );
  const project = found?.items.find((item) => item.slug === slug);
  if (!project) return undefined;
  const path = `/api/v1/projects/${project.id}`;
  const scope = new URLSearchParams({ project: project.id });
  const [roles, members, counts, intake, services, types, settings] = await Promise.all([
    get<{ items: Schemas["ProjectRoleOut"][] }>("/api/v1/project-roles"),
    get<{ items: Schemas["ProjectMemberOut"][] }>(`${path}/members`),
    get<Schemas["CountsOut"] | Response>("/api/v1/entities/counts", scope),
    get<Schemas["IntakeOut"]>(`${path}/intake`),
    get<{ items: Schemas["ProjectRef"][] }>(`${path}/sent-to`),
    get<{ items: Schemas["EntityTypeOut"][] }>("/api/v1/entity-types"),
    get<Schemas["SettingsOut"]>("/api/v1/me/notification-settings"),
  ]);
  const requestTypes = types?.items.filter((type) => type.request) ?? [];
  const countsByRequest =
    (counts instanceof Response ? undefined : counts)?.types.filter((row) =>
      requestTypes.some((type) => type.name === row.type),
    ) ?? [];
  const findRequests = async (field: string, type?: string) => {
    const result = (await fixture({
      ...call,
      path: "/api/v1/entities/search",
      method: "POST",
      body: {
        project: project.id,
        where: { field, op: "eq", value: project.id },
        limit: 1,
        exact_type: false,
        ...(type ? { type } : {}),
      },
    })) as { items?: Schemas["EntityOut"][] } | undefined;
    return (
      result?.items?.some((row) =>
        requestTypes.some((candidate) => candidate.name === row.type),
      ) === true
    );
  };
  const queued = requestTypes.length > 0 && (await findRequests("sent_to"));
  const owned = await Promise.all(
    requestTypes.map((type) => findRequests("owner_project", type.name)),
  );
  const grants = members?.items ?? [];
  return {
    project,
    role: roles?.items.find((item) => item.name === project.my_role) ?? null,
    member_count: grants.length,
    has_admin: grants.some((item) => item.role === "admin"),
    members_preview: grants.slice(0, 12),
    counts: counts && !(counts instanceof Response) ? counts : null,
    request_count: countsByRequest.some((row) => row.count === null)
      ? null
      : countsByRequest.reduce((sum, row) => sum + (row.count ?? 0), 0),
    intake: intake ?? null,
    receives_requests: queued || Boolean(intake?.types.length),
    sends_requests: owned.includes(true) || Boolean(services?.items.length),
    has_stock: types?.items.some((type) => type.name === "iki/reagents.StockItem") === true,
    can_choose_notifications: settings?.kinds.some((kind) => kind.per_project) === true,
  } satisfies Schemas["ProjectPageOut"];
}

async function projectOverviewFixture(
  call: Sent,
  id: string,
): Promise<Schemas["ProjectOverviewOut"]> {
  const get = resourceFixture(call);
  const path = `/api/v1/projects/${id}`;
  const [changes, dashboard, workflows, triggers, webhooks, costs, components] = await Promise.all([
    get<{ items: Schemas["ProjectChangeOut"][] }>(
      `${path}/changes`,
      new URLSearchParams({ limit: "8" }),
    ),
    get<Schemas["DashboardOut"]>(`${path}/dashboard`),
    get<{ items: unknown[] }>("/api/v1/workflows"),
    get<{ items: { enabled: boolean }[] }>(`${path}/triggers`),
    get<{ items: unknown[] }>(`${path}/webhooks`),
    get<Schemas["ProjectCostSummaryOut"]>(`${path}/costs`),
    get<{ items: Schemas["ComponentOut"][] }>("/api/v1/components"),
  ]);
  return {
    changes: changes?.items ?? [],
    dashboard: dashboard ?? { app: null, set_by: null, set_at: null },
    automation: {
      workflows: workflows?.items.length ?? 0,
      triggers: triggers?.items.length ?? 0,
      triggers_on: triggers?.items.filter((item) => item.enabled).length ?? 0,
      webhooks: webhooks?.items.length ?? null,
    },
    costs: costs ?? { since: "", until: "", by: "action", groups: [], totals: [], budget: null },
    has_plugin_panels:
      components?.items.some((item) => item.slots.some((slot) => slot.slot === "project.page")) ===
      true,
  };
}

async function projectRecordsFixture(
  call: Sent,
  id: string,
): Promise<Schemas["ProjectRecordsOut"]> {
  const get = resourceFixture(call);
  const [types, views, searches, services] = await Promise.all([
    get<{ items: Schemas["EntityTypeOut"][] }>("/api/v1/entity-types"),
    get<{ items: Schemas["ComponentOut"][] }>("/api/v1/components"),
    get<{ items: Schemas["SavedSearchOut"][] }>(
      "/api/v1/saved-searches",
      new URLSearchParams({ project: id, limit: "100" }),
    ),
    get<{ items: Schemas["ProjectRef"][] }>(`/api/v1/projects/${id}/sent-to`),
  ]);
  return {
    types: types?.items ?? [],
    views: views?.items ?? [],
    saved_searches: searches?.items ?? [],
    sent_to: services?.items ?? [],
  };
}

async function runPageFixture(call: Sent, ref: string): Promise<unknown> {
  const get = resourceFixture(call);
  const base = `/api/v1/runs/${ref}`;
  const run = await get<Schemas["RunOut"] | Response>(base);
  if (!run || run instanceof Response) return run;
  const path = `/api/v1/runs/${run.hrid}`;
  const [owner, actions, attempts, artifacts] = await Promise.all([
    get<Schemas["ProjectRef"]>(`/api/v1/projects/${run.project}`),
    get<{ items: Schemas["ActionOut"][] }>("/api/v1/actions"),
    get<Schemas["RunPageOut"]["attempts"]>(`${path}/attempts`),
    get<Schemas["RunPageOut"]["artifacts"]>(`${path}/artifacts`),
  ]);
  return {
    run,
    project: owner ?? project({ id: run.project }),
    action: actions?.items.find((action) => action.name === run.action) ?? null,
    attempts: attempts ?? page([]),
    artifacts: artifacts ?? page([]),
  };
}

const composedFixtures = [
  [
    /^\/api\/v1\/entities\/([^/]+)\/page$/,
    (call: Sent, ref: string) => recordPageFixture(call, `/api/v1/entities/${ref}`),
  ],
  [/^\/api\/v1\/entities\/([^/]+)\/overview$/, recordOverviewFixture],
  [/^\/api\/v1\/projects\/([^/]+)\/page$/, projectPageFixture],
  [/^\/api\/v1\/projects\/([^/]+)\/overview$/, projectOverviewFixture],
  [/^\/api\/v1\/projects\/([^/]+)\/records-page$/, projectRecordsFixture],
  [/^\/api\/v1\/projects\/([^/]+)\/notification-policy$/, () => page([])],
  [/^\/api\/v1\/runs\/([^/]+)\/page$/, runPageFixture],
  // The zones pickers offer, and the one new projects start in (DA-S-5), unless a test
  // says otherwise.
  [/^\/api\/v1\/(time-zones)$/, () => ({ zones: TIME_ZONES })],
  [/^\/api\/v1\/deployment\/(calendar)$/, () => ({ time_zone: "America/Los_Angeles" })],
  // Every record has a discussion, empty until a test says otherwise (ADR 0362).
  [/^\/api\/v1\/entities\/([^/]+)\/comment-threads$/, () => page([])],
  [/^\/api\/v1\/entities\/([^/]+)\/comment-audit$/, () => page([])],
  // Made here, with nothing from another deployment, until a test says otherwise (ADR 0378).
  [/^\/api\/v1\/entities\/([^/]+)\/imported-history$/, () => page([])],
  // Nothing done at the bench from an entry's steps, until a test says otherwise (ADR 0335).
  [/^\/api\/v1\/notebook-entries\/([^/]+)\/step-work$/, () => ({ ...page([]), refs: {} })],
] as const;

export const serverFetch: typeof fetch = async (input, init) => {
  const request = new Request(input, init);
  const url = new URL(request.url);
  const text = request.method === "GET" ? "" : await request.text();
  const call: Sent = {
    method: request.method,
    path: url.pathname,
    query: url.searchParams,
    body: text ? (JSON.parse(text) as unknown) : undefined,
    headers: request.headers,
    keepalive: request.keepalive,
    signal: request.signal,
  };
  sent.push(call);
  const route = routes.get(`${call.method} ${call.path}`);
  if (route === undefined) {
    if (call.method === "GET") {
      for (const [pattern, build] of composedFixtures) {
        const ref = pattern.exec(call.path)?.[1];
        if (!ref) continue;
        const generated = await build(call, ref);
        if (generated instanceof Response) return generated;
        if (generated !== undefined) return respond(200, generated);
      }
    }
    return problem(404, "not_found", `No fake for ${call.method} ${call.path}`);
  }
  // An answer may be a promise, to hold a response back until a test lets it go.
  const value = typeof route === "function" ? await (route as (r: Sent) => unknown)(call) : route;
  return value instanceof Response ? value : respond(200, value);
};

// --- Fixtures --------------------------------------------------------------------

/** Some of the zones the server offers, in its order: UTC, then by name. */
export const TIME_ZONES = [
  "UTC",
  "America/Los_Angeles",
  "America/New_York",
  "Asia/Kolkata",
  "Asia/Tokyo",
  "Europe/Berlin",
  "Europe/London",
];

export const CLEAN_SCAN: Schemas["FileScanOut"] = {
  state: "clean",
  usable: true,
  reason: "",
  scanner: "fixture",
  signature_version: "1",
  scanned_at: "2026-11-11T09:00:00Z",
  decision_id: "00000000-0000-7000-8000-0000000d0001",
  released: false,
};

export const ME: Schemas["MeOut"] = {
  id: "00000000-0000-7000-8000-000000000001",
  email: "rosalind@example.com",
  name: "Rosalind Franklin",
  kind: "person",
  active: true,
  imported_from: "",
  agent: null,
  delegation: null,
  org_roles: [],
  can: {
    manage_quarantine: false,
    manage_org: false,
    read_audit: false,
    create_projects: true,
    manage_webhooks: false,
    read_costs: false,
    manage_compute: false,
  },
};

export const TEAM: Schemas["TeamRef"] = {
  id: "00000000-0000-7000-8000-0000000000aa",
  name: "Structural Biology",
  slug: "structural-biology",
};

export const ROLES: Schemas["ProjectRoleOut"][] = [
  { name: "viewer", label: "Viewer", description: "Sees everything in the project." },
  { name: "editor", label: "Editor", description: "Also changes entities and views." },
  { name: "runner", label: "Runner", description: "Also starts runs." },
  { name: "admin", label: "Admin", description: "Also manages members and settings." },
];

/** The deployment's default registry (ADR 0115). */
export const MAIN_REGISTRY: Schemas["RegistryRef"] = {
  id: "00000000-0000-7000-8000-0000000000r1",
  name: "Main",
  slug: "main",
};

export function project(overrides: Partial<Schemas["ProjectOut"]> = {}): Schemas["ProjectOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000p1",
    name: "Kinase Atlas",
    slug: "kinase-atlas",
    description: "",
    team: TEAM,
    archived: false,
    allow_sharing: true,
    time_zone: "America/Los_Angeles",
    registry: MAIN_REGISTRY,
    regulated: false,
    regulated_changed_by: null,
    regulated_changed_at: null,
    created_at: "2026-03-14T09:00:00Z",
    my_role: "admin",
    my_lab_roles: [],
    can: {
      read: true,
      edit: true,
      manage: true,
      manage_members: true,
      manage_webhooks: true,
      export: true,
      import_bundles: false,
      change_registry: false,
      change_regulated: false,
      run: ["self_hosted", "backend", "container", "vm"],
    },
    ...overrides,
  };
}

export function page<T>(items: T[]): { items: T[]; next_cursor: null } {
  return { items, next_cursor: null };
}

/**
 * A lab list's options as the API pages them (ADR 0270): the active ones, or with
 * `archived` every one; only those named by `id` or `hrid` (whatever became of them),
 * whose label or code has `q` in it, or whose label or code is `exact`, in any case;
 * `limit` at a time from `cursor`, a position here.
 */
export function optionPage<
  T extends { id: string; hrid: string; label: string; code: string; archived: boolean },
>(
  every: readonly (T & { superseded_by?: unknown })[],
  query: URLSearchParams,
): { items: T[]; next_cursor: string | null } {
  const ids = query.getAll("id");
  const hrids = query.getAll("hrid");
  const named = ids.length > 0 || hrids.length > 0;
  const q = (query.get("q") ?? "").trim().toLocaleLowerCase();
  const exact = query.get("exact")?.trim().toLocaleLowerCase();
  const found = every.filter(
    (o) =>
      (named || query.get("archived") === "true" || (!o.archived && !o.superseded_by)) &&
      (!ids.length || ids.includes(o.id)) &&
      (!hrids.length || hrids.includes(o.hrid)) &&
      (!q || o.label.toLocaleLowerCase().includes(q) || o.code.toLocaleLowerCase().includes(q)) &&
      (exact === undefined ||
        o.label.toLocaleLowerCase() === exact ||
        o.code.toLocaleLowerCase() === exact),
  );
  const limit = Number(query.get("limit") ?? "50");
  const from = Number(query.get("cursor") ?? "0");
  const items = found.slice(from, from + limit);
  return { items, next_cursor: from + limit < found.length ? String(from + limit) : null };
}

/** The calls every page makes. */
export function signedIn(me: Partial<Schemas["MeOut"]> = {}): void {
  answer("GET /api/v1/me", { ...ME, ...me });
  answer("GET /api/v1/project-roles", page(ROLES));
  answer("GET /api/v1/lab-roles", page([]));
  answer("GET /api/v1/notifications/summary", { unread: 0 });
}

export function notification(
  overrides: Partial<Schemas["NotificationOut"]> = {},
): Schemas["NotificationOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000n1",
    kind: "project.added",
    title: "Maurice Wilkins added you to Kinase Atlas as Editor",
    body: "",
    path: "/projects/kinase-atlas/",
    project: {
      id: "00000000-0000-7000-8000-0000000000p1",
      name: "Kinase Atlas",
      slug: "kinase-atlas",
    },
    actor: { id: "00000000-0000-7000-8000-000000000002", name: "Maurice Wilkins" },
    agent: null,
    kind_label: "Added to a project",
    count: 1,
    records: [],
    created_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    read_at: null,
    ...overrides,
  };
}

/** A stand-in for the browser's EventSource: tests send it events. */
export class FakeEventSource extends EventTarget {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static opened: FakeEventSource[] = [];
  readyState = FakeEventSource.OPEN;

  constructor(
    readonly url: string,
    readonly init?: EventSourceInit,
  ) {
    super();
    FakeEventSource.opened.push(this);
  }

  /** The stream the app has open now. */
  static current(): FakeEventSource | undefined {
    return FakeEventSource.opened.filter((s) => s.readyState !== FakeEventSource.CLOSED).at(-1);
  }

  send(event: string, data: unknown): void {
    this.dispatchEvent(new MessageEvent(event, { data: JSON.stringify(data) }));
  }

  /** The server refused the stream or went away for good. */
  fail(): void {
    this.readyState = FakeEventSource.CLOSED;
    this.dispatchEvent(new Event("error"));
  }

  close(): void {
    this.readyState = FakeEventSource.CLOSED;
  }
}

export function webhook(overrides: Partial<Schemas["WebhookOut"]> = {}): Schemas["WebhookOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000w1",
    scope: "project",
    project: {
      id: "00000000-0000-7000-8000-0000000000p1",
      name: "Kinase Atlas",
      slug: "kinase-atlas",
    },
    url: "https://eln.example.com/hooks/iki",
    description: "Our ELN",
    events: ["project.updated", "project.member_added"],
    active: true,
    disabled_reason: "",
    failing_since: null,
    rotation_ends_at: null,
    last_delivery: { event: "ping", status: "succeeded", created_at: "2026-03-14T09:00:00Z" },
    created_by: { id: ME.id, name: ME.name },
    created_at: "2026-03-14T09:00:00Z",
    ...overrides,
  };
}

export function delivery(overrides: Partial<Schemas["DeliveryOut"]> = {}): Schemas["DeliveryOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000d1",
    message_id: "msg_2dQ8Zx",
    event: "project.updated",
    status: "failed",
    attempts: [
      { at: "2026-03-14T09:00:00Z", status_code: 503, error: "", duration_ms: 41 },
      {
        at: "2026-03-14T09:00:05Z",
        status_code: null,
        error: "Timed out after 15 seconds.",
        duration_ms: 15000,
      },
    ],
    payload: { type: "project.updated", data: { project: { name: "Kinase Atlas" } } },
    redelivered_by: null,
    created_at: "2026-03-14T09:00:00Z",
    finished_at: "2026-03-14T09:00:20Z",
    ...overrides,
  };
}

export const WEBHOOK_EVENTS: Schemas["EventTypeOut"][] = [
  { type: "project.updated", description: "Someone renames or redescribes the project." },
  { type: "project.member_added", description: "Someone adds a person or team." },
];
