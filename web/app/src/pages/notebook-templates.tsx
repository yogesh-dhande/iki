/**
 * The project's entry templates (ADR 0335, 62u and 62v): reusable blank forms an entry
 * starts from, with sections, instructions, prompts for what to record and result tables'
 * columns, and the protocol its entries run, if any. Anyone who writes in the project starts
 * entries from a template's current edition; its Template managers write, share and archive
 * its drafts. Each edition is published under the project's template approval: by its author
 * in a research project, or signed by an independent approver under Regulated QC, signed on
 * its record's page. A template's page lists its editions, drafts the next from the one in
 * use, retires one with a reason, and compares any two.
 *
 * The Experiment template, with prompts for an experiment's purpose, method and
 * observations, is one any project can add, and starts experiments with those questions.
 */

import { ifMatch, unwrap } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearch } from "@tanstack/react-router";
import { useId, useRef, useState } from "react";

import { fieldErrors, iki, problemOf, projectsQuery, useApiMutation, type Project } from "../api";
import { formatDateTime, typesQuery } from "../entities";
import { useReasonFocus } from "../forms";
import { usePageTitle } from "../layout";
import { alignEditions, NOTEBOOK } from "../notebook";
import {
  KIND_LABEL,
  managesTemplates,
  PRIVATE,
  protocolsQuery,
  sharingText,
  templateEditionsQuery,
  templatePublishing,
  templateQuery,
  templatesQuery,
  templateStatus,
  type EntryKind,
  type Sharing,
  type Template,
  type TemplateEditionRow,
  type TemplateRow,
  type TemplateRetired,
  type TemplateShow,
  retiredWhen,
} from "../notebook-library";
import { useProject } from "../project";
import {
  Badge,
  Button,
  CheckboxField,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  RadioField,
  SelectField,
  TextField,
  useMessages,
} from "../ui";
import { NotebookDiff, NotebookDocument } from "./notebook-document";
import {
  blockProblem,
  fromForm,
  MethodForm,
  SharingField,
  toForm,
  type FormBlock,
  UnsavedGuard,
} from "./notebook-method";
import type { TemplateLibrarySearch } from "../notebook-search";
import { NotebookNav } from "./notebook-nav";
import { TemplateStartDialog, templateOrder } from "./notebook-start";

type TemplateBody = Template["body"];

export const EXPERIMENT_TEMPLATE = "Experiment";

function useProjectNames(): Map<string, string> {
  const projects = useQuery(projectsQuery).data ?? [];
  return new Map(projects.map((p) => [p.id, p.name]));
}

// --- The library ------------------------------------------------------------------------------

const SHOWN: Record<TemplateShow, { title: string; option: string; empty: string }> = {
  in_use: { title: "Templates", option: "In use and drafts", empty: "No templates yet." },
  retired: {
    title: "Retired templates",
    option: "Retired",
    empty: "No retired templates. A template retired with a reason is kept here.",
  },
  archived: {
    title: "Archived templates",
    option: "Archived drafts",
    empty: "No archived drafts.",
  },
};

/** The library's address with `changes`: the defaults, no search and those in use, left out. */
function librarySearch(
  prev: TemplateLibrarySearch,
  changes: { q?: string; show?: TemplateShow },
): TemplateLibrarySearch {
  const q = changes.q ?? prev.q ?? "";
  const show = changes.show ?? prev.show ?? "in_use";
  return { ...(q ? { q } : {}), ...(show === "in_use" ? {} : { show }) };
}

