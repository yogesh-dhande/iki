/**
 * Discussion on a record (ADR 0362): threads pinned to the revision their author read, on
 * the record, a notebook entry's block or an observation in one of its result tables; their
 * messages, each message's history, and whom a message can mention. Comments sit beside
 * the record: writing one never changes its values, its revisions or its signatures.
 *
 * A message's text is literal: it's shown as text, never as markup.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import { everyPage, iki } from "./api";
import { blockLabel, type ServerBlock } from "./notebook";
import type { IfMatch } from "./revisioned";

export type CommentThread = Schemas["CommentThreadOut"];
export type CommentMessage = Schemas["CommentMessageOut"];
export type CommentVersion = Schemas["CommentMessageVersionOut"];
export type CommentAnchor = Schemas["CommentAnchor"];
export type CommentEvent = Schemas["CommentAuditOut"];
export type Mentionable = Schemas["NameableOut"];

/** Every discussion query: what a comment event on a record's stream reads again. */
export const COMMENTS = ["comments"] as const;

/** The longest message the server keeps, and the most people one can mention. */
export const BODY_LIMIT = 4000;
export const MENTION_LIMIT = 20;

/** Every thread on a record the reader can see, oldest first. */
export function threadsQuery(ref: string) {
  return queryOptions({
    queryKey: [...COMMENTS, "threads", ref.toUpperCase()],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/entities/{ref}/comment-threads", {
            params: { path: { ref }, query: page },
            signal,
          }),
        ),
      ),
  });
}

/** A thread's messages, tombstones included, oldest first. */
export function messagesQuery(thread: string) {
  return queryOptions({
    queryKey: [...COMMENTS, "messages", thread],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/comment-threads/{thread_id}/messages", {
            params: { path: { thread_id: thread }, query: page },
            signal,
          }),
        ),
      ),
  });
}

/** Each version of a message, with who wrote it and when, up to its tombstone. */
export function historyQuery(thread: string, message: string) {
  return queryOptions({
    queryKey: [...COMMENTS, "history", thread, message],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/comment-threads/{thread_id}/messages/{message_id}/history", {
            params: { path: { thread_id: thread, message_id: message }, query: page },
            signal,
          }),
        ),
      ),
  });
}

/** Whom a message on the record can mention: people who read it in projects you read. */
export function mentionableQuery(ref: string, q: string) {
  return queryOptions({
    queryKey: [...COMMENTS, "people", ref.toUpperCase(), q.trim()],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/comment-people", {
          params: { path: { ref }, query: { limit: 8, ...(q.trim() ? { q: q.trim() } : {}) } },
          signal,
        }),
      ).items,
    // What was found for the last letters stays while the next are found: nothing jumps.
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  });
}

