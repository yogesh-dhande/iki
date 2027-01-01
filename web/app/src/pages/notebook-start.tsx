/**
 * Starting a new notebook entry (ADR 0335): a blank note or experiment; one from a template
 * in the library; a run of a protocol's version in effect; or a copy of another entry's
 * revision, whose layout and method come along and whose results and sign-offs don't.
 * Before a copy is made the person sees what Iki will carry over and what it leaves
 * behind, as Iki works it out. Any of them can be filed in a project folder as it's made
 * (ADR 0337): the one it's started in, or one chosen.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useId, useState, type ReactNode } from "react";
import {
  Button as AriaButton,
  Menu,
  MenuItem,
  MenuTrigger,
  Popover,
  Separator,
} from "react-aria-components";

import { fieldErrors, iki, problemOf, useApiMutation, type Project } from "../api";
import { formatDate, revisionAuthor, type EntityType } from "../entities";
import { FOLDERS, pathText } from "../folders";
import {
  entryPickerQuery,
  entryTypes,
  markJustMade,
  NOTEBOOK_ENTRY,
  recentRevisionsQuery,
  templateEditionQuery,
  today,
  type PickedEntry,
} from "../notebook";
import {
  copyPreviewQuery,
  inEffect,
  KIND_LABEL,
  protocolsQuery,
  protocolVersionQuery,
  protocolVersionsQuery,
  templatesQuery,
  type EntryKind,
  type Protocol,
  type ProtocolVersionRow,
  type TemplateRow,
} from "../notebook-library";
import { SearchPicker, type Matches } from "../search-picker";
import {
  Button,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  RadioField,
  SelectField,
  TextField,
  useMessages,
} from "../ui";
import { NotebookDocument } from "./notebook-document";
import { WithReferences } from "./notebook-mention";

export interface StartSource {
  id: string;
  hrid: string;
  title: string;
  revision: number;
  type: string;
}

/** The project folder a new entry is filed in, as it's made (ADR 0337). */
export interface NewEntryFolder {
  id: string;
  name: string;
}

const REVISION_KIND: Record<string, string> = {
  created: "created",
  edited: "edited",
  state_changed: "review changed",
  archived: "archived",
  restored: "restored",
  moved: "moved",
};

/** What a copy carries over and leaves behind, as people read it. */
const CARRIED: Record<string, string> = {
  section: "Dated sections, with the date you choose",
  prose: "Text marked as method",
  checklist: "Checklists marked as method, unticked",
  prompt: "Prompts, without their answers",
  table: "Result tables’ columns, without rows",
  step: "The protocol’s steps",
  image: "Images in the method",
  file: "Files in the method",
  current_effective_protocol: "The protocol’s version in effect today",
};
const LEFT: Record<string, string> = {
  step_outcomes: "Step outcomes",
  deviations: "Deviations",
  results: "Results",
  table_rows: "Result table rows",
  linked_samples: "Linked samples",
  requests: "Requests",
  material_movements: "Material drawn",
  signatures: "Signatures and review state",
  observations: "Observations",
  attachments: "Images and files written in the entry",
  prompt_answers: "Prompt answers",
  review_history: "Review history",
  method_development_reason: "Why there was no established method",
};

function words(code: string, table: Record<string, string>): string {
  return table[code] ?? code.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
}

// --- Fields a start shares ------------------------------------------------------------------

interface FolderChoice {
  id: string;
  name: string;
  path: { id: string; name: string }[];
}

function folderPickerQuery(projectId: string, typed: string) {
  return queryOptions({
    queryKey: [...FOLDERS, projectId, "picker", typed.trim()],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/folders", {
          params: { path: { project_id: projectId }, query: { limit: 20, q: typed.trim() } },
          signal,
        }),
      ),
    select: (page): Matches<FolderChoice> => ({
      items: page.items.map((f) => ({ id: f.id, name: f.name, path: f.path })),
      more: Boolean(page.next_cursor),
    }),
  });
}

function renderFolder(folder: FolderChoice) {
  return <span>{pathText(folder.path)}</span>;
}

