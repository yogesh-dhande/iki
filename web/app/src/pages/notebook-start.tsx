/**
 * Starting a new notebook entry (ADR 0335): a blank one of any notebook kind, or one from a
 * revision of another, whose layout and method come along and whose results and sign-offs
 * don't. Before creating it, the person sees exactly what's copied, block by block, and
 * what's left behind. Started in a project folder, it's filed there (ADR 0337).
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useId, useState } from "react";
import {
  Button as AriaButton,
  Menu,
  MenuItem,
  MenuTrigger,
  Popover,
  Separator,
} from "react-aria-components";

import { fieldErrors, iki, problemOf, useApiMutation, type Project } from "../api";
import { formatDate, personName, revisionQuery, type EntityType } from "../entities";
import {
  blockLabel,
  entryPickerQuery,
  entryTypes,
  NOTEBOOK_ENTRY,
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
  /** The project folder it's filed in as it's made: the one it's started in. */
  folder?: NewEntryFolder;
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
          folder: folder?.id ?? null,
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
          {folder ? <p className="muted">It’s filed in {folder.name}.</p> : null}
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

// --- New entry ---------------------------------------------------------------------------

type Dialog = { kind: "entry"; type: string } | { kind: "start" };

/** The project folder a new entry is filed in, as it's made (ADR 0337). */
export interface NewEntryFolder {
  id: string;
  name: string;
}

/**
 * New entry ▾: a blank entry of each notebook kind, or one started from another entry. In a
 * folder, what's made is filed there.
 */
export function NewEntryMenu({
  project,
  types,
  folder,
  opened = false,
  onClosed,
}: {
  project: Project;
  types: EntityType[];
  folder?: NewEntryFolder;
  /** Open the first kind's dialog at once, as the project's New menu does. */
  opened?: boolean;
  onClosed?: () => void;
}) {
  const kinds = entryTypes(types);
  const [dialog, setDialog] = useState<Dialog | null>(() =>
    opened ? { kind: "entry", type: kinds[0]?.name ?? NOTEBOOK_ENTRY } : null,
  );
  const close = () => {
    setDialog(null);
    onClosed?.();
  };
  return (
    <>
      <MenuTrigger>
        <AriaButton className="button button-primary">
          New entry
          <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </AriaButton>
        <Popover className="menu-popover" placement="bottom end">
          <Menu
            className="menu"
            aria-label="New entry"
            onAction={(key) => {
              if (key === "start") setDialog({ kind: "start" });
              else setDialog({ kind: "entry", type: String(key) });
            }}
          >
            {kinds.map((t) => (
              <MenuItem key={t.name} id={t.name} className="menu-item">
                {t.name === NOTEBOOK_ENTRY ? "Blank entry" : t.label}
              </MenuItem>
            ))}
            <Separator className="menu-separator" />
            <MenuItem id="start" className="menu-item">
              Start from another entry…
            </MenuItem>
          </Menu>
        </Popover>
      </MenuTrigger>
      {dialog?.kind === "entry" ? (
        <NewEntryDialog
          projectId={project.id}
          type={dialog.type}
          types={types}
          {...(folder ? { folder } : {})}
          onClose={close}
        />
      ) : null}
      {dialog?.kind === "start" ? (
        <StartFromDialog
          project={project}
          types={types}
          {...(folder ? { folder } : {})}
          onClose={close}
        />
      ) : null}
    </>
  );
}

export function NewEntryDialog({
  projectId,
  type,
  types,
  folder,
  onClose,
}: {
  projectId: string;
  type: string;
  types: EntityType[];
  folder?: NewEntryFolder;
  onClose: () => void;
}) {
  const [title, setTitle] = useState("");
  const navigate = useNavigate();
  const { say } = useMessages();
  const label = types.find((t) => t.name === type)?.label ?? "Notebook entry";
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/entities", {
        body: {
          project: projectId,
          type,
          values: { title: title.trim() },
          reason: "",
          ...(folder ? { folder: folder.id } : {}),
        },
      }),
    ),
  );
  return (
    <ConfirmDialog
      isOpen
      title={type === NOTEBOOK_ENTRY ? "New entry" : `New ${label.toLowerCase()}`}
      confirmLabel="Create and start writing"
      confirmVariant="primary"
      confirmDisabled={!title.trim()}
      busy={create.isPending}
      problem={create.error ? problemOf(create.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: (made) => {
            onClose();
            say(folder ? `Created ${made.hrid} in ${folder.name}.` : `Created ${made.hrid}.`);
            void navigate({ to: "/entities/$ref/", params: { ref: made.hrid } });
          },
        });
      }}
    >
      <p>
        {folder ? `It’s filed in ${folder.name}. ` : ""}It’s a draft under the project’s review for
        notebook entries until it’s signed.
      </p>
      <TextField
        label="Title"
        value={title}
        onChange={setTitle}
        maxLength={200}
        help="What the work is, such as “HEK293 transfection, plasmid pIKI-12”."
      />
    </ConfirmDialog>
  );
}
