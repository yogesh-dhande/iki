/**
 * Files (ADR 0177): a project's, or every one its reader can read, found by part of their
 * name, format, when their data was acquired, sample and run; and what uses each.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";

import { everyPage, iki } from "./api";
import type { FileSearch } from "./files-search";

export type FileRow = Schemas["FileRowOut"];
export type FileDetail = Schemas["FileDetailOut"];
export type HoldingRecord = Schemas["HoldingRecordOut"];
export type UsingRun = Schemas["UsingRunOut"];
export type FileSort = NonNullable<Schemas["FileFilters"]["sort"]>;
export type FileFacts = Schemas["FileFactsOut"];
export type ReadGroup = Schemas["ReadGroupOut"];

export const FILES = ["files"] as const;

/** How a list of files is narrowed: what its toolbar and its address hold. */
export interface FileFilter {
  q: string;
  /** Format IDs, media types or families such as `image/*`. */
  format: string[];
  acquiredFrom?: string | undefined;
  acquiredTo?: string | undefined;
  /** A sample's ID or HRID. */
  sample?: string | undefined;
  /** A run's ID or HRID. */
  run?: string | undefined;
  unused?: true | undefined;
  sort: FileSort;
}

/** What a field or param takes, for a picker: only those files are listed. */
export interface Takes {
  accepts: readonly string[];
  maxSize?: number | undefined;
}

export const NO_FILTER: FileFilter = { q: "", format: [], sort: "newest" };

const PAGE = 50;

function query(projectId: string | undefined, filter: FileFilter, takes?: Takes) {
  return {
    ...(projectId ? { project: projectId } : {}),
    ...(filter.q.trim() ? { q: filter.q.trim() } : {}),
    ...(filter.format.length ? { format: filter.format } : {}),
    ...(filter.acquiredFrom ? { acquired_from: filter.acquiredFrom } : {}),
    ...(filter.acquiredTo ? { acquired_to: filter.acquiredTo } : {}),
    ...(filter.sample ? { sample: filter.sample } : {}),
    ...(filter.run ? { run: filter.run } : {}),
    ...(filter.unused ? { unused: true } : {}),
    ...(takes?.accepts.length ? { accepts: [...takes.accepts] } : {}),
    ...(takes?.maxSize != null ? { max_size: takes.maxSize } : {}),
  };
}

function key(projectId: string | undefined, filter: FileFilter, takes?: Takes) {
  return JSON.stringify({ projectId, ...filter, takes });
}

/** A list of files, a page at a time. */
export function filesQuery(projectId: string | undefined, filter: FileFilter, takes?: Takes) {
  return infiniteQueryOptions({
    queryKey: [...FILES, "list", key(projectId, filter, takes)],
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/files", {
          params: {
            query: {
              ...query(projectId, filter, takes),
              sort: filter.sort,
              limit: PAGE,
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    // A search shows the last answer until the next comes, so rows don't flash away.
    placeholderData: keepPreviousData,
  });
}

/** How many files match, up to 1,000. */
export function fileCountQuery(projectId: string | undefined, filter: FileFilter, takes?: Takes) {
  return queryOptions({
    queryKey: [...FILES, "count", key(projectId, { ...filter, sort: "newest" }, takes)],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/files/count", {
          params: { query: query(projectId, filter, takes) },
          signal,
        }),
      ),
    placeholderData: keepPreviousData,
  });
}

/** The formats of the files that match, whatever format is chosen, with how many each. */
export function fileFormatsQuery(projectId: string | undefined, filter: FileFilter, takes?: Takes) {
  const others = { ...filter, format: [], sort: "newest" as const };
  return queryOptions({
    queryKey: [...FILES, "formats", key(projectId, others, takes)],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/files/formats", {
            params: { query: { ...query(projectId, others, takes), ...page } },
            signal,
          }),
        ),
      ),
    placeholderData: keepPreviousData,
  });
}

export function fileQuery(id: string) {
  return queryOptions({
    queryKey: [...FILES, "one", id],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/files/{file_id}", { params: { path: { file_id: id } }, signal }),
      ),
    refetchInterval: (query) => (query.state.data?.scan.state === "pending" ? 2000 : false),
  });
}

