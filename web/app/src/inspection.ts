/**
 * Inspection exports (ADR 0343): a readable copy of one record revision as a PDF, or an
 * inspection pack of records with their readable copies inside a signed bundle. What the
 * request, the project's list and an export's page share: how they're read, and how what
 * an export left out is said.
 *
 * Other pages add what they freeze into an export here: a new omission's words go in
 * {@link OMISSIONS}, under the key the server's `result.omissions` uses.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";

import { iki } from "./api";

export type Inspection = Schemas["InspectionDetailOut"];
export type InspectionListed = Schemas["InspectionOut"];
export type InspectionRecord = Schemas["InspectionRecordOut"];

export const INSPECTIONS = ["inspection-exports"] as const;

/** Whether it's still being written: its page and list look again until it isn't. */
export function writing(made: { state: InspectionListed["state"] }): boolean {
  return made.state === "queued" || made.state === "writing";
}

/** One export, as its requester reads it: every few seconds while it's written. */
export function inspectionQuery(id: string) {
  return queryOptions({
    queryKey: [...INSPECTIONS, id],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/inspection-exports/{export_id}", {
          params: { path: { export_id: id } },
          signal,
        }),
      ),
    refetchInterval: (query) => (query.state.data && writing(query.state.data) ? 2000 : false),
  });
}

/** The exports you asked for in a project, newest first, a page at a time. */
export function inspectionsQuery(projectId: string) {
  return infiniteQueryOptions({
    queryKey: [...INSPECTIONS, "project", projectId],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/inspection-exports", {
          params: {
            path: { project_id: projectId },
            query: { limit: 25, ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: (query) =>
      query.state.data?.pages.some((p) => p.items.some(writing)) ? 2000 : false,
  });
}

/** What each kind of export is, in a word or two. */
export function kindText(made: Pick<InspectionListed, "kind" | "linked">): string {
  if (made.kind === "copy") return "Readable copy";
  return made.linked ? "Inspection pack, with linked records" : "Inspection pack";
}

/** What it was asked for: "LOT-000042, revision 3", or the first and how many more. */
export function selectionText(made: Pick<InspectionListed, "selected">): string {
  const [first, ...rest] = made.selected;
  if (!first) return "Records you can no longer read";
  const named = `${first.hrid}, revision ${String(first.revision)}`;
  return rest.length ? `${named} and ${String(rest.length)} more` : named;
}

/**
 * What an export left out, said to its reader, by the key `result.omissions` gives it.
 * The PDF and the pack say the same in their own words. An unknown key still shows, by
 * {@link omissionText}.
 */
export const OMISSIONS: Record<string, string> = {
  amendments_withheld: "Links to amendments you couldn’t read when it was written are left out.",
  comment_threads_unavailable: "It was asked for before comments were frozen into exports.",
  comment_events_limit: "It holds only the first 2,000 comment events.",
  evidence_unavailable:
    "Some history or signatures from when you asked for it are missing. They were deleted, or your access changed, before it was written.",
  notebook_edits_withheld:
    "Some notebook reasons are shown without the edits that gave them, because the exporter can't read the entry's owning project.",
  files_held: "Original files the scan policy holds are listed by checksum, without their bytes.",
  external_files: "Originals registered at an outside location are listed there, by checksum.",
  image_previews_omitted: "Some images couldn’t be shown in the PDF. Their originals are listed.",
  image_first_frames: "Images with several frames show their first frame in the PDF.",
  mentions_unreadable:
    "Some mentioned records, files or runs you couldn’t open are shown without a name.",
};

export function omissionText(key: string): string {
  return OMISSIONS[key] ?? `Left out: ${key.replaceAll("_", " ")}.`;
}

/** Whether nothing was withheld or left out of a ready export. */
export function complete(result: Schemas["InspectionResult"]): boolean {
  return result.withheld === 0 && Object.keys(result.omissions).length === 0;
}

/** The command that checks a pack offline, with the key Iki signed it with. */
export function verifyCommand(made: Pick<InspectionListed, "file_name" | "verify_with">): string {
  const by = made.verify_with;
  return by ? `iki bundle verify ${made.file_name} --trust ${by.deployment}=${by.key}` : "";
}
