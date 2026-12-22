/**
 * A notebook entry's history (ADR 0335): every revision and checkpoint, who saved which
 * blocks in between, and what changed between any two revisions, word by word. Each save
 * is in the record's audit trail too; this tab reads them as a document's history.
 */

import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useId, useState } from "react";

import { personName, revisionAuthor, revisionQuery, type Entity } from "../entities";
import { usePageTitle } from "../layout";
import {
  blockLabel,
  draftQuery,
  editsQuery,
  isNotebookType,
  recentRevisionsQuery,
  savedEditQuery,
  timelineOf,
  type Checkpointed,
  type NotebookEdit,
  type ServerBlock,
} from "../notebook";
import { problemOf } from "../api";
import { CheckboxField, Loading, ProblemAlert, RelativeTime, Time } from "../ui";
import { type HistorySearch } from "../notebook-search";
import { useEntity } from "./entity-header";
import { WithReferences } from "./notebook-mention";
import { NotebookDiff } from "./notebook-document";

const KIND: Record<NotebookEdit["kind"], string> = {
  autosave: "Autosave",
  checkpoint: "Checkpoint",
  idle: "Checkpoint after a pause in writing",
  submit: "Checkpoint before submitting",
  sign: "Checkpoint before signing",
};

const CHANGE: Record<string, string> = {
  inserted: "added",
  edited: "edited",
  removed: "removed",
  moved: "moved",
};

function who(edit: NotebookEdit): string {
  const person = edit.user ? personName(edit.user) : "Iki";
  return edit.agent ? `${edit.agent.name}, for ${person}` : person;
}

export function NotebookHistory() {
  const { entity, type } = useEntity();
  usePageTitle(`History of ${entity.title} (${entity.hrid})`);
  if (!isNotebookType(type)) {
    return (
      <div className="alert alert-info" role="note">
        <p>
          History by block is for notebook entries. This record’s changes are in its audit trail.
        </p>
      </div>
    );
  }
  return <History entity={entity} />;
}

