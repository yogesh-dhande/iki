/**
 * A project's Entities tab: the one table of records (ADR 0176), held to the project, with
 * the same type pills as All entities, counting the project's records, and its library
 * besides: its collections, saved searches and new entities.
 */

import { useQuery } from "@tanstack/react-query";
import { useNavigate, useSearch } from "@tanstack/react-router";

import { typesQuery } from "../entities";
import { sentToField } from "../filters";
import { usePageTitle } from "../layout";
import { EntityGrid } from "./entity-grid";
import { projectRecordsQuery, useProjectPage } from "../project";
import { Loading, ProblemAlert } from "../ui";
import { problemOf } from "../api";

/** The project's entities: every type, its collections and saved searches. */
export function ProjectEntities() {
  const { project, counts } = useProjectPage();
  const search = useSearch({ from: "/projects/$slug/entities" });
  const navigate = useNavigate({ from: "/projects/$slug/entities" });
  const grid = useQuery({ ...projectRecordsQuery(project.id), enabled: project.can.read });
  // The installed types, as every page has them: this tab's own read is the project's.
  const installed = useQuery(typesQuery);
  const types = installed.data ?? [];
  const type = types.find((t) => t.name === search.type);
  usePageTitle(`${type ? type.label_plural : "Entities"} · ${project.name}`);
  if (!project.can.read)
    return <p className="empty">Only its members can see this project’s entities.</p>;
  if (grid.isError) return <ProblemAlert problem={problemOf(grid.error)} />;
  if (installed.isError) return <ProblemAlert problem={problemOf(installed.error)} />;
  if (!grid.data || !installed.data) return <Loading label="Opening its table…" />;
  const sentTo = grid.data.sent_to;
  const requests = type ? Boolean(type.request) : types.some((t) => t.request);
  return (
    <EntityGrid
      project={project}
      types={types}
      projectGrid={{ views: grid.data.views, saved: grid.data.saved_searches, counts }}
      search={search}
      change={(update, replace) => {
        void navigate({ search: update, ...(replace ? { replace } : {}) });
      }}
      extra={requests ? [sentToField([project, ...sentTo.filter((p) => p.id !== project.id)])] : []}
      library
      pills
    />
  );
}
