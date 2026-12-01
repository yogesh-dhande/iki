/**
 * What a notebook's pages say in their address (ADR 0335), read without loading the pages:
 * the router checks these before it fetches a page's code.
 */

export interface NotebookSearch {
  /** A folder's ID, or "root" for the entries in none. */
  folder?: string;
  q?: string;
  show?: "archived";
  /** Open the New entry dialog, as the project's New menu does. */
  new?: "entry";
}

export function validateNotebookSearch(search: Record<string, unknown>): NotebookSearch {
  const folder =
    typeof search["folder"] === "string" && search["folder"] ? search["folder"] : undefined;
  const q = typeof search["q"] === "string" && search["q"] ? search["q"] : undefined;
  return {
    ...(folder ? { folder } : {}),
    ...(q ? { q } : {}),
    ...(search["show"] === "archived" ? { show: "archived" as const } : {}),
    ...(search["new"] === "entry" ? { new: "entry" as const } : {}),
  };
}

export interface HistorySearch {
  from?: number;
  to?: number | "draft";
}

export function validateHistorySearch(search: Record<string, unknown>): HistorySearch {
  const number = (value: unknown) => {
    const n = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
    return Number.isInteger(n) && n > 0 ? n : undefined;
  };
  const from = number(search["from"]);
  const to = search["to"] === "draft" ? "draft" : number(search["to"]);
  return { ...(from ? { from } : {}), ...(to ? { to } : {}) };
}
