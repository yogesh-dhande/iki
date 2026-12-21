/**
 * The dialogs that organize a project's folders (ADR 0337): a new folder, renaming one,
 * deleting one (three ways, none of which deletes a record), and the folder picker that
 * adds records to a folder or moves records and folders into one. Every one of them leaves
 * the records themselves as they are: filing makes no revision and never touches a
 * signature, so signed and locked records are filed like any other.
 */

import { useInfiniteQuery } from "@tanstack/react-query";
import { useId, useState, type ReactNode, type SubmitEvent } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import { unwrap } from "@ikisci/sdk";

import { iki, problemOf, useApiMutation, type Project } from "../api";
import {
  folderContentsQuery,
  folderSearchQuery,
  pathText,
  type DeleteMode,
  type FolderCrumb,
} from "../folders";
import { useForm } from "../forms";
import { Button, ConfirmDialog, ProblemAlert, RadioField, TextField, useMessages } from "../ui";

/** What a dialog changes a folder in: the project, and the folder it's about. */
export interface FolderAt {
  project: Project;
  /** Its path from the top level, itself last. */
  path: FolderCrumb[];
}

/** A folder's name, as the API takes it: one line, at most 200 characters. */
function nameError(name: string): string | undefined {
  if (!name.trim()) return "Give the folder a name.";
  return undefined;
}

/** A folder made inside `parent`, or at the top level. */
export function NewFolderDialog({
  project,
  parent,
  onClose,
  onCreated,
}: {
  project: Project;
  /** The folder it goes in, its path to it; empty for the top level. */
  parent: FolderCrumb[];
  onClose: () => void;
  onCreated?: (id: string, name: string) => void;
}) {
  const [name, setName] = useState("");
  const { say } = useMessages();
  const create = useApiMutation(async (given: string) =>
    unwrap(
      await iki.POST("/api/v1/projects/{project_id}/folders", {
        params: { path: { project_id: project.id } },
        body: { name: given, parent: parent.at(-1)?.id ?? null, position: 0 },
      }),
    ),
  );
  const form = useForm(create.error, create.isPending);
  const where = parent.length ? `in ${pathText(parent)}` : "at the top level";
  return (
    <FormDialog
      title="New folder"
      busy={create.isPending}
      onClose={onClose}
      submitLabel="Create folder"
      form={form}
      onSubmit={() => {
        if (!form.validate({ name: nameError(name) })) return;
        create.mutate(name.trim(), {
          onSuccess: (made) => {
            say(`Created ${made.name} ${where}.`);
            onCreated?.(made.id, made.name);
            onClose();
          },
        });
      }}
    >
      <TextField
        label="Name"
        value={name}
        onChange={setName}
        maxLength={200}
        // The dialog was just asked for: its one field takes focus.
        // eslint-disable-next-line jsx-a11y/no-autofocus
        autoFocus
        error={form.errors["name"]}
        help={`It goes ${where} of ${project.name}.`}
      />
    </FormDialog>
  );
}

/** A folder renamed. Records in it keep their place; their audit trails say the path changed. */
export function RenameFolderDialog({ at, onClose }: { at: FolderAt; onClose: () => void }) {
  const folder = at.path.at(-1);
  const [name, setName] = useState(folder?.name ?? "");
  const { say } = useMessages();
  const rename = useApiMutation(async (given: string) =>
    unwrap(
      await iki.PATCH("/api/v1/projects/{project_id}/folders/{folder_id}", {
        params: { path: { project_id: at.project.id, folder_id: folder?.id ?? "" } },
        body: { name: given },
      }),
    ),
  );
  const form = useForm(rename.error, rename.isPending);
  if (!folder) return null;
  return (
    <FormDialog
      title={`Rename ${folder.name}`}
      busy={rename.isPending}
      onClose={onClose}
      submitLabel="Rename"
      form={form}
      onSubmit={() => {
        if (!form.validate({ name: nameError(name) })) return;
        rename.mutate(name.trim(), {
          onSuccess: (saved) => {
            say(`Renamed ${folder.name} to ${saved.name}.`);
            onClose();
          },
        });
      }}
    >
      <TextField
        label="Name"
        value={name}
        onChange={setName}
        maxLength={200}
        // The dialog was just asked for: its one field takes focus.
        // eslint-disable-next-line jsx-a11y/no-autofocus
        autoFocus
        error={form.errors["name"]}
        help="The records in it stay where they are. Their audit trails note the new path."
      />
    </FormDialog>
  );
}

