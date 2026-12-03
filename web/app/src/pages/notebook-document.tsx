/**
 * A notebook entry's document as it reads (ADR 0335): at a revision, in its draft for
 * someone who can't edit it, in a diff, and in the preview of starting from it. The same
 * dated margin and blocks as the editor, nothing editable. Text is drawn as text, never
 * as markup, and an image is shown from bytes checked against the SHA-256 Iki recorded.
 * A protocol's step reads as its instruction, whether it's required, and its outcome.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useState, type ReactNode } from "react";

import { everyPage, iki, problemOf } from "../api";
import { formatSize } from "../entities";
import { downloadHref, fileQuery } from "../files";
import {
  diffBodies,
  grouped,
  sectionDate,
  wordDiff,
  type DiffRow,
  type Piece,
  type ServerBlock,
} from "../notebook";
import { OPEN_WITH_PAGE, PreviewButton } from "../previews/preview-places";
import { StoredBytes, readMessage } from "../previews/source";
import { PROTOCOL_STEP_STATUS } from "../status-words";
import { buttonClass, Loading } from "../ui";
import { mentionText, useReferences } from "../notebook-references";
import { MentionChip, RecordBlockView } from "./notebook-mention";
import { ProseText } from "./notebook-prose";
import { ResultTableView } from "./notebook-table";

const INLINE = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);

/** An image block's picture, read from the store and checked, with its file's name. */
export function NotebookFigure({ id, caption }: { id: string; caption: string }) {
  const file = useQuery(fileQuery(id));
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const data = file.data;
  const inline =
    data && data.scan.usable && INLINE.has(data.media_type) && data.size <= OPEN_WITH_PAGE;
  useEffect(() => {
    if (!data || !inline) return;
    const abort = new AbortController();
    let made: string | null = null;
    new StoredBytes(data)
      .whole(abort.signal)
      .then((bytes) => {
        made = URL.createObjectURL(new Blob([bytes], { type: data.media_type }));
        setUrl(made);
      })
      .catch((error: unknown) => {
        if (!abort.signal.aborted) setFailed(readMessage(error));
      });
    return () => {
      abort.abort();
      if (made) URL.revokeObjectURL(made);
    };
  }, [data, inline]);
  if (file.error) return <p className="nb-missing">{problemOf(file.error).detail}</p>;
  if (!data) return <Loading label="Loading the image…" />;
  if (!data.scan.usable) {
    return (
      <p className="nb-missing">
        {data.name} is waiting for its malware scan, or the scan held it.
      </p>
    );
  }
  if (!inline || failed) {
    return (
      <div className="nb-file">
        <FileLine file={data} />
        {failed ? <p className="nb-missing">{failed}</p> : null}
      </div>
    );
  }
  return url ? (
    <img className="nb-image" src={url} alt={caption || data.name} decoding="async" />
  ) : (
    <Loading label={`Reading ${data.name}…`} />
  );
}

function FileLine({
  file,
}: {
  file: { id: string; name: string; size: number; media_type: string; scan: { usable: boolean } };
}) {
  return (
    <p className="nb-file-line">
      <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" />
        <path d="M14 3v5h5" />
      </svg>
      <Link to="/files/$id/" params={{ id: file.id }} className="nb-file-name">
        {file.name}
      </Link>
      <span className="muted">{formatSize(file.size)}</span>
      <PreviewButton id={file.id} name={file.name} mediaType={file.media_type} />
      {file.scan.usable ? (
        <a className={buttonClass("quiet")} href={downloadHref(file.id)} download={file.name}>
          Download
        </a>
      ) : null}
    </p>
  );
}

/** A file block's file: its name, size, a preview where Iki can show it, and download. */
export function NotebookFileCard({ id }: { id: string }) {
  const file = useQuery(fileQuery(id));
  if (file.error) return <p className="nb-missing">{problemOf(file.error).detail}</p>;
  if (!file.data) return <Loading label="Loading the file…" />;
  return (
    <div className="nb-file">
      <FileLine file={file.data} />
    </div>
  );
}

