/**
 * Records in what's written (ADR 0335): the records, worker runs and files an entry
 * mentions with @ in its text or shows as record blocks, as each reader can open them, and
 * finding one to mention.
 *
 * Iki resolves an entry's references for whoever reads it: a target they can't open comes
 * back without its content (`target: null`), and is shown as a plain reference. While an
 * entry is written its record blocks follow their targets; once it's signed or submitted
 * each is pinned to the revision Iki read, and says when a newer one exists.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { keepPreviousData, queryOptions } from "@tanstack/react-query";
import { createContext, useContext } from "react";

import { everyPage, iki } from "./api";
import { NOTEBOOK } from "./entities";
import { exactness } from "./exact-first";
import type { Matches } from "./search-picker";
import type { Span } from "./notebook";
import {
  MIN_TEXT,
  ranOutOfTime,
  type SearchAnswer,
  type SearchKind,
  type SearchResult,
} from "./search";

export type Reference = Schemas["NotebookReferenceOut"];
export type Target = NonNullable<Reference["target"]>;
export type MentionedIn = Schemas["NotebookMentionOut"];

/** Which of an entry's documents: its saved draft, at an edit, or one of its revisions. */
export type DocumentRef = { draft: number } | { revision: number };

export function referencesQuery(entryId: string, document: DocumentRef) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "references", entryId, document],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-entries/{ref}/references", {
            params: {
              path: { ref: entryId },
              query: {
                ...page,
                ...("draft" in document ? { draft: true } : { revision: document.revision }),
              },
            },
            signal,
          }),
        ),
      ),
    // While it's written, a record block shows its target as it is now: read again when
    // the page comes back into view, and kept while the next save's are read.
    staleTime: 0,
    placeholderData: keepPreviousData,
  });
}

/** The notebook entries that mention or show a record, run or file, a page at a time. */
export function mentionedInQuery(recordId: string) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "mentioned-in", recordId],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-references/{record_id}/mentioned-in", {
            params: { path: { record_id: recordId }, query: page },
            signal,
          }),
        ),
      ),
  });
}

export type UsedBy = Schemas["NotebookUsedByOut"];

/** The later notebook entries that used what an entry made, a page at a time. */
export function usedByQuery(entryId: string) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "used-by", entryId],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-entries/{ref}/used-by", {
            params: { path: { ref: entryId }, query: page },
            signal,
          }),
        ),
      ),
  });
}

