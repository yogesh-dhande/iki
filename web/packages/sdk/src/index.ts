/**
 * TypeScript client for the Iki API (`/api/v1`).
 *
 * The types come from the server's OpenAPI document (`make client`), so a
 * request or response that doesn't match the server fails to compile.
 *
 * ```ts
 * const iki = createIkiClient({ accessToken: () => token });
 * const { data, error } = await iki.GET("/api/v1/projects", { params: { query: { member: true } } });
 * ```
 *
 * In Iki's own pages, the browser session signs requests in; pass
 * `csrfToken` so unsafe methods carry the page's CSRF token.
 */

import createClient, {
  type Client,
  defaultPathSerializer,
  type Middleware,
  type PathSerializer,
} from "openapi-fetch";

import { retryAfter, send, submissionKey, wait } from "./request.js";
import { posts } from "./posts.js";
import type { components, paths } from "./schema.js";
import { serviceAccount } from "./service.js";

export type { components, paths };
export { Unreachable } from "./request.js";

/** The API's request and response bodies, by schema name. */
export type Schemas = components["schemas"];

/** The REST API version this client speaks, matching the server's `/api/v1` prefix. */
export const API_VERSION = "v1";

/** An RFC 9457 problem: how every error under `/api/` is described (ADR 0027). It's the
 * OpenAPI document's `Problem`, a union discriminated by `code` (ADR 0290): narrow it with
 * {@link isProblem} to read the members a code carries. */
export type Problem = Schemas["Problem"] | ClientProblem;

/** A problem the client describes, where Iki answered with none: `unexpected_response`
 * for an answer that isn't a problem, such as a proxy's error page, with its status;
 * `network_error` (status 0) for no answer at all. */
export interface ClientProblem {
  type: "about:blank";
  title: string;
  status: number;
  detail: string;
  code: "unexpected_response" | "network_error";
  errors?: Schemas["ProblemError"][];
  request_id?: string;
}

/** Every code a problem may have. */
export type ProblemCode = Problem["code"];

/** The problem a code names, with the members it carries. */
export type ProblemOf<C extends ProblemCode> = Problem extends infer P
  ? P extends { code: infer K }
    ? C extends K
      ? Omit<P, "code"> & { code: C }
      : never
    : never
  : never;

/** A record a reassignment named that changed since it was read. */
export type StaleEntity = Schemas["StaleEntity"];

/** A lab list's option a reorder named that changed, came or went since it was read: a
 * revision is null where it wasn't, or isn't, in the list. */
export type StaleOption = Schemas["StaleOption"];

/** True when `value` has the shape of a problem the API answered with, and, given a
 * `code`, is that code's problem, whose members it then has:
 *
 * ```ts
 * if (isProblem(body, "scan_ambiguous")) choose(body.candidates);
 * ```
 */
export function isProblem(value: unknown): value is Problem;
export function isProblem<C extends ProblemCode>(value: unknown, code: C): value is ProblemOf<C>;
export function isProblem(value: unknown, code?: ProblemCode): boolean {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const candidate = value as Partial<Record<keyof Problem, unknown>>;
  return (
    typeof candidate.status === "number" &&
    typeof candidate.code === "string" &&
    typeof candidate.detail === "string" &&
    (code === undefined || candidate.code === code)
  );
}

/** An API call that answered with a problem. Its `problem` is the {@link Problem} union,
 * so `instanceof` gives a typed problem to narrow by `code`; {@link isApiError} with a
 * code narrows it in one step. */
export class ApiError extends Error {
  readonly problem: Problem;

  /** Seconds Iki asked the caller to wait before trying again. */
  readonly retryAfter: number | undefined;

  /** The `Idempotency-Key` the submission was sent with, if it had one: sending it again
   * with this key, after a 503 or `in_progress`, can't make it twice (ADR 0432). */
  readonly idempotencyKey: string | undefined;

  constructor(problem: Problem, response?: Response) {
    super(problem.detail);
    this.name = "ApiError";
    this.problem = problem;
    this.retryAfter = response && retryAfter(response);
    this.idempotencyKey = response && submissionKey(response);
  }