export function fileSamplesQuery(id: string) {
  return infiniteQueryOptions({
    queryKey: [...FILES, "samples", id],
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/files/{file_id}/samples", {
          params: { path: { file_id: id }, query: pageParam ? { cursor: pageParam } : {} },
          signal,
        }),
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function fileRecordsQuery(id: string) {
  return infiniteQueryOptions({
    queryKey: [...FILES, "records", id],
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/files/{file_id}/records", {
          params: { path: { file_id: id }, query: pageParam ? { cursor: pageParam } : {} },
          signal,
        }),
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function fileRunsQuery(id: string) {
  return infiniteQueryOptions({
    queryKey: [...FILES, "runs", id],
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/files/{file_id}/runs", {
          params: { path: { file_id: id }, query: pageParam ? { cursor: pageParam } : {} },
          signal,
        }),
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** Where a file downloads from: a redirect to a short-lived link, under its name. */
export function downloadHref(id: string): string {
  return `/api/v1/files/${id}/content`;
}

/** "2026-03-14 09:21:07", "2026-03-14", "2026-03-14 09:21 +01:00": when its data was
 * acquired, as precisely as its source said, in its own time. Never converted to the
 * reader's zone: most instruments record their local time without one. */
export function acquiredText(at: string): string {
  const match =
    /^(\d{4}-\d{2}-\d{2})(?:T(\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d{2}:\d{2})?)?$/.exec(at);
  if (!match) return at;
  const [, day, time, offset] = match;
  return [day, time, offset === "Z" ? "UTC" : offset].filter(Boolean).join(" ");
}

/** What a file can state about where its data came from (ADR 0224), in the order its page
 * shows them. */
export const FACTS: readonly (readonly [keyof FileFacts, string])[] = [
  ["instrument", "Instrument"],
  ["manufacturer", "Manufacturer"],
  ["serial", "Serial number"],
  ["instrument_name", "Instrument name"],
  ["operator", "Operator"],
  ["software", "Software"],
  ["protocol", "Protocol"],
];

/** One row of a file page's facts: its label, its value, and where in the file it was read. */
export interface StatedFact {
  key: string;
  label: string;
  value: string;
  statedIn: string;
}

/** The facts a file states, each with its label, leaving out what it doesn't state. An FCS
 * file's declared counts and event data share one Events row, after the instrument's. */
export function statedFacts(facts: FileFacts): StatedFact[] {
  const rows: StatedFact[] = FACTS.flatMap(([key, label]) => {
    const fact = facts[key];
    return fact ? [{ key, label, value: fact.value, statedIn: fact.stated_in }] : [];
  });
  const events = eventsFact(facts);
  return events ? [...rows, events] : rows;
}

/** "20,000", or the value as stated if it isn't a whole number. */
function count(value: string): string {
  return /^\d+$/.test(value) ? BigInt(value).toLocaleString() : value;
}

function counted(value: string, one: string, many: string): string {
  return `${count(value)} ${/^0*1$/.test(value) ? one : many}`;
}

/** "a", "a and b", "a, b and c". */
function and(items: readonly string[]): string {
  return items.length > 1
    ? `${items.slice(0, -1).join(", ")} and ${items.at(-1) ?? ""}`
    : (items[0] ?? "");
}

/** Whether the first FCS data set's DATA segment is in the file, as a scientist would say
 * it. An absent segment with events declared is a header-only file, such as one exported
 * without its events or cut down to share. */
function eventDataText(status: string | undefined, declared: string | undefined): string {
  switch (status) {
    case "Present":
      return "in this file";
    case "Absent":
      if (declared === undefined) return "not in this file";
      return /[1-9]/.test(declared) ? "not in this file (header only)" : "none";
    case "Incomplete":
      return "incomplete (the file ends before its data does)";
    case undefined:
      return "couldn’t be checked";
    default:
      return status;
  }
}

/** "20,000 events declared · 27 parameters · Event data: not in this file (header only)":
 * what an FCS file's first data set declares, and whether its events are there to analyse.
 * Undefined for any other file, and for files added before Iki read these. */
export function eventsFact(facts: FileFacts): StatedFact | undefined {
  const { event_count: events, parameter_count: parameters, event_data: data } = facts;
  if (!events && !parameters && !data) return undefined;
  const value = [
    events ? `${counted(events.value, "event", "events")} declared` : "",
    parameters ? counted(parameters.value, "parameter", "parameters") : "",
    `Event data: ${eventDataText(data?.value, events?.value)}`,
  ].filter(Boolean);
  const sources = [events, parameters, data].flatMap((fact) => (fact ? [fact.stated_in] : []));
  return {
    key: "events",
    label: "Events",
    value: value.join(" · "),
    statedIn: and([...new Set(sources)]),
  };
}

/** "Aurora · N0354 · Admin": a Files list row's instrument, serial number and operator,
 * where its file states them, or "" when it states none. */
export function factsLine(facts: FileFacts): string {
  const instrument = facts.instrument ?? facts.instrument_name;
  return [instrument, facts.serial, facts.operator]
    .flatMap((fact) => (fact ? [fact.value] : []))
    .join(" · ");
}

/** The SAM specification's @RG tags (section 1.3), as a lab would name each. */
export const READ_GROUP_TAGS: readonly (readonly [keyof ReadGroup, string])[] = [
  ["ID", "ID"],
  ["SM", "Sample"],
  ["LB", "Library"],
  ["PL", "Platform"],
  ["PM", "Platform model"],
  ["PU", "Platform unit"],
  ["BC", "Barcode"],
  ["CN", "Sequencing centre"],
  ["DT", "Run date"],
  ["PI", "Insert size"],
  ["PG", "Program"],
  ["KS", "Key sequence"],
  ["FO", "Flow order"],
  ["DS", "Description"],
];

/** The tags any of the read groups gives, in {@link READ_GROUP_TAGS} order: its table's
 * columns. */
export function readGroupColumns(
  groups: readonly ReadGroup[],
): (readonly [keyof ReadGroup, string])[] {
  return READ_GROUP_TAGS.filter(([tag]) => groups.some((group) => group[tag] !== undefined));
}

/** "2 records · 1 run", "Not used", for a file's Used by. */
export function usedByText(used: { records: number; runs: number }): string {
  const parts = [
    used.records ? `${String(used.records)} ${used.records === 1 ? "record" : "records"}` : "",
    used.runs ? `${String(used.runs)} ${used.runs === 1 ? "run" : "runs"}` : "",
  ].filter(Boolean);
  return parts.length ? parts.join(" · ") : "Not used";
}

/** "r1–r2", "r5 on", "r3": a span of a record's revisions that held a file. */
export function spanText(span: { first: number; last: number | null }): string {
  if (span.last === null) return `r${String(span.first)} on`;
  if (span.last === span.first) return `r${String(span.first)}`;
  return `r${String(span.first)}–r${String(span.last)}`;
}

export { SORTS, type FileSearch } from "./files-search";

/** An address's search as a list's filter. Formats are a comma-separated list there. */
export function filterOf(search: FileSearch): FileFilter {
  return {
    q: search.q ?? "",
    format: search.format ? search.format.split(",").filter(Boolean) : [],
    acquiredFrom: search.acquired_from,
    acquiredTo: search.acquired_to,
    sample: search.sample,
    run: search.run,
    ...(search.unused ? { unused: true } : {}),
    sort: search.sort ?? "newest",
  };
}

/** A list's filter as an address's search: the defaults left out. */
export function searchOf(filter: FileFilter): FileSearch {
  return {
    ...(filter.q ? { q: filter.q } : {}),
    ...(filter.format.length ? { format: filter.format.join(",") } : {}),
    ...(filter.acquiredFrom ? { acquired_from: filter.acquiredFrom } : {}),
    ...(filter.acquiredTo ? { acquired_to: filter.acquiredTo } : {}),
    ...(filter.sample ? { sample: filter.sample } : {}),
    ...(filter.run ? { run: filter.run } : {}),
    ...(filter.unused ? { unused: true } : {}),
    ...(filter.sort !== "newest" ? { sort: filter.sort } : {}),
  };
}
