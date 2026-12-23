/**
 * Moves (ADR 0380): another deployment's work arriving here project by project, and this
 * deployment's own moving out, as Admin → Moves shows them to Org Admins.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions } from "@tanstack/react-query";

import { iki } from "./api";

export type IncomingMove = Schemas["MoveImportOut"];
export type IncomingProject = Schemas["MoveImportProjectOut"];
export type OutgoingMove = Schemas["OutgoingMoveOut"];

/** While a move is being imported or applied, its page reads again every few seconds. */
const BUSY = new Set<IncomingMove["state"]>(["importing", "applying"]);

export const incomingMovesQuery = queryOptions({
  queryKey: ["move-imports"],
  queryFn: async ({ signal }) =>
    unwrap(await iki.GET("/api/v1/move-imports", { params: { query: { limit: 50 } }, signal })),
});

export const outgoingMovesQuery = queryOptions({
  queryKey: ["moves"],
  queryFn: async ({ signal }) =>
    unwrap(await iki.GET("/api/v1/moves", { params: { query: { limit: 50 } }, signal })),
});

export function incomingMoveQuery(moveId: string) {
  return queryOptions({
    queryKey: ["move-imports", moveId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/move-imports/{move_id}", {
          params: { path: { move_id: moveId } },
          signal,
        }),
      ),
    refetchInterval: (query) =>
      query.state.data && BUSY.has(query.state.data.state) ? 5000 : false,
  });
}

/** Where the move stands here, in a sentence. */
export const MOVE_STATE: Record<IncomingMove["state"], string> = {
  importing: "Its bundles are arriving and being planned.",
  review: "Every project is planned: review the plans, then apply them.",
  applying: "Its projects are being applied, in order.",
  complete: "Every project is applied. End the move where it's from with its receipt.",
  stopped: "Some projects didn't apply: see why, fix it, then retry the move.",
  abandoned: "It was abandoned here: what wasn't applied was discarded.",
};

/** The projects of a move, each with whether it's applied together with the one before. */
export function grouped(
  projects: IncomingProject[],
): { project: IncomingProject; together: boolean }[] {
  return projects.map((project, index) => ({
    project,
    together: index > 0 && projects[index - 1]?.group === project.group,
  }));
}

/** What the plans of the projects not applied yet say to check first, project by project.
 * None keeps the move from being applied. */
export function toCheck(
  projects: IncomingProject[],
): { project: IncomingProject; warning: string }[] {
  return projects.flatMap((project) =>
    project.state === "applied"
      ? []
      : (project.bundle_import?.plan?.warnings ?? []).map((warning) => ({ project, warning })),
  );
}
