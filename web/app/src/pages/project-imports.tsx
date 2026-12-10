/**
 * Importing a bundle from another Iki deployment (ADR 0096): the Import card in a project's
 * settings uploads one, and lists the project's imports. Each import's page
 * (project-import.tsx) shows what Iki found when it checked it, and the plan for each entity
 * and person, before anything changes.
 */
import { ApiError, isProblem, unwrap, type Schemas } from "@ikisci/sdk";
import {
  infiniteQueryOptions,
  queryOptions,
  useInfiniteQuery,
  type InfiniteData,
  type UseInfiniteQueryResult,
} from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useId, useRef, useState } from "react";

import { whileWorking } from "../activity";
import { iki, problemOf, queryClient, type Project } from "../api";
import { UploadLimit, UploadStatus } from "../file-upload";
import { Badge, Button, Loading, ProblemAlert, Time, useMessages } from "../ui";
import {
  bundleCap,
  checkCap,
  progressLabel,
  sendParts,
  sha256Of,
  startAnswer,
  uploadError,
  type Progress,
} from "../uploads";
import { BUNDLE_IMPORT_STATE } from "../status-words";

export type Import = Schemas["ImportOut"];
export type Planned = Schemas["ImportEntityOut"];
export type Action = Planned["action"];

export const IMPORTS = "imports";

/** The project's imports, newest first, a page at a time ("Show older"); read again while
 * one is being checked or applied. */
function importsQuery(projectId: string) {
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

export function importQuery(id: string) {
  return queryOptions({
    queryKey: [IMPORTS, id],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/imports/{import_id}", {
          params: { path: { import_id: id } },
          signal,
        }),
      ),
    refetchInterval: (query) =>
      query.state.data?.state === "planning" ||
      query.state.data?.state === "uploading" ||
      query.state.data?.state === "scanning" ||
      query.state.data?.state === "applying"
        ? 2000
        : false,
  });
}

export function planResponse<T>(
  id: string,
  result: { data?: T; error?: unknown; response: Response },
): T {
  if (isProblem(result.error) && result.error.code === "stale_plan") {
    void queryClient.invalidateQueries({ queryKey: importQuery(id).queryKey, exact: true });
  }
  return unwrap(result);
}

/** A page of a plan that has since been replaced, or of an import since discarded: the
 * import has been read again, and the page shows it now, reading its plan from the start. */
export class PlanReplaced extends ApiError {}

/** A page of the plan `made` shows. A page that answers stale_plan belongs to a plan that's
 * been replaced: the import is read again first, so the page goes on to show the current
 * plan, or the import's state now, rather than an error. */
async function planPage<T>(
  made: Import,
  result: { data?: T; error?: unknown; response: Response },
): Promise<T> {
  if (isProblem(result.error, "stale_plan")) {
    // Read afresh, even if a read began before the plan was replaced.
    const { queryKey } = importQuery(made.id);
    await queryClient.invalidateQueries({ queryKey, exact: true });
    const now = queryClient.getQueryData(queryKey);
    if (now && (now.planned_at !== made.planned_at || now.state !== made.state)) {
      throw new PlanReplaced(result.error);
    }
  }
  return unwrap(result);
}