  get status(): number {
    return this.problem.status;
  }

  get code(): ProblemCode {
    return this.problem.code;
  }
}

/** An {@link ApiError} whose problem is a code's, with the members that code carries. */
export type ApiErrorOf<C extends ProblemCode> = ApiError & {
  readonly problem: ProblemOf<C>;
  readonly code: C;
};

/** Whether `error` is an API call's problem, and, given a `code`, that code's, whose
 * members its `problem` then has. */
export function isApiError(error: unknown): error is ApiError;
export function isApiError<C extends ProblemCode>(error: unknown, code: C): error is ApiErrorOf<C>;
export function isApiError(error: unknown, code?: ProblemCode): boolean {
  return error instanceof ApiError && (code === undefined || error.code === code);
}

/**
 * `If-Match` for the revision you read (ADR 0289): every change to something with a
 * revision sends it, so it can't overwrite a change made since.
 *
 * ```ts
 * await iki.PATCH("/api/v1/entities/{ref}", { params: { path: { ref }, header: ifMatch(7) }, body });
 * ```
 */
export function ifMatch(revision: number): { "If-Match": string } {
  if (!Number.isInteger(revision) || revision < 1) {
    throw new RangeError(`A revision is a positive whole number, not ${String(revision)}.`);
  }
  return { "If-Match": `"${String(revision)}"` };
}

/** `If-None-Match: *`, for a change made where you read nothing recorded (an amount's first
 * count). */
export function ifNoneMatchAny(): { "If-None-Match": "*" } {
  return { "If-None-Match": "*" };
}

/** Whether a change was refused because what it named changed since it was read (412
 * `stale`): nothing changed. Read it again, then decide. */
export function isStale(error: unknown): error is ApiErrorOf<"stale"> {
  return isApiError(error, "stale");
}

/** Whether a change was refused for not naming the revision it replaces (428
 * `precondition_required`). */
export function isPreconditionRequired(
  error: unknown,
): error is ApiErrorOf<"precondition_required"> {
  return isApiError(error, "precondition_required");
}

export interface ClientOptions {
  /** Where Iki is, such as `https://iki.example.com`. Empty means this page's origin. */
  baseUrl?: string;
  /** Service credentials for a server program. The issuer is the Iki deployment. */
  issuer?: string;
  clientId?: string;
  clientSecret?: string;
  /** Ask for a subset of the credential's scopes. */
  scopes?: readonly string[];
  /** An OAuth access token, for programs. */
  accessToken?: () => string | undefined | Promise<string | undefined>;
  /** The page's CSRF token, for Iki's own pages signed in with the session. */
  csrfToken?: () => string | undefined;
  /** Called for a deprecated operation, which stays through the first LTS line
   * shipping the notice. The path is the template in /api/v1/openapi.json. */
  onDeprecated?: (notice: {
    method: string;
    path: string;
    deprecation: string;
    sunset: string | null;
    link: string | null;
  }) => void;
  /** Set to false when the caller already schedules retries. */
  retry?: boolean;
  fetch?: typeof globalThis.fetch;
}

export type IkiClient = Client<paths>;

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const SIGNED_DOWNLOADS = new Set([
  "/api/v1/bundles/{export_id}/content",
  "/api/v1/files/{file_id}/content",
  "/api/v1/runs/{ref}/artifacts/{artifact_id}/content",
]);

/**
 * A name in a plugin, such as `iki/protein.Protein`, for a path: the `/` between its
 * namespace and the rest goes as it is (ADR 0113), as the API's own links write it.
 * Anything else is escaped whole, so it can't reach another endpoint.
 */
export function encodeName(name: string): string {
  const segments = name.split("/");
  if (segments.length === 2 && segments.every((s) => s !== "" && s !== "." && s !== "..")) {
    return segments.map(encodeURIComponent).join("/");
  }
  return encodeURIComponent(name);
}

/** The API's path params that are names in a plugin. */
const NAME_PARAMS = ["name"];