/** A folder to file the new entry in, or none: optional. */
function FolderField({
  projectId,
  value,
  onChange,
}: {
  projectId: string;
  value: FolderChoice | null;
  onChange: (folder: FolderChoice | null) => void;
}) {
  return (
    <SearchPicker
      label="Folder"
      help="File the new entry in one of the project’s folders, found by name."
      value={value}
      onChange={onChange}
      find={{ query: (typed) => folderPickerQuery(projectId, typed) }}
      textOf={(f) => pathText(f.path)}
      render={renderFolder}
      emptyText={(typed) => (typed ? `No folder matches “${typed}”.` : "No folders yet.")}
    />
  );
}

interface Start {
  title: string;
  date: string;
  folder: FolderChoice | null;
  kind: EntryKind;
}

function useStart(initialKind: EntryKind): [Start, (patch: Partial<Start>) => void] {
  const [start, setStart] = useState<Start>({
    title: "",
    date: today(),
    folder: null,
    kind: initialKind,
  });
  return [
    start,
    (patch) => {
      setStart((was) => ({ ...was, ...patch }));
    },
  ];
}

/** The new entry's title, its sections' date, its kind and its folder. */
function StartFields({
  start,
  set,
  projectId,
  fixedFolder,
  errors,
  kinds = true,
}: {
  start: Start;
  set: (patch: Partial<Start>) => void;
  projectId: string;
  fixedFolder: NewEntryFolder | undefined;
  errors: Record<string, string>;
  kinds?: boolean;
}) {
  const id = useId();
  return (
    <>
      <TextField
        label="Title of the new entry"
        value={start.title}
        onChange={(title) => {
          set({ title });
        }}
        maxLength={200}
        error={errors["title"]}
        help="What the work is, such as “IL-6 ELISA, plate 4”."
      />
      <div className="field">
        <label htmlFor={`${id}-date`}>Date for its sections</label>
        <input
          id={`${id}-date`}
          type="date"
          value={start.date}
          required
          onChange={(event) => {
            set({ date: event.target.value });
          }}
        />
      </div>
      {kinds ? (
        <RadioField
          label="Kind of entry"
          value={start.kind}
          onChange={(kind) => {
            set({ kind });
          }}
          options={[
            { value: "note", label: KIND_LABEL.note },
            { value: "experiment", label: KIND_LABEL.experiment },
          ]}
        />
      ) : null}
      {fixedFolder ? (
        <p className="muted">It’s filed in {fixedFolder.name}.</p>
      ) : (
        <FolderField
          projectId={projectId}
          value={start.folder}
          onChange={(folder) => {
            set({ folder });
          }}
        />
      )}
    </>
  );
}

function startBody(
  project: { id: string },
  start: Start,
  folder: NewEntryFolder | undefined,
  type: string = NOTEBOOK_ENTRY,
): Schemas["NotebookStartFromIn"] {
  return {
    project: project.id,
    title: start.title.trim(),
    section_date: start.date,
    type,
    entry_kind: start.kind,
    folder: folder?.id ?? start.folder?.id ?? null,
  };
}

/** Where a start went: the new entry, said where it's filed. */
function useStarted(onClose: () => void) {
  const navigate = useNavigate();
  const { say } = useMessages();
  return (made: { id: string; hrid: string }, from: string, folder: string | undefined) => {
    onClose();
    say(`Created ${made.hrid} from ${from}${folder ? `, in ${folder}` : ""}.`);
    markJustMade(made.id);
    void navigate({ to: "/entities/$ref/", params: { ref: made.hrid } });
  };
}

function Carried({
  included,
  omitted,
}: {
  included: readonly string[];
  omitted: readonly string[];
}) {
  const id = useId();
  return (
    <div className="nb-start-lists">
      <div>
        <h4 className="nb-start-list-title" id={`${id}-in`}>
          Carried over
        </h4>
        <ul className="nb-start-left" aria-labelledby={`${id}-in`}>
          {included.length ? (
            included.map((code) => <li key={code}>{words(code, CARRIED)}</li>)
          ) : (
            <li>Nothing but the title you give it</li>
          )}
        </ul>
      </div>
      <div>
        <h4 className="nb-start-list-title" id={`${id}-out`}>
          Left behind
        </h4>
        <ul className="nb-start-left" aria-labelledby={`${id}-out`}>
          {omitted.map((code) => (
            <li key={code}>{words(code, LEFT)}</li>
          ))}
        </ul>
      </div>
    </div>
  );
}