export function TemplateLibrary() {
  const project = useProject();
  usePageTitle(`Templates · ${project.name}`);
  const id = useId();
  const search = useSearch({ from: "/projects/$slug/notebook/templates" });
  const navigate = useNavigate({ from: "/projects/$slug/notebook/templates" });
  const writes = project.can.edit && !project.archived;
  const manages = managesTemplates(project);
  const [typed, setTyped] = useState(search.q ?? "");
  const show: TemplateShow = search.show ?? "in_use";
  const q = search.q ?? "";
  const templates = useQuery(templatesQuery(project.id, { q, show }));
  const names = useProjectNames();
  const [dialog, setDialog] = useState<
    { kind: "new"; experiment: boolean } | { kind: "use"; row: TemplateRow } | null
  >(null);
  // The server lists what this project can see and use: each template once.
  const rows = templateOrder(templates.data ?? []);
  const hasExperiment = rows.some(
    (r) => r.title === EXPERIMENT_TEMPLATE && r.owner_project === project.id,
  );
  return (
    <div className="nb-page">
      <NotebookNav slug={project.slug} current="templates" />
      <section className="nb-list" aria-labelledby={`${id}-title`}>
        <div className="nb-list-head">
          <div>
            <h2 className="nb-list-title" id={`${id}-title`}>
              {SHOWN[show].title}
            </h2>
          </div>
          {manages ? (
            <div className="actions nb-list-actions">
              {!hasExperiment && show === "in_use" && !q && templates.isSuccess ? (
                <Button
                  onClick={() => {
                    setDialog({ kind: "new", experiment: true });
                  }}
                >
                  Add the Experiment template
                </Button>
              ) : null}
              <Button
                variant="primary"
                onClick={() => {
                  setDialog({ kind: "new", experiment: false });
                }}
              >
                New template
              </Button>
            </div>
          ) : null}
        </div>
        <form
          className="list-toolbar"
          role="search"
          onSubmit={(event) => {
            event.preventDefault();
            void navigate({ search: (prev) => librarySearch(prev, { q: typed.trim() }) });
          }}
        >
          <div className="field nb-search">
            <label htmlFor={`${id}-q`} className="visually-hidden">
              Find templates by ID or title
            </label>
            <input
              id={`${id}-q`}
              type="search"
              placeholder="Find by ID or title"
              value={typed}
              onChange={(event) => {
                setTyped(event.target.value);
                if (!event.target.value) {
                  void navigate({ search: (prev) => librarySearch(prev, { q: "" }) });
                }
              }}
            />
          </div>
          <Button type="submit">Find</Button>
          <div className="nb-kind-filter">
            <SelectField
              label="Show"
              compact
              value={show}
              onChange={(value) => {
                void navigate({ search: (prev) => librarySearch(prev, { show: value }) });
              }}
              options={(["in_use", "retired", "archived"] as const).map((value) => ({
                value,
                label: SHOWN[value].option,
              }))}
            />
          </div>
        </form>
        {!manages && writes ? (
          <p className="muted">
            Template managers in {project.name} write its templates. Ask a project admin for the
            role to add one.
          </p>
        ) : null}
        {templates.error ? <ProblemAlert problem={problemOf(templates.error)} /> : null}
        {templates.isPending ? <Loading label="Loading templates…" /> : null}
        {templates.isSuccess && !rows.length ? (
          <div className="nb-empty-list">
            <p>{q ? `No template matches “${q}”.` : SHOWN[show].empty}</p>
          </div>
        ) : null}
        {rows.length ? (
          <div className="list-table-box">
            <table className="list-table nb-table" aria-labelledby={`${id}-title`}>
              <thead>
                <tr>
                  <th scope="col" className="list-fill">
                    Template
                  </th>
                  <th scope="col">Starts</th>
                  <th scope="col">Kept by</th>
                  <th scope="col">
                    <span className="visually-hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id}>
                    <td className="list-fill">
                      <Link
                        to="/projects/$slug/notebook/templates/$ref/"
                        params={{ slug: project.slug, ref: row.hrid }}
                        className="nb-row-title"
                      >
                        {row.title}
                      </Link>
                      {row.retired ? (
                        <>
                          {" "}
                          <Badge muted>Retired</Badge>
                        </>
                      ) : null}
                      <span className="cell-meta">
                        <span className="grid-id">{row.hrid}</span>
                        {row.owner_project === project.id
                          ? ` · edition ${String(row.edition)}`
                          : ""}
                        {row.protocol ? " · runs a protocol" : ""}
                        {!row.can_start && !row.archived_at && !row.retired
                          ? ` · ${templateStatus(row)}`
                          : ""}
                      </span>
                      {row.retired ? (
                        <span className="cell-meta nb-retired-row">
                          {retiredWhen(row.retired)} Reason: {row.retired.reason}
                        </span>
                      ) : null}
                    </td>
                    <td data-label="Starts">{KIND_LABEL[row.entry_kind]}</td>
                    <td data-label="Kept by">
                      {row.owner_project === project.id
                        ? "This project"
                        : (names.get(row.owner_project) ?? "Another project")}
                    </td>
                    <td>
                      {writes && row.can_start ? (
                        <Button
                          label={`Use ${row.title}`}
                          onClick={() => {
                            setDialog({ kind: "use", row });
                          }}
                        >
                          Use
                        </Button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>
      {dialog?.kind === "new" ? (
        <NewTemplateDialog
          project={project}
          experiment={dialog.experiment}
          onClose={() => {
            setDialog(null);
          }}
        />
      ) : null}
      {dialog?.kind === "use" ? (
        <TemplateStartDialog
          project={project}
          template={dialog.row}
          onClose={() => {
            setDialog(null);
          }}
        />
      ) : null}
    </div>
  );
}

function NewTemplateDialog({
  project,
  experiment,
  onClose,
}: {
  project: Project;
  /** The Experiment template: its title, kind and prompts given. */
  experiment: boolean;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const { say } = useMessages();
  const [title, setTitle] = useState(experiment ? EXPERIMENT_TEMPLATE : "");
  const [kind, setKind] = useState<EntryKind>(experiment ? "experiment" : "note");
  const [stock, setStock] = useState(true);
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/notebook-templates", {
        body: {
          project: project.id,
          title: title.trim(),
          entry_kind: kind,
          sharing: PRIVATE,
          // An experiment's template starts with Iki's prompts for one, unless declined.
          ...(kind === "experiment" && stock ? {} : { body: [] }),
        },
      }),
    ),
  );
  const problem = create.error ? problemOf(create.error) : undefined;
  const errors = fieldErrors(problem);
  return (
    <ConfirmDialog
      isOpen
      title={experiment ? "Add the Experiment template" : "New template"}
      confirmLabel={experiment ? "Add template" : "Create and write it"}
      confirmVariant="primary"
      confirmDisabled={!title.trim()}
      busy={create.isPending}
      problem={problem && !Object.keys(errors).length ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: (made) => {
            onClose();
            void client.invalidateQueries({ queryKey: [...NOTEBOOK, "library"] });
            say(`Created the template ${made.hrid}.`);
            void navigate({
              to: "/projects/$slug/notebook/templates/$ref/",
              params: { slug: project.slug, ref: made.hrid },
              search: experiment ? {} : { edit: true },
            });
          },
        });
      }}
    >
      {experiment ? (
        <p>
          It starts experiments with prompts for their purpose, method and observations. You can
          change it once it’s added.
        </p>
      ) : (
        <>
          <TextField
            label="Title"
            value={title}
            onChange={setTitle}
            maxLength={200}
            error={errors["title"]}
            help="What it’s for, such as “Western blot” or “Weekly cell culture check”."
          />
          <RadioField
            label="Entries it starts"
            value={kind}
            onChange={setKind}
            options={[
              { value: "note", label: "Notes" },
              {
                value: "experiment",
                label: "Experiments",
                description: "each says which method it followed",
              },
            ]}
          />
          {kind === "experiment" ? (
            <CheckboxField
              label="Start with prompts for purpose, method and observations"
              checked={stock}
              onChange={setStock}
            />
          ) : null}
        </>
      )}
    </ConfirmDialog>
  );
}

