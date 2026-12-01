/**
 * A project's notebook (ADR 0335): its folders, and the entries in each, most recently
 * written first, with their review state, who started each, who saved it last and whether
 * its latest writing is in a revision yet. New entries and folders, and moving them, for
 * those who write in the project; the rest read it. An experiment is a notebook entry, so
 * it's here too.
 */

import { isStale, unwrap } from "@ikisci/sdk";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useId, useState } from "react";
import {
  Button as AriaButton,
  Menu,
  MenuItem,
  MenuTrigger,
  Popover,
  Separator,
} from "react-aria-components";

import { iki, problemOf, useApiMutation } from "../api";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";
import { personName, typesQuery, type EntityType } from "../entities";
import { usePageTitle } from "../layout";
import {
  entryPagesQuery,
  NOTEBOOK,
  NOTEBOOK_ENTRY,
  entryTypes,
  flatTree,
  folderPath,
  folderTree,
  foldersQuery,
  withinFolder,
  type NotebookFolder,
  type NotebookRow,
} from "../notebook";
import { type NotebookSearch } from "../notebook-search";
import { useProject } from "../project";
import {
  Badge,
  Button,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  RelativeTime,
  SelectField,
  TextField,
  useMessages,
} from "../ui";
import { StartFromDialog } from "./notebook-start";

/** The page's address without one of its settings. */
function withoutKey(search: NotebookSearch, key: keyof NotebookSearch): NotebookSearch {
  return Object.fromEntries(Object.entries(search).filter(([k]) => k !== key));
}

type Dialog =
  | { kind: "entry"; type: string }
  | { kind: "start" }
  | { kind: "folder" }
  | { kind: "rename"; folder: NotebookFolder }
  | { kind: "move-folder"; folder: NotebookFolder }
  | { kind: "move-entry"; entry: NotebookRow };