// Applying a reviewed plan keeps its rows and their order, and fills in the generated HRIDs
// and placeholder accounts: the pages are read again once it's applied.
export function plannedQuery(made: Import, action: Action | undefined) {
  return infiniteQueryOptions({
    queryKey: [IMPORTS, made.id, made.planned_at, made.state, "entities", action ?? "all"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      planPage(
        made,
        await iki.GET("/api/v1/imports/{import_id}/entities", {
          params: {
            path: { import_id: made.id },
            query: {
              limit: 100,
              ...(made.planned_at ? { planned_at: made.planned_at } : {}),
              ...(action ? { action } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function peopleQuery(made: Import) {
  return infiniteQueryOptions({
    queryKey: [IMPORTS, made.id, made.planned_at, made.state, "people"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      planPage(
        made,
        await iki.GET("/api/v1/imports/{import_id}/people", {
          params: {
            path: { import_id: made.id },
            query: {
              limit: 100,
              ...(made.planned_at ? { planned_at: made.planned_at } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** Uploads a bundle to import into the project, as a file is uploaded (ADR 0036). Iki then
 * checks it and plans the import. The person waits on it, so they count as active while it
 * runs (ADR 0153). */
export function importBundle(
  file: File,
  projectId: string,
  onProgress: (progress: Progress) => void,
  signal?: AbortSignal,
): Promise<Import> {
  return whileWorking(() => sendBundle(file, projectId, onProgress, signal));
}

async function sendBundle(
  file: File,
  projectId: string,
  onProgress: (progress: Progress) => void,
  signal?: AbortSignal,
): Promise<Import> {
  // Bundles keep their own size limit, which the server checks; this is the scan's.
  await checkCap(file, bundleCap);
  onProgress({ phase: "hashing", done: 0, total: file.size });
  const hash = await sha256Of(
    file,
    (done) => {
      onProgress({ phase: "hashing", done, total: file.size });
    },
    signal,
  );
  const started = await startAnswer(
    iki.POST("/api/v1/projects/{project_id}/imports", {
      params: { path: { project_id: projectId } },
      body: { name: file.name, size: file.size, sha256: hash },
    }),
  );
  const path = { import_id: started.id };
  try {
    await sendParts(
      file,
      started.parts,
      started.parts[0]?.size ?? file.size,
      async (numbers) =>
        unwrap(
          await iki.POST("/api/v1/imports/{import_id}/parts", {
            params: { path },
            body: { numbers },
          }),
        ),
      onProgress,
      signal,
    );
    onProgress({ phase: "checking" });
    return unwrap(await iki.POST("/api/v1/imports/{import_id}/complete", { params: { path } }));
  } catch (error) {
    if (signal?.aborted) {
      // Nothing half-sent is kept.
      void iki.DELETE("/api/v1/imports/{import_id}", { params: { path } });
    }
    throw error;
  }
}

// --- The card in settings -----------------------------------------------------------------

export function Imports({ project }: { project: Project }) {
  const { say } = useMessages();
  const navigate = useNavigate();
  const id = useId();
  const imports = useInfiniteQuery(importsQuery(project.id));
  const [file, setFile] = useState<File>();
  const [progress, setProgress] = useState<Progress>();
  const [error, setError] = useState<string>();
  const transfer = useRef<AbortController>(undefined);

  async function send(chosen: File) {
    setFile(chosen);
    setError(undefined);
    const controller = new AbortController();
    transfer.current = controller;
    try {
      const made = await importBundle(chosen, project.id, setProgress, controller.signal);
      say(`Uploaded ${chosen.name}. Iki is checking it and planning the import.`);
      await navigate({
        to: "/projects/$slug/imports/$importId/",
        params: { slug: project.slug, importId: made.id },
      });
    } catch (caught) {
      if (!controller.signal.aborted) setError(uploadError(caught));
    } finally {
      setProgress(undefined);
      setFile(undefined);
    }
  }

  return (
    <section className={imports.data?.pages[0]?.items.length ? "card card-wide" : "card"}>
      <h2 className="section-title">Import</h2>
      <p>
        Bring in a bundle exported from another Iki deployment that this one trusts, such as from
        staging. Iki checks it and shows what importing it would do before anything changes.
      </p>
      {file && progress ? (
        <div className="upload">
          <p className="visually-hidden" role="status">
            {progressLabel(progress, file.name)}
          </p>
          <p aria-hidden="true">
            <UploadStatus name={file.name} progress={progress} />
          </p>
          {progress.phase === "checking" || progress.phase === "scanning" ? (
            <progress aria-label={progressLabel(progress, file.name)} />
          ) : (
            <>
              <progress
                aria-label={`${progress.phase === "hashing" ? "Reading" : "Uploading"} ${file.name}`}
                max={progress.total || 1}
                value={progress.done}
              />
              <Button
                variant="quiet"
                label={`Cancel uploading ${file.name}`}
                onClick={() => {
                  transfer.current?.abort();
                }}
              >
                Cancel
              </Button>
            </>
          )}
        </div>
      ) : (
        <div className={error ? "field field-invalid" : "field"}>
          <label htmlFor={`${id}-bundle`}>Bundle</label>
          <input
            id={`${id}-bundle`}
            type="file"
            accept=".tar.gz,.tgz,application/gzip"
            aria-invalid={error ? "true" : undefined}
            aria-describedby={error ? `${id}-error` : `${id}-help`}
            onChange={(event) => {
              const chosen = event.target.files?.[0];
              event.target.value = "";
              if (chosen) void send(chosen);
            }}
          />
          {error ? (
            <p className="field-error" id={`${id}-error`}>
              {error}
            </p>
          ) : (
            <p className="field-help" id={`${id}-help`}>
              A .iki-bundle.tar.gz file, from another deployment’s Export card.{" "}
              <UploadLimit cap={bundleCap} noun="bundles" />
            </p>
          )}
        </div>
      )}
      <ImportList project={project} query={imports} />
    </section>
  );
}

function ImportList({
  project,
  query,
}: {
  project: Project;
  query: UseInfiniteQueryResult<InfiniteData<Schemas["Page_ImportOut_"]>>;
}) {
  if (query.isError) return <ProblemAlert problem={problemOf(query.error)} />;
  if (!query.data) return <Loading label="Finding its imports…" />;
  const items = query.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return null;
  return (
    <>
      <table className="table">
        <caption className="visually-hidden">Imports, newest first</caption>
        <thead>
          <tr>
            <th scope="col">Uploaded</th>
            <th scope="col">From</th>
            <th scope="col">State</th>
          </tr>
        </thead>
        <tbody>
          {items.map((made) => (
            <tr key={made.id}>
              <td>
                <Link
                  to="/projects/$slug/imports/$importId/"
                  params={{ slug: project.slug, importId: made.id }}
                >
                  {made.name}
                </Link>
                <br />
                <span className="muted">
                  <Time value={made.created_at} /> by {made.requested_by.name}
                </span>
              </td>
              <td>
                {made.source ? (
                  <>
                    {made.source.deployment}
                    <br />
                    <span className="muted">{made.source.selection}</span>
                  </>
                ) : (
                  <span className="muted">Not read yet</span>
                )}
              </td>
              <td>
                <Badge muted={made.state !== "planned"}>{BUNDLE_IMPORT_STATE[made.state]}</Badge>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {query.hasNextPage ? (
        <div className="actions">
          <Button
            busy={query.isFetchingNextPage}
            busyText="Loading…"
            label="Show older imports"
            onClick={() => void query.fetchNextPage()}
          >
            Show older
          </Button>
        </div>
      ) : null}
    </>
  );
}