const serializePath: PathSerializer = (pathname, params) => {
  let path = pathname;
  for (const key of NAME_PARAMS) {
    const value = params[key];
    if (typeof value === "string") {
      path = path.replace(`{${key}}`, encodeName(value));
    }
  }
  return defaultPathSerializer(path, params);
};

export function createIkiClient(options: ClientOptions = {}): IkiClient {
  const service = serviceAccount(options);
  const transport = options.fetch ?? globalThis.fetch;
  const client = createClient<paths>({
    baseUrl: service?.issuer ?? options.baseUrl ?? "",
    pathSerializer: serializePath,
    credentials: service || options.accessToken ? "omit" : "same-origin",
    fetch: (request) => send(request, transport, service, options.retry),
  });
  const redirectedReads = new WeakSet<Request>();
  const sign: Middleware = {
    async onRequest({ request, schemaPath }) {
      if (
        request.method === "POST" &&
        posts.has(schemaPath) &&
        !request.headers.has("Idempotency-Key")
      ) {
        request.headers.set("Idempotency-Key", crypto.randomUUID());
      }
      const token = await options.accessToken?.();
      if (token) {
        request.headers.set("Authorization", `Bearer ${token}`);
      }
      const csrf = options.csrfToken?.();
      if (csrf && !SAFE_METHODS.has(request.method)) {
        request.headers.set("X-CSRFToken", csrf);
      }
      if (request.redirect !== "follow") return request;
      // The browser can enforce its page origin on every hop, including for a CSRF header.
      // Pages read cross-origin storage using /content-url, or navigate a download link.
      const page = (globalThis as { location?: { origin: string } }).location;
      if (page?.origin === new URL(request.url).origin) {
        return new Request(request, { mode: "same-origin" });
      }
      // Programs have no page origin. Inspect one read redirect where Fetch exposes it.
      // A browser calling another origin can't inspect Location on an opaque redirect.
      if (request.method === "GET" || request.method === "HEAD") {
        const read = new Request(request, { redirect: "manual" });
        redirectedReads.add(read);
        return read;
      }
      return new Request(request, { redirect: "error" });
    },
    async onResponse({ request, response, schemaPath, options: { fetch } }) {
      const deprecation = response.headers.get("Deprecation");
      if (deprecation !== null) {
        options.onDeprecated?.({
          method: request.method,
          path: schemaPath,
          deprecation,
          sunset: response.headers.get("Sunset"),
          link: response.headers.get("Link"),
        });
      }
      if (!redirectedReads.has(request)) return response;
      if (response.type === "opaqueredirect")
        throw new Error("Iki's redirect could not be checked.");
      const location = response.headers.get("Location");
      if (!location || ![301, 302, 303, 307, 308].includes(response.status)) return response;
      await response.body?.cancel();
      const origin = new URL(request.url);
      const next = new URL(location, origin);
      const download = request.method === "GET" && SIGNED_DOWNLOADS.has(schemaPath);
      if (
        !["http:", "https:"].includes(next.protocol) ||
        (origin.protocol === "https:" && next.protocol === "http:") ||
        next.username ||
        next.password ||
        (!download && next.origin !== origin.origin)
      )
        throw new Error("Iki returned an unsafe redirect.");
      // Storage reads use the raw transport so only Iki ever receives its token.
      const follow = service ? transport : fetch;
      return follow(
        new Request(next, {
          method: request.method,
          signal: request.signal,
          credentials: download ? "omit" : request.credentials,
          ...(download ? {} : { headers: request.headers }),
          redirect: "error",
        }),
      );
    },
  };
  client.use(sign);
  return client;
}

/**
 * The response's data, or an {@link ApiError} for its problem. Use it to turn
 * openapi-fetch's `{ data, error }` into a value or an exception:
 *
 * ```ts
 * const project = unwrap(await iki.GET("/api/v1/projects/{project_id}", …));
 * ```
 */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || !result.response.ok) {
    const problem: Problem = isProblem(result.error)
      ? result.error
      : {
          type: "about:blank",
          title: result.response.statusText || "Error",
          status: result.response.status,
          detail: `The server answered HTTP ${String(result.response.status)}.`,
          code: "unexpected_response",
        };
    throw new ApiError(problem, result.response);
  }
  return result.data as T;
}

