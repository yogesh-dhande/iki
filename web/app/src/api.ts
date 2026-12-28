/**
 * The API, as the app uses it: one client signed in with the browser session,
 * and TanStack Query hooks for each resource.
 */

import {
  ApiError,
  createIkiClient,
  unwrap,
  type IkiClient,
  type Problem,
  type Schemas,
} from "@ikisci/sdk";
import {
  CancelledError,
  infiniteQueryOptions,
  QueryClient,
  queryOptions,
  useMutation,
  type DefaultError,
  type QueryExecuteOptions,
  type QueryKey,
} from "@tanstack/react-query";
import { useCallback } from "react";

import { BACKGROUND_HEADER, isIdle } from "./activity";
import { fetchPageRead, runPageQuery } from "./page-reads";

export type Me = Schemas["MeOut"];
export type Project = Schemas["ProjectOut"];
export type Member = Schemas["ProjectMemberOut"];
export type TeamRef = Schemas["TeamRef"];
export type Role = Schemas["ProjectRoleOut"];
export type RoleName = Role["name"];
export type LabRole = Schemas["LabRoleOut"];
export type LabRoleGrant = Schemas["LabRoleGrantOut"];
export type Notification = Schemas["NotificationOut"];
export type Webhook = Schemas["WebhookOut"];
export type WebhookCreated = Schemas["WebhookCreated"];
export type Delivery = Schemas["DeliveryOut"];
export type DeliverySummary = Schemas["DeliverySummary"];
export type PayloadVersion = Schemas["PayloadVersionOut"];
export type InventoryWebhook = Schemas["InventoryOut"];
export type WebhookScope = "project" | "org";

function csrfToken(): string | undefined {
  return document.querySelector<HTMLMetaElement>('meta[name="csrf-token"]')?.content;
}

export const iki: IkiClient = createIkiClient({
  baseUrl: window.location.origin,
  csrfToken,
  retry: false, // PageQueryClient schedules retries and restarts interrupted page reads.
  // Page data uses GET or HEAD, and stops when the page goes away (page-reads.ts). A query
  // that sends JSON selects fetchPageRead too. A write goes straight to the browser, so a
  // save in flight finishes after the page has gone, as does an independent operation such
  // as a download, which supplies its own fetch.
  fetch: (input, init) => {
    const method = init?.method ?? (input instanceof Request ? input.method : "GET");
    return method === "GET" || method === "HEAD"
      ? fetchPageRead(input, init)
      : globalThis.fetch(input, init);
  },
});

/** What each write refreshes (refreshes.ts): loaded with the first write, not with the app,
 * using keys shared with the pages' domain modules. */
let declared: Promise<typeof import("./refreshes").refreshesOf> | undefined;
function refreshesOf(): NonNullable<typeof declared> {
  declared ??= import("./refreshes").then(
    (loaded) => loaded.refreshesOf,
    (error: unknown) => {
      // Not loaded, as when the page is left while it loads: the next write tries again.
      declared = undefined;
      throw error;
    },
  );
  return declared;
}

const WRITES = new Set(["POST", "PUT", "PATCH", "DELETE"]);
let nextRefresh = 0;
/** Refreshes started and not yet done, in the order their writes were answered. */
const refreshing = new Map<number, Promise<unknown>>();

// A write that succeeded refreshes what it can make stale, wherever it shows, whoever made
// it: a page, a dialog, a plugin's component.
iki.use({
  onResponse({ request, response, schemaPath, params }) {
    if (!WRITES.has(request.method) || !response.ok) return;
    const id = nextRefresh++;
    const refreshed = refreshesOf().then(
      (of) => {
        const keys = of(request.method, schemaPath, params.path ?? {}) ?? [];
        return Promise.all(keys.map((queryKey) => queryClient.invalidateQueries({ queryKey })));
      },
      // The write was made: only refreshing what it changed was lost, which the page's next
      // read of it brings back.
      () => undefined,
    );
    refreshing.set(
      id,
      refreshed.finally(() => refreshing.delete(id)),
    );
  },
});

/**
 * Makes writes, then waits for what they refresh to be read again: a "Saved" message then
 * shows beside what was saved, not before it.
 */
export async function afterRefreshes<T>(write: () => Promise<T>): Promise<T> {
  const from = nextRefresh;
  const result = await write();
  await Promise.all([...refreshing].filter(([id]) => id >= from).map(([, done]) => done));
  return result;
}

