/**
 * A record's Discussion (ADR 0362), on its Overview: threads on the record, on a block of a
 * notebook entry or on an observation in one of its result tables, each pinned to the
 * revision its author read, and saying so once the record has moved on. People reply,
 * mention colleagues who can read it, edit and delete their own messages (an edit keeps
 * the earlier text in the message's history; a deletion leaves an attributed note), and
 * resolve and reopen threads, as GitHub's review conversations do.
 *
 * Discussion sits beside the record: nothing here changes its values, its revisions or its
 * signatures, and every comment is in its audit trail and its inspection copies.
 *
 * Focus: starting a thread puts it in the new comment's box; sending it moves focus to the
 * thread it made; cancelling gives it back to the button that started it. Opening a thread
 * from a notification, a search or a block's button scrolls to it and focuses its heading.
 * Resolving a thread moves focus to the next open one, or to the resolved threads' toggle.
 */

import { isStale } from "@ikisci/sdk";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useEffect, useId, useRef, useState, type RefObject } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";

import { meQuery, problemOf, useApiMutation } from "../api";
import { CommentComposer, type ComposerHandle } from "../comment-composer";
import {
  anchorChoices,
  anchorKey,
  anchorLabel,
  bodyOf,
  bodyPieces,
  COMMENTS,
  deleteMessage,
  editMessage,
  historyQuery,
  messagesQuery,
  openThread,
  replyTo,
  setResolved,
  threadsQuery,
  settleDiscussionIntent,
  useDiscussionIntent,
  type Anchor,
  type CommentMessage,
  type CommentThread,
  type Picked,
  type Written,
} from "../comments";
import { apiRef, recordSearch, revisionQuery, type Entity } from "../entities";
import { useEventStream } from "../event-stream";
import { isNotebookType, sameContent, type ServerBlock } from "../notebook";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";
import { Button, ConfirmDialog, Loading, ProblemAlert, RelativeTime, useMessages } from "../ui";
import { useRecordAddress } from "./entity-header";
import { UtcTime } from "./revision-text";
import type { EntityType } from "../entities";

/** Someone the server didn't tell, by name, as the person who mentioned them picked them. */
interface NotTold {
  thread: string;
  names: string[];
}

function plural(n: number, one: string, many: string): string {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}

/** The people an answer says weren't told, by the names they were picked by. */
function notToldNames(unavailable: readonly string[], named: readonly Picked[]): string[] {
  return unavailable.map((id) => named.find((p) => p.id === id)?.name ?? "Someone");
}

/** Focuses an element, scrolling it to the middle of the screen first. */
function bringIntoView(el: HTMLElement | null): void {
  if (!el) return;
  el.scrollIntoView({ block: "center" });
  el.focus({ preventScroll: true });
}

/** The section's threads and what's done with them, below its heading (discussion-section.tsx),
 * once someone opens it: `section` is the section they're in. */