// --- Copying an entry ------------------------------------------------------------------------

/** What copying a revision makes, as Iki works it out for the project and date. */
function CopyPreview({
  source,
  number,
  projectId,
  date,
}: {
  source: string;
  number: number;
  projectId: string;
  date: string;
}) {
  const read = useQuery(copyPreviewQuery(source, number, projectId, date));
  if (read.error) return <ProblemAlert problem={problemOf(read.error)} />;
  if (!read.data) return <Loading label={`Reading revision ${String(number)}…`} />;
  const preview = read.data;
  return (
    <div className="nb-start-preview">
      <h3 className="section-title">The new entry</h3>
      {preview.protocol ? (
        <p className="alert alert-info" role="note">
          {preview.protocol.changed
            ? `It runs version ${preview.protocol.version} of the protocol, the one in effect now, not the version this entry ran.`
            : `It runs version ${preview.protocol.version} of the protocol, as this entry did.`}{" "}
          Its steps are added as published, each waiting for its outcome.
        </p>
      ) : null}
      <div className="nb-start-carried">
        {/* Its mentions read as the revision copied names them. */}
        <WithReferences entryId={source} document={{ revision: number }} body={preview.body}>
          <NotebookDocument
            body={preview.body}
            empty="Nothing: this revision has no sections, prompts, tables or text marked as method."
          />
        </WithReferences>
      </div>
      <Carried included={preview.included} omitted={preview.omitted} />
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
  /** The entry to copy; the person chooses one if none is given. */
  source?: StartSource;
  project: { id: string; slug: string; name: string } | null;
  types: EntityType[];
  /** The project folder it's filed in as it's made: the one it's started in. */
  folder?: NewEntryFolder;
  onClose: () => void;
}) {
  const id = useId();
  const [picked, setPickedEntry] = useState<PickedEntry | null>(null);
  const chosen: StartSource | null = source ?? (picked ? { ...picked.row } : null);
  const [revision, setRevision] = useState<string>("");
  const [start, set] = useStart(picked?.row.entry_kind ?? "note");
  const kinds = entryTypes(types);
  const [type, setType] = useState<string>(source?.type ?? kinds[0]?.name ?? NOTEBOOK_ENTRY);
  const revisions = useQuery({
    ...recentRevisionsQuery(chosen?.id ?? ""),
    enabled: Boolean(chosen),
  });
  const number = revision ? Number(revision) : (chosen?.revision ?? 0);
  const started = useStarted(onClose);
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/notebook-entries/{ref}/revisions/{number}/start-from", {
        params: { path: { ref: chosen?.id ?? "", number } },
        body: { ...startBody(project ?? { id: "" }, start, folder, type), entry_kind: null },
      }),
    ),
  );
  const problem = create.error ? problemOf(create.error) : undefined;
  const errors = fieldErrors(problem);
  const options: Schemas["RevisionOut"][] = revisions.data?.items ?? [];
  return (
    <ConfirmDialog
      isOpen
      title={source ? `Copy ${source.hrid} into a new entry` : "Copy another entry"}
      confirmLabel="Create entry"
      confirmVariant="primary"
      confirmDisabled={!chosen || !start.title.trim() || !start.date || !project}
      busy={create.isPending}
      problem={problem && !Object.keys(errors).length ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: (made) => {
            started(
              made,
              `${chosen?.hrid ?? "the entry"}, revision ${String(number)}`,
              folder?.name ?? start.folder?.name,
            );
          },
        });
      }}
    >
      {source ? null : (
        <SearchPicker
          label="Copy"
          required
          help={`An entry in ${project?.name ?? "this project"}, by its ID or title.`}
          value={picked}
          onChange={(value) => {
            setPickedEntry(value);
            setRevision("");
            if (value) setType(value.row.type);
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
                    {r.user ? ` by ${revisionAuthor(r)}` : ""}
                  </option>
                ))
              ) : (
                <option value={String(chosen.revision)}>
                  Revision {chosen.revision} (current)
                </option>
              )}
            </select>
          </div>
          <StartFields
            start={start}
            set={set}
            projectId={project?.id ?? ""}
            fixedFolder={folder}
            errors={errors}
            kinds={false}
          />
          {kinds.length > 1 ? (
            <SelectField
              label="Type of entry"
              value={type}
              onChange={setType}
              options={kinds.map((t) => ({ value: t.name, label: t.label }))}
            />
          ) : null}
          {project ? (
            <CopyPreview
              source={chosen.id}
              number={number}
              projectId={project.id}
              date={start.date || today()}
            />
          ) : null}
        </>
      ) : null}
    </ConfirmDialog>
  );
}