// What the page asks for by itself doesn't keep the session open (ADR 0153).
iki.use({
  onRequest({ request }) {
    if (isIdle()) request.headers.set(BACKGROUND_HEADER, "1");
    return request;
  },
});

let signingIn = false;
let signedOut = false;
const signedOutListeners = new Set<() => void>();

/**
 * Found out in the background (the live-update stream, the bell's count) that
 * the session ended: say so, with a link to sign in, but don't leave the page,
 * which could hold something half typed.
 */
export function markSignedOut(): void {
  if (signedOut) return;
  signedOut = true;
  for (const listener of signedOutListeners) listener();
}

export function isSignedOut(): boolean {
  return signedOut;
}

export function onSignedOutChange(listener: () => void): () => void {
  signedOutListeners.add(listener);
  return () => {
    signedOutListeners.delete(listener);
  };
}

/** For tests. */
export function resetSignedOut(): void {
  signedOut = false;
  signingIn = false;
}

/** Where to sign in to come back to this page. */
export function signInUrl(): string {
  const next = window.location.pathname + window.location.search;
  return `/login/?next=${encodeURIComponent(next)}`;
}

/** Signed out (the session ended, or the person was deactivated): sign in again, then come back. */
export function signInAgain(): void {
  // Every failed query reports the 401; one navigation is enough.
  if (signingIn) return;
  signingIn = true;
  window.location.assign(signInUrl());
}

/** Each query's reads take its signal, so TanStack cancels one whose last observer leaves
 * (a form closes, a page is left). A caller still awaiting the same read, such as the next
 * route's loader, reads again instead of failing with the cancellation. */
class PageQueryClient extends QueryClient {
  override async query<
    TQueryFnData,
    TError = DefaultError,
    TData = TQueryFnData,
    TQueryData = TQueryFnData,
    TQueryKey extends QueryKey = QueryKey,
    TPageParam = never,
  >(
    options: QueryExecuteOptions<TQueryFnData, TError, TData, TQueryData, TQueryKey, TPageParam>,
  ): Promise<TData> {
    for (;;) {
      try {
        return await super.query(options);
      } catch (error) {
        if (!(error instanceof CancelledError && error.revert)) throw error;
      }
    }
  }
}

export const queryClient = new PageQueryClient({
  defaultOptions: {
    queries: {
      // TanStack passes ordinary and infinite query executions through this hook.
      persister: (read, context) =>
        runPageQuery(
          () => read(context),
          () => context.signal,
        ),
      staleTime: 30_000,
      retry: (failures, error) =>
        !(error instanceof ApiError && error.status < 500) && failures < 2,
    },
  },
});

queryClient.getQueryCache().subscribe((event) => {
  const error: unknown = event.query.state.error;
  if (error instanceof ApiError && error.status === 401) {
    if (event.query.meta?.["background"]) {
      markSignedOut();
    } else {
      signInAgain();
    }
  }
});

/** The query {@link everyPage} sends for each page: the largest page the API serves, from
 * the previous page's cursor. */
export interface EveryPageQuery {
  limit: number;
  cursor?: string;
}

/** The most items a page holds (ADR 0291): what {@link everyPage} asks for. */
const MOST_PER_PAGE = 100;

/**
 * Every item of a collection, each page fetched in turn by following `next_cursor`, for
 * a screen that needs the whole collection: a dropdown, a catalog of what's installed, an
 * admin table. `fetchPage` sends `page` as (part of) its request's query:
 *
 * ```ts
 * everyPage(async (page) => unwrap(await iki.GET("/api/v1/actions", { params: { query: page } })));
 * ```
 *
 * A list people browse open-ended reads a page at a time instead (`infiniteQueryOptions`,
 * "Show more"), as {@link projectPagesQuery} does.
 */
export async function everyPage<T>(
  fetchPage: (page: EveryPageQuery) => Promise<{ items: T[]; next_cursor?: string | null }>,
  cursor?: string,
): Promise<T[]> {
  const items: T[] = [];
  do {
    const page = await fetchPage(
      cursor ? { limit: MOST_PER_PAGE, cursor } : { limit: MOST_PER_PAGE },
    );
    items.push(...page.items);
    cursor = page.next_cursor ?? undefined;
  } while (cursor);
  return items;
}

const byName = <T extends { name: string }>(a: T, b: T) => a.name.localeCompare(b.name);

