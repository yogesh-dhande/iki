/**
 * A record's Discussion section (ADR 0362) on its Overview, as the page loads it: how many
 * threads are open, and a button to show them or start one. The threads themselves, and
 * everything done with them (record-discussion.tsx), load when someone opens the section:
 * with its button, a block's button, or a link to one of its threads (?comment_thread=), as a
 * notification or a search result is. Live updates start then too.
 */

import { useQuery } from "@tanstack/react-query";
import { useSearch } from "@tanstack/react-router";
import { Suspense, useId, useRef, useState } from "react";

import { problemOf } from "../api";
import { askDiscussion, threadsQuery, useDiscussionIntent } from "../comments";
import { apiRef, type Entity, type EntityType } from "../entities";
import { lazyPart } from "../lazy-part";
import { Loading, ProblemAlert } from "../ui";

const RecordDiscussion = lazyPart(
  () => import("./record-discussion").then((m) => m.RecordDiscussion),
  "The discussion couldn’t load.",
);

function count(n: number, one: string, many: string): string {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}

export function DiscussionSection({
  entity,
  type,
}: {
  entity: Entity;
  type: EntityType | undefined;
}) {
  const id = useId();
  const section = useRef<HTMLElement>(null);
  const threads = useQuery(threadsQuery(apiRef(entity)));
  const intent = useDiscussionIntent(entity.id);
  const { comment_thread: linked } = useSearch({ from: "/entities/$ref" });
  const [opened, setOpened] = useState(false);
  if (!opened && (intent ?? linked)) setOpened(true);
  const all = threads.data ?? [];
  const open = all.filter((t) => !t.resolved_at).length;
  const resolved = all.length - open;

  return (
    <section
      ref={section}
      className="card record-section discussion"
      aria-labelledby={`${id}-title`}
      id="discussion"
    >
      <div className="section-head discussion-head">
        <h2 className="section-title" id={`${id}-title`}>
          Discussion
          {open ? (
            <span className="discussion-count">
              {" "}
              <span className="visually-hidden">:</span> {count(open, "open", "open")}
            </span>
          ) : null}
        </h2>
        <p className="muted">
          Comments are kept beside the record, never in it: they don’t change its values, its
          revisions or its signatures. Each one is in its audit trail.
        </p>
      </div>
      {opened ? (
        <Suspense fallback={<Loading label="Opening the discussion…" />}>
          <RecordDiscussion entity={entity} type={type} section={section} />
        </Suspense>
      ) : threads.isPending ? (
        <Loading label="Loading the discussion…" />
      ) : threads.error ? (
        <ProblemAlert problem={problemOf(threads.error)} />
      ) : (
        <div className="discussion-start">
          <button
            type="button"
            className="button"
            onClick={() => {
              askDiscussion(
                entity.id,
                all.length ? { kind: "open" } : { kind: "start", at: { anchor: "record" } },
              );
            }}
          >
            {all.length ? "Show the discussion" : "Start a discussion"}
          </button>
          <span className="muted">
            {all.length
              ? [
                  open ? count(open, "open thread", "open threads") : null,
                  resolved ? count(resolved, "resolved thread", "resolved threads") : null,
                ]
                  .filter(Boolean)
                  .join(", ") + "."
              : "No comments yet. Ask a question, or mention a colleague who can read it."}
          </span>
        </div>
      )}
    </section>
  );
}