export function RecordDiscussion({
  entity,
  type,
  section,
}: {
  entity: Entity;
  type: EntityType | undefined;
  section: RefObject<HTMLElement | null>;
}) {
  const ref = apiRef(entity);
  const id = useId();
  const client = useQueryClient();
  const threads = useQuery(threadsQuery(ref));
  const me = useQuery(meQuery).data;
  const { say } = useMessages();
  const navigate = useNavigate();
  const address = useRecordAddress();
  const { comment_thread: linked } = useSearch({ from: "/entities/$ref" });
  // Someone else's comment, reply or resolution on this record: read it again.
  const refresh = () => void client.invalidateQueries({ queryKey: COMMENTS });
  useEventStream(`/api/v1/entities/${encodeURIComponent(ref)}/comment-events`, true, {
    ready: refresh,
    resync: refresh,
    comments: refresh,
  });
  const notebook = isNotebookType(type);
  const current = bodyOf(entity.values);
  const all = threads.data ?? [];
  const open = all.filter((t) => !t.resolved_at);
  const resolved = all.filter((t) => t.resolved_at);
  const [showResolved, setShowResolved] = useState(false);
  // The threads whose conversation is shown though they're resolved.
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  const [starting, setStarting] = useState<{ at: Anchor } | null>(null);
  const [notTold, setNotTold] = useState<NotTold | null>(null);
  // A thread to focus once it's shown: one just made, linked, or asked for.
  const [focusing, setFocusingState] = useState<{ thread: string; seq: number } | null>(null);
  const setFocusing = (thread: string) => {
    setFocusingState((was) => ({ thread, seq: (was?.seq ?? 0) + 1 }));
  };
  // The last focusing done: each is done once, when its thread is shown.
  const focused = useRef(0);
  const startButton = useRef<HTMLButtonElement>(null);
  const resolvedToggle = useRef<HTMLButtonElement>(null);

  // Each pinned revision a thread on a block is about, other than the current one, for
  // what that block said then.
  const pins = [
    ...new Set(
      all
        .filter((t) => t.anchor !== "record" && t.revision !== entity.revision)
        .map((t) => t.revision),
    ),
  ];
  const pinned = useQueries({
    queries: pins.map((n) => ({ ...revisionQuery(ref, n), enabled: notebook })),
  });
  const bodyAt = (n: number): readonly ServerBlock[] | undefined =>
    n === entity.revision ? current : bodyOf(pinned[pins.indexOf(n)]?.data?.values);

  // A block's button asked: start a thread there, or show its threads.
  const intent = useDiscussionIntent(entity.id);
  const [seenIntent, setSeenIntent] = useState(0);
  useEffect(() => {
    if (intent) settleDiscussionIntent(entity.id, intent.seq);
  }, [intent, entity.id]);
  if (intent && intent.seq !== seenIntent) {
    setSeenIntent(intent.seq);
    if (intent.kind === "start") {
      setStarting({ at: intent.at });
    } else if (intent.kind === "open") {
      // Opened from the section's button, which shows only with threads: the first one.
      const first = open[0] ?? resolved[0];
      if (first) {
        if (first.resolved_at) {
          setShowResolved(true);
          setExpanded((was) => new Set([...was, first.id]));
        }
        setFocusing(first.id);
      }
    } else {
      const first =
        open.find((t) => t.block_id === intent.block) ??
        resolved.find((t) => t.block_id === intent.block);
      if (first) {
        if (first.resolved_at) {
          setShowResolved(true);
          setExpanded((was) => new Set([...was, first.id]));
        }
        setFocusing(first.id);
      }
    }
  }

  // A link to one of its threads (?comment_thread=): shown, once its threads are read.
  const [linkHandled, setLinkHandled] = useState<string | null>(null);
  const missing = Boolean(linked && threads.isSuccess && !all.some((t) => t.id === linked));
  if (linked && threads.isSuccess && linkHandled !== linked) {
    setLinkHandled(linked);
    const found = all.find((t) => t.id === linked);
    if (found) {
      if (found.resolved_at) {
        setShowResolved(true);
        setExpanded((was) => new Set([...was, found.id]));
      }
      setFocusing(found.id);
    }
  }

  useEffect(() => {
    if (!focusing || focused.current === focusing.seq) return;
    const heading = document.getElementById(`thread-${focusing.thread}`);
    if (!heading) return;
    focused.current = focusing.seq;
    bringIntoView(heading);
  });

  // The composer opened by a block's button: in view, its box focused (takeFocus).
  useEffect(() => {
    if (starting) section.current?.scrollIntoView({ block: "start" });
  }, [starting, section]);

  // Focus for the resolved threads' toggle, which may not be shown yet.
  const toggleNext = useRef(false);
  useEffect(() => {
    if (!toggleNext.current || !resolvedToggle.current) return;
    toggleNext.current = false;
    resolvedToggle.current.focus();
  });

  const resolvedNow = (thread: CommentThread) => {
    // Its conversation folds into the resolved threads: focus goes to the next open one.
    const index = open.findIndex((t) => t.id === thread.id);
    const next = open[index + 1] ?? open[index - 1];
    if (next && next.id !== thread.id) {
      setFocusing(next.id);
    } else {
      // Once the threads are read again, which shows the resolved threads' toggle.
      toggleNext.current = true;
    }
    setExpanded((was) => {
      const left = new Set(was);
      left.delete(thread.id);
      return left;
    });
    say(showResolved ? "Thread resolved." : "Thread resolved. It’s under resolved threads.");
  };

  return (
    <>
      {missing ? (
        <div className="alert alert-warning" role="note">
          <p>
            The thread you followed isn’t here: it may have been on a record you can no longer read.{" "}
            <button
              type="button"
              className="button button-quiet"
              onClick={() => {
                void navigate({
                  to: "/entities/$ref/",
                  params: address.params,
                  search: address.search,
                  replace: true,
                });
              }}
            >
              Dismiss
            </button>
          </p>
        </div>
      ) : null}
      {threads.isPending ? <Loading label="Loading the discussion…" /> : null}
      {threads.error ? <ProblemAlert problem={problemOf(threads.error)} /> : null}
      {starting ? (
        <NewThread
          entity={entity}
          notebook={notebook}
          at={starting.at}
          onCancel={() => {
            setStarting(null);
            requestAnimationFrame(() => startButton.current?.focus());
          }}
          onOpened={(thread, named) => {
            setStarting(null);
            setFocusing(thread.id);
            setNotTold(
              (thread.unavailable_mentions ?? []).length
                ? {
                    thread: thread.id,
                    names: notToldNames(thread.unavailable_mentions ?? [], named),
                  }
                : null,
            );
            say("Comment posted.");
          }}
        />
      ) : threads.isPending ? null : (
        // Once its threads are read, so it doesn't move under a press as they come.
        <div className="discussion-start">
          <button
            ref={startButton}
            type="button"
            className="button"
            onClick={() => {
              setStarting({ at: { anchor: "record" } });
            }}
          >
            {all.length ? "Start a new thread" : "Start a discussion"}
          </button>
          {threads.isSuccess && !all.length ? (
            <span className="muted">
              No comments yet. Ask a question, or mention a colleague who can read it.
            </span>
          ) : null}
        </div>
      )}
      {open.length ? (
        <ol className="comment-threads" aria-label="Open threads">
          {open.map((thread) => (
            <ThreadCard
              key={thread.id}
              thread={thread}
              entity={entity}
              me={me?.id}
              pinnedBody={bodyAt(thread.revision)}
              currentBody={current}
              expanded
              notTold={notTold?.thread === thread.id ? notTold.names : null}
              onNotTold={(names) => {
                setNotTold(names.length ? { thread: thread.id, names } : null);
              }}
              onResolved={() => {
                resolvedNow(thread);
              }}
              onReopened={() => undefined}
            />
          ))}
        </ol>
      ) : null}
      {resolved.length ? (
        <div className="comment-resolved">
          <button
            ref={resolvedToggle}
            type="button"
            className="button button-quiet"
            aria-expanded={showResolved}
            aria-controls={`${id}-resolved`}
            onClick={() => {
              setShowResolved(!showResolved);
            }}
          >
            {showResolved ? "Hide" : "Show"}{" "}
            {plural(resolved.length, "resolved thread", "resolved threads")}
          </button>
          <ol
            className="comment-threads"
            id={`${id}-resolved`}
            aria-label="Resolved threads"
            hidden={!showResolved}
          >
            {showResolved
              ? resolved.map((thread) => (
                  <ThreadCard
                    key={thread.id}
                    thread={thread}
                    entity={entity}
                    me={me?.id}
                    pinnedBody={bodyAt(thread.revision)}
                    currentBody={current}
                    expanded={expanded.has(thread.id)}
                    onExpand={(show) => {
                      setExpanded((was) => {
                        const next = new Set(was);
                        if (show) next.add(thread.id);
                        else next.delete(thread.id);
                        return next;
                      });
                    }}
                    notTold={null}
                    onNotTold={() => undefined}
                    onResolved={() => undefined}
                    onReopened={() => {
                      setFocusing(thread.id);
                      say("Thread reopened.");
                    }}
                  />
                ))
              : null}
          </ol>
        </div>
      ) : null}
    </>
  );
}

