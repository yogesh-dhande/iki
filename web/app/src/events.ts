/**
 * Live updates: one EventSource on `/api/v1/events` per tab, signed in with
 * the browser session. Events carry ids and counts, never content; they
 * update the bell's count and refresh the notification queries, and My work.
 *
 * - Each `ready`, the first included, refreshes the inbox and My work. Only
 *   from then on does every change come as an event: the page reads what it
 *   shows while the stream opens, and something sent in between is in
 *   `ready`'s count but comes as no event. The browser also reconnects by
 *   itself when a stream ends (server restarts end them, and each lasts at
 *   most 30 minutes), and something may have been missed meanwhile.
 * - `resync` says the server dropped events this tab hadn't read yet: the
 *   notifications and My work are read again, as on `ready`.
 * - A tab hidden for a while closes its stream and reopens it when shown, so
 *   background tabs don't hold a connection each.
 * - Leaving the page closes its stream as the navigation begins (page-reads.ts),
 *   not when the browser gets round to it: WebKit cuts a document's loads off
 *   before pagehide and logs a stream it cuts off as an error, and a page kept
 *   for going back to then holds no connection (a browser keeps a page that has
 *   one open less often). It opens again if the page stays or is back.
 * - If the server refuses the stream (too many tabs, or signed out), the
 *   browser stops; this checks who's signed in and tries again later.
 * - When the session has ended, the page says so (see `markSignedOut`) but
 *   stays, so nothing half typed is lost.
 */

import { useEffect } from "react";

import { iki, isSignedOut, markSignedOut, NOTIFICATIONS, queryClient, unreadQuery } from "./api";
import { ENTITIES } from "./entities";
import { isLeaving, whileHere } from "./page-reads";
import { WORK } from "./people";

export const EVENTS_URL = "/api/v1/events";
/** How long a hidden tab keeps its stream. */
export const HIDDEN_GRACE_MS = 5 * 60_000;
/** Before opening the stream again after the server refused it. */
export const REFUSED_RETRY_MS = 30_000;

function parse(event: MessageEvent<string>): Record<string, unknown> {
  try {
    const data: unknown = JSON.parse(event.data);
    return data && typeof data === "object" ? (data as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

function setUnread(data: Record<string, unknown>): void {
  const unread = data["unread"];
  if (typeof unread === "number") {
    queryClient.setQueryData(unreadQuery.queryKey, unread);
  }
}

/**
 * Fetches these queries again. A load still in flight was sent before what the
 * event announces, so it's cancelled, not waited on: otherwise TanStack Query
 * hands back that load when the query has no data yet (an inbox still opening),
 * and the new notification is missing until the next event.
 */
export async function refresh(
  queryKey: readonly unknown[] = [...NOTIFICATIONS, "list"],
): Promise<void> {
  await queryClient.cancelQueries({ queryKey });
  await queryClient.invalidateQueries({ queryKey });
}

/** Keeps a live-update stream open while the app is mounted. */
export function useLiveUpdates(enabled: boolean): void {
  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") return;
    let source: EventSource | undefined;
    let hiddenTimer: ReturnType<typeof setTimeout> | undefined;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;

    const close = () => {
      source?.close();
      source = undefined;
    };

    const open = () => {
      if (source || isSignedOut() || isLeaving()) return;
      const stream = new EventSource(EVENTS_URL, { withCredentials: true });
      source = stream;
      stream.addEventListener("ready", (event: MessageEvent<string>) => {
        setUnread(parse(event));
        void refresh();
        void refresh(WORK);
      });
      stream.addEventListener("notification", (event: MessageEvent<string>) => {
        setUnread(parse(event));
        void refresh();
      });
      stream.addEventListener("notifications_read", (event: MessageEvent<string>) => {
        setUnread(parse(event));
        void refresh();
      });
      stream.addEventListener("resync", (event: MessageEvent<string>) => {
        setUnread(parse(event));
        void refresh(NOTIFICATIONS);
        void refresh(WORK);
      });
      // A signed entry was amended, or its addendum released (ADR 0361): both versions'
      // links and which is the current conclusion, read again wherever records show. An
      // entry's own draft isn't: only writing in it changes it, and reading it again could
      // move what someone is typing.
      stream.addEventListener("notebook_amendment", () => {
        void queryClient.invalidateQueries({
          queryKey: ENTITIES,
          predicate: ({ queryKey: [, part, what] }) =>
            !(part === "notebook" && (what === "draft" || what === "edits")),
        });
      });
      // Someone's work changed (ADR 0122): My work, and the records on it, read again.
      stream.addEventListener("work", () => {
        void refresh(WORK);
      });
      stream.addEventListener("signed_out", () => {
        close();
        markSignedOut();
      });
      stream.addEventListener("error", () => {
        // CONNECTING: the browser is reconnecting by itself. CLOSED: it gave up.
        if (stream.readyState !== EventSource.CLOSED || source !== stream) return;
        close();
        void iki.GET("/api/v1/me").then(
          ({ response }) => {
            if (response.status === 401) {
              markSignedOut();
            } else {
              retryTimer = setTimeout(open, REFUSED_RETRY_MS * (1 + Math.random() / 2));
            }
          },
          () => {
            retryTimer = setTimeout(open, REFUSED_RETRY_MS * (1 + Math.random() / 2));
          },
        );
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
  }, [enabled]);
}
