/**
 * Starting a new notebook entry from a revision of another (ADR 0335): its layout and its
 * method come along, its results and sign-offs don't. Before creating it, the person sees
 * exactly what's copied, block by block, and what's left behind.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useId, useState } from "react";

import { fieldErrors, iki, problemOf, useApiMutation } from "../api";
import { formatDate, personName, revisionQuery, type EntityType } from "../entities";
import {
  blockLabel,
  entryPickerQuery,
  entryTypes,
  flatTree,
  folderTree,
  foldersQuery,
  recentRevisionsQuery,
  startedFrom,
  today,
  type PickedEntry,
  type ServerBlock,
} from "../notebook";
import { SearchPicker } from "../search-picker";
import { ConfirmDialog, Loading, ProblemAlert, SelectField, TextField, useMessages } from "../ui";
import { NotebookDocument } from "./notebook-document";

export interface StartSource {
  id: string;
  hrid: string;
  title: string;
  revision: number;
  type: string;
}

const REVISION_KIND: Record<string, string> = {
  created: "created",
  edited: "edited",
  state_changed: "review changed",
  archived: "archived",
  restored: "restored",
  moved: "moved",
};

/** What's copied and what isn't, from one revision. */
function Preview({ source, number, date }: { source: string; number: number; date: string }) {
  const read = useQuery(revisionQuery(source, number));
  if (read.error) return <ProblemAlert problem={problemOf(read.error)} />;
  if (!read.data) return <Loading label={`Reading revision ${String(number)}…`} />;
  const body = (read.data.values["body"] ?? []) as ServerBlock[];
  const { carried, left } = startedFrom(body, date);
  return (
    <div className="nb-start-preview">
      <h3 className="section-title">Copied into the new entry</h3>
      <p className="muted">
        Each section’s heading, dated {formatDate(date)}, and the text and checklists marked as
        method, with every step unticked.
      </p>
      <div className="nb-start-carried">
        <NotebookDocument
          body={carried}
          empty="Nothing: this revision has no sections and nothing marked as method."
        />
      </div>
      <h3 className="section-title">Not copied</h3>
      <ul className="nb-start-left">
        {left.length ? (
          <li>
            {left.length} {left.length === 1 ? "block" : "blocks"} not marked as method:{" "}
            {left.slice(0, 6).map(blockLabel).join(", ")}
            {left.length > 6 ? `, and ${String(left.length - 6)} more` : ""}.
          </li>
        ) : null}
        <li>
          Its signatures and review state: the new entry starts as a draft, under its own review.
        </li>
        <li>Its results, the material drawn for it, and its other values.</li>
        <li>Its child entries.</li>
      </ul>
    </div>
  );
}