// --- A new thread -------------------------------------------------------------------------

function NewThread({
  entity,
  notebook,
  at,
  onCancel,
  onOpened,
}: {
  entity: Entity;
  notebook: boolean;
  at: Anchor;
  onCancel: () => void;
  onOpened: (thread: CommentThread, named: readonly Picked[]) => void;
}) {
  const id = useId();
  const ref = apiRef(entity);
  // The revision it's on: the one shown when it opened, until the writer moves it on.
  const [pin, setPin] = useState({ revision: entity.revision, body: bodyOf(entity.values) });
  const choices = notebook ? anchorChoices(pin.body) : [];
  const [chosen, setChosen] = useState(() => {
    const key = anchorKey(at);
    return choices.some((c) => c.key === key) ? key : "record";
  });
  const choice = choices.find((c) => c.key === chosen);
  const target: Anchor = choice
    ? {
        anchor: choice.anchor,
        ...(choice.block_id ? { block_id: choice.block_id } : {}),
        ...(choice.row_id ? { row_id: choice.row_id } : {}),
      }
    : { anchor: "record" };
  const opened = useApiMutation(({ written }: { written: Written; named: readonly Picked[] }) =>
    openThread(ref, pin.revision, target, written),
  );
  const moved = entity.revision !== pin.revision;
  const problem = opened.error ? problemOf(opened.error) : undefined;
  const bodyError = problem?.errors?.find((e) => e.pointer === "#/body")?.detail;
  return (
    <div className="comment-new" role="group" aria-labelledby={`${id}-title`}>
      <h3 className="comment-new-title" id={`${id}-title`}>
        New thread on revision {pin.revision}
      </h3>
      {notebook && choices.length > 1 ? (
        <div className="field comment-anchor">
          <label htmlFor={`${id}-on`}>On</label>
          <select
            id={`${id}-on`}
            value={chosen}
            onChange={(event) => {
              setChosen(event.target.value);
            }}
          >
            {choices.map((c) => (
              <option key={c.key} value={c.key}>
                {c.label}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      {bodyError ? null : <ProblemAlert problem={problem} />}
      <CommentComposer
        record={ref}
        label="Your comment"
        submitLabel="Comment"
        busy={opened.isPending}
        takeFocus
        error={bodyError}
        describedBy={`${id}-pin`}
        onCancel={onCancel}
        onSubmit={(written, named) => {
          opened.mutate(
            { written, named },
            {
              onSuccess: (thread) => {
                onOpened(thread, named);
              },
            },
          );
        }}
      >
        <p className="comment-pin-note muted" id={`${id}-pin`}>
          {notebook
            ? `It’s on revision ${String(pin.revision)}, as you read it: changes written since and not yet in a revision aren’t in it.`
            : `It’s on revision ${String(pin.revision)}, as you read it.`}
        </p>
        {moved ? (
          <div className="alert alert-warning comment-moved" role="note">
            <p>
              The record is at revision {entity.revision} now. Your comment stays on revision{" "}
              {pin.revision}, which you read, unless you move it.
            </p>
            <Button
              variant="quiet"
              onClick={() => {
                const body = bodyOf(entity.values);
                setPin({ revision: entity.revision, body });
                if (!anchorChoices(body).some((c) => c.key === chosen)) setChosen("record");
              }}
            >
              Comment on revision {entity.revision} instead
            </Button>
          </div>
        ) : null}
      </CommentComposer>
    </div>
  );
}

// --- A thread -----------------------------------------------------------------------------

/** Where a thread's anchor is now, beside the revision it's pinned to. */
function PinNote({
  thread,
  entity,
  pinnedBody,
  currentBody,
}: {
  thread: CommentThread;
  entity: Entity;
  pinnedBody: readonly ServerBlock[] | undefined;
  currentBody: readonly ServerBlock[];
}) {
  const movedOn = thread.current_revision !== thread.revision;
  const anchored = thread.anchor !== "record" && thread.block_id;
  let where: string | null = null;
  if (anchored && movedOn) {
    if (!thread.current_position) {
      where = `It’s no longer in revision ${String(thread.current_revision)}.`;
    } else if (pinnedBody) {
      const was = pinnedBody.find((b) => b.block_id === thread.block_id);
      const now = currentBody.find((b) => b.block_id === thread.block_id);
      if (was && now && !sameContent(was, now)) {
        where = `It’s changed since: revision ${String(thread.current_revision)} reads differently.`;
      }
    }
  }
  const number = String(thread.revision);
  return (
    <p className="comment-pin">
      <span>
        On revision {thread.revision}
        {movedOn ? (
          <>
            . <strong>The record is at revision {thread.current_revision} now.</strong>
          </>
        ) : (
          ", the current one."
        )}
      </span>
      {where ? <span> {where}</span> : null}{" "}
      {movedOn ? (
        <Link
          to="/entities/$ref/revisions/$number/"
          params={{ ref: entity.hrid, number }}
          search={recordSearch(entity)}
        >
          Open revision {thread.revision}
        </Link>
      ) : null}
    </p>
  );
}

function ThreadCard({
  thread,
  entity,
  me,
  pinnedBody,
  currentBody,
  expanded,
  onExpand,
  notTold,
  onNotTold,
  onResolved,
  onReopened,
}: {
  thread: CommentThread;
  entity: Entity;
  me: string | undefined;
  pinnedBody: readonly ServerBlock[] | undefined;
  currentBody: readonly ServerBlock[];
  expanded: boolean;
  onExpand?: (show: boolean) => void;
  notTold: string[] | null;
  onNotTold: (names: string[]) => void;
  onResolved: () => void;
  onReopened: () => void;
}) {
  const ref = apiRef(entity);
  const { say } = useMessages();
  const replyBox = useRef<ComposerHandle>(null);
  const messages = useQuery({ ...messagesQuery(thread.id), enabled: expanded });
  const isResolved = Boolean(thread.resolved_at);
  const reply = useApiMutation(({ written }: { written: Written; named: readonly Picked[] }) =>
    replyTo(thread.id, written),
  );
  const state = useApiMutation(({ header, resolved }: { header: IfMatch; resolved: boolean }) =>
    setResolved(thread.id, header, resolved),
  );
  const threadsKey = threadsQuery(ref).queryKey;
  const live = { ...thread, revision: thread.version };
  const revisioned = useRevisioned(live, { error: state.error, refresh: threadsKey });
  const label = anchorLabel(thread, pinnedBody);
  const inEntry = thread.anchor !== "record" && thread.block_id && thread.current_position;
  const stateProblem = revisioned.changed
    ? changedProblem(
        isResolved
          ? "Someone resolved it meanwhile: it’s shown as it is now."
          : "Someone reopened it or replied meanwhile: it’s shown as it is now.",
      )
    : state.error && !isStale(state.error)
      ? problemOf(state.error)
      : undefined;
  const replyProblem = reply.error ? problemOf(reply.error) : undefined;
  const replyBodyError = replyProblem?.errors?.find((e) => e.pointer === "#/body")?.detail;

  return (
    <li className="comment-thread" data-resolved={isResolved ? "" : undefined}>
      <article aria-labelledby={`thread-${thread.id}`}>
        <header className="comment-thread-head">
          <div className="comment-thread-what">
            <h3 className="comment-thread-title" id={`thread-${thread.id}`} tabIndex={-1}>
              {label}
            </h3>
            <PinNote
              thread={thread}
              entity={entity}
              pinnedBody={pinnedBody}
              currentBody={currentBody}
            />
            {isResolved ? (
              <p className="comment-resolved-by">
                Resolved{thread.resolved_by ? ` by ${thread.resolved_by.name}` : ""}{" "}
                {thread.resolved_at ? <RelativeTime value={thread.resolved_at} /> : null}
              </p>
            ) : null}
          </div>
          <div className="comment-thread-actions">
            {inEntry && thread.block_id ? (
              <Button
                variant="quiet"
                label={`Show in the entry: ${label.replace(/^On /, "")}`}
                onClick={() => {
                  const block = document.getElementById(`block-${thread.block_id ?? ""}`);
                  if (!block) {
                    say("It isn’t in the entry as it’s shown now.");
                    return;
                  }
                  if (!block.hasAttribute("tabindex")) block.tabIndex = -1;
                  bringIntoView(block);
                }}
              >
                Show in the entry
              </Button>
            ) : null}
            {thread.can.resolve ? (
              <Button
                variant="quiet"
                busy={state.isPending || revisioned.rereading}
                busyText={isResolved ? "Reopening…" : "Resolving…"}
                label={`${isResolved ? "Reopen" : "Resolve"} the thread ${label.charAt(0).toLowerCase()}${label.slice(1)}`}
                onClick={() => {
                  revisioned.submit((header) => {
                    state.mutate(
                      { header, resolved: !isResolved },
                      {
                        onSuccess: () => {
                          if (isResolved) onReopened();
                          else onResolved();
                        },
                      },
                    );
                  });
                }}
              >
                {isResolved ? "Reopen" : "Resolve"}
              </Button>
            ) : null}
          </div>
        </header>
        <ProblemAlert problem={stateProblem} />
        {expanded ? (
          <>
            {messages.isPending ? <Loading label="Loading the conversation…" /> : null}
            {messages.error ? <ProblemAlert problem={problemOf(messages.error)} /> : null}
            <ol
              className="comments"
              aria-label={`Messages ${label.charAt(0).toLowerCase()}${label.slice(1)}`}
            >
              {(messages.data ?? []).map((message) => (
                <MessageItem
                  key={message.id}
                  message={message}
                  thread={thread}
                  record={ref}
                  mine={message.author.id === me}
                  onNotTold={onNotTold}
                />
              ))}
            </ol>
            {isResolved && onExpand ? (
              <Button
                variant="quiet"
                onClick={() => {
                  onExpand(false);
                }}
              >
                Hide the conversation
              </Button>
            ) : null}
          </>
        ) : onExpand ? (
          <Button
            variant="quiet"
            onClick={() => {
              onExpand(true);
            }}
          >
            Show the conversation ({plural(thread.message_count, "message", "messages")})
          </Button>
        ) : null}
        {notTold?.length ? (
          <div className="alert alert-warning comment-not-told" role="status">
            <p>
              Not told: {notTold.join(", ")}. They can’t open this record, so they weren’t notified.
              Mentioning someone never shares the record with them.
            </p>
            <Button
              variant="quiet"
              onClick={() => {
                onNotTold([]);
              }}
            >
              Dismiss
            </Button>
          </div>
        ) : null}
        {isResolved ? (
          <p className="muted comment-closed">
            {thread.can.resolve
              ? "It’s resolved. Reopen it to reply."
              : "It’s resolved. Its author or a manager of the project can reopen it."}
          </p>
        ) : expanded ? (
          <>
            {replyBodyError ? null : <ProblemAlert problem={replyProblem} />}
            <CommentComposer
              key={thread.id}
              handle={replyBox}
              record={ref}
              label="Reply"
              submitLabel="Reply"
              busy={reply.isPending}
              error={replyBodyError}
              onSubmit={(written, named) => {
                reply.mutate(
                  { written, named },
                  {
                    onSuccess: (sent) => {
                      replyBox.current?.clear();
                      onNotTold(notToldNames(sent.unavailable_mentions ?? [], named));
                      say("Reply posted.");
                    },
                  },
                );
              }}
            />
          </>
        ) : null}
      </article>
    </li>
  );
}

// --- A message ----------------------------------------------------------------------------

function Byline({ message }: { message: CommentMessage }) {
  return (
    <>
      <span className="comment-author">{message.author.name}</span>
      {message.agent ? <span className="comment-agent">, through {message.agent.name}</span> : null}
    </>
  );
}

/** A message's text, its mentions of the people it names marked: never read as markup. */
export function CommentBody({
  body,
  mentions,
}: {
  body: string;
  mentions: readonly { name: string }[];
}) {
  return (
    <p className="comment-body">
      {bodyPieces(body, mentions).map((piece, i) =>
        piece.mention ? (
          <span key={i} className="comment-mention">
            {piece.text}
          </span>
        ) : (
          piece.text
        ),
      )}
    </p>
  );
}

function MessageItem({
  message,
  thread,
  record,
  mine,
  onNotTold,
}: {
  message: CommentMessage;
  thread: CommentThread;
  record: string;
  mine: boolean;
  onNotTold: (names: string[]) => void;
}) {
  const { say } = useMessages();
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [history, setHistory] = useState(false);
  const editButton = useRef<HTMLButtonElement>(null);
  const live = { ...message, revision: message.version };
  const messagesKey = messagesQuery(thread.id).queryKey;
  const edit = useApiMutation(
    ({ header, written }: { header: IfMatch; written: Written; named: readonly Picked[] }) =>
      editMessage(thread.id, message.id, header, written),
  );
  const remove = useApiMutation((header: IfMatch) => deleteMessage(thread.id, message.id, header));
  const editing_ = useRevisioned(live, { open: editing, error: edit.error, refresh: messagesKey });
  const deleting_ = useRevisioned(live, {
    open: deleting,
    error: remove.error,
    refresh: messagesKey,
  });
  const deleted = message.body === null;
  const edited = message.version > 1 && !deleted;
  const editProblem = editing_.changed
    ? changedProblem(
        "This message changed since you started editing it, in another tab or by an agent acting for you. Check it, then save again.",
      )
    : edit.error && !isStale(edit.error)
      ? problemOf(edit.error)
      : undefined;
  const editBodyError = editProblem?.errors?.find((e) => e.pointer === "#/body")?.detail;
  const stopEditing = () => {
    setEditing(false);
    edit.reset();
    requestAnimationFrame(() => editButton.current?.focus());
  };

  return (
    <li className="comment" data-deleted={deleted ? "" : undefined}>
      <p className="comment-meta">
        <Byline message={message} /> · <RelativeTime value={message.created_at} />
        {edited ? (
          <>
            {" · "}
            <button
              type="button"
              className="button button-quiet comment-edited"
              aria-label="edited: show its history"
              onClick={() => {
                setHistory(true);
              }}
            >
              edited
            </button>
          </>
        ) : null}
      </p>
      {deleted ? (
        <p className="comment-deleted">
          Deleted by {message.author.name}{" "}
          {message.deleted_at ? <RelativeTime value={message.deleted_at} /> : null}.{" "}
          <button
            type="button"
            className="button button-quiet"
            onClick={() => {
              setHistory(true);
            }}
          >
            Show its history
          </button>
        </p>
      ) : editing ? (
        <>
          {editBodyError ? null : <ProblemAlert problem={editProblem} />}
          <CommentComposer
            record={record}
            label="Edit your comment"
            submitLabel="Save"
            busy={edit.isPending || editing_.rereading}
            initial={editing_.read.body ?? ""}
            picked={(editing_.read.mentions ?? []).map((p) => ({ id: p.id, name: p.name }))}
            error={editBodyError}
            takeFocus
            onCancel={stopEditing}
            onSubmit={(written, named) => {
              editing_.submit((header) => {
                edit.mutate(
                  { header, written, named },
                  {
                    onSuccess: (saved) => {
                      onNotTold(notToldNames(saved.unavailable_mentions ?? [], named));
                      stopEditing();
                      say("Comment saved. Its earlier text is in its history.");
                    },
                  },
                );
              });
            }}
          />
        </>
      ) : (
        <CommentBody body={message.body ?? ""} mentions={message.mentions ?? []} />
      )}
      {mine && !deleted && !editing ? (
        <div className="comment-message-actions">
          <button
            ref={editButton}
            type="button"
            className="button button-quiet"
            aria-label="Edit your comment"
            onClick={() => {
              setEditing(true);
            }}
          >
            Edit
          </button>
          <button
            type="button"
            className="button button-quiet button-danger"
            aria-label="Delete your comment"
            onClick={() => {
              setDeleting(true);
            }}
          >
            Delete
          </button>
        </div>
      ) : null}
      <ConfirmDialog
        isOpen={deleting}
        title="Delete your comment?"
        confirmLabel="Delete it"
        busy={remove.isPending || deleting_.rereading}
        problem={
          deleting_.changed
            ? changedProblem("It changed since you opened this: check it, then delete it again.")
            : remove.error && !isStale(remove.error)
              ? problemOf(remove.error)
              : undefined
        }
        onCancel={() => {
          setDeleting(false);
          remove.reset();
        }}
        onConfirm={() => {
          deleting_.submit((header) => {
            remove.mutate(header, {
              onSuccess: () => {
                setDeleting(false);
                say("Comment deleted. Its history keeps what it said.");
              },
            });
          });
        }}
      >
        <p>
          A note that you deleted it takes its place in the thread. What it said stays in its
          history and in the record’s audit trail.
        </p>
        <blockquote className="comment-quote">
          <CommentBody body={deleting_.read.body ?? ""} mentions={deleting_.read.mentions ?? []} />
        </blockquote>
      </ConfirmDialog>
      {history ? (
        <HistoryDialog
          thread={thread.id}
          message={message}
          onClose={() => {
            setHistory(false);
          }}
        />
      ) : null}
    </li>
  );
}

const VERSION_WORD = (n: number, deleted: boolean) =>
  deleted ? "Deleted" : n === 1 ? "Written" : "Edited";

function HistoryDialog({
  thread,
  message,
  onClose,
}: {
  thread: string;
  message: CommentMessage;
  onClose: () => void;
}) {
  const versions = useQuery(historyQuery(thread, message.id));
  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Modal className="dialog dialog-wide">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            History of {message.author.name}’s comment
          </Heading>
          <p className="muted">
            Every version, as it was written, with who wrote it and when (UTC). Nobody can change or
            remove it.
          </p>
          {versions.isPending ? <Loading label="Loading its history…" /> : null}
          {versions.error ? <ProblemAlert problem={problemOf(versions.error)} /> : null}
          <ol className="comment-history">
            {(versions.data ?? []).map((v) => (
              <li key={v.number}>
                <p className="comment-meta">
                  <strong>
                    {VERSION_WORD(v.number, v.body === null)} by {v.actor.name}
                  </strong>
                  {v.agent ? `, through ${v.agent.name}` : ""} · <UtcTime value={v.at} /> · version{" "}
                  {v.number}
                </p>
                {/* Written at the deployment a bundle import brought it from (ADR 0378). */}
                {v.imported_from ? (
                  <p className="comment-meta">
                    At {v.imported_from}, before a bundle import brought it here.
                  </p>
                ) : null}
                {v.body === null ? (
                  <p className="comment-deleted">
                    Its text was deleted {v.imported_from ? `at ${v.imported_from}` : "here"}.
                  </p>
                ) : (
                  <CommentBody body={v.body} mentions={message.mentions ?? []} />
                )}
              </li>
            ))}
          </ol>
          <div className="actions">
            <Button onClick={onClose}>Close</Button>
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