function renderRow(p: PickedEntry) {
  return (
    <span>
      {p.row.title} <span className="muted">{p.row.hrid}</span>
      {p.row.entry_kind === "experiment" ? <span className="muted"> · Experiment</span> : null}
    </span>
  );
}

// --- From a template ---------------------------------------------------------------------------

interface TemplateChoice {
  id: string;
  row: TemplateRow;
}

function matchTemplates(options: readonly TemplateChoice[], typed: string): TemplateChoice[] {
  const q = typed.trim().toLowerCase();
  return q
    ? options.filter(
        (o) => o.row.title.toLowerCase().includes(q) || o.row.hrid.toLowerCase().includes(q),
      )
    : [...options];
}

function renderTemplate(choice: TemplateChoice) {
  return (
    <span>
      {choice.row.title} <span className="muted">· {KIND_LABEL[choice.row.entry_kind]}</span>
    </span>
  );
}

/** Templates with the Experiment template first, as the one a lab reaches for most. */
export function templateOrder(rows: readonly TemplateRow[]): TemplateRow[] {
  return [...rows].sort(
    (a, b) =>
      Number(b.title === "Experiment") - Number(a.title === "Experiment") ||
      a.title.localeCompare(b.title),
  );
}

function TemplatePreview({
  projectId,
  template,
}: {
  projectId: string;
  template: Schemas["NotebookTemplateEdition"];
}) {
  const protocols = useQuery(protocolsQuery(projectId)).data ?? [];
  const protocol = template.protocol ? protocols.find((p) => p.id === template.protocol) : null;
  return (
    <div className="nb-start-preview">
      <h3 className="section-title">
        {template.title} · edition {template.edition}
      </h3>
      {template.protocol ? (
        <p className="alert alert-info" role="note">
          It runs {protocol ? `“${protocol.title}”` : "the template’s protocol"} at its version in
          effect today, its steps first, then the template.
        </p>
      ) : null}
      <div className="nb-start-carried">
        <NotebookDocument
          body={template.body}
          empty="Nothing: the template is empty, so the entry starts blank."
        />
      </div>
    </div>
  );
}

