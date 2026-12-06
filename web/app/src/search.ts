/**
 * Searching everything (ADR 0176): what the palette asks the server, how each result
 * opens, and the ⌘K shortcut that opens it, on the app's pages and the server's.
 *
 * Anything that opens the palette dispatches `iki:search` on the window: the sidebar's
 * button, the shortcut here, a page's own link. The palette listens for it.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { keepPreviousData, queryOptions } from "@tanstack/react-query";

import { iki } from "./api";

export type SearchAnswer = Schemas["SearchEverythingOut"];
export type SearchGroup = Schemas["SearchGroupOut"];
export type SearchResult = Schemas["SearchResultOut"];
export type SearchKind = SearchGroup["kind"];

/** The event that opens the palette. */
export const SEARCH_EVENT = "iki:search";

/** The shortest text the server searches records, requests and runs for. */
export const MIN_TEXT = 3;

/** How long typing pauses before the palette asks: one request a word, not a letter. */
export const DEBOUNCE_MS = 150;

export const KIND_LABELS: Record<SearchKind, string> = {
  actions: "Actions",
  entities: "Entities",
  requests: "Requests",
  runs: "Runs",
  files: "Files",
  comments: "Comments",
  projects: "Projects",
  saved_views: "Saved views",
  people: "People",
};

/** What a result is, said beside it: "Request", "Run", "Saved view". */
export const RESULT_LABELS: Record<SearchResult["kind"], string> = {
  action: "Action",
  entity: "Entity",
  request: "Request",
  run: "Run",
  file: "File",
  comment: "Comment",
  project: "Project",
  saved_view: "Saved view",
  person: "Person",
};

/**
 * Where an action's run form opens in a project (ADR 0374): the run form a project's and a
 * record's pages open, with the action chosen.
 */
export function runFormHref(projectSlug: string, action: string): string {
  return `/projects/${projectSlug}/runs/new/?${new URLSearchParams({ action }).toString()}`;
}

/** Opens the palette, wherever it's listening. */
export function openSearch(): void {
  window.dispatchEvent(new CustomEvent(SEARCH_EVENT));
}

/** Whether a key press is ⌘K (or Ctrl+K off the Mac): the palette's shortcut. */
export function isSearchShortcut(event: KeyboardEvent): boolean {
  return (
    event.key.toLowerCase() === "k" &&
    (event.metaKey || event.ctrlKey) &&
    !event.altKey &&
    !event.shiftKey
  );
}

const BOUND = Symbol.for("iki.searchShortcut");

/**
 * Makes ⌘K (Ctrl+K) open the palette, once per page however often it's called. A press
 * something else already took (its default prevented) is left alone, so a second
 * listener for the same shortcut, such as the sidebar's, can't open it twice.
 */
export function bindSearchShortcut(target: Window = window): void {
  const marked = target as unknown as Record<symbol, boolean>;
  if (marked[BOUND]) return;
  marked[BOUND] = true;
  target.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || !isSearchShortcut(event)) return;
    event.preventDefault();
    openSearch();
  });
}

export function searchQuery(q: string, kind: SearchKind | null) {
  return queryOptions({
    queryKey: ["search", q, kind],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/search", {
          params: { query: kind ? { q, kind } : { q } },
          signal,
        }),
      ),
    // What was found for the last text stays while the next is found: nothing jumps.
    placeholderData: keepPreviousData,
    staleTime: 15_000,
  });
}

/**
 * The paths the web app draws itself: opening one there needs no page load. A saved view
 * opens from its own address, `/saved-searches/<id>/`, as the sidebar's do: that puts it
 * in its grid as it was saved, or says why the grid can't show it.
 */
const APP_PATHS = [
  "/entities/",
  "/requests/",
  "/runs/",
  "/projects/",
  "/work/",
  "/types/",
  "/saved-searches/",
];

export function isAppPath(href: string): boolean {
  return APP_PATHS.some((p) => href.startsWith(p));
}

/**
 * Whether searching any of `kinds` (or any kind) ran out of time: its group has no count
 * (ADR 0176). What it found isn't everything, and finding nothing isn't "nothing matches":
 * a search says it took too long, and can be tried again.
 */
export function ranOutOfTime(
  answer: SearchAnswer | undefined,
  kinds?: ReadonlySet<SearchKind>,
): boolean {
  if (!answer?.q) return false;
  return answer.groups.some((g) => g.total === null && (!kinds || kinds.has(g.kind)));
}

/** What a search that ran out of time says, with nothing found, and with some. */
export const TOOK_TOO_LONG = "The search took too long.";
export const TOOK_TOO_LONG_PARTLY = "The search took too long, so this may not be everything.";

/** A group's count as shown: "12", or "1,000+" past what the server counts to. */
export function shownTotal(group: SearchGroup): string {
  if (group.total === null) return "";
  const n = group.total.toLocaleString("en-US");
  return group.more_than_total ? `${n}+` : n;
}
