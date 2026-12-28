import { useInfiniteQuery } from "@tanstack/react-query";
import { Link, useNavigate, useRouter, useSearch } from "@tanstack/react-router";
import { Suspense, useRef, useState, type MouseEvent } from "react";

import {
  inboxQuery,
  markAllNotifications,
  markNotification,
  problemOf,
  useApiMutation,
  type InboxFilter,
  type Notification,
  afterRefreshes,
} from "../api";
import { replyFromNotification, type Picked, type Written } from "../comments";
import { lazyPart } from "../lazy-part";
import { usePageTitle } from "../layout";
import { Button, Loading, PageHeader, ProblemAlert, RelativeTime, useMessages } from "../ui";

// A mention's reply box (ADR 0362), loaded when Reply is pressed.
const CommentComposer = lazyPart(
  () => import("../comment-composer").then((m) => m.CommentComposer),
  "The reply box couldn’t load.",
);

export function Notifications() {
  usePageTitle("Notifications");
  const filter: InboxFilter = useSearch({ from: "/notifications" }).show ?? "all";
  const inbox = useInfiniteQuery(inboxQuery(filter));
  const items = inbox.data?.pages.flatMap((p) => p.items) ?? [];
  const { say } = useMessages();
  const markAll = useApiMutation((upTo: string | undefined) => markAllNotifications(upTo));
  const anyUnread = items.some((n) => !n.read_at);

  return (
    <>
      <PageHeader
        title="Notifications"
        actions={
          <div className="actions">
            {anyUnread ? (
              <Button
                busy={markAll.isPending}
                busyText="Marking…"
                onClick={() => {
                  // Only what's on screen: anything arriving meanwhile stays unread.
                  markAll.mutate(items[0]?.created_at, {
                    onSuccess: ({ marked }) => {
                      say(
                        `Marked ${String(marked)} notification${marked === 1 ? "" : "s"} as read.`,
                      );
                    },
                  });
                }}
              >
                Mark all as read
              </Button>
            ) : null}
            <a className="button button-quiet" href="/account/notifications/">
              Notification settings
            </a>
          </div>
        }
      />
      <nav className="tabs" aria-label="Show">
        <Link
          to="/notifications/"
          search={{}}
          activeOptions={{ includeSearch: true }}
          activeProps={{ "aria-current": "page" }}
        >
          All
        </Link>
        <Link
          to="/notifications/"
          search={{ show: "unread" }}
          activeOptions={{ includeSearch: true }}
          activeProps={{ "aria-current": "page" }}
        >
          Unread
        </Link>
      </nav>
      <ProblemAlert problem={markAll.error ? problemOf(markAll.error) : undefined} />
      {inbox.isPending ? (
        <Loading label="Loading your notifications…" />
      ) : inbox.isError ? (
        <ProblemAlert problem={problemOf(inbox.error)} />
      ) : items.length === 0 ? (
        <section className="card empty">
          {filter === "unread" ? (
            <p>You’re all caught up.</p>
          ) : (
            <>
              <h2>No notifications yet</h2>
              <p>
                You’ll hear here when someone adds you to a project or team, changes your role,
                needs your approval, or assigns you work, and when records you’re named in, or
                watch, change as their type says to tell you.
              </p>
            </>
          )}
        </section>
      ) : (
        <>
          <ul className="rows notifications">
            {items.map((notification) => (
              <NotificationRow key={notification.id} notification={notification} />
            ))}
          </ul>
          {inbox.hasNextPage ? (
            <p>
              <Button
                busy={inbox.isFetchingNextPage}
                busyText="Loading…"
                onClick={() => void inbox.fetchNextPage()}
              >
                Show older
              </Button>
            </p>
          ) : null}
        </>
      )}
    </>
  );
}

/** Whether the app shows this path itself, or the server renders it. */
function useIsAppPath(): (path: string) => boolean {
  const router = useRouter();
  return (path) => {
    const matches = router.matchRoutes(path);
    const last = matches[matches.length - 1];
    return Boolean(last && last.routeId !== "__root__");
  };
}

