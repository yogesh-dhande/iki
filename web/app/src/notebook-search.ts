/**
 * What a notebook's pages say in their address (ADR 0335), read without loading the pages:
 * the router checks these before it fetches a page's code.
 */

export interface NotebookSearch {
  q?: string;
  show?: "archived";
  /** Only notes or only experiments. */
  kind?: "note" | "experiment";
  /** Open the New entry dialog, as the project's New menu does. */
  new?: "entry";
}

export function validateNotebookSearch(search: Record<string, unknown>): NotebookSearch {
  const q = typeof search["q"] === "string" && search["q"] ? search["q"] : undefined;
  return {
    ...(q ? { q } : {}),
    ...(search["show"] === "archived" ? { show: "archived" as const } : {}),
    ...(search["kind"] === "note" || search["kind"] === "experiment"
      ? { kind: search["kind"] }
      : {}),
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

/** The template library: ?q= finds by ID or title; ?show=retired|archived lists the retired
 * templates or the archived drafts instead of those in use. */
export interface TemplateLibrarySearch {
  q?: string;
  show?: "retired" | "archived";
}

export function validateTemplateLibrarySearch(
  search: Record<string, unknown>,
): TemplateLibrarySearch {
  const q = typeof search["q"] === "string" && search["q"] ? search["q"] : undefined;
  const show = search["show"];
  return {
    ...(q ? { q } : {}),
    ...(show === "retired" || show === "archived" ? { show } : {}),
  };
}

/** A template's page: ?edit=true opens it to be written, as a new one is. */
export interface TemplateSearch {
  edit?: boolean;
}

export function validateTemplateSearch(search: Record<string, unknown>): TemplateSearch {
  return search["edit"] === true || search["edit"] === "true" ? { edit: true } : {};
}

/** Comparing a template's editions: `from`, the earlier edition's HRID. */
export interface TemplateCompareSearch {
  from?: string;
}

export function validateTemplateCompareSearch(
  search: Record<string, unknown>,
): TemplateCompareSearch {
  const from = search["from"];
  return typeof from === "string" && /^[A-Z]{2,6}-\d{1,12}$/.test(from) ? { from } : {};
}