function History({ entity }: { entity: Entity }) {
  const search = useSearch({ from: "/entities/$ref/history" });
  const navigate = useNavigate({ from: "/entities/$ref/history" });
  const readsDraft = entity.owner_project !== null;
  const draft = useQuery({ ...draftQuery(entity.id), enabled: readsDraft, staleTime: 0 });
  const edits = useQuery({ ...editsQuery(entity.id), enabled: readsDraft });
  const revisions = useQuery(recentRevisionsQuery(entity.id));
  const to = search.to ?? (draft.data?.pending ? "draft" : entity.revision);
  const toNumber = to === "draft" ? entity.revision : to;
  const from = search.from ?? Math.max(1, to === "draft" ? entity.revision : toNumber - 1);
  const choose = (next: HistorySearch) => {
    void navigate({ search: { ...search, ...next }, replace: true });
  };
  return (
    <div className="record-body nb-history">
      <div className="record-main">
        <Compare
          entity={entity}
          from={from}
          to={to}
          pending={draft.data?.pending ?? false}
          draftBody={draft.data?.body}
          revisions={(revisions.data?.items ?? []).map((r) => ({
            number: r.number,
            label: `Revision ${String(r.number)}${r.created_at ? ` · ${new Date(r.created_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}` : ""}${r.user ? ` · ${revisionAuthor(r)}` : ""}`,
          }))}
          onChoose={choose}
        />
        {readsDraft ? (
          <Timeline
            entity={entity}
            edits={edits.data}
            problem={edits.error ? problemOf(edits.error) : undefined}
            draftBody={draft.data?.body ?? []}
            onCompare={(a, b) => {
              choose({ from: a, to: b });
              window.scrollTo({ top: 0, behavior: "smooth" });
            }}
          />
        ) : null}
      </div>
    </div>
  );
}

function Compare({
  entity,
  from,
  to,
  pending,
  draftBody,
  revisions,
  onChoose,
}: {
  entity: Entity;
  from: number;
  to: number | "draft";
  pending: boolean;
  draftBody: ServerBlock[] | undefined;
  revisions: { number: number; label: string }[];
  onChoose: (next: HistorySearch) => void;
}) {
  const id = useId();
  const [same, setSame] = useState(false);
  const before = useQuery(revisionQuery(entity.id, from));
  const after = useQuery({
    ...revisionQuery(entity.id, to === "draft" ? entity.revision : to),
    enabled: to !== "draft",
  });
  const options = revisions.length
    ? revisions
    : Array.from({ length: entity.revision }, (_, i) => ({
        number: entity.revision - i,
        label: `Revision ${String(entity.revision - i)}`,
      }));
  const beforeBody = before.data
    ? ((before.data.values["body"] ?? []) as ServerBlock[])
    : undefined;
  const afterBody =
    to === "draft"
      ? draftBody
      : after.data
        ? ((after.data.values["body"] ?? []) as ServerBlock[])
        : undefined;
  const problem = before.error ?? after.error;
  return (
    <section className="card" aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <h2 className="section-title" id={`${id}-title`}>
          What changed
        </h2>
        <p className="muted">
          Between two revisions of the document, block by block: added words are underlined, removed
          ones struck through.
        </p>
      </div>
      <div className="nb-compare-controls">
        <div className="field">
          <label htmlFor={`${id}-from`}>From</label>
          <select
            id={`${id}-from`}
            value={String(from)}
            onChange={(event) => {
              onChoose({ from: Number(event.target.value) });
            }}
          >
            {options.map((r) => (
              <option key={r.number} value={String(r.number)}>
                {r.label}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor={`${id}-to`}>To</label>
          <select
            id={`${id}-to`}
            value={String(to)}
            onChange={(event) => {
              const value = event.target.value;
              onChoose({ to: value === "draft" ? "draft" : Number(value) });
            }}
          >
            {pending ? (
              <option value="draft">The draft, with changes not in a revision yet</option>
            ) : null}
            {options.map((r) => (
              <option key={r.number} value={String(r.number)}>
                {r.label}
              </option>
            ))}
          </select>
        </div>
        <CheckboxField label="Show unchanged blocks" checked={same} onChange={setSame} />
      </div>
      {problem ? <ProblemAlert problem={problemOf(problem)} /> : null}
      {beforeBody && afterBody ? (
        // Mentions read by name as the later document has them.
        <WithReferences
          entryId={entity.id}
          document={to === "draft" ? { draft: 0 } : { revision: to }}
          body={[...beforeBody, ...afterBody]}
        >
          <NotebookDiff before={beforeBody} after={afterBody} showSame={same} />
        </WithReferences>
      ) : problem ? null : (
        <Loading label="Comparing…" />
      )}
    </section>
  );
}

function Timeline({
  entity,
  edits,
  problem,
  draftBody,
  onCompare,
}: {
  entity: Entity;
  edits: NotebookEdit[] | undefined;
  problem: ReturnType<typeof problemOf> | undefined;
  draftBody: ServerBlock[];
  onCompare: (from: number, to: number | "draft") => void;
}) {
  const id = useId();
  const groups = edits ? timelineOf(edits) : [];
  return (
    <section className="card" aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <h2 className="section-title" id={`${id}-title`}>
          Saves and checkpoints
        </h2>
        <p className="muted">
          Newest first. Every autosave is kept with who made it and the blocks it changed; a
          checkpoint makes what was saved a numbered revision.
        </p>
      </div>
      {problem ? <ProblemAlert problem={problem} /> : null}
      {!edits && !problem ? <Loading label="Loading the history…" /> : null}
      {edits && !edits.length ? <p className="muted">No saves yet.</p> : null}
      <ol className="nb-timeline">
        {groups.map((group) => (
          <TimelineGroup
            key={group.checkpoint?.sequence ?? `draft-${String(group.autosaves[0]?.sequence ?? 0)}`}
            entity={entity}
            group={group}
            draftBody={draftBody}
            onCompare={onCompare}
          />
        ))}
      </ol>
    </section>
  );
}

function TimelineGroup({
  entity,
  group,
  draftBody,
  onCompare,
}: {
  entity: Entity;
  group: Checkpointed;
  draftBody: ServerBlock[];
  onCompare: (from: number, to: number | "draft") => void;
}) {
  const [open, setOpen] = useState(false);
  const checkpoint = group.checkpoint;
  const saves = group.autosaves;
  const body = useQuery({
    ...savedEditQuery(entity.id, checkpoint?.sequence ?? 0),
    enabled: open && checkpoint !== null,
  }).data?.body;
  const labels = new Map<string, string>();
  for (const block of [...draftBody, ...(body ?? [])]) {
    if (block.block_id) labels.set(block.block_id, blockLabel(block));
  }
  const people = [...new Set(saves.map(who))];
  const changed = new Set(saves.flatMap((s) => s.changes.map((c) => c.block_id)));
  // Saves after the entry's lock was lifted each give a reason (ADR 0120).
  const reasons = [...new Set(saves.map((s) => s.reason).filter(Boolean))];
  return (
    <li
      className={`nb-timeline-item${checkpoint ? " nb-timeline-checkpoint" : " nb-timeline-draft"}`}
    >
      <div className="nb-timeline-head">
        {checkpoint ? (
          <>
            <span className="nb-timeline-title">
              <Link
                to="/entities/$ref/revisions/$number/"
                params={{ ref: entity.hrid, number: String(checkpoint.revision ?? 0) }}
              >
                Revision {checkpoint.revision}
              </Link>{" "}
              · {KIND[checkpoint.kind]}
            </span>
            <span className="row-meta">
              {who(checkpoint)}, <Time value={checkpoint.created_at} />
            </span>
            {checkpoint.reason ? (
              <span className="row-meta nb-timeline-reason">Reason: “{checkpoint.reason}”</span>
            ) : null}
          </>
        ) : (
          <>
            <span className="nb-timeline-title">Not in a revision yet</span>
            <span className="row-meta">Autosaved, waiting for a checkpoint</span>
          </>
        )}
      </div>
      {saves.length ? (
        <p className="row-meta">
          {saves.length} {saves.length === 1 ? "autosave" : "autosaves"} by {people.join(", ")},
          changing {changed.size} {changed.size === 1 ? "block" : "blocks"}, the last{" "}
          <RelativeTime value={saves[0]?.created_at ?? ""} />.
          {reasons.length
            ? ` ${reasons.length === 1 ? "Reason" : "Reasons"}: ${reasons.map((r) => `“${r}”`).join("; ")}`
            : ""}
        </p>
      ) : null}
      <div className="actions">
        {checkpoint && (checkpoint.revision ?? 0) > 1 ? (
          <button
            type="button"
            className="button button-quiet"
            onClick={() => {
              onCompare((checkpoint.revision ?? 2) - 1, checkpoint.revision ?? 1);
            }}
          >
            Compare with the revision before
          </button>
        ) : null}
        {!checkpoint ? (
          <button
            type="button"
            className="button button-quiet"
            onClick={() => {
              onCompare(entity.revision, "draft");
            }}
          >
            Compare with revision {entity.revision}
          </button>
        ) : null}
        {saves.length ? (
          <button
            type="button"
            className="button button-quiet"
            aria-expanded={open}
            onClick={() => {
              setOpen(!open);
            }}
          >
            {open ? "Hide the autosaves" : "Show each autosave"}
          </button>
        ) : null}
      </div>
      {open ? (
        <ol className="nb-saves" aria-label="Autosaves">
          {saves.map((save) => (
            <li key={save.sequence}>
              <span className="row-meta">
                <Time value={save.created_at} /> · {who(save)}
                {save.reason ? ` · Reason: “${save.reason}”` : ""}
              </span>
              <ul className="nb-save-changes">
                {save.changes.map((c) => (
                  <li key={`${c.block_id}-${c.kind}`}>
                    {labels.get(c.block_id) ?? "A block no longer in the entry"}{" "}
                    {CHANGE[c.kind] ?? c.kind}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ol>
      ) : null}
    </li>
  );
}
