/** The file lists' address, read without loading the file pages: the router checks it
 * before it fetches a page's code. */

import type { FileSort } from "./files";

export const SORTS: { value: FileSort; label: string }[] = [
  { value: "-created_at", label: "Newest added" },
  { value: "created_at", label: "Oldest added" },
  { value: "name", label: "Name, A to Z" },
  { value: "-name", label: "Name, Z to A" },
  { value: "-acquired_at", label: "Latest acquired" },
  { value: "acquired_at", label: "Earliest acquired" },
];

/** From an address's search: a list's filter, with anything unknown left out. */
export function validateFileSearch(search: Record<string, unknown>): {
  q?: string;
  format?: string;
  from?: string;
  to?: string;
  sample?: string;
  run?: string;
  unused?: true;
  sort?: FileSort;
  project?: string;
} {
  const text = (name: string) =>
    typeof search[name] === "string" && search[name] ? { [name]: search[name] } : {};
  const day = (name: string) =>
    typeof search[name] === "string" && /^\d{4}-\d{2}-\d{2}$/.test(search[name])
      ? { [name]: search[name] }
      : {};
  const sort = search["sort"];
  return {
    ...text("q"),
    ...text("format"),
    ...day("from"),
    ...day("to"),
    ...text("sample"),
    ...text("run"),
    ...(search["unused"] === true || search["unused"] === "true" ? { unused: true } : {}),
    ...text("project"),
    ...(typeof sort === "string" && SORTS.some((s) => s.value === sort)
      ? { sort: sort as FileSort }
      : {}),
  };
}

export type FileSearch = ReturnType<typeof validateFileSearch>;