export function ProjectNotebook() {
  const project = useProject();
  usePageTitle(`Notebook · ${project.name}`);
  const search = useSearch({ from: "/projects/$slug/notebook" });
  const navigate = useNavigate({ from: "/projects/$slug/notebook" });
  const types = useQuery(typesQuery).data ?? [];
  const folders = useQuery(foldersQuery(project.id));
  const all = folders.data ?? [];
  const selected =
    search.folder && search.folder !== "root" ? all.find((f) => f.id === search.folder) : undefined;
  const writes = project.can.edit && !project.archived;
  const kinds = entryTypes(types);
  const [dialog, setDialog] = useState<Dialog | null>(() =>
    search.new === "entry" && writes
      ? { kind: "entry", type: kinds[0]?.name ?? NOTEBOOK_ENTRY }
      : null,
  );
  const [typed, setTyped] = useState(search.q ?? "");
  const filter = {
    folder: search.folder ?? "",
    q: search.q ?? "",
    archived: search.show === "archived",
  };
  const entries = useInfiniteQuery(entryPagesQuery(project.id, filter));
  const rows = entries.data?.pages.flatMap((p) => p.items) ?? [];
  const path = selected ? folderPath(all, selected.id) : [];
  const heading =
    search.show === "archived"
      ? "Archived entries"
      : search.folder === "root"
        ? "Not in a folder"
        : selected
          ? selected.name
          : "All entries";
  const close = () => {
    setDialog(null);
    if (search.new) void navigate({ search: (prev) => withoutKey(prev, "new"), replace: true });
  };
  const tableId = useId();
  return (
    <div className="nb-page">
      <nav className="nb-tree card" aria-label="Notebook folders">
        <div className="nb-tree-head">
          <h2 className="section-title">Folders</h2>
          {writes ? (
            <Button
              variant="quiet"
              onClick={() => {
                setDialog({ kind: "folder" });
              }}
            >
              New folder
            </Button>
          ) : null}
        </div>
        {folders.error ? <ProblemAlert problem={problemOf(folders.error)} /> : null}
        <ul className="nb-tree-list">
          <TreeLink
            label="All entries"
            current={!search.folder && search.show !== "archived"}
            search={{}}
          />
          <TreeLink
            label="Not in a folder"
            current={search.folder === "root" && search.show !== "archived"}
            search={{ folder: "root" }}
          />
          {flatTree(folderTree(all)).map((node) => (
            <TreeLink
              key={node.folder.id}
              label={node.folder.name}
              count={node.folder.entries}
              depth={node.depth + 1}
              current={search.folder === node.folder.id && search.show !== "archived"}
              search={{ folder: node.folder.id }}
            />
          ))}
          <li className="nb-tree-sep" aria-hidden="true" />
          <TreeLink
            label="Archived entries"
            current={search.show === "archived"}
            search={{ show: "archived" }}
          />
        </ul>
        {folders.isSuccess && !all.length ? (
          <p className="muted nb-tree-empty">
            No folders yet.{" "}
            {writes ? "Folders keep a project’s entries in order, by study, assay or month." : ""}
          </p>
        ) : null}
      </nav>
      <section className="nb-list" aria-labelledby={`${tableId}-title`}>
        <div className="nb-list-head">
          <div>
            {path.length > 1 ? (
              <p className="nb-crumbs">
                {path.slice(0, -1).map((f) => (
                  <span key={f.id}>
                    <Link
                      to="/projects/$slug/notebook/"
                      params={{ slug: project.slug }}
                      search={{ folder: f.id }}
                    >
                      {f.name}
                    </Link>
                    {" › "}
                  </span>
                ))}
              </p>
            ) : null}
            <h2 className="nb-list-title" id={`${tableId}-title`}>
              {heading}
            </h2>
          </div>
          <div className="actions nb-list-actions">
            {selected && writes ? (
              <MenuTrigger>
                <AriaButton className="button">Folder</AriaButton>
                <Popover className="menu-popover" placement="bottom end">
                  <Menu
                    className="menu"
                    aria-label={`Folder ${selected.name}`}
                    onAction={(key) => {
                      if (key === "rename") setDialog({ kind: "rename", folder: selected });
                      if (key === "move") setDialog({ kind: "move-folder", folder: selected });
                      if (key === "sub") setDialog({ kind: "folder" });
                    }}
                  >
                    <MenuItem id="sub" className="menu-item">
                      New folder in {selected.name}…
                    </MenuItem>
                    <MenuItem id="rename" className="menu-item">
                      Rename…
                    </MenuItem>
                    <MenuItem id="move" className="menu-item">
                      Move to another folder…
                    </MenuItem>
                  </Menu>
                </Popover>
              </MenuTrigger>
            ) : null}
            {writes ? (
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
            ) : null}
          </div>
        </div>
        <form
          className="list-toolbar"
          role="search"
          onSubmit={(event) => {
            event.preventDefault();
            void navigate({
              search: (prev) =>
                typed.trim() ? { ...prev, q: typed.trim() } : withoutKey(prev, "q"),
            });
          }}
        >
          <div className="field nb-search">
            <label htmlFor={`${tableId}-q`} className="visually-hidden">
              Find entries by ID or title
            </label>
            <input
              id={`${tableId}-q`}
              type="search"
              placeholder="Find by ID or title"
              value={typed}
              onChange={(event) => {
                setTyped(event.target.value);
                if (!event.target.value) void navigate({ search: (prev) => withoutKey(prev, "q") });
              }}
            />
          </div>
          <Button type="submit">Find</Button>
        </form>
        {entries.error ? <ProblemAlert problem={problemOf(entries.error)} /> : null}
        {entries.isPending ? <Loading label="Loading entries…" /> : null}
        {entries.isSuccess && !rows.length ? (
          <div className="nb-empty-list">
            <p>
              {search.q
                ? `No entry here matches “${search.q}”.`
                : search.show === "archived"
                  ? "No archived entries."
                  : selected
                    ? `No entries in ${selected.name} yet.`
                    : "No entries yet."}
            </p>
            {writes && !search.q && search.show !== "archived" ? (
              <Button
                variant="primary"
                onClick={() => {
                  setDialog({ kind: "entry", type: kinds[0]?.name ?? NOTEBOOK_ENTRY });
                }}
              >
                Write the first entry here
              </Button>
            ) : null}
          </div>
        ) : null}
        {rows.length ? (
          <div className="list-table-box">
            <table className="list-table nb-table" aria-labelledby={`${tableId}-title`}>
              <thead>
                <tr>
                  <th scope="col" className="list-fill">
                    Entry
                  </th>
                  <th scope="col">Review</th>
                  <th scope="col">Started by</th>
                  <th scope="col">Last saved</th>
                  <th scope="col">Revision</th>
                  {writes ? (
                    <th scope="col" className="list-table-end">
                      <span className="visually-hidden">Actions</span>
                    </th>
                  ) : null}
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <EntryRow
                    key={row.id}
                    row={row}
                    types={types}
                    folders={all}
                    showFolder={!search.folder}
                    writes={writes}
                    onMove={() => {
                      setDialog({ kind: "move-entry", entry: row });
                    }}
                  />
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        {entries.hasNextPage ? (
          <div className="actions">
            <Button
              busy={entries.isFetchingNextPage}
              busyText="Loading…"
              onClick={() => void entries.fetchNextPage()}
            >
              Show more
            </Button>
          </div>
        ) : null}
      </section>
      {dialog?.kind === "entry" ? (
        <NewEntryDialog
          projectId={project.id}
          type={dialog.type}
          types={types}
          folder={selected}
          onClose={close}
        />
      ) : null}
      {dialog?.kind === "start" ? (
        <StartFromDialog
          project={project}
          types={types}
          {...(selected ? { folder: selected.id } : {})}
          onClose={close}
        />
      ) : null}
      {dialog?.kind === "folder" ? (
        <FolderDialog projectId={project.id} parent={selected} onClose={close} />
      ) : null}
      {dialog?.kind === "rename" ? (
        <RenameDialog
          folder={all.find((f) => f.id === dialog.folder.id) ?? dialog.folder}
          onClose={close}
        />
      ) : null}
      {dialog?.kind === "move-folder" ? (
        <MoveDialog
          what={{
            kind: "folder",
            item: all.find((f) => f.id === dialog.folder.id) ?? dialog.folder,
          }}
          folders={all}
          projectName={project.name}
          onClose={close}
        />
      ) : null}
      {dialog?.kind === "move-entry" ? (
        <MoveDialog
          what={{ kind: "entry", item: rows.find((r) => r.id === dialog.entry.id) ?? dialog.entry }}
          folders={all}
          projectName={project.name}
          onClose={close}
        />
      ) : null}
    </div>
  );
}

function TreeLink({
  label,
  current,
  search,
  count,
  depth = 0,
}: {
  label: string;
  current: boolean;
  search: NotebookSearch;
  count?: number;
  depth?: number;
}) {
  const project = useProject();
  return (
    <li style={{ paddingInlineStart: `${String(depth * 0.9)}rem` }}>
      <Link
        to="/projects/$slug/notebook/"
        params={{ slug: project.slug }}
        search={search}
        className="nb-tree-link"
        aria-current={current ? "page" : undefined}
      >
        <span className="nb-tree-name">{label}</span>
        {count ? <span className="nb-tree-count">{count}</span> : null}
      </Link>
    </li>
  );
}

function EntryRow({
  row,
  types,
  folders,
  showFolder,
  writes,
  onMove,
}: {
  row: NotebookRow;
  types: EntityType[];
  folders: NotebookFolder[];
  showFolder: boolean;
  writes: boolean;
  onMove: () => void;
}) {
  const type = types.find((t) => t.name === row.type);
  const folder = showFolder && row.folder ? folderPath(folders, row.folder) : [];
  return (
    <tr>
      <td className="list-fill">
        <Link to="/entities/$ref/" params={{ ref: row.hrid }} className="nb-row-title">
          {row.title}
        </Link>
        <span className="cell-meta">
          <span className="grid-id">{row.hrid}</span>
          {type && type.name !== NOTEBOOK_ENTRY ? ` · ${type.label}` : ""}
          {folder.length ? ` · in ${folder.map((f) => f.name).join(" › ")}` : ""}
          {row.part_of ? " · part of another entry" : ""}
        </span>
      </td>
      <td>
        {row.review_label ? (
          <Badge muted={!row.signed}>{row.review_label}</Badge>
        ) : (
          <span className="muted">Not reviewed</span>
        )}
        {row.locked ? <span className="cell-meta">Locked</span> : null}
      </td>
      <td>{personName(row.created_by)}</td>
      <td>
        <RelativeTime value={row.edited_at} />
        {row.edited_by ? <span className="cell-meta">by {personName(row.edited_by)}</span> : null}
      </td>
      <td>
        {row.pending ? (
          <span className="nb-row-pending">
            <span className="nb-dot" aria-hidden="true" />
            After {row.revision}
            <span className="cell-meta">Autosaved, not checkpointed</span>
          </span>
        ) : (
          <>
            {row.revision}
            <span className="cell-meta">
              <RelativeTime value={row.checkpointed_at} />
            </span>
          </>
        )}
      </td>
      {writes ? (
        <td className="list-table-end">
          {!row.locked && !row.archived ? (
            <Button variant="quiet" label={`Move ${row.hrid}`} onClick={onMove}>
              Move
            </Button>
          ) : null}
        </td>
      ) : null}
    </tr>
  );
}

function folderOptions(
  folders: NotebookFolder[],
  projectName: string,
  exclude: ReadonlySet<string> = new Set(),
) {
  return [
    { value: "", label: `${projectName}’s notebook (no folder)` },
    ...flatTree(folderTree(folders))
      .filter((n) => !exclude.has(n.folder.id))
      .map((n) => ({
        value: n.folder.id,
        label: `${"  ".repeat(n.depth)}${n.depth ? "└ " : ""}${n.folder.name}`,
      })),
  ];
}

function NewEntryDialog({
  projectId,
  type,
  types,
  folder,
  onClose,
}: {
  projectId: string;
  type: string;
  types: EntityType[];
  folder: NotebookFolder | undefined;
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
          values: { title: title.trim(), ...(folder ? { folder: folder.id } : {}) },
          reason: "",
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
            say(`Created ${made.hrid}.`);
            void navigate({ to: "/entities/$ref/", params: { ref: made.hrid } });
          },
        });
      }}
    >
      <p>
        {folder ? `Filed in ${folder.name}. ` : ""}It’s a draft under the project’s review for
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