function NotificationRow({ notification }: { notification: Notification }) {
  const unread = !notification.read_at;
  const navigate = useNavigate();
  const isAppPath = useIsAppPath();
  const toggle = useApiMutation((read: boolean) => markNotification(notification.id, read));

  const go = () => {
    if (isAppPath(notification.path)) {
      // A path can have a query (a mention's thread): an href, which the router parses.
      void navigate({ href: notification.path });
    } else {
      window.location.assign(notification.path);
    }
  };

  const open = async (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
      // Opening it elsewhere (a new tab, say): this page stays, and it's read.
      if (unread) toggle.mutate(true);
      return;
    }
    event.preventDefault();
    if (unread) {
      // Marked read before leaving, so it's read when the person comes back.
      try {
        await afterRefreshes(() => markNotification(notification.id, true));
      } catch {
        // Opening it matters more; it stays unread.
      }
    }
    go();
  };

  const meta = [notification.project?.name, byline(notification)].filter(Boolean);
  // A mention: answered here, in its thread, without opening the record (ADR 0362).
  const replyable = notification.comment_thread ? notification.entities[0]?.id : undefined;
  const [replying, setReplying] = useState(false);
  const [notTold, setNotTold] = useState<string[]>([]);
  const replyButton = useRef<HTMLButtonElement>(null);
  // Several records told of together: the ones you can read now, each to open.
  const records = notification.count > 1 ? notification.entities : [];

  return (
    <li className={unread ? "row notification notification-unread" : "row notification"}>
      <div className="row-main">
        <span className="row-title">
          {unread ? <span className="unread-dot" aria-hidden="true" /> : null}
          {unread ? <span className="visually-hidden">Unread: </span> : null}
          {notification.path ? (
            <a href={notification.path} onClick={(event) => void open(event)}>
              {notification.title}
            </a>
          ) : (
            notification.title
          )}
        </span>
        {notification.body ? <span className="notification-body">{notification.body}</span> : null}
        {records.length ? (
          <ul className="notification-records" aria-label={`Records in: ${notification.title}`}>
            {records.map((record) => (
              <li key={record.id}>
                <Link to="/entities/$ref/" params={{ ref: record.id }}>
                  {record.hrid}
                </Link>
              </li>
            ))}
            {notification.count > records.length ? (
              <li className="muted">and {String(notification.count - records.length)} more</li>
            ) : null}
          </ul>
        ) : null}
        <span className="row-meta">
          {meta.length ? `${meta.join(" · ")} · ` : ""}
          <RelativeTime value={notification.created_at} />
        </span>
      </div>
      {toggle.error ? (
        <div className="row-problem">
          <ProblemAlert problem={problemOf(toggle.error)} />
        </div>
      ) : null}
      <div className="row-actions">
        {replyable ? (
          <button
            ref={replyButton}
            type="button"
            className="button button-quiet"
            aria-expanded={replying}
            aria-label={`Reply: ${notification.title}`}
            onClick={() => {
              setReplying(!replying);
            }}
          >
            Reply
          </button>
        ) : null}
        <Button
          variant="quiet"
          busy={toggle.isPending}
          onClick={() => {
            toggle.mutate(unread);
          }}
        >
          {unread ? "Mark read" : "Mark unread"}
          <span className="visually-hidden">: {notification.title}</span>
        </Button>
      </div>
      {replyable && replying ? (
        <div className="row-reply">
          <InboxReply
            notification={notification}
            record={replyable}
            onDone={(sent, names) => {
              setReplying(false);
              setNotTold(names);
              if (sent && unread) toggle.mutate(true);
              requestAnimationFrame(() => replyButton.current?.focus());
            }}
          />
        </div>
      ) : null}
      {notTold.length ? (
        <div className="row-reply alert alert-warning" role="status">
          <p>
            Your reply is posted. Not told: {notTold.join(", ")}. They can’t open the record, so
            they weren’t notified.
          </p>
        </div>
      ) : null}
    </li>
  );
}

/** Who caused it, as records name them (ADR 0072): "by Ada Lovelace, through Claude Code". */
export function byline(notification: Notification): string | undefined {
  if (!notification.actor) return undefined;
  const agent = notification.agent ? `, through ${notification.agent.name}` : "";
  return `by ${notification.actor.name}${agent}`;
}

/** A reply to a mention, from the inbox: in the thread the mention names, as any reply. */
function InboxReply({
  notification,
  record,
  onDone,
}: {
  notification: Notification;
  /** The record the thread is on, whose readers can be mentioned. */
  record: string;
  /** Sent or cancelled; sent, with whom it mentioned who weren't told. */
  onDone: (sent: boolean, notTold: string[]) => void;
}) {
  const { say } = useMessages();
  const reply = useApiMutation(({ written }: { written: Written; named: readonly Picked[] }) =>
    replyFromNotification(notification.id, written),
  );
  const problem = reply.error ? problemOf(reply.error) : undefined;
  const bodyError = problem?.errors?.find((e) => e.pointer === "#/body")?.detail;
  return (
    <>
      {bodyError ? null : <ProblemAlert problem={problem} />}
      <Suspense fallback={<Loading label="Opening the reply…" />}>
        <CommentComposer
          record={record}
          label={`Reply to: ${notification.title}`}
          submitLabel="Reply"
          busy={reply.isPending}
          error={bodyError}
          takeFocus
          onCancel={() => {
            onDone(false, []);
          }}
          onSubmit={(written, named) => {
            reply.mutate(
              { written, named },
              {
                onSuccess: (sent) => {
                  const notTold = (sent.unavailable_mentions ?? []).map(
                    (id) => named.find((p) => p.id === id)?.name ?? "Someone",
                  );
                  say("Reply posted in the thread.");
                  onDone(true, notTold);
                },
              },
            );
          }}
        />
      </Suspense>
    </>
  );
}