/**
 * A folder deleted: at once if it's empty; otherwise, its contents moved up a level, or
 * it and every folder inside it removed. Records are never deleted: they stay in the
 * project, and in any other folders they're in.
 */
export function DeleteFolderDialog({
  at,
  onClose,
  onDeleting,
  onDeleted,
}: {
  at: FolderAt;
  onClose: () => void;
  /** As it's sent (true), and if it fails (false): what reads the folder stops, so what's
   * refreshed once it's gone doesn't ask for it. */
  onDeleting?: (deleting: boolean) => void;
  /** Once it's deleted: going elsewhere, say, before the message is said there. */
  onDeleted?: () => Promise<void> | void;
}) {
  const folder = at.path.at(-1);
  const parent = at.path.slice(0, -1);
  const { say } = useMessages();
  const [sending, setSending] = useState(false);
  // Whether there's anything in it: one item is enough to know.
  const inside = useInfiniteQuery({
    ...folderContentsQuery(at.project.id, folder?.id),
    select: (data) => (data.pages[0]?.items.length ?? 0) > 0,
    enabled: !sending,
  });
  const [mode, setMode] = useState<Exclude<DeleteMode, "empty">>("move_up");
  const remove = useApiMutation(async (chosen: DeleteMode) => {
    unwrap(
      await iki.DELETE("/api/v1/projects/{project_id}/folders/{folder_id}", {
        params: {
          path: { project_id: at.project.id, folder_id: folder?.id ?? "" },
          query: { mode: chosen },
        },
      }),
    );
  });
  if (!folder) return null;
  const empty = inside.data === false;
  const up = parent.length ? pathText(parent) : "the top level";
  return (
    <ConfirmDialog
      isOpen
      title={`Delete ${folder.name}?`}
      confirmLabel="Delete folder"
      confirmDisabled={inside.isPending}
      busy={remove.isPending}
      problem={remove.error ? problemOf(remove.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        setSending(true);
        onDeleting?.(true);
        remove.mutate(empty ? "empty" : mode, {
          onError: () => {
            setSending(false);
            onDeleting?.(false);
          },
          onSuccess: () => {
            onClose();
            void Promise.resolve(onDeleted?.()).then(() => {
              say(`Deleted ${folder.name}. No records were deleted.`);
            });
          },
        });
      }}
    >
      <p>
        Deleting a folder never deletes a record. Each record in it stays in {at.project.name}, and
        in any other folders it’s in.
      </p>
      {inside.isPending ? <p className="muted">Checking what’s in it…</p> : null}
      {inside.data === true ? (
        <RadioField
          label="What happens to what’s in it"
          value={mode}
          onChange={setMode}
          options={[
            {
              value: "move_up",
              label: `Move its contents to ${up}`,
              description: parent.length
                ? "its folders and records go up one level, with nothing else changed"
                : "its folders go to the top level; its records leave the folder and show at the top level unless they’re filed elsewhere",
            },
            {
              value: "remove_tree",
              label: "Delete it and every folder inside it",
              description:
                "the records in them leave those folders, and show at the top level unless they’re filed elsewhere",
            },
          ]}
        />
      ) : null}
    </ConfirmDialog>
  );
}