/** A protocol step's outcome as the page shows it: who recorded it named, not their ID. */
export interface Outcome {
  status: "pending" | "done" | "done_with_deviation" | "skipped";
  who: string | null;
  at: string | null;
  reason: string | null;
  performed: string | null;
}

function Recorded({ value }: { value: string }) {
  return (
    <time dateTime={value}>
      {new Date(value).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}
    </time>
  );
}

/** A step of the protocol the entry started from (ADR 0335): its instruction as the
 * protocol's approved version gives it, which isn't written in the entry, and its outcome,
 * which is recorded apart from the document. `actions` is where recording one goes. */
export function ProtocolStep({
  instruction,
  required,
  outcome,
  actions,
}: {
  instruction: string;
  required: boolean;
  outcome?: Outcome | undefined;
  actions?: ReactNode;
}) {
  const by = outcome?.who ?? "someone";
  // An optional step reads as part of the method: nothing to record.
  const status = !required
    ? " nb-protocol-step-optional"
    : outcome
      ? ` nb-protocol-step-${outcome.status}`
      : "";
  return (
    <div className={`nb-protocol-step${status}`}>
      <p className="nb-protocol-step-head">
        <span className="nb-protocol-step-tag">Protocol step</span>
        {required ? (
          <span className="nb-protocol-step-required">Required</span>
        ) : (
          <span className="nb-protocol-step-optional-tag">Optional</span>
        )}
      </p>
      <p className="nb-protocol-step-text">{instruction}</p>
      {outcome?.status === "done" || outcome?.status === "done_with_deviation" ? (
        <p className="nb-protocol-step-outcome">
          {PROTOCOL_STEP_STATUS[outcome.status]} by {by}
          {outcome.at ? (
            <>
              , <Recorded value={outcome.at} />
            </>
          ) : null}
          .
          {outcome.status === "done_with_deviation" ? (
            <>
              {outcome.performed ? ` Instead: ${outcome.performed}` : ""}
              {outcome.reason ? ` Why: ${outcome.reason}` : ""}
            </>
          ) : outcome.reason ? (
            ` ${outcome.reason}`
          ) : (
            ""
          )}
        </p>
      ) : outcome?.status === "skipped" ? (
        <p className="nb-protocol-step-outcome">
          Skipped by {by}
          {outcome.at ? (
            <>
              , <Recorded value={outcome.at} />
            </>
          ) : null}
          {outcome.reason ? `: ${outcome.reason}` : "."}
        </p>
      ) : outcome && required ? (
        <p className="nb-protocol-step-outcome muted">
          Not recorded yet. It needs an outcome before the entry can be signed.
        </p>
      ) : null}
      {actions}
    </div>
  );
}

type ResultTable = Extract<ServerBlock, { kind: "table" }>["table"];

function cellText(cell: ResultTable["rows"][number]["cells"][number]): string {
  return Array.isArray(cell) ? cell.join(", ") : String(cell ?? "");
}

function columnText(column: ResultTable["columns"][number]): string {
  return column.unit ? `${column.field} (${column.unit})` : column.field;
}