/** What a later entry used, in a phrase: “ABL1 lysate”, “ABL1, EGFR and 2 more”. */
export function usedText(entry: Pick<UsedBy, "used" | "used_count">): string {
  const names = entry.used.map((record) => record.title || record.hrid);
  const more = entry.used_count - names.length;
  if (more > 0) return `${names.join(", ")} and ${String(more)} more`;
  if (names.length <= 1) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1] ?? ""}`;
}

// --- What a document's references show --------------------------------------------------

export interface References {
  /** Each target as this reader can open it, by its ID: null if they can't. Absent until
   * Iki has said. */
  targets: ReadonlyMap<string, Target | null>;
  /** A record block's target, by the block's ID: its pin is the block's own. */
  blocks: ReadonlyMap<string, Target | null>;
  /** Targets just picked, before a save resolves them. */
  picked: ReadonlyMap<string, Choice>;
  /** Remembers one picked, while the entry is written. */
  onPick?: (choice: Choice) => void;
  loading: boolean;
}

export const NO_REFERENCES: References = {
  targets: new Map(),
  blocks: new Map(),
  picked: new Map(),
  loading: false,
};

/** A document's references, read for its blocks and its text's mentions. */
export function referencesOf(
  found: readonly Reference[],
  picked: ReadonlyMap<string, Choice> = new Map(),
  loading = false,
): References {
  const targets = new Map<string, Target | null>();
  const blocks = new Map<string, Target | null>();
  for (const ref of found) {
    if (ref.kind === "record") blocks.set(ref.block_id, ref.target);
    // A mention shows its target as it is now; a record block's may be pinned.
    if (ref.kind === "mention" || !targets.has(ref.record_id)) {
      targets.set(ref.record_id, ref.target);
    }
  }
  return { targets, blocks, picked, loading };
}

export const ReferencesContext = createContext<References>(NO_REFERENCES);

export function useReferences(): References {
  return useContext(ReferencesContext);
}

/** Whether a document has anything to resolve: a mention or record block, or a mention in
 * its text. Reading nothing for a document without one saves a request. */
export function hasReferences(
  body: readonly {
    kind: string;
    prose?: readonly Pick<Span, "text" | "mention">[] | null | undefined;
    working_table?: { rows: readonly { cells: Record<string, unknown> }[] } | undefined;
  }[],
): boolean {
  return body.some(
    (b) =>
      b.kind === "mention" ||
      b.kind === "record" ||
      (b.kind === "prose" && (b.prose ?? []).some((s) => s.mention)) ||
      // A working table's records resolve as its mentions do.
      (b.kind === "working_table" &&
        (b.working_table?.rows ?? []).some((r) =>
          Object.values(r.cells).some((c) => typeof c === "object" && c !== null),
        )),
  );
}

// --- Where a target opens ----------------------------------------------------------------

export type TargetKind = "entity" | "run" | "file";

export function targetKind(target: Pick<Target, "type">): TargetKind {
  return target.type === "file" ? "file" : target.type === "run" ? "run" : "entity";
}

/** The link to a target, as the router takes it. */
export function targetLink(target: Pick<Target, "id" | "hrid" | "type">) {
  switch (targetKind(target)) {
    case "file":
      return { to: "/files/$id/", params: { id: target.id } } as const;
    case "run":
      return { to: "/runs/$ref/", params: { ref: target.hrid ?? target.id } } as const;
    case "entity":
      return { to: "/entities/$ref/", params: { ref: target.hrid ?? target.id } } as const;
  }
}

/** What a mention reads as: the target's name and its ID, or a plain reference to one the
 * reader can't open, which says nothing of it. */
export function mentionText(
  id: string,
  refs: References,
): { name: string; hrid: string | null; open: boolean } {
  const target = refs.targets.get(id);
  if (target) return { name: target.title, hrid: target.hrid ?? null, open: true };
  if (target === null) return { name: "A record you can’t open", hrid: null, open: false };
  const picked = refs.picked.get(id);
  if (picked) return { name: picked.title, hrid: picked.hrid, open: true };
  return { name: "@", hrid: null, open: false };
}

// --- Finding what to mention --------------------------------------------------------------

/** One record, run or file to mention or show. */
export interface Choice {
  id: string;
  kind: "entity" | "request" | "run" | "file";
  title: string;
  hrid: string | null;
  /** What it is: its type, a run's action and status. */
  detail: string;
  /** Whether it's in the entry's own project. */
  here: boolean;
  recent: boolean;
}

const MENTIONABLE = new Set<SearchResult["kind"]>(["entity", "request", "run", "file"]);

/** The groups of a search that what's mentioned, or shown as a block, comes from. */
const MENTIONABLE_GROUPS = new Set<SearchKind>(["entities", "requests", "runs", "files"]);

/** Whether searching what can be mentioned ran out of time: some may not be listed. */
export function mentionRanOut(answer: SearchAnswer | undefined): boolean {
  return ranOutOfTime(answer, MENTIONABLE_GROUPS);
}

function choiceOf(result: SearchResult, project: string, recent: ReadonlySet<string>): Choice {
  return {
    id: result.id,
    kind: result.kind as Choice["kind"],
    title: result.title,
    hrid: result.hrid,
    detail: result.detail,
    here: result.projects.some((p) => p.id === project),
    recent: recent.has(result.id),
  };
}

/**
 * What a search found that can be mentioned, best first: the one whose ID or whole name is
 * what was typed (`typed`), then what the person used lately, then what's in the entry's
 * own project, then the rest, each in the order Iki ranked them. With nothing typed, what
 * they used lately, their project's first. `recent` is the search's answer with nothing
 * typed. The entry being written (`self`) isn't offered: it can't be shown in itself, and a
 * link to the page one is on goes nowhere.
 */
export function rankChoices(
  answer: SearchAnswer | undefined,
  recent: SearchAnswer | undefined,
  project: string,
  limit = 8,
  self?: string,
): Choice[] {
  const lately = new Set((recent?.recent ?? []).map((r) => r.id));
  const typed = answer?.q ?? "";
  const found = answer?.q
    ? answer.groups.flatMap((g) => g.results)
    : (answer?.recent ?? recent?.recent ?? []);
  const seen = new Set<string>();
  const choices: Choice[] = [];
  for (const result of found) {
    if (!MENTIONABLE.has(result.kind) || seen.has(result.id) || result.id === self) continue;
    seen.add(result.id);
    choices.push(choiceOf(result, project, lately));
  }
  const rank = (c: Choice) =>
    exactness(typed, c.hrid, c.title) * 4 + (c.recent ? 0 : 2) + (c.here ? 0 : 1);
  return choices
    .map((choice, i) => ({ choice, i }))
    .sort((a, b) => rank(a.choice) - rank(b.choice) || a.i - b.i)
    .slice(0, limit)
    .map(({ choice }) => choice);
}

/** Whether what's typed is enough for Iki to search records by: three characters, or the
 * start of an ID such as SMP-. */
export function searchable(typed: string): boolean {
  const q = typed.trim();
  return q.length >= MIN_TEXT || /^[A-Za-z]{2,}-\d*$/.test(q);
}

/** What `typed` finds to mention. Only ever its own answer: a list that keeps an older
 * text's answer on show meanwhile says so itself (`useMentionSearch`). */
export function mentionSearchQuery(typed: string) {
  const q = typed.trim();
  return queryOptions({
    queryKey: ["search", "mention", q],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/search", {
          params: { query: q ? { q, per_kind: 8 } : { q } },
          signal,
        }),
      ),
    staleTime: 15_000,
  });
}

/** A choice as a screen reader hears it in the list, and as its option reads. */
export function choiceLabel(choice: Choice): string {
  return [choice.title, choice.hrid !== choice.title ? choice.hrid : null, choice.detail]
    .filter(Boolean)
    .join(", ");
}

/** What `typed` finds to show as a record block in entry `self`: as `rankChoices` orders
 * them, narrowed by what's typed while it's too little to search. */
export function recordChoicesQuery(
  typed: string,
  recent: SearchAnswer | undefined,
  project: string,
  self?: string,
) {
  const q = typed.trim();
  const enough = searchable(q);
  return queryOptions({
    ...mentionSearchQuery(enough ? q : ""),
    select: (answer: SearchAnswer): Matches<Choice> => {
      const ranked = rankChoices(answer, recent, project, 20, self);
      const lower = q.toLowerCase();
      const items =
        enough || !lower
          ? ranked
          : ranked.filter((c) => `${c.title} ${c.hrid ?? ""}`.toLowerCase().includes(lower));
      return { items, more: false, ranOut: mentionRanOut(answer) };
    },
  });
}