export const meQuery = queryOptions({
  queryKey: ["me"],
  queryFn: async ({ signal }) => unwrap(await iki.GET("/api/v1/me", { signal })),
  staleTime: 5 * 60_000,
});

export const rolesQuery = queryOptions({
  queryKey: ["project-roles"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(await iki.GET("/api/v1/project-roles", { params: { query: page }, signal })),
    ),
  staleTime: Infinity,
});

/** The lab roles installed plugins declare (ADR 0116); none unless a plugin declares some. */
export const labRolesQuery = queryOptions({
  queryKey: ["lab-roles"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(await iki.GET("/api/v1/lab-roles", { params: { query: page }, signal })),
    ),
  staleTime: Infinity,
});

/** Every project the reader can see, each page fetched in turn: for choosing one in a
 * form. Browsing them is a page at a time, with {@link projectPagesQuery}. */
export const projectsQuery = queryOptions({
  queryKey: ["projects"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(
        await iki.GET("/api/v1/projects", {
          params: { query: page },
          signal,
        }),
      ),
    ),
});

/** The projects the reader can see as people browse them, a page at a time ("Show
 * more"): archived ones last, then by team and name, in the server's order. `member` keeps
 * those they have a role in, and `archived: false` the active ones. */
export function projectPagesQuery(filter: { member?: boolean; archived?: boolean } = {}) {
  return infiniteQueryOptions({
    queryKey: ["projects", "pages", filter],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects", {
          params: {
            query: {
              sort: "name",
              limit: 50,
              ...filter,
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** Whether there are active projects the reader sees but has no role in, as an Org Admin
 * does: one row is enough to say so. */
export const othersProjectsQuery = queryOptions({
  queryKey: ["projects", "others"],
  queryFn: async ({ signal }) =>
    unwrap(
      await iki.GET("/api/v1/projects", {
        params: { query: { member: false, archived: false, limit: 1 } },
        signal,
      }),
    ).items.length > 0,
});

/** Whether the reader can see a project, by its slug: an empty list if not, rather than a
 * refusal, as a request's sides may each be a project the other can't open. */
export function seesProjectQuery(slug: string) {
  return queryOptions({
    queryKey: ["projects", "sees", slug],
    queryFn: async ({ signal }) =>
      unwrap(await iki.GET("/api/v1/projects", { params: { query: { slug, limit: 1 } }, signal }))
        .items.length > 0,
  });
}

/** One project, by ID: what a run, batch or workflow run says it's in. */
export function projectByIdQuery(id: string) {
  return queryOptions({
    queryKey: ["projects", "by-id", id],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}", {
          params: { path: { project_id: id } },
          signal,
        }),
      ),
  });
}

/** One project, by its slug. Its key says "by-slug": a slug is whatever people name a
 * project, so it mustn't share a place with the other answers kept under "projects". */
export function projectQuery(slug: string) {
  return queryOptions({
    queryKey: ["projects", "by-slug", slug],
    queryFn: async ({ signal }) => {
      const found = unwrap(
        await iki.GET("/api/v1/projects", { params: { query: { slug } }, signal }),
      );
      const project = found.items[0];
      if (!project) {
        throw new ApiError({
          type: "about:blank",
          title: "Not Found",
          status: 404,
          detail: "There’s no such project, or you can’t see it.",
          code: "not_found",
        });
      }
      return project;
    },
  });
}

export function membersQuery(projectId: string) {
  return queryOptions({
    queryKey: ["projects", projectId, "members"],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/projects/{project_id}/members", {
            params: {
              path: { project_id: projectId },
              query: page,
            },
            signal,
          }),
        ),
      ),
  });
}

export function grantableTeamsQuery(projectId: string) {
  return queryOptions({
    queryKey: ["projects", projectId, "grantable-teams"],
    queryFn: async ({ signal }) =>
      (
        await everyPage(async (page) =>
          unwrap(
            await iki.GET("/api/v1/projects/{project_id}/grantable-teams", {
              params: {
                path: { project_id: projectId },
                query: page,
              },
              signal,
            }),
          ),
        )
      ).sort(byName),
  });
}

export const creatableTeamsQuery = queryOptions({
  queryKey: ["teams", "can-create-projects"],
  queryFn: async ({ signal }) =>
    (
      await everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/teams", {
            params: {
              query: { can_create_projects: true, ...page },
            },
            signal,
          }),
        ),
      )
    ).sort(byName),
});