// --- One template -------------------------------------------------------------------------------

export function TemplatePage() {
  const project = useProject();
  const { ref } = useParams({ from: "/projects/$slug/notebook/templates/$ref" });
  const read = useQuery(templateQuery(ref, project.id));
  usePageTitle(read.data ? `${read.data.title} · Templates` : "Template");
  return (
    <div className="nb-page">
      <NotebookNav slug={project.slug} current="templates" />
      {read.error ? <ProblemAlert problem={problemOf(read.error)} /> : null}
      {read.data ? (
        <TemplateDetail key={read.data.id} project={project} template={read.data} />
      ) : null}
      {read.isPending ? <Loading label="Loading the template…" /> : null}
    </div>
  );
}

function TemplateDetail({ project, template }: { project: Project; template: Template }) {
  const id = useId();
  const writes = project.can.edit && !project.archived;
  const own = template.owner_project === project.id;
  const manages = own && template.can_manage && !project.archived;
  const controls =
    manages && template.approved_revision === null && template.review !== "submitted";
  const archived = Boolean(template.archived_at);
  const names = useProjectNames();
  // Read only to name the protocol it runs.
  const protocols =
    useQuery({ ...protocolsQuery(project.id), enabled: Boolean(template.protocol) }).data ?? [];
  const protocol = template.protocol ? protocols.find((p) => p.id === template.protocol) : null;
  // Its editions are its own project's to see: another project starts from the current one.
  const editions = useQuery({ ...templateEditionsQuery(template.id), enabled: own });
  const list = editions.data ?? [];
  const current = list.find((e) => e.current);
  // A new edition is drafted from the latest published one; an open draft is continued.
  const latest = list.find((e) => e.approved_revision !== null);
  const drafting = list.find(
    (e) =>
      e.approved_revision === null && !e.archived_at && (!latest || e.edition > latest.edition),
  );
  const seeds = manages && !archived && editions.isSuccess && latest?.id === template.id;
  const retires =
    manages && current?.id === template.id && template.availability === "active" && !archived;
  const navigate = useNavigate();
  const { edit } = useSearch({ from: "/projects/$slug/notebook/templates/$ref" });
  const [editing, setEditing] = useState(Boolean(edit));
  const [dialog, setDialog] = useState<"use" | "share" | "archive" | "edition" | "retire" | null>(
    null,
  );
  const close = () => {
    setDialog(null);
  };
  // Shown with its editions, so what it says about them doesn't move it once they're read.
  if (own && editions.isPending) return <Loading label="Loading the template’s editions…" />;
  if (editing && controls && !archived) {
    return (
      <TemplateEditor
        project={project}
        template={template}
        onDone={() => {
          setEditing(false);
          if (edit) {
            void navigate({
              to: "/projects/$slug/notebook/templates/$ref/",
              params: { slug: project.slug, ref: template.hrid },
              replace: true,
            });
          }
        }}
      />
    );
  }
  const previous = list.find((e) => e.edition < template.edition);
  return (
    <section className="card nb-library-item" aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <div>
          <h2 className="nb-list-title" id={`${id}-title`}>
            {template.title}{" "}
            <Badge muted={!template.can_start}>
              {templateStatus(
                template,
                own && editions.isSuccess ? current?.id === template.id : undefined,
              )}
            </Badge>
          </h2>
          <p className="muted">
            <span className="grid-id">{template.hrid}</span>
            {own ? ` · Edition ${String(template.edition)}` : ""} · Starts{" "}
            {KIND_LABEL[template.entry_kind].toLowerCase()}s ·{" "}
            {own
              ? sharingText(template.sharing, names)
              : `Shared by ${names.get(template.owner_project) ?? "another project"}`}
          </p>
          {template.protocol ? (
            <p>
              Its entries run{" "}
              {protocol ? (
                <Link
                  to="/projects/$slug/notebook/protocols/$ref/"
                  params={{ slug: project.slug, ref: protocol.hrid }}
                >
                  {protocol.title}
                </Link>
              ) : (
                "a protocol"
              )}{" "}
              at its version in effect, its steps first.
            </p>
          ) : null}
        </div>
        <div className="actions">
          {writes && template.can_start ? (
            <Button
              variant="primary"
              onClick={() => {
                setDialog("use");
              }}
            >
              Use template
            </Button>
          ) : null}
          {controls && !archived ? (
            <>
              <Button
                onClick={() => {
                  setEditing(true);
                }}
              >
                Edit
              </Button>
              <Button
                variant="quiet"
                onClick={() => {
                  setDialog("share");
                }}
              >
                Sharing
              </Button>
            </>
          ) : null}
          {seeds && !drafting ? (
            <Button
              {...(template.retired ? { variant: "primary" as const } : {})}
              onClick={() => {
                setDialog("edition");
              }}
            >
              {template.retired ? "Draft a new edition" : "Draft the next edition"}
            </Button>
          ) : null}
          {retires ? (
            <Button
              variant="quiet"
              onClick={() => {
                setDialog("retire");
              }}
            >
              Retire
            </Button>
          ) : null}
          {controls ? (
            <Button
              variant="quiet"
              onClick={() => {
                setDialog("archive");
              }}
            >
              {archived ? "Restore" : "Archive"}
            </Button>
          ) : null}
        </div>
      </div>
      {own ? (
        <Publishing
          project={project}
          template={template}
          current={current}
          retiredLater={list.find((e) => e.availability === "retired")}
          drafting={seeds ? drafting : undefined}
          previous={previous}
        />
      ) : template.retired ? (
        <div className="nb-publishing">
          <Retirement retired={template.retired} />
        </div>
      ) : null}
      <NotebookDocument
        body={template.body}
        empty="Nothing in it yet: entries started from it begin blank."
      />
      {own ? (
        <Editions project={project} template={template} editions={list} error={editions.error} />
      ) : null}
      {dialog === "use" ? (
        <TemplateStartDialog project={project} template={template} onClose={close} />
      ) : null}
      {dialog === "share" ? (
        <TemplateShareDialog
          template={template}
          projectId={project.id}
          allowed={project.allow_sharing}
          regulated={project.regulated}
          onClose={close}
        />
      ) : null}
      {dialog === "archive" ? (
        <ArchiveDialog template={template} regulated={project.regulated} onClose={close} />
      ) : null}
      {dialog === "edition" ? (
        <NewEditionDialog project={project} template={template} onClose={close} />
      ) : null}
      {dialog === "retire" ? <RetireDialog template={template} onClose={close} /> : null}
    </section>
  );
}