/** The record's discussion events, newest first, a page at a time, for its audit trail. */
export function commentAuditQuery(ref: string, person: string | undefined) {
  return infiniteQueryOptions({
    queryKey: [...COMMENTS, "audit", ref.toUpperCase(), person ?? null],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/comment-audit", {
          params: {
            path: { ref },
            query: {
              limit: 25,
              ...(person ? { person } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
}

// --- Writing ------------------------------------------------------------------------------

/** Where a new thread is: the record, or a block (and an observation in it) of a notebook
 * entry's revision. */
export interface Anchor {
  anchor: CommentAnchor;
  block_id?: string;
  row_id?: string;
}

export interface Written {
  body: string;
  mentions: string[];
}

export async function openThread(ref: string, revision: number, at: Anchor, written: Written) {
  return unwrap(
    await iki.POST("/api/v1/entities/{ref}/comment-threads", {
      params: { path: { ref } },
      body: { revision, ...at, ...written },
    }),
  );
}

export async function replyTo(thread: string, written: Written) {
  return unwrap(
    await iki.POST("/api/v1/comment-threads/{thread_id}/messages", {
      params: { path: { thread_id: thread } },
      body: written,
    }),
  );
}

/** A reply from a mention's notification: to the thread it names, as any other reply. */
export async function replyFromNotification(notification: string, written: Written) {
  return unwrap(
    await iki.POST("/api/v1/notifications/{notification_id}/reply", {
      params: { path: { notification_id: notification } },
      body: written,
    }),
  );
}

export async function editMessage(
  thread: string,
  message: string,
  header: IfMatch,
  written: Written,
) {
  return unwrap(
    await iki.PATCH("/api/v1/comment-threads/{thread_id}/messages/{message_id}", {
      params: { path: { thread_id: thread, message_id: message }, header },
      body: written,
    }),
  );
}

export async function deleteMessage(thread: string, message: string, header: IfMatch) {
  return unwrap(
    await iki.DELETE("/api/v1/comment-threads/{thread_id}/messages/{message_id}", {
      params: { path: { thread_id: thread, message_id: message }, header },
    }),
  );
}

export async function setResolved(thread: string, header: IfMatch, resolved: boolean) {
  return unwrap(
    await iki.PATCH("/api/v1/comment-threads/{thread_id}", {
      params: { path: { thread_id: thread }, header },
      body: { resolved },
    }),
  );
}

// --- Mentions -------------------------------------------------------------------------------

/** Someone picked from the suggestions while writing: their ID goes with the message. */
export interface Picked {
  id: string;
  name: string;
}

/** The text a mention puts in the message: "@Ada Lovelace". */
export function mentionText(person: { name: string }): string {
  return `@${person.name}`;
}

/** Of the people picked, those the text still mentions, each once, at most twenty. */
export function mentionsIn(text: string, picked: readonly Picked[]): string[] {
  const ids: string[] = [];
  for (const person of picked) {
    if (!ids.includes(person.id) && text.includes(mentionText(person))) ids.push(person.id);
  }
  return ids.slice(0, MENTION_LIMIT);
}

/** What's being typed after an @ just before the caret, if anything: where it starts (the
 * @) and the letters so far. A name has spaces, so up to two words follow the first. */
export function mentionAt(text: string, caret: number): { start: number; query: string } | null {
  const before = text.slice(0, caret);
  const start = before.lastIndexOf("@");
  if (start < 0) return null;
  const preceding = start === 0 ? " " : before.charAt(start - 1);
  if (!/[\s([{"'“‘]/.test(preceding)) return null;
  const query = before.slice(start + 1);
  if (query.length > 40 || query.includes("\n") || /^\s/.test(query)) return null;
  if ((query.match(/ /g) ?? []).length > 2) return null;
  return { start, query };
}

/** A message's text in pieces, its mentions of the people it names marked, for showing as
 * text: nothing in it is ever read as markup. */
export function bodyPieces(
  body: string,
  mentioned: readonly { name: string }[],
): { text: string; mention: boolean }[] {
  const names = [...new Set(mentioned.map((p) => mentionText(p)))]
    .filter((n) => n.length > 1)
    .sort((a, b) => b.length - a.length);
  const pieces: { text: string; mention: boolean }[] = [];
  let rest = body;
  while (rest) {
    let at = -1;
    let found = "";
    for (const name of names) {
      const i = rest.indexOf(name);
      if (i >= 0 && (at < 0 || i < at)) {
        at = i;
        found = name;
      }
    }
    if (at < 0) {
      pieces.push({ text: rest, mention: false });
      break;
    }
    if (at > 0) pieces.push({ text: rest.slice(0, at), mention: false });
    pieces.push({ text: found, mention: true });
    rest = rest.slice(at + found.length);
  }
  return pieces;
}

// --- Anchors --------------------------------------------------------------------------------

/** A place in a notebook entry's revision a thread can be on, as a picker offers it. */
export interface AnchorChoice extends Anchor {
  /** Unique among the choices: what a select's value is. */
  key: string;
  label: string;
}

type ResultTableBlock = Extract<ServerBlock, { kind: "table" }>;

function cellText(cell: ResultTableBlock["table"]["rows"][number]["cells"][number]): string {
  return Array.isArray(cell) ? cell.join(", ") : String(cell ?? "");
}

/** An observation in a result table, by its place and first values: "Row 2: 97.1, Lot 4". */
export function rowLabel(block: ResultTableBlock, rowId: string): string {
  const index = block.table.rows.findIndex((r) => r.id === rowId);
  const row = block.table.rows[index];
  if (!row) return "An observation";
  const values = row.cells.map(cellText).filter(Boolean).slice(0, 3).join(", ");
  return `Row ${String(index + 1)}${values ? `: ${values}` : ""}`;
}

/** Every place in a revision's document a thread can be on: the record itself, each block,
 * and each observation in its result tables. */
export function anchorChoices(body: readonly ServerBlock[]): AnchorChoice[] {
  const choices: AnchorChoice[] = [{ key: "record", anchor: "record", label: "The whole record" }];
  for (const block of body) {
    if (!block.block_id) continue;
    choices.push({
      key: block.block_id,
      anchor: "section",
      block_id: block.block_id,
      label: blockLabel(block),
    });
    if (block.kind === "table") {
      for (const row of block.table.rows) {
        choices.push({
          key: `${block.block_id}:${row.id}`,
          anchor: "observation",
          block_id: block.block_id,
          row_id: row.id,
          label: `${blockLabel(block)}, ${rowLabel(block, row.id)}`,
        });
      }
    }
  }
  return choices;
}

/** The key of a thread's (or an anchor's) place among {@link anchorChoices}. */
export function anchorKey(at: {
  anchor: CommentAnchor;
  block_id?: string | null;
  row_id?: string | null;
}) {
  if (at.anchor === "record" || !at.block_id) return "record";
  return at.anchor === "observation" && at.row_id ? `${at.block_id}:${at.row_id}` : at.block_id;
}

/** The body of a revision's values: a notebook entry's document, or nothing. A record's
 * values give each block every part a block can have, those it hasn't as null (a record
 * block's caption): left out here, as a draft's blocks leave them. */
export function bodyOf(values: Record<string, unknown> | undefined): readonly ServerBlock[] {
  if (!values) return [];
  let found = bodies.get(values);
  if (!found) {
    const body = values["body"];
    found = Array.isArray(body)
      ? body.map(
          (block: Record<string, unknown>) =>
            Object.fromEntries(
              Object.entries(block).filter(([, value]) => value !== null),
            ) as unknown as ServerBlock,
        )
      : [];
    bodies.set(values, found);
  }
  return found;
}

/** Each revision's body, read once: each of an entry's blocks asks for its own (ADR 0381). */
const bodies = new WeakMap<object, readonly ServerBlock[]>();
const blocks = new WeakMap<readonly ServerBlock[], ReadonlyMap<string, ServerBlock>>();

/** The block with `blockId` in a revision's body, as `bodyOf` reads it. */
export function blockOf(
  values: Record<string, unknown> | undefined,
  blockId: string,
): ServerBlock | undefined {
  const body = bodyOf(values);
  let byId = blocks.get(body);
  if (!byId) {
    byId = new Map(body.flatMap((b) => (b.block_id ? [[b.block_id, b] as const] : [])));
    blocks.set(body, byId);
  }
  return byId.get(blockId);
}

/** What a thread is on, in a sentence, as its pinned revision's document has it. */
export function anchorLabel(thread: CommentThread, pinned: readonly ServerBlock[] | undefined) {
  if (thread.anchor === "record" || !thread.block_id) return "On the record";
  const block = pinned?.find((b) => b.block_id === thread.block_id);
  if (!block) return thread.anchor === "observation" ? "On an observation" : "On a block";
  if (thread.anchor === "observation" && thread.row_id && block.kind === "table") {
    return `On ${rowLabel(block, thread.row_id)} of ${blockLabel(block)}`;
  }
  return `On ${blockLabel(block)}`;
}

// --- Asking the Discussion section --------------------------------------------------------

/** What a block's discussion button asks the record's Discussion section to do. */
export type DiscussionIntent =
  | { kind: "start"; at: Anchor; seq: number }
  | { kind: "show"; block: string; seq: number }
  | { kind: "open"; seq: number };

const intents = new Map<string, DiscussionIntent>();
const listeners = new Set<() => void>();
let sequence = 0;

/** Asks a record's Discussion section to start a thread somewhere, or show a block's. */
export function askDiscussion(
  record: string,
  intent: { kind: "start"; at: Anchor } | { kind: "show"; block: string } | { kind: "open" },
): void {
  sequence += 1;
  intents.set(record, { ...intent, seq: sequence });
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Done with what was asked: it isn't asked again when the section is next shown. */
export function settleDiscussionIntent(record: string, seq: number): void {
  if (intents.get(record)?.seq !== seq) return;
  intents.delete(record);
  for (const listener of listeners) listener();
}

/** What's asked of a record's Discussion section and not yet done: each has its own
 * `seq`. One asked before the section is loaded is done once it is. */
export function useDiscussionIntent(record: string): DiscussionIntent | undefined {
  return useSyncExternalStore(
    subscribe,
    () => intents.get(record),
    () => undefined,
  );
}
