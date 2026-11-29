/**
 * A fake Iki API for component tests: answers by method and path, and records
 * what the app sent, so tests check the calls the pages make.
 */

import type { Schemas } from "@ikisci/sdk";
import core from "../../../server/src/iki_plugin_iki__core/manifest.json";

/** The test deployment uses the same generated declarations that ship with the server. */
export const CORE_FORMATS: Schemas["InstalledFormatOut"][] = Object.values(core.plugin.formats).map(
  (format) => {
    const [canonical] = format.media_types;
    if (!canonical) throw new Error(`Missing canonical media type for ${format.id}.`);
    return { ...format, canonical, parsers: [] };
  },
);

/** JSON to answer with, a Response, or a function of the request giving either. */
type Answer = unknown;

export interface Sent {
  method: string;
  path: string;
  query: URLSearchParams;
  body: unknown;
  headers: Headers;
}

let routes = new Map<string, Answer>();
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
  };
  sent.push(call);
  const route = routes.get(`${call.method} ${call.path}`);
  if (route === undefined) {
    return problem(404, "not_found", `No fake for ${call.method} ${call.path}`);
  }
  // An answer may be a promise, to hold a response back until a test lets it go.
  const value = typeof route === "function" ? await (route as (r: Sent) => unknown)(call) : route;
  return value instanceof Response ? value : respond(200, value);
};

// --- Fixtures --------------------------------------------------------------------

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
    registry: MAIN_REGISTRY,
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