export function StartFromDialog({
  source,
  project,
  types,
  folder,
  onClose,
}: {
  /** The entry to start from; the person chooses one if none is given. */
  source?: StartSource;
  project: { id: string; slug: string; name: string } | null;
  types: EntityType[];
  /** The folder the new entry goes in, to begin with. */
  folder?: string;
  onClose: () => void;
}) {
  const id = useId();
  const navigate = useNavigate();
  const { say } = useMessages();
  const [picked, setPickedEntry] = useState<PickedEntry | null>(null);
  const chosen: StartSource | null = source ?? (picked ? { ...picked.row } : null);
  const [revision, setRevision] = useState<string>("");
  const [title, setTitle] = useState("");
  const [date, setDate] = useState(today());
  const kinds = entryTypes(types);
  const [kind, setKind] = useState<string>(
    source?.type ?? kinds[0]?.name ?? "iki/core.NotebookEntry",
  );
  const folders =
    useQuery({ ...foldersQuery(project?.id ?? ""), enabled: Boolean(project) }).data ?? [];
  const [into, setInto] = useState<string>(folder ?? "");
  const revisions = useQuery({
    ...recentRevisionsQuery(chosen?.id ?? ""),
    enabled: Boolean(chosen),
  });
  const number = revision ? Number(revision) : (chosen?.revision ?? 0);
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/notebook-entries/{ref}/revisions/{number}/start-from", {
        params: { path: { ref: chosen?.id ?? "", number } },
        body: {
          project: project?.id ?? "",
          title: title.trim(),
          section_date: date,
          type: kind,
          folder: into || null,
        },
      }),
    ),
  );
  const problem = create.error ? problemOf(create.error) : undefined;
  const errors = fieldErrors(problem);
  const options: Schemas["RevisionOut"][] = revisions.data?.items ?? [];
  return (
    <ConfirmDialog
      isOpen
      title={source ? `Start a new entry from ${source.hrid}` : "Start a new entry from another"}
      confirmLabel="Create entry"
      confirmVariant="primary"
      confirmDisabled={!chosen || !title.trim() || !date || !project}
      busy={create.isPending}
      problem={problem && !Object.keys(errors).length ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: (made) => {
            onClose();
            say(
              `Created ${made.hrid} from ${chosen?.hrid ?? "the entry"}, revision ${String(number)}.`,
            );
            void navigate({ to: "/entities/$ref/", params: { ref: made.hrid } });
          },
        });
      }}
    >
      {source ? null : (
        <SearchPicker
          label="Start from"
          help={`An entry in ${project?.name ?? "this project"}, by its ID or title.`}
          value={picked}
          onChange={(value) => {
            setPickedEntry(value);
            setRevision("");
            if (value) setKind(value.row.type);
          }}
          find={{ query: (typed) => entryPickerQuery(project?.id ?? "", typed) }}
          textOf={(p) => `${p.row.hrid} · ${p.row.title}`}
          render={renderRow}
          emptyText={(typed) => (typed ? `No entry matches “${typed}”.` : "No entries yet.")}
        />
      )}
      {chosen ? (
        <>
          <div className="field">
            <label htmlFor={`${id}-revision`}>Revision</label>
            <select
              id={`${id}-revision`}
              value={String(number)}
              onChange={(event) => {
                setRevision(event.target.value);
              }}
            >
              {options.length ? (
                options.map((r) => (
                  <option key={r.number} value={String(r.number)}>
                    Revision {r.number}
                    {r.number === chosen.revision ? " (current)" : ""} ·{" "}
                    {REVISION_KIND[r.kind] ?? r.kind}
                    {r.created_at ? ` ${formatDate(r.created_at.slice(0, 10))}` : ""}
                    {r.user ? ` by ${personName(r.user)}` : ""}
                  </option>
                ))
              ) : (
                <option value={String(chosen.revision)}>
                  Revision {chosen.revision} (current)
                </option>
              )}
            </select>
          </div>
          <TextField
            label="Title of the new entry"
            value={title}
            onChange={setTitle}
            maxLength={200}
            error={errors["title"]}
          />
          <div className="field">
            <label htmlFor={`${id}-date`}>Date for its sections</label>
            <input
              id={`${id}-date`}
              type="date"
              value={date}
              required
              onChange={(event) => {
                setDate(event.target.value);
              }}
            />
          </div>
          {project ? (
            <SelectField
              label="Folder"
              value={into}
              onChange={setInto}
              options={[
                { value: "", label: `${project.name}’s notebook (no folder)` },
                ...flatTree(folderTree(folders)).map((n) => ({
                  value: n.folder.id,
                  label: `${"  ".repeat(n.depth)}${n.depth ? "└ " : ""}${n.folder.name}`,
                })),
              ]}
            />
          ) : null}
          {kinds.length > 1 ? (
            <SelectField
              label="Kind of entry"
              value={kind}
              onChange={setKind}
              options={kinds.map((t) => ({ value: t.name, label: t.label }))}
            />
          ) : null}
          <Preview source={chosen.id} number={number} date={date || today()} />
        </>
      ) : null}
    </ConfirmDialog>
  );
}

function renderRow(p: PickedEntry) {
  return (
    <span>
      {p.row.title} <span className="muted">{p.row.hrid}</span>
    </span>
  );
}