// --- Notifications ---------------------------------------------------------------

/** Every notification query: invalidated together when live updates say something changed. */
export const NOTIFICATIONS = ["notifications"] as const;

/** The header bell's count. Live updates keep it current (see events.ts). */
export const unreadQuery = queryOptions({
  queryKey: [...NOTIFICATIONS, "summary"],
  // On every page, refreshed in the background: a 401 here isn't the person's doing.
  meta: { background: true },
  queryFn: async ({ signal }) =>
    unwrap(await iki.GET("/api/v1/notifications/summary", { signal })).unread,
});

export type InboxFilter = "unread" | "all";

/** The inbox, newest first, a page at a time ("Show older"). */
export function inboxQuery(filter: InboxFilter) {
  return infiniteQueryOptions({
    queryKey: [...NOTIFICATIONS, "list", filter],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/notifications", {
          params: {
            query: {
              limit: 50,
              ...(filter === "unread" ? { unread: true } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export async function markNotification(id: string, read: boolean): Promise<Notification> {
  return unwrap(
    await iki.PATCH("/api/v1/notifications/{notification_id}", {
      params: { path: { notification_id: id } },
      body: { read },
    }),
  );
}

/** Marks read what arrived by `upTo` (the newest the person has seen). */
export async function markAllNotifications(upTo: string | undefined) {
  return unwrap(await iki.POST("/api/v1/notifications/read", { body: { up_to: upTo ?? null } }));
}

export type Watching = Schemas["WatchOut"];
export type WatchMode = Watching["mode"];
export type NotificationSettings = Schemas["SettingsOut"];
export type NotifyBy = Schemas["KindOut"]["delivery"];

export async function chooseWatch(ref: string, mode: WatchMode): Promise<Watching> {
  return unwrap(
    await iki.PUT("/api/v1/entities/{ref}/watch", { params: { path: { ref } }, body: { mode } }),
  );
}

/** How you're told of each kind of notification, everywhere and in single projects. */
export const notificationSettingsQuery = queryOptions({
  queryKey: [...NOTIFICATIONS, "settings"],
  meta: { background: true },
  queryFn: async ({ signal }) =>
    unwrap(await iki.GET("/api/v1/me/notification-settings", { signal })),
});

/** Chooses how you're told of kinds in one project; null follows your choice everywhere. */
export async function chooseInProject(
  project: string,
  choices: { kind: string; delivery: NotifyBy | null }[],
): Promise<NotificationSettings> {
  return unwrap(
    await iki.PATCH("/api/v1/me/notification-settings", {
      body: { projects: choices.map((c) => ({ project, ...c })) },
    }),
  );
}

// --- Teams -------------------------------------------------------------------------

/** Every read of teams (teams.ts): a roster change refreshes them all. */
export const TEAMS = ["teams"] as const;

// --- Webhooks ----------------------------------------------------------------------

export const WEBHOOKS = ["webhooks"] as const;

/** The events a webhook may choose, as one payload version describes them (the latest without one). */
export function webhookEventsQuery(scope: WebhookScope, payloadVersion?: number) {
  return queryOptions({
    queryKey: ["webhook-events", scope, payloadVersion ?? "latest"],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/webhook-events", {
            params: {
              query: {
                scope,
                ...(payloadVersion === undefined ? {} : { payload_version: payloadVersion }),
                ...page,
              },
            },
            signal,
          }),
        ),
      ),
    staleTime: Infinity,
  });
}

/** The payload versions Iki can send, oldest first: a webhook can move to any newer one. */
export const webhookPayloadVersionsQuery = queryOptions({
  queryKey: ["webhook-payload-versions"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(
        await iki.GET("/api/v1/webhook-payload-versions", { params: { query: page }, signal }),
      ),
    ),
  staleTime: Infinity,
});

export const webhookPolicyQuery = queryOptions({
  queryKey: [...WEBHOOKS, "policy"],
  queryFn: async ({ signal }) => unwrap(await iki.GET("/api/v1/webhook-policy", { signal })),
});

/** A project's webhooks, or the organization's (no project). */
export function webhooksQuery(projectId: string | undefined) {
  return queryOptions({
    queryKey: [...WEBHOOKS, "list", projectId ?? "org"],
    queryFn: ({ signal }) =>
      everyPage(async (page) => {
        return projectId
          ? unwrap(
              await iki.GET("/api/v1/projects/{project_id}/webhooks", {
                params: { path: { project_id: projectId }, query: page },
                signal,
              }),
            )
          : unwrap(await iki.GET("/api/v1/webhooks", { params: { query: page }, signal }));
      }),
  });
}

export const inventoryQuery = queryOptions({
  queryKey: [...WEBHOOKS, "inventory"],
  queryFn: ({ signal }) =>
    everyPage(async (page) =>
      unwrap(
        await iki.GET("/api/v1/project-webhooks", {
          params: { query: page },
          signal,
        }),
      ),
    ),
});

export function webhookQuery(webhookId: string) {
  return queryOptions({
    queryKey: [...WEBHOOKS, "one", webhookId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/webhooks/{webhook_id}", {
          params: { path: { webhook_id: webhookId } },
          signal,
        }),
      ),
  });
}

