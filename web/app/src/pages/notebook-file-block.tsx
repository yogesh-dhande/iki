/**
 * A file block's file (ADR 0335, 62v): its name, size and SHA-256, a preview where Iki can
 * show its format, the records imported from it and the runs it started, with their status,
 * and, while the entry is written, its earlier files once it's been replaced.
 *
 * It keeps its height from the moment it shows: what's read after the document has shown
 * (the file, what it made, its runs) fills lines that are already there, so nothing under
 * it moves as someone reaches for it.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId, useState } from "react";
import {
  Button as AriaButton,
  Dialog,
  Heading,
  Menu,
  MenuItem,
  MenuTrigger,
  Modal,
  ModalOverlay,
  Popover,
} from "react-aria-components";

import { everyPage, iki, problemOf } from "../api";
import { formatSize } from "../entities";
import { downloadHref, fileQuery, fileRunsQuery, type UsingRun } from "../files";
import { PreviewButton } from "../previews/preview-places";
import { RUN_STATUS } from "../status-words";
import { Button, buttonClass, Loading, Time } from "../ui";

export interface NotebookFileContext {
  entry: string;
  draft: boolean;
  project?: { id: string; slug: string } | undefined;
  revision?: number | undefined;
}

/** Runs still on their way: their status is read again until they're done. */
const ACTIVE = new Set<UsingRun["status"]>(["awaiting_approval", "queued", "running", "parked"]);

function fileBlockRecordsQuery(
  context: NotebookFileContext | undefined,
  block: string | null | undefined,
  id: string,
) {
  return {
    queryKey: [
      "notebook-file-records",
      context?.entry,
      block,
      id,
      context?.revision,
      context?.draft,
    ],
    enabled: Boolean(context?.entry && block),
    queryFn: async ({ signal }: { signal: AbortSignal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-entries/{ref}/file-blocks/{block_id}/records", {
          signal,
          params: {
            path: { ref: context?.entry ?? "", block_id: block ?? "" },
            query: context?.draft
              ? { draft: true }
              : context?.revision
                ? { revision: context.revision }
                : {},
          },
        }),
      ),
  };
}

/** The runs that took the file in, as a param or an input: what it started. */
function started(runs: readonly UsingRun[]): UsingRun[] {
  return runs.filter((run) => run.roles.some((role) => role === "param" || role === "input"));
}

function runsText(runs: readonly UsingRun[]): string {
  if (!runs.length) return "no runs";
  const counts = new Map<string, number>();
  for (const run of runs) {
    const said = RUN_STATUS[run.status].toLowerCase();
    counts.set(said, (counts.get(said) ?? 0) + 1);
  }
  const parts = [...counts].map(([said, n]) => (runs.length === 1 ? said : `${String(n)} ${said}`));
  return `${String(runs.length)} ${runs.length === 1 ? "run" : "runs"}: ${parts.join(", ")}`;
}