function FolderDialog({
  projectId,
  parent,
  onClose,
}: {
  projectId: string;
  parent: NotebookFolder | undefined;
  onClose: () => void;
}) {
  const [name, setName] = useState("");
  const { say } = useMessages();
  const create = useApiMutation(async () =>
    unwrap(
      await iki.POST("/api/v1/entities", {
        body: {
          project: projectId,
          type: "iki/core.NotebookFolder",
          values: { name: name.trim(), ...(parent ? { parent: parent.id } : {}) },
          reason: "",
        },
      }),
    ),
  );
  return (
    <ConfirmDialog
      isOpen
      title={parent ? `New folder in ${parent.name}` : "New folder"}
      confirmLabel="Create folder"
      confirmVariant="primary"
      confirmDisabled={!name.trim()}
      busy={create.isPending}
      problem={create.error ? problemOf(create.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        create.mutate(undefined, {
          onSuccess: () => {
            onClose();
            say(`Created the folder ${name.trim()}.`);
          },
        });
      }}
    >
      <TextField
        label="Name"
        value={name}
        onChange={setName}
        maxLength={200}
        help="Such as a study, an assay or a month."
      />
    </ConfirmDialog>
  );
}

/** The words a dialog shows when what it changes moved on while it was open. */
const CHANGED = changedProblem(
  "Someone changed it while this was open. The page now shows their change: check it, then try again.",
);