export function TemplateStartDialog({
  project,
  template,
  folder,
  onClose,
}: {
  project: Pick<Project, "id" | "name">;
  /** The edition to start from; the person chooses one if none is given. */
  template?: TemplateRow;
  folder?: NewEntryFolder;
  onClose: () => void;
}) {
  const [picked, setPicked] = useState<TemplateChoice | null>(
    template?.can_start ? { id: template.id, row: template } : null,
  );
  const chosen = picked?.row;
  const showPicker = !template || !chosen;
  const library = useQuery({ ...templatesQuery(project.id), enabled: showPicker });
  const options = templateOrder((library.data ?? []).filter((row) => row.can_start)).map((row) => ({
    id: row.id,
    row,
  }));
  const approved = chosen?.approved_revision ?? null;
  const preview = useQuery({
    ...templateEditionQuery(project.id, {
      entity_id: chosen?.id ?? "",
      entity_revision: approved ?? 0,
    }),
    enabled: Boolean(chosen) && approved !== null,
  });
  const [start, set] = useStart(template?.entry_kind ?? "note");
  const [replacement, setReplacement] = useState<"available" | "missing" | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const started = useStarted(onClose);
  const create = useApiMutation(async (edition: TemplateRow) =>
    unwrap(
      await iki.POST("/api/v1/notebook-templates/{ref}/start-from", {
        params: { path: { ref: edition.id } },
        body: startBody(project, start, folder),
      }),
    ),
  );

  async function refreshEdition(previous: TemplateRow) {
    setRefreshing(true);
    const refreshed = await library.refetch();
    setRefreshing(false);
    if (!refreshed.isSuccess) return;
    const current = refreshed.data.find(
      (row) => row.can_start && row.family_id === previous.family_id,
    );
    if (current?.id === previous.id) return;
    setPicked(current ? { id: current.id, row: current } : null);
    create.reset();
    setReplacement(current ? "available" : "missing");
  }

  const problem = create.error ? problemOf(create.error) : undefined;
  const errors = fieldErrors(problem);
  return (
    <ConfirmDialog
      isOpen
      title={
        template && chosen
          ? `Start an entry from “${chosen.title}”`
          : "Start an entry from a template"
      }
      confirmLabel="Create entry"
      confirmVariant="primary"
      confirmDisabled={!chosen || !preview.isSuccess || !start.title.trim() || !start.date}
      busy={create.isPending || refreshing}
      problem={!refreshing && problem && !Object.keys(errors).length ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        if (!chosen) return;
        create.mutate(chosen, {
          onSuccess: (made, edition) => {
            started(made, `the template “${edition.title}”`, folder?.name ?? start.folder?.name);
          },
          onError: (error, edition) => {
            if (error.status === 404 || error.status === 409) void refreshEdition(edition);
          },
        });
      }}
    >
      {replacement ? (
        <p className="alert alert-warning" role="status">
          {replacement === "available"
            ? "A newer edition is available. Review it below, then select Create entry to confirm."
            : "That edition is no longer available. Choose another approved template."}
        </p>
      ) : null}
      {showPicker ? (
        library.error ? (
          <ProblemAlert problem={problemOf(library.error)} />
        ) : library.isPending ? (
          <Loading label="Loading approved templates…" />
        ) : !options.length ? (
          <p className="muted">No approved templates are available in {project.name}.</p>
        ) : (
          <SearchPicker
            label="Template"
            required
            disabled={create.isPending || refreshing}
            help={`An approved template available in ${project.name}.`}
            value={picked}
            onChange={(value) => {
              setPicked(value);
              setReplacement(null);
              create.reset();
              if (value) set({ kind: value.row.entry_kind });
            }}
            find={{ options, match: matchTemplates }}
            textOf={(c) => c.row.title}
            render={renderTemplate}
            emptyText={(typed) => `No template matches “${typed}”.`}
          />
        )
      ) : null}
      {chosen ? (
        <>
          <StartFields
            start={start}
            set={set}
            projectId={project.id}
            fixedFolder={folder}
            errors={errors}
          />
          {preview.data ? (
            <TemplatePreview projectId={project.id} template={preview.data} />
          ) : preview.error ? (
            <>
              <ProblemAlert problem={problemOf(preview.error)} />
              {problemOf(preview.error).status === 404 ? (
                <Button disabled={refreshing} onClick={() => void refreshEdition(chosen)}>
                  Refresh templates
                </Button>
              ) : null}
            </>
          ) : (
            <Loading label="Reading the approved edition…" />
          )}
        </>
      ) : null}
    </ConfirmDialog>
  );
}

// --- From a protocol -----------------------------------------------------------------------------

interface ProtocolChoice {
  id: string;
  row: Protocol;
}

function matchProtocols(options: readonly ProtocolChoice[], typed: string): ProtocolChoice[] {
  const q = typed.trim().toLowerCase();
  return q
    ? options.filter(
        (o) => o.row.title.toLowerCase().includes(q) || o.row.hrid.toLowerCase().includes(q),
      )
    : [...options];
}

function renderProtocol(choice: ProtocolChoice) {
  return (
    <span>
      {choice.row.title} <span className="muted">{choice.row.hrid}</span>
    </span>
  );
}