/** A dialog holding a form: its title, its fields, and its buttons. */
function FormDialog({
  title,
  busy,
  onClose,
  onSubmit,
  submitLabel,
  form,
  children,
}: {
  title: string;
  busy: boolean;
  onClose: () => void;
  onSubmit: () => void;
  submitLabel: string;
  form: ReturnType<typeof useForm>;
  children: ReactNode;
}) {
  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable={!busy}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            {title}
          </Heading>
          <form
            {...form.props}
            onSubmit={(event: SubmitEvent<HTMLFormElement>) => {
              event.preventDefault();
              onSubmit();
            }}
          >
            {form.alert}
            {children}
            <div className="actions">
              <Button variant="primary" type="submit" busy={busy} busyText="Saving…">
                {submitLabel}
              </Button>
              <Button variant="quiet" onClick={onClose} disabled={busy}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

/** Where the picker files things: a folder, with its path, or the top level (null). */
export type Destination = { id: string; path: FolderCrumb[] } | null;
type FilingProject = Pick<Project, "id" | "name">;

/**
 * The folder picker: find a folder by name, or browse them all by name with their paths,
 * and file what's chosen there. `allowTopLevel` offers the project's top level too, for a
 * move; `excluded` leaves out folders it can't go in (the one it's in, a folder's own
 * subfolders). Choosing a project comes first when there are several it can be filed in.
 */
export function FolderPicker({
  title,
  intro,
  projects,
  confirmLabel,
  allowTopLevel = false,
  excluded = () => false,
  extra,
  onConfirm,
  onClose,
  onDone,
}: {
  title: string;
  intro?: ReactNode;
  /** The projects it can be filed in: those the reader edits. */
  projects: readonly FilingProject[];
  confirmLabel: string;
  allowTopLevel?: boolean;
  excluded?: (folder: { id: string; path: FolderCrumb[] }, project: FilingProject) => boolean;
  /** More to choose, above the folders: where a record is moved from, say. Above them,
   * the folders found as people type never move it. */
  extra?: (project: FilingProject) => ReactNode;
  /** Files it; its message is said once it's done. */
  onConfirm: (project: FilingProject, destination: Destination) => Promise<string>;
  onClose: () => void;
  /** Once it's filed, in place of `onClose`. */
  onDone?: () => void;
}) {
  const ids = useId();
  const [projectId, setProjectId] = useState(projects[0]?.id ?? "");
  const project = projects.find((p) => p.id === projectId) ?? projects[0];
  const [q, setQ] = useState("");
  const [chosen, setChosen] = useState<string | undefined>(undefined);
  const [unchosen, setUnchosen] = useState(false);
  const { say } = useMessages();
  const found = useInfiniteQuery({
    ...folderSearchQuery(project?.id ?? "", q),
    enabled: Boolean(project),
  });
  const create = useApiMutation(async (name: string) =>
    unwrap(
      await iki.POST("/api/v1/projects/{project_id}/folders", {
        params: { path: { project_id: project?.id ?? "" } },
        body: { name, parent: null, position: 0 },
      }),
    ),
  );
  const file = useApiMutation(async (destination: Destination) =>
    project ? onConfirm(project, destination) : "",
  );
  const all = (found.data?.pages.flatMap((p) => p.items) ?? []).filter(
    (f) => project && !excluded(f, project),
  );
  const top = allowTopLevel && !q.trim();
  const picked = chosen === TOP ? null : all.find((f) => f.id === chosen);
  const ready = chosen === TOP || picked !== undefined;
  const typed = q.trim();
  const exact = all.some((f) => f.name.toLowerCase() === typed.toLowerCase());
  const busy = file.isPending || create.isPending;
  if (!project) return null;
  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable={!busy}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Modal className="dialog folder-picker-dialog">
        <Dialog className="dialog-body folder-picker">
          <Heading slot="title" className="section-title">
            {title}
          </Heading>
          <form
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              if (!ready) {
                setUnchosen(true);
                return;
              }
              file.mutate(picked ? { id: picked.id, path: picked.path } : null, {
                onSuccess: (message) => {
                  if (message) say(message);
                  (onDone ?? onClose)();
                },
              });
            }}
          >
            <ProblemAlert
              problem={
                file.error
                  ? problemOf(file.error)
                  : create.error
                    ? problemOf(create.error)
                    : undefined
              }
              pending={busy}
            />
            {intro}
            {projects.length > 1 ? (
              <div className="field">
                <label htmlFor={`${ids}-project`}>Project</label>
                <select
                  id={`${ids}-project`}
                  value={project.id}
                  onChange={(event) => {
                    setProjectId(event.target.value);
                    setChosen(undefined);
                  }}
                >
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>
            ) : null}
            {extra?.(project)}
            <div className="field">
              <label htmlFor={`${ids}-q`}>Find a folder</label>
              <input
                id={`${ids}-q`}
                type="search"
                autoComplete="off"
                // The dialog was opened to choose a folder: finding one comes first.
                // eslint-disable-next-line jsx-a11y/no-autofocus
                autoFocus
                value={q}
                maxLength={200}
                placeholder="Folder name"
                aria-describedby={`${ids}-found`}
                onChange={(event) => {
                  setQ(event.target.value);
                }}
              />
            </div>
            <fieldset
              className={unchosen && !ready ? "folder-choices field-invalid" : "folder-choices"}
              aria-describedby={unchosen && !ready ? `${ids}-unchosen` : undefined}
            >
              <legend className="visually-hidden">Folder</legend>
              {unchosen && !ready ? (
                <p className="field-error" id={`${ids}-unchosen`}>
                  Choose a folder.
                </p>
              ) : null}
              <p className="visually-hidden" id={`${ids}-found`} role="status">
                {found.isSuccess
                  ? `${all.length.toLocaleString()}${found.hasNextPage ? " or more" : ""} ${all.length === 1 ? "folder" : "folders"}`
                  : ""}
              </p>
              {/* Busy while it shows the folders found for what was typed before. */}
              <ul className="folder-choice-list" aria-busy={found.isPlaceholderData || undefined}>
                {top ? (
                  <FolderChoice
                    name={`${ids}-folder`}
                    value={TOP}
                    checked={chosen === TOP}
                    onChoose={setChosen}
                    label="Top level"
                    path={`${project.name}, in no folder`}
                  />
                ) : null}
                {all.map((f) => (
                  <FolderChoice
                    key={f.id}
                    name={`${ids}-folder`}
                    value={f.id}
                    checked={chosen === f.id}
                    onChoose={setChosen}
                    label={f.name}
                    path={f.path.length > 1 ? pathText(f.path.slice(0, -1)) : undefined}
                  />
                ))}
              </ul>
              {found.isPending ? <p className="muted">Finding folders…</p> : null}
              {found.isSuccess && all.length === 0 && !top ? (
                <p className="muted">
                  {typed
                    ? `No folders named like “${typed}”.`
                    : `${project.name} has no folders yet.`}
                </p>
              ) : null}
              {found.hasNextPage ? (
                <Button
                  variant="quiet"
                  busy={found.isFetchingNextPage}
                  busyText="Loading…"
                  onClick={() => void found.fetchNextPage()}
                >
                  Show more folders
                </Button>
              ) : null}
              {typed && found.isSuccess && !exact ? (
                <Button
                  variant="quiet"
                  busy={create.isPending}
                  busyText="Creating…"
                  onClick={() => {
                    create.mutate(typed, {
                      onSuccess: (made) => {
                        say(`Created ${made.name} at the top level.`);
                        setQ(made.name);
                        setChosen(made.id);
                      },
                    });
                  }}
                >
                  New folder “{typed}” at the top level
                </Button>
              ) : null}
            </fieldset>
            <div className="actions">
              <Button variant="primary" type="submit" busy={file.isPending} busyText="Working…">
                {confirmLabel}
              </Button>
              <Button variant="quiet" onClick={onClose} disabled={busy}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

