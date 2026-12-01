/**
 * A project's folders (ADR 0337): plain rows in the project, outside records and their
 * revisions, each holding references to records. A record is stored once and can be in
 * several folders; taking it out of one never deletes it, and filing never makes a
 * revision or touches a signature. These are the reads the Folders tab, the folder picker,
 * a record's page and its audit trail make, and the address the Folders tab keeps.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";

import { everyPage, iki } from "./api";
import { ENTITIES } from "./entities";

export type FolderItem = Schemas["FolderItem"];
export type FolderRecord = Schemas["FolderRecord"];
export type FolderCrumb = Schemas["FolderCrumb"];
export type FolderFound = Schemas["FolderFound"];
export type FolderMembership = Schemas["FolderMembership"];
export type OrganizationEvent = Schemas["OrganizationEventOut"];
export type FolderSort = "name" | "updated" | "newest";
export type DeleteMode = "empty" | "move_up" | "remove_tree";

/** Kept under the records' key: a record created, renamed or archived changes what a
 * folder lists, and every write to records refreshes it (refreshes.ts). */
export const FOLDERS = [...ENTITIES, "folders"] as const;

/** The most a change takes at once, as the API does. */
export const MAX_FILED = 100;

/** The Folders tab's address: ?folder=<id>&type=<type>&sort=updated. */
export interface FolderSearch {
  folder?: string | undefined;
  type?: string | undefined;
  sort?: Exclude<FolderSort, "name"> | undefined;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const TYPE = /^[a-z][a-z0-9_]*\/[a-z][a-z0-9_]*\.[A-Za-z][A-Za-z0-9_]*$/;

export function validateFolderSearch(search: Record<string, unknown>): FolderSearch {
  const out: FolderSearch = {};
  const { folder, type, sort } = search;
  if (typeof folder === "string" && UUID.test(folder)) out.folder = folder;
  if (typeof type === "string" && TYPE.test(type)) out.type = type;
  if (sort === "updated" || sort === "newest") out.sort = sort;
  return out;
}

/** What one folder holds, or the project's top level: its folders first, then the records
 * the reader can open, a page at a time. */
export function folderContentsQuery(
  projectId: string,
  folder: string | undefined,
  options: { type?: string | undefined; sort?: FolderSort | undefined } = {},
) {
  const sort = options.sort ?? "name";
  return infiniteQueryOptions({
    queryKey: [...FOLDERS, projectId, "contents", folder ?? null, options.type ?? null, sort],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/folder-contents", {
          params: {
            path: { project_id: projectId },
            query: {
              limit: 50,
              sort,
              ...(folder ? { folder } : {}),
              ...(options.type ? { type: [options.type] } : {}),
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

/** The folders directly inside one, or at the top level: a branch of the tree. */
export function subfoldersQuery(projectId: string, parent: string | undefined) {
  return queryOptions({
    queryKey: [...FOLDERS, projectId, "subfolders", parent ?? null],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/projects/{project_id}/folder-contents", {
            params: {
              path: { project_id: projectId },
              query: {
                ...page,
                kind: "folder",
                sort: "position",
                ...(parent ? { folder: parent } : {}),
              },
            },
            signal,
          }),
        ),
      ).then((items) => items.filter((item): item is FolderItem => item.kind === "folder")),
  });
}

/** The project's folders whose names contain `q`, by name, each with its path: what the
 * folder picker offers. */
export function folderSearchQuery(projectId: string, q: string) {
  return infiniteQueryOptions({
    queryKey: [...FOLDERS, projectId, "search", q.trim()],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/folders", {
          params: {
            path: { project_id: projectId },
            query: { limit: 50, q: q.trim(), ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
}

/** Every folder the record is in, in each project the reader can read. */
export function recordFoldersQuery(ref: string) {
  return queryOptions({
    queryKey: [...FOLDERS, "of", ref.toUpperCase()],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/entities/{ref}/folders", {
            params: { path: { ref }, query: page },
            signal,
          }),
        ),
      ),
  });
}

/** The record's folder changes, newest first, for its audit trail: apart from its
 * revisions, as filing changes nothing in it. */
export function organizationEventsQuery(ref: string, person: string | undefined) {
  return infiniteQueryOptions({
    queryKey: [...FOLDERS, "events", ref.toUpperCase(), person ?? null],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/organization-events", {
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

/** A folder's path as people read it: "Cloning › Round 2". The top level is the project's. */
export function pathText(path: readonly { name: string }[], top = "Top level"): string {
  return path.length ? path.map((c) => c.name).join(" › ") : top;
}

/** "PLS-000012", "3 records", "2 folders and 3 records": what a change is about. */
export function countText(records: readonly { hrid: string }[], folders: number): string {
  const parts = [];
  if (folders) parts.push(folders === 1 ? "1 folder" : `${folders.toLocaleString()} folders`);
  if (records.length === 1 && !folders) parts.push(records[0]?.hrid ?? "1 record");
  else if (records.length)
    parts.push(records.length === 1 ? "1 record" : `${records.length.toLocaleString()} records`);
  return parts.join(" and ");
}

/** Records into a folder, or out of one, as the API takes them, all together or none:
 * `from` null adds, `to` null removes, both move; `only` files each in `to` alone, from
 * wherever it was. At most `MAX_FILED` at once. */
export async function changePlacements(
  projectId: string,
  records: readonly string[],
  from: string | null,
  to: string | null,
  only = false,
): Promise<string[]> {
  return unwrap(
    await iki.POST("/api/v1/projects/{project_id}/folder-placements", {
      params: { path: { project_id: projectId } },
      body: { records: [...records], from_folder: from, to_folder: to, only },
    }),
  ).records;
}

/** Folders into another, or to the top level (`parent` null), all together or none. */
export async function moveFolders(
  projectId: string,
  folders: readonly string[],
  parent: string | null,
): Promise<void> {
  unwrap(
    await iki.POST("/api/v1/projects/{project_id}/folder-moves", {
      params: { path: { project_id: projectId } },
      body: { folders: folders.map((id) => ({ id })), parent },
    }),
  );
}