export function deliveriesQuery(webhookId: string) {
  return infiniteQueryOptions({
    queryKey: [...WEBHOOKS, "deliveries", webhookId],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/webhooks/{webhook_id}/deliveries", {
          params: {
            path: { webhook_id: webhookId },
            query: { limit: 25, ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function deliveryQuery(webhookId: string, deliveryId: string) {
  return queryOptions({
    queryKey: [...WEBHOOKS, "delivery", deliveryId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/webhooks/{webhook_id}/deliveries/{delivery_id}", {
          params: { path: { webhook_id: webhookId, delivery_id: deliveryId } },
          signal,
        }),
      ),
  });
}

/** Looks a person or service account up by email address, for adding them to a project. */
export async function findPerson(email: string) {
  const found = unwrap(
    await iki.GET("/api/v1/users", {
      // The membership change needs this person's ID before it can submit the PUT.
      fetch: globalThis.fetch,
      params: { query: { email: email.trim() } },
    }),
  );
  return found.items[0];
}

/** The problem an API call failed with, or a generic one for network errors. */
export function problemOf(error: unknown): Problem {
  if (error instanceof ApiError) {
    return error.problem;
  }
  return {
    type: "about:blank",
    title: "Network error",
    status: 0,
    detail: "Iki couldn’t be reached. Check your connection and try again.",
    code: "network_error",
  };
}

/** Field errors from a `validation_failed` problem, by body field name. */
export function fieldErrors(problem: Problem | undefined): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const error of problem?.errors ?? []) {
    const field = error.pointer?.replace(/^#\//, "") ?? error.parameter;
    if (field && !(field in errors)) {
      errors[field] = error.detail;
    }
  }
  return errors;
}

/** What to do once a mutation ends: after the queries it refreshes have refetched. */
export interface MutateCallbacks<TResult, TVariables> {
  onSuccess?: (result: TResult, variables: TVariables) => void;
  onError?: (error: ApiError, variables: TVariables) => void;
  /** Once it's answered, or failed in any way: after `onSuccess` or `onError`. */
  onSettled?: () => void;
}

/**
 * A mutation, which refreshes what its writes can make stale (refreshes.ts) before its
 * `onSuccess`.
 *
 * Its `mutate` calls back even if the component that called it has gone, as it
 * often has: the refreshed data can replace it (an approved run's banner, a
 * deleted row). TanStack Query's own `mutate` drops callbacks then, so a
 * "Saved" message would sometimes never show.
 */
export function useApiMutation<TVariables, TResult>(
  mutationFn: (variables: TVariables) => Promise<TResult>,
) {
  const mutation = useMutation<TResult, ApiError, TVariables>({
    mutationFn: (variables) => afterRefreshes(() => mutationFn(variables)),
    onError: (error) => {
      if (error instanceof ApiError && error.status === 401) {
        signInAgain();
      }
    },
  });
  const { mutateAsync } = mutation;
  const mutate = useCallback(
    (variables: TVariables, callbacks?: MutateCallbacks<TResult, TVariables>) => {
      void mutateAsync(variables)
        .then(
          (result) => callbacks?.onSuccess?.(result, variables),
          (error: unknown) => {
            // The mutation's state holds it too, for the component to show.
            if (error instanceof ApiError) callbacks?.onError?.(error, variables);
          },
        )
        .finally(() => callbacks?.onSettled?.());
    },
    [mutateAsync],
  );
  return { ...mutation, mutate };
}
