import { unwrap } from "@ikisci/sdk";
import { infiniteQueryOptions } from "@tanstack/react-query";

import { iki } from "./api";

export const IMPORTS = "imports";

/** The project's imports, newest first, a page at a time ("Show older"); read again while
 * one is being checked or applied. */
export function importsQuery(projectId: string) {
  return infiniteQueryOptions({
    queryKey: [IMPORTS, "project", projectId],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/imports", {
          params: {
            path: { project_id: projectId },
            query: { limit: 25, ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: (query) =>
      query.state.data?.pages.some((p) =>
        p.items.some(
          (i) => i.state === "scanning" || i.state === "planning" || i.state === "applying",
        ),
      )
        ? 2000
        : false,
  });
}
