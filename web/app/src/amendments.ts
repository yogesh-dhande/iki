/**
 * Amending a signed notebook entry (ADR 0361). A released entry is never changed: a
 * correction is a new entry, an addendum, that amends one exact signed release, says why,
 * and is signed under the same review procedure. Once it's released it supersedes the
 * version it amends, and the last released version in the chain is the current conclusion.
 *
 * The API gives each entry in a chain its links as IDs and exact revisions, only those the
 * reader can open: what it amends, the released addendum that supersedes it, an addendum
 * still in review, and the current conclusion. This module says where a version stands
 * from them, and names the versions it links to.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions, useQuery, useSuspenseQuery } from "@tanstack/react-query";

import { iki } from "./api";
import { ENTITIES } from "./entities";

export type AmendmentChain = Schemas["NotebookAmendmentChain"];
export type AmendmentVersion = Schemas["NotebookAmendmentVersion"];

/** Each entry's links, as `GET /notebook-entries/{ref}/amendments` gives them. */
export const AMENDMENTS = [...ENTITIES, "amendments"] as const;

/** An entry's links and whether it's the released conclusion. The record's own read has
 * them only for an entry in a chain; this answers for any entry, as the server decides
 * what a released entry is. */
export function amendmentsQuery(id: string) {
  return queryOptions({
    queryKey: [...AMENDMENTS, id],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-entries/{ref}/amendments", {
          params: { path: { ref: id } },
          signal,
        }),
      ),
  });
}

/**
 * Where a version stands in its chain:
 * - `current`: it's the current signed conclusion;
 * - `superseded`: it was released, and a released addendum supersedes it;
 * - `unreleased`: it's an addendum that isn't signed and released yet.
 */
export type Standing = "current" | "superseded" | "unreleased";

export function standing(id: string, chain: AmendmentChain): Standing {
  if (chain.current?.id === id) return "current";
  if (chain.amended_by) return "superseded";
  // Only a released entry can be amended, so one that isn't current and isn't superseded
  // is an addendum still on its way to release.
  return "unreleased";
}

/** Whether a released entry, as its links say, is the one to amend: the current conclusion,
 * with no addendum in review already. */
export function amendable(id: string, chain: AmendmentChain | null | undefined): boolean {
  return Boolean(chain && chain.current?.id === id && !chain.pending && !chain.amended_by);
}

/** The entry an addendum amends, as its own value has it: set by the server when the
 * addendum is started, and never changed (ADR 0361). */
export function amendsValue(
  values: Record<string, unknown>,
): { record_id: string; record_revision: number; reason: string } | undefined {
  const rows = values["amendment"];
  if (!Array.isArray(rows) || !rows.length) return undefined;
  const row = rows[0] as Record<string, unknown>;
  return typeof row["record_revision"] === "number" && typeof row["reason"] === "string"
    ? {
        record_id: typeof row["record_id"] === "string" ? row["record_id"] : "",
        record_revision: row["record_revision"],
        reason: row["reason"],
      }
    : undefined;
}

/** The versions a chain links to, other than `self`, each once. */
export function linkedIds(chain: AmendmentChain | null | undefined, self?: string): string[] {
  if (!chain) return [];
  const ids = [chain.amends, chain.amended_by, chain.pending, chain.current].flatMap((v) =>
    v && v.id !== self ? [v.id] : [],
  );
  return [...new Set(ids)];
}

export interface VersionName {
  hrid: string;
  title: string;
}

/** Names as a page reads them: each linked version's HRID and title, or null for one the
 * reader can no longer open, as access may have changed since the chain was read. */
type Names = Readonly<Record<string, VersionName | null>>;

async function nameOf(id: string, signal: AbortSignal): Promise<VersionName | null> {
  const read = await iki.GET("/api/v1/entities/{ref}", { params: { path: { ref: id } }, signal });
  if (read.response.status === 404 || read.response.status === 403) return null;
  const entity = unwrap(read);
  return { hrid: entity.hrid, title: entity.title };
}

/** The names of these versions, each read once, side by side. */
function versionNamesQuery(ids: readonly string[]) {
  const sorted = [...new Set(ids)].sort();
  return queryOptions({
    queryKey: [...AMENDMENTS, "names", ...sorted],
    queryFn: async ({ signal }): Promise<Names> => {
      const read = await Promise.all(sorted.map((id) => nameOf(id, signal)));
      return Object.fromEntries(sorted.map((id, at) => [id, read[at] ?? null]));
    },
    // An HRID never changes, and a title seldom does.
    staleTime: 5 * 60_000,
    // Nothing to name: there's nothing to wait for.
    ...(sorted.length ? {} : { initialData: {} }),
  });
}

function named(found: Names | undefined, known: ReadonlyMap<string, VersionName>) {
  const names = new Map(known);
  for (const [id, name] of Object.entries(found ?? {})) if (name) names.set(id, name);
  return names;
}

/**
 * The HRID and title of each entry a chain links to, read as the reader may open it:
 * `known` are those the page has already (the rows of a list, say), which aren't read again.
 * One read per other entry, and none for a record in no chain. Each is named once it's
 * read: until then a link says what it is without its name.
 */
export function useVersionNames(
  ids: readonly string[],
  known: ReadonlyMap<string, VersionName> = new Map(),
): Map<string, VersionName> {
  const found = useQuery(versionNamesQuery(ids.filter((id) => !known.has(id))));
  return named(found.data, known);
}

/** As `useVersionNames`, waiting for every name: for a page that says first of all which
 * version is current, which is drawn once, named, rather than moving as names come. */
export function useVersionNamesNow(ids: readonly string[]): Map<string, VersionName> {
  return named(useSuspenseQuery(versionNamesQuery(ids)).data, new Map());
}

/** How a version reads in a sentence: "NBK-000012 · Corrected thermal shift". */
export function versionText(name: VersionName | undefined, fallback = "An entry"): string {
  if (!name) return fallback;
  return name.title && name.title !== name.hrid ? `${name.hrid} · ${name.title}` : name.hrid;
}