/**
 * Where its publishing has got to and what's next: signing happens on the edition's record
 * page, with its Signatures, which leave for the identity provider and come back there.
 */
function Publishing({
  project,
  template,
  current,
  retiredLater,
  drafting,
  previous,
}: {
  project: Project;
  template: Template;
  current: TemplateEditionRow | undefined;
  /** The family's retired edition, if it was retired: no edition is in use. */
  retiredLater: TemplateEditionRow | undefined;
  /** The next edition, already being drafted from this one. */
  drafting: TemplateEditionRow | undefined;
  /** The edition before this one, to compare it with. */
  previous: TemplateEditionRow | undefined;
}) {
  const unsigned = template.approved_revision === null && !template.archived_at;
  const sign =
    template.review === "submitted"
      ? "Review it and sign its approval"
      : template.review_flow === "research"
        ? "Sign it to publish it"
        : "Sign it and submit it";
  // Its author signs a draft; under Regulated QC, its approver signs what's submitted.
  const signs = unsigned && (template.review === "submitted" || template.can_manage);
  return (
    <div className="nb-publishing">
      {template.retired ? <Retirement retired={template.retired} /> : null}
      <p>
        {templatePublishing(template, current, retiredLater)}
        {signs ? (
          <>
            {" "}
            <Link to="/entities/$ref/" params={{ ref: template.hrid }}>
              {sign}
            </Link>
            {" on its record’s page."}
          </>
        ) : null}
      </p>
      {drafting ? (
        <p>
          Edition {drafting.edition} is being drafted from it.{" "}
          <Link
            to="/projects/$slug/notebook/templates/$ref/"
            params={{ slug: project.slug, ref: drafting.hrid }}
          >
            Open edition {drafting.edition}
          </Link>
        </p>
      ) : null}
      {previous ? (
        <p>
          <Link
            to="/projects/$slug/notebook/templates/$ref/compare/"
            params={{ slug: project.slug, ref: template.hrid }}
            search={{ from: previous.hrid }}
          >
            What changed since edition {previous.edition}
          </Link>
        </p>
      ) : null}
    </div>
  );
}

