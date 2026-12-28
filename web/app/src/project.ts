/** The project a page is about, and what its pages share about it. */

import { unwrap } from "@ikisci/sdk";
import { queryOptions, useSuspenseQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";

import {
  iki,
  meQuery,
  projectQuery,
  queryClient,
  problemOf,
  useApiMutation,
  type Project,
} from "./api";
import { ENTITIES } from "./entities";
import { useMessages } from "./ui";

export const PROJECT_PAGES = [...ENTITIES, "project-pages"] as const;
export const PROJECT_OVERVIEWS = [...ENTITIES, "project-overviews"] as const;
export const PROJECT_RECORDS = [...ENTITIES, "project-records"] as const;

export function projectPageQuery(slug: string) {
  return queryOptions({
    queryKey: [...PROJECT_PAGES, slug],
    queryFn: async ({ signal }) => {
      const { id } = await queryClient.query(projectQuery(slug));
      return unwrap(
        await iki.GET("/api/v1/projects/{project_id}/page", {
          params: { path: { project_id: id } },
          signal,
        }),
      );
    },
  });
}

export function projectOverviewQuery(projectId: string) {
  return queryOptions({
    queryKey: [...PROJECT_OVERVIEWS, projectId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/overview", {
          params: { path: { project_id: projectId } },
          signal,
        }),
      ),
  });
}

export function projectRecordsQuery(projectId: string) {
  return queryOptions({
    queryKey: [...PROJECT_RECORDS, projectId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/entities-page", {
          params: { path: { project_id: projectId } },
          signal,
        }),
      ),
  });
}

export function useProjectPage() {
  const { slug } = useParams({ from: "/projects/$slug" });
  return useSuspenseQuery(projectPageQuery(slug)).data;
}

/** The project the current page is about, from the `$slug` in its address. */
export function useProject(): Project {
  return useProjectPage().project;
}

/** An Org Admin who isn't a project Admin makes themselves one. The server records it. */
export function useJoinAsAdmin(project: Project) {
  const me = useSuspenseQuery(meQuery).data;
  const { say } = useMessages();
  const join = useApiMutation(async () =>
    unwrap(
      await iki.PUT("/api/v1/projects/{project_id}/members/users/{user_id}", {
        params: { path: { project_id: project.id, user_id: me.id } },
        body: { role: "admin" },
      }),
    ),
  );
  return {
    join: () => {
      join.mutate(undefined, {
        onSuccess: () => {
          say(`You’re now an Admin of ${project.name}.`);
        },
      });
    },
    busy: join.isPending,
    problem: join.error ? problemOf(join.error) : undefined,
  };
}