/** Fetch one typed page at a time. The first cursor is null. Stop iterating to
 * leave later pages unread. A failed call throws the same ApiError as unwrap.
 *
 * ```ts
 * for await (const page of pages(cursor =>
 *   iki.GET("/api/v1/projects", { params: { query: { member: true, cursor } } })
 * )) console.log(page.items);
 * ```
 */
export async function* pages<Page extends { next_cursor: string | null }>(
  read: (cursor: string | null) => Promise<{ data?: Page; error?: unknown; response: Response }>,
): AsyncGenerator<Page> {
  let cursor: string | null = null;
  do {
    const page: Page = unwrap(await read(cursor));
    cursor = page.next_cursor;
    yield page;
  } while (cursor);
}

type Run = Schemas["RunOut"];
type RunReference = string | Pick<Run, "hrid" | "batch">;

const terminal: Record<Schemas["HookRunEnded"]["status"], true> = {
  succeeded: true,
  failed: true,
  cancelled: true,
  timed_out: true,
  rejected: true,
  declined: true,
};

/** A run ended without succeeding. Its details are available as `run`. */
export class RunFailed extends Error {
  constructor(readonly run: Run) {
    super(`${run.hrid} ${run.status}: ${run.error?.message ?? run.status}`);
    this.name = "RunFailed";
  }
}

/** Wait for the requested runs in input order, including duplicates. Pass the runs
 * from a batch launch to read each batch a page at a time. Bare IDs and HRIDs are
 * read individually. Set check to false to inspect unsuccessful runs, poll to the
 * maximum delay in seconds, and signal to AbortSignal.timeout(ms) for a deadline. */
export async function waitForRuns(
  client: IkiClient,
  runs: readonly RunReference[],
  {
    check = true,
    poll = 2,
    signal = new AbortController().signal,
  }: { check?: boolean; poll?: number; signal?: AbortSignal } = {},
): Promise<Run[]> {
  const refs = runs.map((run) => (typeof run === "string" ? run : run.hrid));
  const pending = new Map<string, string | undefined>(refs.map((ref) => [ref, undefined]));
  for (const run of runs) {
    if (typeof run !== "string" && run.batch) pending.set(run.hrid, run.batch.hrid);
  }
  const done = new Map<string, Run>();
  function observe(ref: string, run: Run) {
    if (Object.hasOwn(terminal, run.status)) {
      done.set(ref, run);
      pending.delete(ref);
    }
  }

  let delay = Math.min(1, poll);
  while (pending.size) {
    const groups = new Map<string | undefined, Set<string>>();
    for (const [ref, batch] of pending) {
      const wanted = groups.get(batch) ?? new Set<string>();
      wanted.add(ref);
      groups.set(batch, wanted);
    }
    for (const [batch, wanted] of groups) {
      if (batch === undefined) {
        for (const ref of wanted) {
          signal.throwIfAborted();
          const result = await client.GET("/api/v1/runs/{ref}", {
            params: { path: { ref } },
            signal,
          });
          observe(ref, unwrap(result));
        }
        continue;
      }
      const results = pages((cursor) => {
        signal.throwIfAborted();
        return client.GET("/api/v1/runs", {
          params: { query: { batch, limit: 100, cursor } },
          signal,
        });
      });
      for await (const page of results) {
        for (const run of page.items) {
          if (wanted.delete(run.hrid)) observe(run.hrid, run);
        }
        if (!wanted.size) break;
      }
      if (wanted.size) throw new Error(`Missing from batch ${batch}: ${[...wanted].join(", ")}.`);
    }
    if (pending.size) {
      await wait(delay, signal);
      delay = Math.min(delay * 1.5, poll);
    }
  }
  return refs.map((ref) => {
    const run = done.get(ref);
    if (!run) throw new Error(`Missing run ${ref}.`);
    if (check && run.status !== "succeeded") throw new RunFailed(run);
    return run;
  });
}
