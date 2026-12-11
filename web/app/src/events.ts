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

import { iki, markSignedOut, NOTIFICATIONS, queryClient, unreadQuery } from "./api";
import { ENTITIES } from "./entities";
import { useEventStream } from "./event-stream";
import { WORK } from "./people";

export const EVENTS_URL = "/api/v1/events";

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
  const notification = (data: Record<string, unknown>) => {
    setUnread(data);
    void refresh();
  };
  useEventStream(
    EVENTS_URL,
    enabled,
    {
      ready: (data) => {
        notification(data);
        void refresh(WORK);
      },
      notification,
      notifications_read: notification,
      resync: (data) => {
        setUnread(data);
        void refresh(NOTIFICATIONS);
        void refresh(WORK);
      },
      // A signed entry was amended, or its addendum released (ADR 0361). Open drafts
      // have their own copy, so this refresh won't move what's being typed.
      notebook_amendment: () => void refresh(ENTITIES),
      work: () => void refresh(WORK),
    },
    async () => {
      const { response } = await iki.GET("/api/v1/me");
      if (response.status === 401) markSignedOut();
    },
  );
}