/** A file block's file and what came of it. `menu` is the editor's own actions for it. */
export function FileBlockCard({
  id,
  block,
  context,
}: {
  id: string;
  block?: string | null | undefined;
  context?: NotebookFileContext | undefined;
}) {
  const detailsId = useId();
  const [open, setOpen] = useState(false);
  const file = useQuery(fileQuery(id));
  const records = useQuery(fileBlockRecordsQuery(context, block, id));
  const runs = useInfiniteQuery({
    ...fileRunsQuery(id),
    refetchInterval: (query) =>
      query.state.data?.pages.some((p) => p.items.some((run) => ACTIVE.has(run.status)))
        ? 5000
        : false,
  });
  const project = context?.project;
  const offered = useQuery({
    queryKey: ["notebook-file-actions", project?.id, id],
    enabled: Boolean(project),
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/files/{file_id}/actions", {
            signal,
            params: { path: { file_id: id }, query: { ...page, project_id: project?.id ?? "" } },
          }),
        ),
      ),
  });
  const data = file.data;
  const made = records.data?.items ?? [];
  const madeMore = Boolean(records.data?.next_cursor);
  const ran = started(runs.data?.pages.flatMap((p) => p.items) ?? []);
  const reading = (records.isLoading && Boolean(block)) || runs.isLoading;
  const actions = (offered.data ?? []).flatMap((action) =>
    action.params.map((param) => ({ action, param })),
  );
  const summary = reading
    ? "Reading what came of it…"
    : `${made.length || madeMore ? `${String(made.length)}${madeMore ? "+" : ""} ${made.length === 1 && !madeMore ? "record" : "records"} imported` : "No records imported"}, ${runsText(ran)}.`;

  return (
    <div className="nb-file nb-file-block">
      <p className="nb-file-line">
        <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" />
          <path d="M14 3v5h5" />
        </svg>
        {data ? (
          <Link to="/files/$id/" params={{ id }} className="nb-file-name">
            {data.name}
          </Link>
        ) : file.error ? (
          <span className="nb-missing">{problemOf(file.error).detail}</span>
        ) : (
          <span className="muted">Loading the file…</span>
        )}
      </p>
      <div className="nb-file-meta">
        {data ? (
          <>
            <span className="muted">{formatSize(data.size)}</span>
            <span className="nb-file-sum muted" title={`SHA-256 ${data.sha256}`}>
              SHA-256 <code>{data.sha256.slice(0, 12)}…</code>
              <span className="visually-hidden">, the file’s checksum</span>
            </span>
            {!data.scan.usable ? (
              <span className="nb-missing">Waiting for its malware scan, or held by it.</span>
            ) : null}
            <span className="nb-file-actions">
              <PreviewButton id={id} name={data.name} mediaType={data.media_type} />
              {data.scan.usable ? (
                <a className={buttonClass("quiet")} href={downloadHref(id)} download={data.name}>
                  Download
                </a>
              ) : null}
              {project && actions.length ? (
                <MenuTrigger>
                  <AriaButton className="button button-quiet">
                    Run…
                    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                      <path d="m6 9 6 6 6-6" />
                    </svg>
                  </AriaButton>
                  <Popover className="menu-popover" placement="bottom end">
                    <Menu className="menu" aria-label={`Run an action on ${data.name}`}>
                      {actions.map(({ action, param }) => (
                        <MenuItem
                          key={`${action.name}:${param}`}
                          id={`${action.name}:${param}`}
                          className="menu-item"
                          textValue={action.label}
                          href={`/projects/${project.slug}/runs/new/?${new URLSearchParams({ action: action.name, file: id, fileParam: param }).toString()}`}
                        >
                          {action.label}
                          {action.params.length > 1 ? ` (${param})` : ""}
                        </MenuItem>
                      ))}
                    </Menu>
                  </Popover>
                </MenuTrigger>
              ) : null}
            </span>
          </>
        ) : null}
      </div>
      <p className="nb-file-uses">
        <span className="nb-file-summary">{summary}</span>
        {!reading && (made.length || ran.length) ? (
          <Button
            variant="quiet"
            aria-expanded={open}
            aria-controls={detailsId}
            onClick={() => {
              setOpen(!open);
            }}
          >
            {open ? "Hide" : "Show"}
          </Button>
        ) : null}
      </p>
      <div id={detailsId} hidden={!open} className="nb-file-details">
        {made.length ? (
          <ul className="value-list" aria-label="Imported records">
            {made.map((item) => (
              <li key={item.record_id}>
                <Link
                  to="/entities/$ref/revisions/$number/"
                  params={{ ref: item.record_id, number: String(item.record_revision) }}
                >
                  {item.hrid} · revision {item.record_revision}
                </Link>
              </li>
            ))}
          </ul>
        ) : null}
        {ran.length ? (
          <ul className="value-list" aria-label="Runs it started">
            {ran.map((run) => (
              <li key={run.id}>
                <Link to="/runs/$ref/" params={{ ref: run.hrid }}>
                  {run.hrid}
                </Link>{" "}
                {run.label} · <span className="nb-run-status">{RUN_STATUS[run.status]}</span>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  );
}

type FileVersion = Schemas["NotebookFileVersion"];

/** A file block's files, newest first: the one it holds, and each it held before, with the
 * revision that first kept it. Any earlier one can be put back. */
export function FileVersionsDialog({
  entry,
  block,
  current,
  onRestore,
  onClose,
}: {
  entry: string;
  block: string;
  current: string;
  onRestore?: (version: FileVersion) => void;
  onClose: () => void;
}) {
  const versions = useQuery({
    queryKey: ["notebook-file-versions", entry, block],
    queryFn: ({ signal }) =>
      everyPage(async (page) =>
        unwrap(
          await iki.GET("/api/v1/notebook-entries/{ref}/file-blocks/{block_id}/versions", {
            signal,
            params: { path: { ref: entry, block_id: block }, query: page },
          }),
        ),
      ),
    staleTime: 0,
  });
  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body">
          {({ close }) => (
            <>
              <Heading slot="title" className="section-title">
                The block’s files
              </Heading>
              <p className="muted">
                Each file this block has held, newest first. Replacing a file keeps the earlier one
                here and in the entry’s history.
              </p>
              {versions.error ? (
                <p className="nb-missing">{problemOf(versions.error).detail}</p>
              ) : !versions.data ? (
                <Loading label="Loading its files…" />
              ) : (
                <ol className="rows nb-file-versions" aria-label="Files, newest first">
                  {versions.data.map((version) => (
                    <li key={`${version.file_id}:${String(version.edit)}`} className="row">
                      <div>
                        {version.file ? (
                          <Link to="/files/$id/" params={{ id: version.file.id }}>
                            {version.file.name}
                          </Link>
                        ) : (
                          <span className="muted">A file you can no longer open</span>
                        )}
                        {version.file_id === current ? (
                          <>
                            {" "}
                            <span className="badge">Current</span>
                          </>
                        ) : null}
                        <p className="muted">
                          {version.file ? `${formatSize(version.file.size)} · ` : ""}
                          Added <Time value={version.saved_at} />
                          {version.revision
                            ? `, first kept in revision ${String(version.revision)}`
                            : ", not in a revision yet"}
                        </p>
                        {version.file ? (
                          <p className="muted nb-file-sum">
                            SHA-256 <code>{version.file.sha256}</code>
                          </p>
                        ) : null}
                      </div>
                      {version.file && version.file_id !== current && onRestore ? (
                        <Button
                          variant="quiet"
                          label={`Use again: ${version.file.name}`}
                          onClick={() => {
                            onRestore(version);
                            close();
                          }}
                        >
                          Use again
                        </Button>
                      ) : null}
                    </li>
                  ))}
                </ol>
              )}
              <div className="actions">
                <Button variant="quiet" onClick={close}>
                  Close
                </Button>
              </div>
            </>
          )}
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