function RenameDialog({ folder, onClose }: { folder: NotebookFolder; onClose: () => void }) {
  const [name, setName] = useState(folder.name);
  const { say } = useMessages();
  const rename = useApiMutation(async (header: IfMatch) =>
    unwrap(
      await iki.PATCH("/api/v1/entities/{ref}", {
        params: { path: { ref: folder.id }, header },
        body: { values: { name: name.trim() }, reason: "" },
      }),
    ),
  );
  // From the revision it was opened at, which the person saw.
  const rev = useRevisioned(folder, { error: rename.error, refresh: NOTEBOOK });
  return (
    <ConfirmDialog
      isOpen
      title={`Rename ${rev.read.name}`}
      confirmLabel="Rename"
      confirmVariant="primary"
      confirmDisabled={!name.trim() || name.trim() === rev.read.name}
      busy={rename.isPending || rev.rereading}
      problem={
        rev.changed
          ? CHANGED
          : rename.error && !isStale(rename.error)
            ? problemOf(rename.error)
            : undefined
      }
      onCancel={onClose}
      onConfirm={() => {
        rev.submit((header) => {
          rename.mutate(header, {
            onSuccess: () => {
              onClose();
              say(`Renamed the folder to ${name.trim()}.`);
            },
          });
        });
      }}
    >
      <TextField label="Name" value={name} onChange={setName} maxLength={200} />
    </ConfirmDialog>
  );
}