/** The version of a protocol entries start from today, and its method as it reads. */
function ProtocolPreview({
  projectId,
  versions,
}: {
  projectId: string;
  versions: UseQueryResult<ProtocolVersionRow[]>;
}) {
  const current = versions.data ? inEffect(versions.data) : undefined;
  const method = useQuery({
    ...protocolVersionQuery(current?.id ?? "", projectId),
    enabled: Boolean(current),
  });
  if (versions.error) return <ProblemAlert problem={problemOf(versions.error)} />;
  if (!versions.data) return <Loading label="Finding the version in effect…" />;
  if (!current) {
    return (
      <p className="alert alert-warning" role="note">
        No version of this protocol is in effect today, so no entry can start from it yet. A version
        is in effect once it’s signed, published and its date has come.
      </p>
    );
  }
  return (
    <div className="nb-start-preview">
      <h3 className="section-title">
        Version {current.version}, in effect from {formatDate(current.effective_from)}
      </h3>
      <p className="muted">
        Its steps are copied into the entry as published, each required one waiting for its outcome.
      </p>
      <div className="nb-start-carried">
        {method.data ? (
          <NotebookDocument body={method.data.body} />
        ) : method.error ? (
          <ProblemAlert problem={problemOf(method.error)} />
        ) : (
          <Loading label="Reading the method…" />
        )}
      </div>
    </div>
  );
}

export function ProtocolStartDialog({
  project,
  protocol,
  folder,
  onClose,
}: {
  project: Pick<Project, "id" | "name">;
  /** The protocol to run; the person chooses one if none is given. */
  protocol?: Protocol;
  folder?: NewEntryFolder;
  onClose: () => void;
}) {
  const library = useQuery({ ...protocolsQuery(project.id), enabled: !protocol });
  const options = (library.data ?? [])
    .filter((p) => !p.archived_at)
    .map((row) => ({ id: row.id, row }));
  const [picked, setPicked] = useState<ProtocolChoice | null>(null);
  const chosen = protocol ?? picked?.row ?? null;
  // The version entries start from today: the one in effect.
  const versions = useQuery({
    ...protocolVersionsQuery(chosen?.id ?? "", project.id),
    enabled: Boolean(chosen),
  });
  const version = versions.data ? (inEffect(versions.data)?.id ?? null) : null;
  const [start, set] = useStart("experiment");
  const started = useStarted(onClose);
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/notebook-protocol-versions/{ref}/start-from", {
        params: { path: { ref: version ?? "" } },
        body: startBody(project, start, folder),
      }),
    ),
  );
  const problem = create.error ? problemOf(create.error) : undefined;
  const errors = fieldErrors(problem);
  return (
    <ConfirmDialog
      isOpen
      title={protocol ? `Run “${protocol.title}”` : "Run a protocol"}
      confirmLabel="Create entry"
      confirmVariant="primary"
      confirmDisabled={!chosen || !version || !start.title.trim() || !start.date}
      busy={create.isPending}
      problem={problem && !Object.keys(errors).length ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: (made) => {
            started(
              made,
              `the protocol “${chosen?.title ?? ""}”`,
              folder?.name ?? start.folder?.name,
            );
          },
        });
      }}
    >
      {protocol ? null : library.data && !options.length ? (
        <p className="muted">
          No protocols yet. Write one on the Protocols tab, or ask a project that keeps one to share
          it with {project.name}.
        </p>
      ) : (
        <SearchPicker
          label="Protocol"
          required
          help={`One of ${project.name}’s protocols, or one shared with it.`}
          value={picked}
          onChange={setPicked}
          find={{ options, match: matchProtocols }}
          textOf={(c) => c.row.title}
          render={renderProtocol}
          emptyText={(typed) => (typed ? `No protocol matches “${typed}”.` : "No protocols yet.")}
        />
      )}
      {chosen ? (
        <>
          <StartFields
            start={start}
            set={set}
            projectId={project.id}
            fixedFolder={folder}
            errors={errors}
          />
          <ProtocolPreview projectId={project.id} versions={versions} />
        </>
      ) : null}
    </ConfirmDialog>
  );
}

// --- New entry ---------------------------------------------------------------------------------

type Dialog =
  | { kind: "entry"; type: string; entryKind: EntryKind }
  | { kind: "template" }
  | { kind: "protocol" }
  | { kind: "copy" };

