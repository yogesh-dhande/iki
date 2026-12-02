/**
 * The project's entry templates (ADR 0335, 62v): reusable documents an entry starts from,
 * with sections, instructions, prompts for what to record and result tables' columns, and
 * the protocol its entries run, if any. Anyone who writes in the project starts entries
 * from them; its Template managers write them, share them and archive them. A template
 * has plain revisions, never signatures: what an entry records is signed in the entry.
 *
 * The Experiment template, with prompts for an experiment's purpose, method and
 * observations, is one any project can add, and starts experiments with those questions.
 */

import { ifMatch, unwrap } from "@ikisci/sdk";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearch } from "@tanstack/react-router";
import { useId, useState } from "react";

import { fieldErrors, iki, problemOf, projectsQuery, useApiMutation, type Project } from "../api";
import { typesQuery } from "../entities";
import { usePageTitle } from "../layout";
import { NOTEBOOK } from "../notebook";
import {
  KIND_LABEL,
  managesTemplates,
  PRIVATE,
  protocolsQuery,
  sharingText,
  templateQuery,
  templatesQuery,
  type EntryKind,
  type Sharing,
  type Template,
  type TemplateRow,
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
import { NotebookDocument } from "./notebook-document";
import {
  blockProblem,
  fromForm,
  MethodForm,
  SharingField,
  toForm,
  type FormBlock,
  UnsavedGuard,
} from "./notebook-method";
import { NotebookNav } from "./notebook-nav";
import { TemplateStartDialog, templateOrder } from "./notebook-start";

type TemplateBody = Template["body"];

export const EXPERIMENT_TEMPLATE = "Experiment";

function useProjectNames(): Map<string, string> {
  const projects = useQuery(projectsQuery).data ?? [];
  return new Map(projects.map((p) => [p.id, p.name]));
}

// --- The library ------------------------------------------------------------------------------

export function TemplateLibrary() {
  const project = useProject();
  usePageTitle(`Templates · ${project.name}`);
  const id = useId();
  const writes = project.can.edit && !project.archived;
  const manages = managesTemplates(project);
  const [typed, setTyped] = useState("");
  const [archived, setArchived] = useState(false);
  const [q, setQ] = useState("");
  const templates = useQuery(templatesQuery(project.id, { q, archived }));
  const names = useProjectNames();
  const [dialog, setDialog] = useState<
    { kind: "new"; experiment: boolean } | { kind: "use"; row: TemplateRow } | null
  >(null);
  const rows = templateOrder(
    (templates.data ?? []).filter((row) => row.can_start || row.approved_revision === null),
  );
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
              {archived ? "Archived templates" : "Templates"}
            </h2>
            <p className="nb-views">
              <Button
                variant="quiet"
                onClick={() => {
                  setArchived(!archived);
                }}
              >
                {archived ? "Show the active templates" : "Show archived templates"}
              </Button>
            </p>
          </div>
          {manages ? (
            <div className="actions nb-list-actions">
              {!hasExperiment && !archived && !q && templates.isSuccess ? (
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
            setQ(typed.trim());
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
                if (!event.target.value) setQ("");
              }}
            />
          </div>
          <Button type="submit">Find</Button>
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
            <p>
              {q
                ? `No template matches “${q}”.`
                : archived
                  ? "No archived templates."
                  : "No templates yet."}
            </p>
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
                      <span className="cell-meta">
                        <span className="grid-id">{row.hrid}</span>
                        {row.protocol ? " · runs a protocol" : ""}
                        {!row.can_start && !row.archived_at ? ` · ${templateStatus(row)}` : ""}
                      </span>
                    </td>
                    <td>{KIND_LABEL[row.entry_kind]}</td>
                    <td>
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
      {read.data ? <TemplateDetail project={project} template={read.data} /> : null}
      {read.isPending ? <Loading label="Loading the template…" /> : null}
    </div>
  );
}

function templateStatus(template: TemplateRow): string {
  if (template.archived_at) return "Archived";
  if (template.availability === "retired") return "Retired";
  if (template.can_start) return "Approved";
  if (template.approved_revision !== null) return "Unavailable";
  if (template.review === "submitted") return "In review";
  if (template.review === "legacy") return "Needs approval";
  return "Draft";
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
  const protocols = useQuery(protocolsQuery(project.id)).data ?? [];
  const protocol = template.protocol ? protocols.find((p) => p.id === template.protocol) : null;
  const navigate = useNavigate();
  const { edit } = useSearch({ from: "/projects/$slug/notebook/templates/$ref" });
  const [editing, setEditing] = useState(Boolean(edit));
  const [dialog, setDialog] = useState<"use" | "share" | "archive" | null>(null);
  const close = () => {
    setDialog(null);
  };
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
  return (
    <section className="card nb-library-item" aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <div>
          <h2 className="nb-list-title" id={`${id}-title`}>
            {template.title} <Badge muted={!template.can_start}>{templateStatus(template)}</Badge>
          </h2>
          <p className="muted">
            <span className="grid-id">{template.hrid}</span> · Starts{" "}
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
      <NotebookDocument
        body={template.body}
        empty="Nothing in it yet: entries started from it begin blank."
      />
      {dialog === "use" ? (
        <TemplateStartDialog project={project} template={template} onClose={close} />
      ) : null}
      {dialog === "share" ? (
        <TemplateShareDialog
          template={template}
          projectId={project.id}
          allowed={project.allow_sharing}
          onClose={close}
        />
      ) : null}
      {dialog === "archive" ? <ArchiveDialog template={template} onClose={close} /> : null}
    </section>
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
    }) => {
      const saved = unwrap(
        await iki.PATCH("/api/v1/notebook-templates/{ref}", {
          params: { path: { ref: template.id }, header: ifMatch(template.revision) },
          body: { ...body, reason: "" },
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
  const save = usePatchTemplate(template);
  const problem = save.error ? problemOf(save.error) : undefined;
  const errors = fieldErrors(problem);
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
            save.mutate(
              {
                title: title.trim(),
                entry_kind: kind,
                protocol: protocol || null,
                body: fromForm<TemplateBody[number]>(blocks),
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
  onClose,
}: {
  template: Template;
  projectId: string;
  allowed: boolean;
  onClose: () => void;
}) {
  const [sharing, setSharing] = useState<Sharing>(template.sharing ?? PRIVATE);
  const save = usePatchTemplate(template);
  const { say } = useMessages();
  return (
    <ConfirmDialog
      isOpen
      title={`Share “${template.title}”`}
      confirmLabel="Save sharing"
      confirmVariant="primary"
      confirmDisabled={!allowed || (sharing.scope === "projects" && !sharing.projects?.length)}
      busy={save.isPending}
      problem={save.error ? problemOf(save.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        save.mutate(
          { sharing },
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
    </ConfirmDialog>
  );
}

function ArchiveDialog({ template, onClose }: { template: Template; onClose: () => void }) {
  const archived = Boolean(template.archived_at);
  const save = usePatchTemplate(template);
  const { say } = useMessages();
  return (
    <ConfirmDialog
      isOpen
      title={archived ? `Restore “${template.title}”?` : `Archive “${template.title}”?`}
      confirmLabel={archived ? "Restore" : "Archive"}
      confirmVariant={archived ? "primary" : "danger"}
      busy={save.isPending}
      problem={save.error ? problemOf(save.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        save.mutate(
          { archived: !archived },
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
    </ConfirmDialog>
  );
}