function WorkingTableView({ table }: { table: Schemas["WorkingTable"] }) {
  return (
    <div className="table-scroll">
      <table className="table">
        <caption>Working table</caption>
        <thead>
          <tr>
            {table.columns.map((column) => (
              <th key={column.name} scope="col">
                {column.label}
                {column.unit ? ` (${column.unit})` : ""}
                {column.formula ? (
                  <div>
                    <code>{column.formula}</code>
                  </div>
                ) : null}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row) => (
            <tr key={row.id}>
              {table.columns.map(({ name }) => {
                const value = row.cells[name];
                const pin = row.pins?.[name];
                const delta = row.differences?.[name];
                return (
                  <td key={name}>
                    {value && typeof value === "object" ? (
                      pin ? (
                        <Link
                          to="/entities/$ref/revisions/$number/"
                          params={{ ref: value.record_id, number: String(pin.record_revision) }}
                        >
                          Record · revision {pin.record_revision}
                        </Link>
                      ) : (
                        <Link to="/entities/$ref/" params={{ ref: value.record_id }}>
                          Record
                        </Link>
                      )
                    ) : (
                      (value ?? "")
                    )}
                    {delta ? (
                      <div className="nb-block-note">
                        Difference {delta > 0 ? "+" : ""}
                        {delta}
                      </div>
                    ) : null}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export interface NotebookFileContext {
  entry: string;
  draft: boolean;
  project?: { id: string; slug: string } | undefined;
  revision?: number | undefined;
}

export function NotebookFileBlockContent({
  id,
  block,
  context,
}: {
  id: string;
  block?: string | null | undefined;
  context?: NotebookFileContext | undefined;
}) {
  const records = useQuery({
    queryKey: [
      "notebook-file-records",
      context?.entry,
      block,
      id,
      context?.revision,
      context?.draft,
    ],
    enabled: Boolean(context?.entry && block),
    queryFn: async ({ signal }) =>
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
  return (
    <>
      {records.data?.items.length ? (
        <ul className="value-list" aria-label="Imported records">
          {records.data.items.map((item) => (
            <li key={item.record_id}>
              <Link
                to="/entities/$ref/revisions/$number/"
                params={{
                  ref: item.record_id,
                  number: String(item.record_revision),
                }}
              >
                {item.hrid} · revision {item.record_revision}
              </Link>
            </li>
          ))}
        </ul>
      ) : null}
      <NotebookFileCard id={id} />
      {project && offered.data?.length ? (
        <ul className="value-list" aria-label="File actions">
          {offered.data.map((action) =>
            action.params.map((param) => (
              <li key={`${action.name}:${param}`}>
                <Link
                  to="/projects/$slug/runs/new/"
                  params={{ slug: project.slug }}
                  search={{ action: action.name, file: id, fileParam: param }}
                >
                  {action.label}
                  {action.params.length > 1 ? ` (${param})` : ""}
                </Link>
              </li>
            )),
          )}
        </ul>
      ) : null}
    </>
  );
}

/** One block, as it reads. */
export function BlockView({
  block,
  outcome,
  fileContext,
}: {
  block: ServerBlock;
  outcome?: Outcome | undefined;
  fileContext?: NotebookFileContext | undefined;
}) {
  switch (block.kind) {
    case "section":
      return (
        <h3 className="nb-heading nb-heading-read">
          {block.heading} <span className="visually-hidden">({sectionDate(block.date)})</span>
        </h3>
      );
    case "prose":
      return block.prose.length ? (
        <ProseText spans={block.prose} />
      ) : (
        <p className="muted">(empty text)</p>
      );
    case "checklist":
      return (
        <ul className="nb-checklist nb-checklist-read">
          {block.steps.map((step, i) => (
            <li key={i} className="nb-step">
              <span
                className={`nb-check${step.checked ? " nb-check-done" : ""}`}
                aria-hidden="true"
              />
              <span className="visually-hidden">{step.checked ? "Done: " : "Not done: "}</span>
              <span className="nb-step-text">{step.text}</span>
            </li>
          ))}
        </ul>
      );
    case "image":
      return (
        <figure className="nb-figure">
          <NotebookFigure id={block.image} caption={block.caption} />
          <figcaption className="nb-caption-read">{block.caption}</figcaption>
        </figure>
      );
    case "file":
      return (
        <figure className="nb-figure nb-figure-file">
          <NotebookFileBlockContent id={block.file} block={block.block_id} context={fileContext} />
          <figcaption className="nb-caption-read">{block.caption}</figcaption>
        </figure>
      );
    case "prompt":
      return (
        <div>
          <strong>{block.prompt_label}</strong>
          {block.prompt_hint ? <p className="muted">{block.prompt_hint}</p> : null}
          {block.prompt_answer ? <p>{block.prompt_answer}</p> : null}
        </div>
      );
    case "table":
      return <ResultTableView table={block.table} blockId={block.block_id} />;
    case "working_table":
      return <WorkingTableView table={block.working_table} />;
    case "working_values":
      return (
        <dl>
          {Object.entries(block.working_values).map(([name, amount]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>
                {amount.value ?? "—"}
                {amount.unit ? ` ${amount.unit}` : ""}
              </dd>
            </div>
          ))}
        </dl>
      );
    case "mention":
      return (
        <p className="nb-prose nb-prose-read">
          <MentionChip id={block.record_id} />
        </p>
      );
    case "record":
      return <RecordBlockView blockId={block.block_id} recordId={block.record_id} />;
    case "step":
      return (
        <ProtocolStep instruction={block.instruction} required={block.required} outcome={outcome} />
      );
  }
}

function Margin({ section }: { section: ServerBlock | null }) {
  return (
    <div className="nb-margin">
      {section?.kind === "section" ? (
        <div className="nb-stamp">
          <span className="nb-stamp-text">{sectionDate(section.date)}</span>
        </div>
      ) : null}
    </div>
  );
}

function methodOf(block: ServerBlock): boolean {
  return (block.kind === "prose" || block.kind === "checklist") && block.method === true;
}

/** An entry's document, read only. */
export function NotebookDocument({
  body,
  empty,
  outcomes,
  fileContext,
}: {
  body: readonly ServerBlock[];
  fileContext?: NotebookFileContext | undefined;
  empty?: ReactNode;
  /** Its protocol steps' outcomes, by block ID, where they're known. */
  outcomes?: ReadonlyMap<string, Outcome>;
}) {
  if (!body.length) return <p className="muted nb-empty">{empty ?? "Nothing written yet."}</p>;
  return (
    <div className="nb-doc nb-doc-read">
      {grouped(body.map((b, i) => ({ ...b, key: b.block_id ?? String(i) }))).map((group, i) => (
        <div className="nb-group" key={group.section?.key ?? `undated-${String(i)}`}>
          <Margin section={group.section} />
          <div className="nb-blocks">
            {group.blocks.map((block) => (
              <div
                className="nb-block"
                key={block.key}
                id={block.block_id ? `block-${block.block_id}` : undefined}
                data-kind={block.kind}
                data-method={methodOf(block) ? "" : undefined}
              >
                {methodOf(block) ? <span className="nb-method-tag">Method</span> : null}
                <div className="nb-block-body">
                  <BlockView
                    block={block}
                    fileContext={fileContext}
                    outcome={block.block_id ? outcomes?.get(block.block_id) : undefined}
                  />
                </div>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

// --- Differences ------------------------------------------------------------------------

function Pieces({ pieces }: { pieces: Piece[] }) {
  return (
    <>
      {pieces.map((piece, i) =>
        piece.op === "same" ? (
          <span key={i}>{piece.text}</span>
        ) : piece.op === "added" ? (
          <ins key={i}>{piece.text}</ins>
        ) : (
          <del key={i}>{piece.text}</del>
        ),
      )}
    </>
  );
}

/** A block's text, to compare: each mention as its target's name, as the reader sees it. */
function blockText(block: ServerBlock, name: (id: string) => string): string {
  switch (block.kind) {
    case "section":
      return `${block.heading} (${sectionDate(block.date)})`;
    case "prose":
      return block.prose.map((s) => (s.mention ? `@${name(s.mention)}` : s.text)).join("");
    case "checklist":
      return block.steps.map((s) => `${s.checked ? "☑" : "☐"} ${s.text}`).join("\n");
    case "image":
    case "file":
      return block.caption;
    case "prompt":
      return [block.prompt_label, block.prompt_hint, block.prompt_answer]
        .filter(Boolean)
        .join("\n");
    case "table":
      return [
        block.table.type,
        block.table.columns.map(columnText).join("\t"),
        ...block.table.rows.map((row) => row.cells.map(cellText).join("\t")),
      ].join("\n");
    case "step":
      return `${block.instruction}${block.required ? " (required)" : ""}`;
    case "working_table":
      return "Working table";
    case "working_values":
      return "Named working values";
    case "mention":
      return `@${name(block.record_id)}`;
    case "record":
      return `Record: ${name(block.record_id)}`;
  }
}

function marksText(block: ServerBlock): string {
  return block.kind === "prose" ? JSON.stringify(block.prose.map((s) => s.marks ?? [])) : "";
}

const CHANGE_LABEL: Record<DiffRow["change"], string> = {
  same: "",
  added: "Added",
  removed: "Removed",
  edited: "Edited",
  moved: "Moved",
  "edited-moved": "Edited and moved",
};

/** What changed in a block, as it reads: its words added and removed, and what else did. */
function EditedBlock({ before, after }: { before: ServerBlock; after: ServerBlock }) {
  const refs = useReferences();
  // A mention the later document no longer resolves reads as a plain one.
  const name = (id: string) => {
    const shown = mentionText(id, refs);
    return shown.open || refs.targets.has(id) ? shown.name : "a record";
  };
  const notes: string[] = [];
  if (before.kind !== after.kind)
    notes.push(`Was ${before.kind === "prose" ? "text" : before.kind}.`);
  if (methodOf(before) !== methodOf(after))
    notes.push(methodOf(after) ? "Marked as method." : "No longer marked as method.");
  if (before.kind === "section" && after.kind === "section" && before.date !== after.date) {
    notes.push(`Date changed from ${sectionDate(before.date)} to ${sectionDate(after.date)}.`);
  }
  if (
    (before.kind === "image" && after.kind === "image" && before.image !== after.image) ||
    (before.kind === "file" && after.kind === "file" && before.file !== after.file)
  ) {
    notes.push("The file was replaced.");
  }
  if (before.kind === "record" && after.kind === "record") {
    const pinned = after.record_revision ?? (after.run_snapshot ? 0 : null);
    const was = before.record_revision ?? (before.run_snapshot ? 0 : null);
    if (pinned !== was || before.run_snapshot !== after.run_snapshot) {
      notes.push(
        after.record_revision != null
          ? `Pinned at revision ${String(after.record_revision)}.`
          : after.run_snapshot
            ? "Pinned as the run was then."
            : "No longer pinned.",
      );
    }
  }
  const textBefore = blockText(before, name);
  const textAfter = blockText(after, name);
  if (textBefore === textAfter && marksText(before) !== marksText(after))
    notes.push("Formatting changed.");
  return (
    <>
      {after.kind === "image" || after.kind === "file" ? <BlockView block={after} /> : null}
      {textBefore !== textAfter ? (
        <p className={`nb-diff-text${after.kind === "section" ? " nb-heading-read" : ""}`}>
          <Pieces pieces={wordDiff(textBefore, textAfter)} />
        </p>
      ) : after.kind === "image" || after.kind === "file" ? null : (
        <BlockView block={after} />
      )}
      {notes.length ? <p className="nb-diff-note">{notes.join(" ")}</p> : null}
    </>
  );
}

/** Two revisions of a document, block by block, as the later one reads. */
export function NotebookDiff({
  before,
  after,
  showSame,
}: {
  before: readonly ServerBlock[];
  after: readonly ServerBlock[];
  showSame: boolean;
}) {
  const rows = diffBodies(before, after);
  const changed = rows.filter((r) => r.change !== "same");
  if (!changed.length) return <p className="muted nb-empty">No differences in the document.</p>;
  return (
    <ol className="nb-diff" aria-label="Differences, block by block">
      {rows.map((row, i) => {
        if (row.change === "same" && !showSame) return null;
        const block = row.after ?? row.before;
        if (!block) return null;
        const label = CHANGE_LABEL[row.change];
        return (
          <li
            key={`${block.block_id ?? ""}-${String(i)}`}
            className={`nb-diff-row nb-diff-${row.change}`}
          >
            {label ? <span className="nb-diff-label">{label}</span> : null}
            <div className="nb-diff-body">
              {(row.change === "edited" || row.change === "edited-moved") &&
              row.before &&
              row.after ? (
                <EditedBlock before={row.before} after={row.after} />
              ) : row.change === "removed" ? (
                <del className="nb-diff-removed-body">
                  <BlockView block={block} />
                </del>
              ) : (
                <BlockView block={block} />
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