/**
 * New entry ▾: a blank note or experiment (and a blank entry of each installed subtype),
 * one from a template, a run of a protocol, or a copy of another entry. In a folder, what's
 * made is filed there.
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
  /** Open the blank entry dialog at once, as the project's New menu does. */
  opened?: boolean;
  onClosed?: () => void;
}) {
  const kinds = entryTypes(types).filter((t) => t.name !== NOTEBOOK_ENTRY);
  const [dialog, setDialog] = useState<Dialog | null>(() =>
    opened ? { kind: "entry", type: NOTEBOOK_ENTRY, entryKind: "note" } : null,
  );
  const close = () => {
    setDialog(null);
    onClosed?.();
  };
  const where = folder ? { folder } : {};
  let shown: ReactNode = null;
  if (dialog?.kind === "entry") {
    shown = (
      <NewEntryDialog
        projectId={project.id}
        type={dialog.type}
        entryKind={dialog.entryKind}
        types={types}
        {...where}
        onClose={close}
      />
    );
  } else if (dialog?.kind === "template") {
    shown = <TemplateStartDialog project={project} {...where} onClose={close} />;
  } else if (dialog?.kind === "protocol") {
    shown = <ProtocolStartDialog project={project} {...where} onClose={close} />;
  } else if (dialog?.kind === "copy") {
    shown = <StartFromDialog project={project} types={types} {...where} onClose={close} />;
  }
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
              const chosen = String(key);
              if (chosen === "template" || chosen === "protocol" || chosen === "copy") {
                setDialog({ kind: chosen });
              } else if (chosen === "experiment") {
                setDialog({ kind: "entry", type: NOTEBOOK_ENTRY, entryKind: "experiment" });
              } else {
                setDialog({ kind: "entry", type: chosen, entryKind: "note" });
              }
            }}
          >
            <MenuItem id={NOTEBOOK_ENTRY} className="menu-item">
              Blank note
            </MenuItem>
            <MenuItem id="experiment" className="menu-item">
              Blank experiment
            </MenuItem>
            {kinds.map((t) => (
              <MenuItem key={t.name} id={t.name} className="menu-item">
                {t.label}
              </MenuItem>
            ))}
            <Separator className="menu-separator" />
            <MenuItem id="template" className="menu-item">
              From a template…
            </MenuItem>
            <MenuItem id="protocol" className="menu-item">
              Run a protocol…
            </MenuItem>
            <MenuItem id="copy" className="menu-item">
              Copy another entry…
            </MenuItem>
          </Menu>
        </Popover>
      </MenuTrigger>
      {shown}
    </>
  );
}

export function NewEntryDialog({
  projectId,
  type,
  entryKind = "note",
  types,
  folder,
  onClose,
}: {
  projectId: string;
  type: string;
  entryKind?: EntryKind;
  types: EntityType[];
  folder?: NewEntryFolder;
  onClose: () => void;
}) {
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState<EntryKind>(entryKind);
  const navigate = useNavigate();
  const { say } = useMessages();
  const label =
    type === NOTEBOOK_ENTRY
      ? KIND_LABEL[kind]
      : (types.find((t) => t.name === type)?.label ?? "Notebook entry");
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/entities", {
        body: {
          project: projectId,
          type,
          values: {
            title: title.trim(),
            ...(type === NOTEBOOK_ENTRY && kind === "experiment"
              ? { entry_kind: "experiment" }
              : {}),
          },
          reason: "",
          ...(folder ? { folder: folder.id } : {}),
        },
      }),
    ),
  );
  return (
    <ConfirmDialog
      isOpen
      title={`New ${label.toLowerCase()}`}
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
            markJustMade(made.id);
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
      {type === NOTEBOOK_ENTRY ? (
        <RadioField
          label="Kind of entry"
          value={kind}
          onChange={setKind}
          options={[
            {
              value: "note",
              label: KIND_LABEL.note,
              description: "Observations, plans and other writing.",
            },
            {
              value: "experiment",
              label: KIND_LABEL.experiment,
              description: "Work done by a method it names.",
            },
          ]}
        />
      ) : null}
    </ConfirmDialog>
  );
}