/** The top level's value among the picker's choices: no folder has it. */
const TOP = "top";

function FolderChoice({
  name,
  value,
  checked,
  onChoose,
  label,
  path,
}: {
  name: string;
  value: string;
  checked: boolean;
  onChoose: (value: string) => void;
  label: string;
  /** Where it is, if it's inside another folder. */
  path?: string | undefined;
}) {
  const id = `${name}-${value}`;
  return (
    <li className="folder-choice">
      <input
        type="radio"
        id={id}
        name={name}
        value={value}
        checked={checked}
        onChange={() => {
          onChoose(value);
        }}
      />
      <label htmlFor={id}>
        <FolderIcon />
        <span className="folder-choice-name">{label}</span>
        {path ? <span className="folder-choice-path">in {path}</span> : null}
      </label>
    </li>
  );
}

/** A folder's glyph, before its name. Decorative: its name says what it is. */
export function FolderIcon({ open = false }: { open?: boolean }) {
  return (
    <svg className="folder-icon" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      {open ? (
        <path d="M1.5 4A1.5 1.5 0 0 1 3 2.5h3.1l1.5 1.5H13A1.5 1.5 0 0 1 14.5 5.5V6H4.2a1.5 1.5 0 0 0-1.4 1L1.5 11V4Zm1.6 3.4A.5.5 0 0 1 3.6 7h11.2a.5.5 0 0 1 .5.6l-1.1 5.2a1 1 0 0 1-1 .7H2.3a.5.5 0 0 1-.5-.6l1.3-5.5Z" />
      ) : (
        <path d="M1.5 4A1.5 1.5 0 0 1 3 2.5h3.1l1.5 1.5H13A1.5 1.5 0 0 1 14.5 5.5v6A1.5 1.5 0 0 1 13 13H3a1.5 1.5 0 0 1-1.5-1.5V4Z" />
      )}
    </svg>
  );
}