type Moving = { kind: "folder"; item: NotebookFolder } | { kind: "entry"; item: NotebookRow };

function MoveDialog({
  what,
  folders,
  projectName,
  onClose,
}: {
  /** As the page has it now: the dialog keeps it as it was when it opened. */
  what: Moving;
  folders: NotebookFolder[];
  projectName: string;
  onClose: () => void;
}) {
  const current = what.kind === "folder" ? (what.item.parent ?? "") : (what.item.folder ?? "");
  const [to, setTo] = useState(current);
  const { say } = useMessages();
  const name = what.kind === "folder" ? what.item.name : `${what.item.hrid} · ${what.item.title}`;
  // A folder can't go into itself or a folder inside it.
  const exclude = what.kind === "folder" ? withinFolder(folders, what.item.id) : new Set<string>();
  const move = useApiMutation(async (header: IfMatch) =>
    unwrap(
      await iki.PATCH("/api/v1/entities/{ref}", {
        params: { path: { ref: what.item.id }, header },
        body: {
          values: what.kind === "folder" ? { parent: to || null } : { folder: to || null },
          reason: "",
        },
      }),
    ),
  );
  const moved = useRevisioned<NotebookFolder | NotebookRow>(what.item, {
    error: move.error,
    refresh: NOTEBOOK,
  });
  const target = to ? folders.find((f) => f.id === to)?.name : `${projectName}’s notebook`;
  return (
    <ConfirmDialog
      isOpen
      title={`Move ${what.kind === "folder" ? `the folder ${what.item.name}` : what.item.hrid}`}
      confirmLabel="Move"
      confirmVariant="primary"
      confirmDisabled={to === current}
      busy={move.isPending || moved.rereading}
      problem={
        moved.changed
          ? CHANGED
          : move.error && !isStale(move.error)
            ? problemOf(move.error)
            : undefined
      }
      onCancel={onClose}
      onConfirm={() => {
        moved.submit((header) => {
          move.mutate(header, {
            onSuccess: () => {
              onClose();
              say(`Moved ${name} to ${target ?? "the folder"}.`);
            },
          });
        });
      }}
    >
      <p>
        {what.kind === "folder"
          ? "Its entries and folders move with it. Moving it doesn’t change any entry."
          : "Moving it is a revision of its own, in its history. Its child entries stay where they are."}
      </p>
      <SelectField
        label="Move to"
        value={to}
        onChange={setTo}
        options={folderOptions(folders, projectName, exclude)}
      />
    </ConfirmDialog>
  );
}
