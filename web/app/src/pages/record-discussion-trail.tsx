/**
 * A record's discussion on its Audit trail (ADR 0362), after its revisions: each thread
 * opened, each reply, edit and deletion, and each resolution, newest first, with the person
 * who acted, any agent acting for them, how, when (in UTC), the revision the thread is
 * pinned to, and the text of the version the event wrote. Narrowed to a person as the rest
 * of the trail is. Discussion isn't a revision: it changes nothing in the record and never
 * touches its signatures. The trail's CSV has it too.
 */

import { useInfiniteQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";

import { problemOf } from "../api";
import { commentAuditQuery, type CommentEvent } from "../comments";
import { apiRef, recordSearch, type Entity } from "../entities";
import { Button, buttonClass, ProblemAlert } from "../ui";
import { CommentBody } from "./record-discussion";
import { UtcTime, VIA } from "./revision-text";

const ACTIONS: Record<string, string> = {
  "comment.opened": "Started a thread",
  "comment.replied": "Replied",
  "comment.edited": "Edited a comment",
  "comment.deleted": "Deleted a comment",
  "comment.resolved": "Resolved a thread",
  "comment.reopened": "Reopened a thread",
};

const ANCHORS: Record<string, string> = {
  section: "on a block of the entry",
  observation: "on an observation in the entry",
};

/** What happened, in words: "Edited a comment (version 2)". */
export function discussionText(event: CommentEvent): string {
  const action = ACTIONS[event.action] ?? event.action;
  const where = event.anchor ? ANCHORS[event.anchor] : undefined;
  const version =
    event.message && event.version && event.version > 1 && event.action === "comment.edited"
      ? ` (version ${String(event.version)})`
      : "";
  return `${action}${version}${where ? `, ${where}` : ""}`;
}

export function DiscussionEvents({
  entity,
  person,
}: {
  entity: Entity;
  person: string | undefined;
}) {
  const events = useInfiniteQuery(commentAuditQuery(apiRef(entity), person));
  const items = events.data?.pages.flatMap((p) => p.items) ?? [];
  // Only where there's something to say: many records are never discussed.
  if (events.isPending || (events.isSuccess && items.length === 0)) return null;
  return (
    <section aria-labelledby="discussion-events-title" className="discussion-events">
      <div className="trail-heading">
        <h2 className="section-title" id="discussion-events-title">
          Discussion
        </h2>
      </div>
      <p className="muted">
        Comments aren’t revisions. Writing, editing, deleting or resolving one changes nothing in
        the record, and never touches its signatures. Each is kept here as it was written.
      </p>
      {events.error ? <ProblemAlert problem={problemOf(events.error)} /> : null}
      <ol className="folder-events discussion-event-list">
        {items.map((event) => (
          <li key={event.id} className="folder-event discussion-event">
            <span className="folder-event-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" focusable="false">
                <path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1.1-4.4A8 8 0 1 1 21 12z" />
              </svg>
            </span>
            <div className="discussion-event-body">
              <p className="row-title">
                {discussionText(event)} on revision {event.revision}
              </p>
              <p className="trail-meta">
                By {event.actor_name || event.actor_email || "someone no longer recorded"}
                {event.agent ? `, through ${event.agent.name}` : ""} · <UtcTime value={event.at} />{" "}
                · {VIA[event.via] ?? event.via}
              </p>
              {event.message ? (
                event.body === null ? (
                  <p className="comment-deleted">Its text was deleted here.</p>
                ) : (
                  <blockquote className="comment-quote">
                    <CommentBody body={event.body} mentions={[]} />
                  </blockquote>
                )
              ) : null}
              <Link
                className={buttonClass("quiet")}
                to="/entities/$ref/"
                params={{ ref: entity.hrid }}
                search={{ ...recordSearch(entity), comment_thread: event.thread }}
              >
                Open the thread
              </Link>
            </div>
          </li>
        ))}
      </ol>
      {events.hasNextPage ? (
        <div className="actions">
          <Button
            busy={events.isFetchingNextPage}
            busyText="Loading…"
            label="Show older discussion"
            onClick={() => void events.fetchNextPage()}
          >
            Show older
          </Button>
        </div>
      ) : null}
    </section>
  );
}