/** Why, when and by whom an edition was retired, as its page says it first. */
function Retirement({ retired }: { retired: TemplateRetired }) {
  return (
    <>
      <p className="nb-retired-when">{retiredWhen(retired)}</p>
      <p>
        <span className="nb-retired-label">Reason:</span> {retired.reason}
      </p>
    </>
  );
}

/** Every edition of the template its reader may see, newest first. */
function Editions({
  project,
  template,
  editions,
  error,
}: {
  project: Project;
  template: Template;
  editions: readonly TemplateEditionRow[];
  error: Error | null;
}) {
  const id = useId();
  return (
    <div className="nb-editions">
      <h3 className="section-title" id={`${id}-title`}>
        Editions
      </h3>
      {error ? <ProblemAlert problem={problemOf(error)} /> : null}
      {editions.length ? (
        <div className="list-table-box">
          <table className="list-table nb-table" aria-labelledby={`${id}-title`}>
            <thead>
              <tr>
                <th scope="col" className="list-fill">
                  Edition
                </th>
                <th scope="col">Published</th>
                <th scope="col">Status</th>
                <th scope="col">
                  <span className="visually-hidden">Compare</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {editions.map((e, i) => {
                const before = editions[i + 1];
                const here = e.id === template.id;
                return (
                  <tr key={e.id} aria-current={here ? "page" : undefined}>
                    <td className="list-fill">
                      {here ? (
                        <span className="nb-row-title">Edition {e.edition} (this one)</span>
                      ) : (
                        <Link
                          to="/projects/$slug/notebook/templates/$ref/"
                          params={{ slug: project.slug, ref: e.hrid }}
                          className="nb-row-title"
                        >
                          Edition {e.edition}
                        </Link>
                      )}
                      <span className="cell-meta">
                        <span className="grid-id">{e.hrid}</span>
                        {e.title !== template.title ? ` · ${e.title}` : ""}
                      </span>
                    </td>
                    <td data-label="Published">
                      {e.approved_at ? (
                        formatDateTime(e.approved_at)
                      ) : (
                        <span className="muted">Not yet</span>
                      )}
                    </td>
                    <td data-label="Status">
                      <Badge muted={!e.current}>{templateStatus(e, e.current)}</Badge>
                    </td>
                    <td>
                      {before ? (
                        <Link
                          to="/projects/$slug/notebook/templates/$ref/compare/"
                          params={{ slug: project.slug, ref: e.hrid }}
                          search={{ from: before.hrid }}
                        >
                          Compare with edition {before.edition}
                        </Link>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

/** Drafting the next edition from this one: a copy of it, reviewed on its own, while this
 * one stays in use until the new one is published. */
function NewEditionDialog({
  project,
  template,
  onClose,
}: {
  project: Project;
  template: Template;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const { say } = useMessages();
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/notebook-templates/{ref}/editions", {
        params: { path: { ref: template.id }, header: ifMatch(template.revision) },
        body: {},
      }),
    ),
  );
  return (
    <ConfirmDialog
      isOpen
      title={`Draft edition ${String(template.edition + 1)} of “${template.title}”?`}
      confirmLabel="Draft it"
      confirmVariant="primary"
      busy={create.isPending}
      problem={create.error ? problemOf(create.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: (made) => {
            onClose();
            void client.invalidateQueries({ queryKey: [...NOTEBOOK, "library"] });
            if (!made) return;
            say(`Drafted edition ${String(made.edition)}, ${made.hrid}.`);
            void navigate({
              to: "/projects/$slug/notebook/templates/$ref/",
              params: { slug: project.slug, ref: made.hrid },
              search: { edit: true },
            });
          },
        });
      }}
    >
      {template.retired ? (
        <p>
          It starts as a copy of edition {template.edition}, to change and publish under the
          project’s template approval. Edition {template.edition} stays retired: no entries start
          from this template until the new edition is published.
        </p>
      ) : (
        <p>
          It starts as a copy of edition {template.edition}, to change and publish under the
          project’s template approval. Until it’s published, entries keep starting from edition{" "}
          {template.edition}.
        </p>
      )}
    </ConfirmDialog>
  );
}

/** Retiring the edition in use: no new entries start from it, and entries started from it
 * keep it. It needs a reason, kept in its history. */
function RetireDialog({ template, onClose }: { template: Template; onClose: () => void }) {
  const client = useQueryClient();
  const { say } = useMessages();
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState(false);
  const retire = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/entities/{ref}/states/{field}", {
        params: {
          path: { ref: template.id, field: "availability" },
          header: ifMatch(template.revision),
        },
        body: { state: "retired", reason: reason.trim() },
      }),
    ),
  );
  const problem = retire.error ? problemOf(retire.error) : undefined;
  const errors = fieldErrors(problem);
  return (
    <ConfirmDialog
      isOpen
      title={`Retire edition ${String(template.edition)} of “${template.title}”?`}
      confirmLabel="Retire it"
      confirmVariant="danger"
      busy={retire.isPending}
      problem={problem && !errors["reason"] ? problem : undefined}
      onCancel={onClose}
      onConfirm={() => {
        if (!reason.trim()) {
          setMissing(true);
          return;
        }
        retire.mutate(undefined, {
          onSuccess: () => {
            onClose();
            void client.invalidateQueries({ queryKey: [...NOTEBOOK, "library"] });
            say(`Retired edition ${String(template.edition)} of ${template.title}.`);
          },
        });
      }}
    >
      <p>
        No new entries start from it, here or in projects it’s shared with, until a new edition is
        published. Entries already started from it keep it. Retiring can’t be undone.
      </p>
      <TextField
        label="Reason"
        value={reason}
        onChange={(value) => {
          setReason(value);
          setMissing(false);
        }}
        maxLength={2000}
        multiline
        error={
          errors["reason"] ??
          (missing ? "Say why it’s retired: it’s kept in its history." : undefined)
        }
        help="Why, for the record, such as the method it records being withdrawn."
      />
    </ConfirmDialog>
  );
}

function usePatchTemplate(template: Template) {
  const client = useQueryClient();
  return useApiMutation(
    async (body: {
      title?: string;
      entry_kind?: EntryKind;
      protocol?: string | null;
      body?: TemplateBody;
      sharing?: Sharing;
      archived?: boolean;
      /** Why, when a draft returned for correction is changed. */
      reason?: string;
    }) => {
      const saved = unwrap(
        await iki.PATCH("/api/v1/notebook-templates/{ref}", {
          params: { path: { ref: template.id }, header: ifMatch(template.revision) },
          body: { reason: "", ...body },
        }),
      );
      await client.invalidateQueries({ queryKey: [...NOTEBOOK, "library"] });
      return saved;
    },
  );
}

function TemplateEditor({
  project,
  template,
  onDone,
}: {
  project: Project;
  template: Template;
  onDone: () => void;
}) {
  const types = useQuery(typesQuery).data ?? [];
  const protocols = (useQuery(protocolsQuery(project.id)).data ?? []).filter((p) => !p.archived_at);
  const { say } = useMessages();
  const [title, setTitle] = useState(template.title);
  const [kind, setKind] = useState<EntryKind>(template.entry_kind);
  const [protocol, setProtocol] = useState(template.protocol ?? "");
  const [blocks, setBlocks] = useState<FormBlock[]>(() => toForm(template.body));
  const [tried, setTried] = useState(false);
  const [dirty, setDirty] = useState(false);
  // A draft returned for correction says why each change was made (ADR 0335). In a
  // regulated project, so does a change to what the draft has saved (ADR 0392): Iki says
  // when one does, since adding to it doesn't.
  const [reason, setReason] = useState("");
  const save = usePatchTemplate(template);
  const problem = save.error ? problemOf(save.error) : undefined;
  const errors = fieldErrors(problem);
  const returned = template.edit_reason_required;
  const needsReason = returned || errors["reason"] !== undefined;
  const asksReason = needsReason || project.regulated;
  const touch = () => {
    setDirty(true);
  };
  return (
    <section className="card nb-library-item" aria-label={`Editing ${template.title}`}>
      <h2 className="nb-list-title">Edit the template</h2>
      <UnsavedGuard unsaved={dirty && !save.isPending} what="template" />
      <TextField
        label="Title"
        value={title}
        onChange={(v) => {
          setTitle(v);
          touch();
        }}
        maxLength={200}
        error={errors["title"]}
      />
      <RadioField
        label="Entries it starts"
        value={kind}
        onChange={(v) => {
          setKind(v);
          touch();
        }}
        options={[
          { value: "note", label: "Notes" },
          { value: "experiment", label: "Experiments" },
        ]}
      />
      <SelectField
        label="Protocol its entries run"
        value={protocol}
        onChange={(v) => {
          setProtocol(v);
          touch();
        }}
        options={[
          { value: "", label: "None" },
          ...protocols.map((p) => ({ value: p.id, label: p.title })),
        ]}
        help="Its version in effect when an entry starts, with the steps before the template."
      />
      <h3 className="section-title">Contents</h3>
      <MethodForm
        label="Contents"
        blocks={blocks}
        kinds={["section", "prose", "checklist", "prompt", "table"]}
        tables={{ projectId: project.id, types }}
        showProblems={tried}
        onChange={(next) => {
          setBlocks(next);
          touch();
        }}
      />
      {asksReason ? (
        <TextField
          label="Reason for these changes"
          value={reason}
          onChange={setReason}
          maxLength={2000}
          multiline
          optional={!needsReason}
          error={
            errors["reason"] ??
            (tried && returned && !reason.trim()
              ? "It was returned for correction: say what you changed and why."
              : undefined)
          }
          help={
            returned
              ? "It was returned for correction. The reason is kept with the change, for its approver."
              : `${project.name} is regulated: changing or removing what’s saved in the draft needs a reason. Adding to it doesn’t. The reason is kept with the change.`
          }
        />
      ) : null}
      <ProblemAlert
        problem={problem && !Object.keys(errors).length ? problem : undefined}
        pending={save.isPending}
      />
      <div className="actions">
        <Button
          variant="primary"
          busy={save.isPending}
          busyText="Saving…"
          disabled={!title.trim()}
          onClick={() => {
            setTried(true);
            if (blocks.some((b) => blockProblem(b))) {
              say("Some blocks need something written in them first.");
              return;
            }
            if (returned && !reason.trim()) return;
            save.mutate(
              {
                title: title.trim(),
                entry_kind: kind,
                protocol: protocol || null,
                body: fromForm<TemplateBody[number]>(blocks),
                ...(asksReason ? { reason: reason.trim() } : {}),
              },
              {
                onSuccess: () => {
                  setDirty(false);
                  say("Saved the template.");
                  onDone();
                },
              },
            );
          }}
        >
          Save template
        </Button>
        <Button variant="quiet" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </section>
  );
}

function TemplateShareDialog({
  template,
  projectId,
  allowed,
  regulated,
  onClose,
}: {
  template: Template;
  projectId: string;
  allowed: boolean;
  regulated: boolean;
  onClose: () => void;
}) {
  const [sharing, setSharing] = useState<Sharing>(template.sharing ?? PRIVATE);
  const save = usePatchTemplate(template);
  const { say } = useMessages();
  const reason = useTemplateReason(save.error, regulated, false);
  return (
    <ConfirmDialog
      isOpen
      title={`Share “${template.title}”`}
      confirmLabel="Save sharing"
      confirmVariant="primary"
      confirmDisabled={!allowed || (sharing.scope === "projects" && !sharing.projects?.length)}
      busy={save.isPending}
      problem={reason.problem}
      onCancel={onClose}
      onConfirm={() => {
        if (!reason.ready()) return;
        save.mutate(
          { sharing, reason: reason.value },
          {
            onSuccess: () => {
              onClose();
              say("Saved who can use the template.");
            },
          },
        );
      }}
    >
      <p>Projects it’s shared with start entries from it. Only this project changes it.</p>
      <SharingField
        value={sharing}
        onChange={setSharing}
        projectId={projectId}
        allowed={allowed}
        what="template"
      />
      {reason.field}
    </ConfirmDialog>
  );
}

function ArchiveDialog({
  template,
  regulated,
  onClose,
}: {
  template: Template;
  regulated: boolean;
  onClose: () => void;
}) {
  const archived = Boolean(template.archived_at);
  const save = usePatchTemplate(template);
  const { say } = useMessages();
  // Archiving or restoring a regulated project's record needs a reason (ADR 0392).
  const reason = useTemplateReason(save.error, regulated, regulated);
  return (
    <ConfirmDialog
      isOpen
      title={archived ? `Restore “${template.title}”?` : `Archive “${template.title}”?`}
      confirmLabel={archived ? "Restore" : "Archive"}
      confirmVariant={archived ? "primary" : "danger"}
      busy={save.isPending}
      problem={reason.problem}
      onCancel={onClose}
      onConfirm={() => {
        if (!reason.ready()) return;
        save.mutate(
          { archived: !archived, reason: reason.value },
          {
            onSuccess: () => {
              onClose();
              say(archived ? "Restored the template." : "Archived the template.");
            },
          },
        );
      }}
    >
      <p>
        {archived
          ? "Entries can start from it again."
          : "No new entries start from it. Entries already started from it keep what it gave them."}
      </p>
      {reason.field}
    </ConfirmDialog>
  );
}

/**
 * The Reason field of a template's dialog: asked in a regulated project, `required` there
 * when the change always needs one, and whenever Iki refuses the change for want of one.
 * The refusal is said at the field, and anything else in the dialog's alert.
 */
function useTemplateReason(error: unknown, regulated: boolean, required: boolean) {
  const [value, setValue] = useState("");
  const [missing, setMissing] = useState(false);
  const problem = error ? problemOf(error) : undefined;
  const refused = fieldErrors(problem)["reason"];
  const needed = required || refused !== undefined;
  const ref = useRef<HTMLDivElement>(null);
  const ask = useReasonFocus(ref, refused);
  return {
    value: value.trim(),
    problem: refused ? undefined : problem,
    /** Whether it can be sent: asks for the reason when it needs one and has none. */
    ready(): boolean {
      if (needed && !value.trim()) {
        setMissing(true);
        ask();
        return false;
      }
      return true;
    },
    field:
      regulated || needed ? (
        <div ref={ref}>
          <TextField
            label="Reason"
            value={value}
            onChange={(next) => {
              setValue(next);
              setMissing(false);
            }}
            error={refused ?? (missing ? "Give a reason for this change." : undefined)}
            maxLength={2000}
            optional={!needed}
            multiline
            help="Why, for the record. It’s kept in its history."
          />
        </div>
      ) : null,
  };
}

// --- Comparing editions -------------------------------------------------------------------------

/**
 * Two editions of a template side by side, as one reads after the other: what its later
 * edition changed in its title, the entries it starts, its protocol and its contents, block
 * by block. `$ref` is the later edition; `?from=` the earlier, the one before it unless said.
 */
export function TemplateCompare() {
  const project = useProject();
  const { ref } = useParams({ from: "/projects/$slug/notebook/templates/$ref/compare" });
  const search = useSearch({ from: "/projects/$slug/notebook/templates/$ref/compare" });
  const navigate = useNavigate();
  const to = useQuery(templateQuery(ref, project.id));
  const editions = useQuery({
    ...templateEditionsQuery(to.data?.id ?? ref),
    enabled: Boolean(to.data),
  });
  const list = editions.data ?? [];
  const later = list.find((e) => e.hrid === ref || e.id === ref);
  const earlier =
    list.find((e) => e.hrid === search.from) ??
    (later ? list.find((e) => e.edition < later.edition) : undefined);
  const from = useQuery({
    ...templateQuery(earlier?.hrid ?? "", project.id),
    enabled: Boolean(earlier),
  });
  const [same, setSame] = useState(false);
  const title = to.data ? `Compare editions of ${to.data.title}` : "Compare editions";
  usePageTitle(`${title} · Templates`);
  const id = useId();
  const problem = to.error ?? editions.error ?? from.error;
  const options = list.map((e) => ({
    value: e.hrid,
    label: `Edition ${String(e.edition)} · ${templateStatus(e, e.current)}`,
  }));
  const go = (later: string, earlier: string | undefined) => {
    void navigate({
      to: "/projects/$slug/notebook/templates/$ref/compare/",
      params: { slug: project.slug, ref: later },
      search: earlier ? { from: earlier } : {},
      replace: true,
    });
  };
  return (
    <div className="nb-page">
      <NotebookNav slug={project.slug} current="templates" />
      <section className="card nb-library-item" aria-labelledby={`${id}-title`}>
        <div className="section-head">
          <div>
            <h2 className="nb-list-title" id={`${id}-title`}>
              {title}
            </h2>
            {to.data ? (
              <p className="muted">
                <Link
                  to="/projects/$slug/notebook/templates/$ref/"
                  params={{ slug: project.slug, ref: to.data.hrid }}
                >
                  Back to edition {to.data.edition}
                </Link>
              </p>
            ) : null}
          </div>
        </div>
        {problem ? <ProblemAlert problem={problemOf(problem)} /> : null}
        {to.isPending || editions.isPending ? <Loading label="Loading its editions…" /> : null}
        {later && options.length > 1 ? (
          <div className="nb-compare-pick">
            <SelectField
              label="Earlier edition"
              value={earlier?.hrid ?? ""}
              onChange={(value) => {
                go(later.hrid, value);
              }}
              options={options}
            />
            <SelectField
              label="Later edition"
              value={later.hrid}
              onChange={(value) => {
                go(value, earlier?.hrid);
              }}
              options={options}
            />
          </div>
        ) : null}
        {editions.isSuccess && options.length < 2 ? (
          <p className="muted">It has one edition so far: there’s nothing to compare it with.</p>
        ) : null}
        {from.isPending && earlier ? <Loading label="Loading the earlier edition…" /> : null}
        {to.data && from.data ? <EditionChanges before={from.data} after={to.data} /> : null}
        {to.data && from.data ? (
          <CheckboxField label="Show unchanged blocks too" checked={same} onChange={setSame} />
        ) : null}
        {to.data && from.data ? (
          <EditionDiff before={from.data} after={to.data} same={same} />
        ) : null}
      </section>
    </div>
  );
}

/** What it says about itself that changed: its title, its entries' kind, its protocol. */
function EditionChanges({ before, after }: { before: Template; after: Template }) {
  // Read only to name the protocols, when its later edition runs another.
  const protocols =
    useQuery({
      ...protocolsQuery(after.owner_project),
      enabled: before.protocol !== after.protocol,
    }).data ?? [];
  const named = (id: string | null) =>
    id ? (protocols.find((p) => p.id === id)?.title ?? "A protocol") : "None";
  const changes = [
    before.title !== after.title ? ["Title", before.title, after.title] : null,
    before.entry_kind !== after.entry_kind
      ? ["Entries it starts", KIND_LABEL[before.entry_kind], KIND_LABEL[after.entry_kind]]
      : null,
    before.protocol !== after.protocol
      ? ["Protocol its entries run", named(before.protocol), named(after.protocol)]
      : null,
  ].filter((c): c is string[] => c !== null);
  return (
    <div className="nb-compare-facts">
      <h3 className="section-title">
        Edition {before.edition} to edition {after.edition}
      </h3>
      {changes.length ? (
        <dl className="rail-facts">
          {changes.map(([label, was, now]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>
                <del>{was}</del> → <ins>{now}</ins>
              </dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className="muted">Its title, the entries it starts and its protocol are the same.</p>
      )}
    </div>
  );
}

function EditionDiff({
  before,
  after,
  same,
}: {
  before: Template;
  after: Template;
  same: boolean;
}) {
  const aligned = alignEditions(before.body, after.body);
  return <NotebookDiff before={aligned.before} after={aligned.after} showSame={same} />;
}
