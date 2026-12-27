/**
 * A project's Folders tab (ADR 0337): its folder tree beside what the folder you're in
 * holds, its folders first, then the records you can open, of every type. A record is
 * stored once and can be in several folders; the top level lists the records filed in
 * none. Records and folders are moved by dragging them onto a folder in the table, the
 * tree or the path above it, or by keyboard from the Move to… dialog, and picked to move
 * or file several at once. Filing changes nothing in a record: no revision is made, and
 * signed and locked records are filed like any other.
 */

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { createContext, useContext, useId, useState, type DragEvent, type ReactNode } from "react";
import {
  Button as AriaButton,
  Menu,
  MenuItem,
  MenuTrigger,
  Popover,
  Separator,
} from "react-aria-components";

import { problemOf, useApiMutation, type Project } from "../api";
import { typeDisplayName, typesQuery, type EntityType } from "../entities";
import {
  changePlacements,
  countText,
  folderContentsQuery,
  MAX_FILED,
  moveFolders,
  subfoldersQuery,
  type FolderCrumb,
  type FolderItem,
  type FolderRecord,
  type FolderSearch,
} from "../folders";
import { usePageTitle } from "../layout";
import { entryTypes } from "../notebook";
import { countsQuery } from "../lists";
import { useProject } from "../project";
import { TypeWithDot } from "../type-color";
import {
  Badge,
  Button,
  buttonClass,
  Loading,
  ProblemAlert,
  RelativeTime,
  useMessages,
} from "../ui";
import {
  DeleteFolderDialog,
  FolderIcon,
  FolderPicker,
  NewFolderDialog,
  RenameFolderDialog,
  type Destination,
  type FolderAt,
} from "./folder-dialogs";
import { NewEntryMenu } from "./notebook-start";

/** The address of a folder, `undefined` for the top level, keeping the type and order
 * chosen. */
function useFolderSearch(): (folder: string | undefined) => FolderSearch {
  const search = useSearch({ from: "/projects/$slug/folders" });
  return (folder) => ({ ...search, folder });
}

/** What's dragged: rows of this table, as nothing else dragged is. */
const DRAGGED = "application/x-iki-folder-items";

/** What's picked, or dragged: records and folders of the folder you're in. */
interface Picked {
  records: FolderRecord[];
  folders: FolderItem[];
}

/** A dialog open on the page, and what it's about. */
type Open =
  | { kind: "new" }
  | { kind: "rename"; at: FolderAt }
  | { kind: "delete"; at: FolderAt }
  | { kind: "move"; picked: Picked }
  | { kind: "add"; picked: Picked };

const key = (item: FolderItem | FolderRecord) => `${item.kind}:${item.id}`;

/** Folders being deleted: nothing reads what's in them, so the refresh once they're gone
 * doesn't ask for them. */
const Deleting = createContext<ReadonlySet<string>>(new Set());

export function ProjectFolders() {
  const project = useProject();
  const search = useSearch({ from: "/projects/$slug/folders" });
  const navigate = useNavigate({ from: "/projects/$slug/folders" });
  const editable = project.can.edit && !project.archived;
  const [deleting, setDeleting] = useState<ReadonlySet<string>>(new Set());
  const contents = useInfiniteQuery({
    ...folderContentsQuery(project.id, search.folder, {
      type: search.type,
      sort: search.sort ?? "name",
    }),
    enabled: !(search.folder && deleting.has(search.folder)),
  });
  const items = contents.data?.pages.flatMap((p) => p.items) ?? [];
  // The path to the folder you're in, from the top level: nothing at the top level.
  const path: FolderCrumb[] = search.folder ? (contents.data?.pages[0]?.breadcrumb ?? []) : [];
  const here = path.at(-1);
  const types = useQuery(typesQuery).data ?? [];
  usePageTitle(`${here ? here.name : "Folders"} · ${project.name}`);
  const [picks, setPicks] = useState<{ folder: string | undefined; keys: Set<string> }>({
    folder: search.folder,
    keys: new Set(),
  });
  // What's picked is the folder's: going to another starts afresh.
  const picked = picks.folder === search.folder ? picks.keys : new Set<string>();
  const pick = (keys: Set<string>) => {
    setPicks({ folder: search.folder, keys });
  };
  const pickedItems: Picked = {
    records: items.filter((i): i is FolderRecord => i.kind === "record" && picked.has(key(i))),
    folders: items.filter((i): i is FolderItem => i.kind === "folder" && picked.has(key(i))),
  };
  const [open, setOpen] = useState<Open | null>(null);
  const close = () => {
    setOpen(null);
  };
  const { say } = useMessages();
  const file = useApiMutation(
    async ({ what, to, add }: { what: Picked; to: Destination; add: boolean }) =>
      fileItems(project, here?.id ?? null, what, to, add),
  );
  const drop = (what: Picked, to: Destination, add: boolean) => {
    file.mutate(
      { what, to, add },
      {
        onSuccess: (message) => {
          if (message) say(message);
          pick(new Set());
        },
      },
    );
  };
  const go = (folder: string | undefined) => navigate({ search: (prev) => ({ ...prev, folder }) });
  const missing = contents.error && problemOf(contents.error).status === 404;
  return (
    <Deleting.Provider value={deleting}>
      <div className="folders-page">
        <FolderTree project={project} path={path} current={search.folder} onDrop={drop} />
        <section className="folders-main" aria-labelledby="folder-title">
          <FolderPath project={project} path={path} onDrop={drop} />
          <div className="folders-heading">
            <h2 className="folders-title" id="folder-title">
              <FolderIcon open />
              {here ? here.name : "Top level"}
            </h2>
            {editable ? (
              <div className="actions folders-heading-actions">
                <Button
                  onClick={() => {
                    setOpen({ kind: "new" });
                  }}
                >
                  New folder
                </Button>
                {/* A notebook entry started here is filed here (ADR 0337). */}
                {entryTypes(types).length ? (
                  <NewEntryMenu
                    project={project}
                    types={types}
                    {...(here ? { folder: { id: here.id, name: here.name } } : {})}
                  />
                ) : null}
                {here ? (
                  <FolderMenu
                    label={`Actions for ${here.name}`}
                    onAction={(action) => {
                      const at = { project, path };
                      if (action === "rename") setOpen({ kind: "rename", at });
                      if (action === "delete") setOpen({ kind: "delete", at });
                      if (action === "move")
                        setOpen({
                          kind: "move",
                          picked: {
                            records: [],
                            folders: [
                              {
                                kind: "folder",
                                id: here.id,
                                name: here.name,
                                parent_id: path.at(-2)?.id ?? null,
                                position: 0,
                                has_subfolders: false,
                              },
                            ],
                          },
                        });
                    }}
                  />
                ) : null}
              </div>
            ) : null}
          </div>
          <p className="folders-lede">
            {here
              ? "Folders hold references: a record is stored once, and can be in several folders."
              : `Folders at the top level of ${project.name}, and the records filed in none of them.`}
          </p>
          <FolderFilters project={project} search={search} />
          <ProblemAlert
            problem={file.error ? problemOf(file.error) : undefined}
            pending={file.isPending}
          />
          {missing ? (
            <div className="empty">
              <p>This folder isn’t in {project.name} any more. Someone may have deleted it.</p>
              <Link
                to="/projects/$slug/folders/"
                params={{ slug: project.slug }}
                search={{}}
                className={buttonClass()}
              >
                Go to the top level
              </Link>
            </div>
          ) : contents.error ? (
            <ProblemAlert problem={problemOf(contents.error)} />
          ) : null}
          {contents.isPending ? <Loading label="Loading folder…" /> : null}
          {contents.isSuccess && items.length === 0 ? (
            <div className="empty">
              <p>
                {search.type
                  ? "Nothing of that type here."
                  : here
                    ? "This folder is empty."
                    : `Nothing in ${project.name} yet.`}
              </p>
              {!search.type && editable ? (
                <p className="muted">
                  {here
                    ? "Drag records here, or choose Add to folder… on a record or in a list of records."
                    : "Records show here until they’re filed in a folder."}
                </p>
              ) : null}
            </div>
          ) : null}
          {items.length ? (
            <>
              {editable ? (
                <SelectionBar
                  picked={pickedItems}
                  inFolder={Boolean(here)}
                  busy={file.isPending}
                  onMove={() => {
                    setOpen({ kind: "move", picked: pickedItems });
                  }}
                  onAdd={() => {
                    setOpen({ kind: "add", picked: pickedItems });
                  }}
                  onRemove={() => {
                    drop({ records: pickedItems.records, folders: [] }, null, false);
                  }}
                  onClear={() => {
                    pick(new Set());
                  }}
                />
              ) : null}
              <ContentsTable
                project={project}
                items={items}
                editable={editable}
                inFolder={Boolean(here)}
                picked={picked}
                busy={contents.isPlaceholderData}
                onPick={pick}
                onDrop={drop}
                onAction={(item, action) => {
                  const one: Picked =
                    item.kind === "record"
                      ? { records: [item], folders: [] }
                      : { records: [], folders: [item] };
                  if (action === "move") setOpen({ kind: "move", picked: one });
                  if (action === "add") setOpen({ kind: "add", picked: one });
                  if (action === "remove") drop(one, null, false);
                  if (item.kind === "folder" && (action === "rename" || action === "delete")) {
                    const at = { project, path: [...path, { id: item.id, name: item.name }] };
                    setOpen({ kind: action, at });
                  }
                }}
              />
              {contents.hasNextPage ? (
                <div className="actions">
                  <Button
                    busy={contents.isFetchingNextPage}
                    busyText="Loading…"
                    onClick={() => void contents.fetchNextPage()}
                  >
                    Show more
                  </Button>
                </div>
              ) : null}
            </>
          ) : null}
          <p className="folders-note">
            {editable ? (
              <>
                Drag to move. To add a record to a folder and keep it where it is too, hold{" "}
                <kbd className="kbd">Alt</kbd> or, on a Mac, <kbd className="kbd">Option</kbd> as
                you drop.{" "}
              </>
            ) : null}
            Filing never changes a record: it makes no new revision, and signatures stay as they
            are. Folders list only the records you can open.
          </p>
        </section>
        {open?.kind === "new" ? (
          <NewFolderDialog project={project} parent={path} onClose={close} />
        ) : null}
        {open?.kind === "rename" ? <RenameFolderDialog at={open.at} onClose={close} /> : null}
        {open?.kind === "delete" ? (
          <DeleteFolderDialog
            at={open.at}
            onClose={close}
            onDeleting={(yes) => {
              const id = open.at.path.at(-1)?.id;
              if (!id) return;
              const next = new Set(deleting);
              if (yes) next.add(id);
              else next.delete(id);
              setDeleting(next);
            }}
            onDeleted={async () => {
              // Deleting the folder you're in takes you to where it was.
              if (open.at.path.at(-1)?.id === here?.id) await go(open.at.path.at(-2)?.id);
            }}
          />
        ) : null}
        {open?.kind === "move" || open?.kind === "add" ? (
          <FolderPicker
            title={`${open.kind === "move" ? "Move" : "Add"} ${countText(open.picked.records, open.picked.folders.length)} ${open.kind === "move" ? "to" : "to a folder"}`}
            intro={
              <p className="muted">
                {open.kind === "add"
                  ? `${open.picked.records.length === 1 ? "It stays" : "They stay"} ${here ? `in ${here.name}` : "where they are"} too. A record is stored once, however many folders it’s in.`
                  : here
                    ? `${open.picked.records.length + open.picked.folders.length === 1 ? "It leaves" : "They leave"} ${here.name}. Records stay in any other folders they’re in.`
                    : "Records stay in any other folders they’re in."}
              </p>
            }
            projects={[project]}
            confirmLabel={open.kind === "move" ? "Move" : "Add to folder"}
            allowTopLevel={open.kind === "move" && Boolean(here)}
            excluded={(folder) =>
              folder.id === here?.id ||
              open.picked.folders.some((f) => folder.path.some((c) => c.id === f.id))
            }
            onConfirm={async (_, to) => {
              const message = await fileItems(
                project,
                here?.id ?? null,
                open.picked,
                to,
                open.kind === "add",
              );
              pick(new Set());
              return message;
            }}
            onClose={close}
          />
        ) : null}
      </div>
    </Deleting.Provider>
  );
}

/**
 * Files what's picked or dragged: records moved from the folder you're in, or added and
 * kept here too (`add`); folders moved. The top level as the destination takes records out
 * of the folder they're in. Says what happened, in words.
 */
async function fileItems(
  project: Project,
  from: string | null,
  what: Picked,
  to: Destination,
  add: boolean,
): Promise<string> {
  const where = to ? (to.path.at(-1)?.name ?? "the folder") : "the top level";
  const records = what.records.map((r) => r.id);
  // A folder isn't moved into itself, nor where it is already.
  const folders = what.folders
    .filter((f) => f.id !== to?.id && f.parent_id !== (to?.id ?? null))
    .map((f) => f.id);
  const said: string[] = [];
  if (records.length && (to?.id ?? null) !== from) {
    if (add && to) {
      await changePlacements(project.id, records, null, to.id);
      said.push(
        `Added ${countText(what.records, 0)} to ${where}. ${what.records.length === 1 ? "It’s" : "They’re"} still where ${what.records.length === 1 ? "it was" : "they were"} too.`,
      );
    } else if (from === null && to) {
      // At the top level, it's in no folder: moved, it's filed.
      await changePlacements(project.id, records, null, to.id);
      said.push(`Moved ${countText(what.records, 0)} to ${where}.`);
    } else if (from !== null) {
      await changePlacements(project.id, records, from, to?.id ?? null);
      said.push(
        to
          ? `Moved ${countText(what.records, 0)} to ${where}.`
          : `Removed ${countText(what.records, 0)} from this folder. No records were deleted.`,
      );
    }
  }
  if (folders.length) {
    await moveFolders(project.id, folders, to?.id ?? null);
    said.push(`Moved ${countText([], folders.length)} to ${where}.`);
  }
  return said.join(" ");
}

// --- The tree ------------------------------------------------------------------------

/** The project's folders as a tree, the top level first, open along the path to the
 * folder you're in. Each folder is a link and a place to drop. */
function FolderTree({
  project,
  path,
  current,
  onDrop,
}: {
  project: Project;
  path: FolderCrumb[];
  current: string | undefined;
  onDrop: (what: Picked, to: Destination, add: boolean) => void;
}) {
  const editable = project.can.edit && !project.archived;
  const folderSearch = useFolderSearch();
  return (
    <nav className="folder-tree" aria-label="Folders">
      <ul className="folder-tree-list">
        <li>
          <DropTarget enabled={editable} to={null} onDrop={onDrop} className="folder-tree-row">
            <span className="folder-tree-toggle-space" aria-hidden="true" />
            <Link
              to="/projects/$slug/folders/"
              params={{ slug: project.slug }}
              search={folderSearch(undefined)}
              aria-current={current === undefined ? "page" : undefined}
              className="folder-tree-link"
            >
              <FolderIcon open={current === undefined} />
              Top level
            </Link>
          </DropTarget>
          <Branch
            project={project}
            parent={undefined}
            trail={[]}
            path={path}
            current={current}
            onDrop={onDrop}
          />
        </li>
      </ul>
    </nav>
  );
}

function Branch({
  project,
  parent,
  trail,
  path,
  current,
  onDrop,
}: {
  project: Project;
  parent: string | undefined;
  /** The path to `parent`. */
  trail: FolderCrumb[];
  path: FolderCrumb[];
  current: string | undefined;
  onDrop: (what: Picked, to: Destination, add: boolean) => void;
}) {
  const deleting = useContext(Deleting);
  const gone = parent !== undefined && deleting.has(parent);
  const folders = useQuery({ ...subfoldersQuery(project.id, parent), enabled: !gone });
  if (gone) return null;
  if (folders.isPending) return <p className="folder-tree-loading muted">Loading…</p>;
  if (folders.error) return <ProblemAlert problem={problemOf(folders.error)} />;
  if (!folders.data.length) return null;
  return (
    <ul className="folder-tree-list">
      {folders.data.map((f) => (
        <TreeNode
          key={f.id}
          project={project}
          folder={f}
          trail={[...trail, { id: f.id, name: f.name }]}
          path={path}
          current={current}
          onDrop={onDrop}
        />
      ))}
    </ul>
  );
}

function TreeNode({
  project,
  folder,
  trail,
  path,
  current,
  onDrop,
}: {
  project: Project;
  folder: FolderItem;
  trail: FolderCrumb[];
  path: FolderCrumb[];
  current: string | undefined;
  onDrop: (what: Picked, to: Destination, add: boolean) => void;
}) {
  // Opened along the path to where you are, and where you are, and left open as you go
  // elsewhere, as in a file browser; open or closed by hand, it stays as chosen.
  const [chosen, setChosen] = useState<boolean | undefined>(undefined);
  const onPath = path.some((c) => c.id === folder.id);
  if (onPath && chosen === undefined) setChosen(true);
  const open = folder.has_subfolders && (chosen ?? onPath);
  const editable = project.can.edit && !project.archived;
  const here = current === folder.id;
  const folderSearch = useFolderSearch();
  return (
    <li>
      <DropTarget
        enabled={editable}
        to={{ id: folder.id, path: trail }}
        onDrop={onDrop}
        className="folder-tree-row"
      >
        {folder.has_subfolders ? (
          <button
            type="button"
            className="folder-tree-toggle"
            aria-expanded={open}
            aria-label={`${open ? "Hide" : "Show"} folders in ${folder.name}`}
            onClick={() => {
              setChosen(!open);
            }}
          >
            <svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">
              <path d="M6 4l4 4-4 4" />
            </svg>
          </button>
        ) : (
          <span className="folder-tree-toggle-space" aria-hidden="true" />
        )}
        <Link
          to="/projects/$slug/folders/"
          params={{ slug: project.slug }}
          search={folderSearch(folder.id)}
          aria-current={here ? "page" : undefined}
          className="folder-tree-link"
        >
          <FolderIcon open={here} />
          <span className="folder-tree-name">{folder.name}</span>
        </Link>
      </DropTarget>
      {open ? (
        <Branch
          project={project}
          parent={folder.id}
          trail={trail}
          path={path}
          current={current}
          onDrop={onDrop}
        />
      ) : null}
    </li>
  );
}

// --- The path, filters and picking ---------------------------------------------------

/** Where you are: the top level, then each folder down to this one, each a place to drop. */
function FolderPath({
  project,
  path,
  onDrop,
}: {
  project: Project;
  path: FolderCrumb[];
  onDrop: (what: Picked, to: Destination, add: boolean) => void;
}) {
  const folderSearch = useFolderSearch();
  if (!path.length) return null;
  const editable = project.can.edit && !project.archived;
  return (
    <nav aria-label="Folder path" className="folder-path">
      <ol>
        <li>
          <DropTarget enabled={editable} to={null} onDrop={onDrop}>
            <Link
              to="/projects/$slug/folders/"
              params={{ slug: project.slug }}
              search={folderSearch(undefined)}
            >
              Top level
            </Link>
          </DropTarget>
        </li>
        {path.slice(0, -1).map((c, i) => (
          <li key={c.id}>
            <DropTarget
              enabled={editable}
              to={{ id: c.id, path: path.slice(0, i + 1) }}
              onDrop={onDrop}
            >
              <Link
                to="/projects/$slug/folders/"
                params={{ slug: project.slug }}
                search={folderSearch(c.id)}
              >
                {c.name}
              </Link>
            </DropTarget>
          </li>
        ))}
        <li aria-current="page">{path.at(-1)?.name}</li>
      </ol>
    </nav>
  );
}

/** Which records it shows, by type, and in what order. Folders stay, to find your way. */
function FolderFilters({ project, search }: { project: Project; search: FolderSearch }) {
  const ids = useId();
  const navigate = useNavigate({ from: "/projects/$slug/folders" });
  const counts = useQuery(countsQuery(project.id)).data;
  const types = useQuery(typesQuery).data ?? [];
  const offered = (counts?.types ?? []).map((c) => c.type);
  if (search.type && !offered.includes(search.type)) offered.push(search.type);
  const label = (name: string) => {
    const type = types.find((t: EntityType) => t.name === name);
    return type ? typeDisplayName(type, types).label : name;
  };
  return (
    <div className="toolbar toolbar-compact folders-toolbar">
      <span className="inline-field">
        <label htmlFor={`${ids}-type`}>Type</label>
        <select
          id={`${ids}-type`}
          value={search.type ?? ""}
          onChange={(event) => {
            void navigate({
              search: (prev) => ({ ...prev, type: event.target.value || undefined }),
              replace: true,
            });
          }}
        >
          <option value="">Any type</option>
          {offered
            .map((name) => ({ name, label: label(name) }))
            .sort((a, b) => a.label.localeCompare(b.label))
            .map((t) => (
              <option key={t.name} value={t.name}>
                {t.label}
              </option>
            ))}
        </select>
      </span>
      <span className="inline-field">
        <label htmlFor={`${ids}-sort`}>Sort</label>
        <select
          id={`${ids}-sort`}
          value={search.sort ?? ""}
          onChange={(event) => {
            const sort = event.target.value;
            void navigate({
              search: (prev) => ({
                ...prev,
                sort: sort === "-updated_at" || sort === "-created_at" ? sort : undefined,
              }),
              replace: true,
            });
          }}
        >
          <option value="">By name</option>
          <option value="-updated_at">Last changed first</option>
          <option value="-created_at">Newest first</option>
        </select>
      </span>
    </div>
  );
}

/** What's picked, and what can be done with it all at once. */
function SelectionBar({
  picked,
  inFolder,
  busy,
  onMove,
  onAdd,
  onRemove,
  onClear,
}: {
  picked: Picked;
  inFolder: boolean;
  busy: boolean;
  onMove: () => void;
  onAdd: () => void;
  onRemove: () => void;
  onClear: () => void;
}) {
  const n = picked.records.length + picked.folders.length;
  const over = n > MAX_FILED;
  return (
    // The count stays in the page, so screen readers hear it change as rows are picked.
    <div className={n ? "selection-bar" : undefined}>
      <p role="status" className={n ? undefined : "visually-hidden"}>
        {n ? `${n.toLocaleString()} selected` : ""}
        {over ? `: move or file at most ${MAX_FILED.toLocaleString()} at once` : ""}
      </p>
      {n && !over ? (
        <>
          <Button variant="primary" disabled={busy} onClick={onMove}>
            Move to…
          </Button>
          {inFolder && picked.records.length && !picked.folders.length ? (
            <Button disabled={busy} onClick={onAdd}>
              Add to folder…
            </Button>
          ) : null}
          {inFolder && picked.records.length && !picked.folders.length ? (
            <Button disabled={busy} onClick={onRemove}>
              Remove from this folder
            </Button>
          ) : null}
        </>
      ) : null}
      {n ? (
        <Button variant="quiet" onClick={onClear}>
          Clear selection
        </Button>
      ) : null}
    </div>
  );
}

// --- The table -----------------------------------------------------------------------

type RowAction = "move" | "add" | "remove" | "rename" | "delete";

function ContentsTable({
  project,
  items,
  editable,
  inFolder,
  picked,
  busy,
  onPick,
  onDrop,
  onAction,
}: {
  project: Project;
  items: (FolderItem | FolderRecord)[];
  editable: boolean;
  inFolder: boolean;
  picked: Set<string>;
  busy: boolean;
  onPick: (keys: Set<string>) => void;
  onDrop: (what: Picked, to: Destination, add: boolean) => void;
  onAction: (item: FolderItem | FolderRecord, action: RowAction) => void;
}) {
  const types = useQuery(typesQuery).data ?? [];
  const folderSearch = useFolderSearch();
  const all = items.length > 0 && items.every((i) => picked.has(key(i)));
  const some = !all && items.some((i) => picked.has(key(i)));
  const [dragging, setDragging] = useState<Set<string>>(new Set());
  const toggle = (item: FolderItem | FolderRecord) => {
    const next = new Set(picked);
    if (next.has(key(item))) next.delete(key(item));
    else next.add(key(item));
    onPick(next);
  };
  const dragStart = (event: DragEvent, item: FolderItem | FolderRecord) => {
    // Dragging a picked row takes everything picked with it.
    const moving = picked.has(key(item)) ? items.filter((i) => picked.has(key(i))) : [item];
    if (moving.length > MAX_FILED) {
      // As many as an action takes, at most: the selection bar says so.
      event.preventDefault();
      return;
    }
    const what: Picked = {
      records: moving.filter((i): i is FolderRecord => i.kind === "record"),
      folders: moving.filter((i): i is FolderItem => i.kind === "folder"),
    };
    event.dataTransfer.effectAllowed = "copyMove";
    event.dataTransfer.setData(DRAGGED, JSON.stringify({ project: project.id, ...what }));
    event.dataTransfer.setData("text/plain", countText(what.records, what.folders.length));
    setDragging(new Set(moving.map(key)));
  };
  return (
    <div className="table-scroll folders-table-scroll">
      <table
        className="table folders-table"
        aria-labelledby="folder-title"
        aria-busy={busy || undefined}
      >
        <thead>
          <tr>
            {editable ? (
              <th scope="col" className="folders-pick">
                <input
                  type="checkbox"
                  className="grid-tick"
                  aria-label="Select all shown"
                  checked={all}
                  ref={(node) => {
                    if (node) node.indeterminate = some;
                  }}
                  onChange={() => {
                    onPick(all ? new Set() : new Set(items.map(key)));
                  }}
                />
              </th>
            ) : null}
            <th scope="col">Name</th>
            <th scope="col">Type</th>
            <th scope="col">Status</th>
            <th scope="col" className="folders-changed">
              Last changed
            </th>
            {editable ? (
              <th scope="col">
                <span className="visually-hidden">Actions</span>
              </th>
            ) : null}
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const isPicked = picked.has(key(item));
            const row = (
              <>
                {editable ? (
                  <td className="folders-pick">
                    <input
                      type="checkbox"
                      className="grid-tick"
                      aria-label={`Select ${item.kind === "folder" ? item.name : `${item.title} (${item.hrid})`}`}
                      checked={isPicked}
                      onChange={() => {
                        toggle(item);
                      }}
                    />
                  </td>
                ) : null}
                <th scope="row" className="folders-name">
                  {item.kind === "folder" ? (
                    <Link
                      to="/projects/$slug/folders/"
                      params={{ slug: project.slug }}
                      search={folderSearch(item.id)}
                      className="folders-item-link"
                      draggable={false}
                    >
                      <FolderIcon />
                      {item.name}
                    </Link>
                  ) : (
                    <Link
                      to="/entities/$ref/"
                      params={{ ref: item.hrid }}
                      search={{ project: project.slug }}
                      className="folders-item-link"
                      draggable={false}
                    >
                      <span className="folders-record-title">{item.title}</span>
                      {item.title !== item.hrid ? (
                        <code className="folders-hrid">{item.hrid}</code>
                      ) : null}
                    </Link>
                  )}
                </th>
                <td>
                  {item.kind === "folder" ? (
                    <span className="muted">Folder</span>
                  ) : (
                    <TypeWithDot
                      type={item.type}
                      shown={(() => {
                        const type = types.find((t) => t.name === item.type);
                        return type ? typeDisplayName(type, types) : { label: item.type };
                      })()}
                    />
                  )}
                </td>
                <td>
                  {item.kind === "record" ? (
                    <span className="tags">
                      {item.locked ? <Badge>Locked</Badge> : null}
                      {item.archived ? <Badge muted>Archived</Badge> : null}
                    </span>
                  ) : null}
                </td>
                <td className="folders-changed">
                  {item.kind === "record" ? <RelativeTime value={item.updated_at} /> : null}
                </td>
                {editable ? (
                  <td className="folders-row-actions">
                    <RowMenu item={item} inFolder={inFolder} onAction={onAction} />
                  </td>
                ) : null}
              </>
            );
            if (!editable) return <tr key={key(item)}>{row}</tr>;
            const to: Destination =
              item.kind === "folder"
                ? { id: item.id, path: [{ id: item.id, name: item.name }] }
                : null;
            return (
              <DraggableRow
                key={key(item)}
                picked={isPicked}
                dragging={dragging.has(key(item))}
                dropTo={item.kind === "folder" && !dragging.has(key(item)) ? to : undefined}
                onDragStart={(event) => {
                  dragStart(event, item);
                }}
                onDragEnd={() => {
                  setDragging(new Set());
                }}
                onDrop={onDrop}
              >
                {row}
              </DraggableRow>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** A row that's dragged by a pointer, and, if it's a folder, takes a drop. By keyboard,
 * its Move to… does the same. */
function DraggableRow({
  picked,
  dragging,
  dropTo,
  onDragStart,
  onDragEnd,
  onDrop,
  children,
}: {
  picked: boolean;
  dragging: boolean;
  dropTo: Destination | undefined;
  onDragStart: (event: DragEvent) => void;
  onDragEnd: () => void;
  onDrop: (what: Picked, to: Destination, add: boolean) => void;
  children: ReactNode;
}) {
  const [over, setOver] = useState(false);
  const target = dropTo !== undefined;
  return (
    // Dragged by a pointer; by keyboard, its Move to… does the same.
    <tr
      className={[
        picked ? "is-picked" : "",
        dragging ? "is-dragging" : "",
        over ? "is-drop-target" : "",
      ]
        .filter(Boolean)
        .join(" ")}
      draggable
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      onDragOver={(event) => {
        if (!target || !event.dataTransfer.types.includes(DRAGGED)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = event.altKey || event.ctrlKey ? "copy" : "move";
        setOver(true);
      }}
      onDragLeave={() => {
        setOver(false);
      }}
      onDrop={(event) => {
        setOver(false);
        if (!target) return;
        const what = dropped(event);
        if (!what) return;
        event.preventDefault();
        onDrop(what, dropTo, event.altKey || event.ctrlKey);
      }}
    >
      {children}
    </tr>
  );
}

/** A place in the tree or the path a drag can end: a folder, or the top level. */
function DropTarget({
  enabled,
  to,
  onDrop,
  className,
  children,
}: {
  enabled: boolean;
  to: Destination;
  onDrop: (what: Picked, to: Destination, add: boolean) => void;
  className?: string;
  children: ReactNode;
}) {
  const [over, setOver] = useState(false);
  const classes = [className ?? "", over ? "is-drop-target" : ""].filter(Boolean).join(" ");
  if (!enabled) return <div className={className}>{children}</div>;
  return (
    // A pointer's drop target; by keyboard, Move to… chooses the same folder.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      className={classes || undefined}
      onDragOver={(event) => {
        if (!event.dataTransfer.types.includes(DRAGGED)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = to && (event.altKey || event.ctrlKey) ? "copy" : "move";
        setOver(true);
      }}
      onDragLeave={() => {
        setOver(false);
      }}
      onDrop={(event) => {
        setOver(false);
        const what = dropped(event);
        if (!what) return;
        event.preventDefault();
        onDrop(what, to, Boolean(to) && (event.altKey || event.ctrlKey));
      }}
    >
      {children}
    </div>
  );
}

/** What a drop carries, if it's rows of this page's table. */
function dropped(event: DragEvent): Picked | undefined {
  try {
    const data = JSON.parse(event.dataTransfer.getData(DRAGGED)) as Partial<Picked>;
    return { records: data.records ?? [], folders: data.folders ?? [] };
  } catch {
    return undefined;
  }
}

/** A row's ⋯ menu: what can be done with it, by keyboard as by pointer. */
function RowMenu({
  item,
  inFolder,
  onAction,
}: {
  item: FolderItem | FolderRecord;
  inFolder: boolean;
  onAction: (item: FolderItem | FolderRecord, action: RowAction) => void;
}) {
  const name = item.kind === "folder" ? item.name : item.hrid;
  return (
    <MenuTrigger>
      <AriaButton className="button button-icon button-quiet" aria-label={`Actions for ${name}`}>
        <MoreIcon />
      </AriaButton>
      <Popover className="menu-popover" placement="bottom end">
        <Menu
          className="menu"
          aria-label={`Actions for ${name}`}
          onAction={(action) => {
            onAction(item, action as RowAction);
          }}
        >
          <MenuItem id="move" className="menu-item">
            Move to…
          </MenuItem>
          {item.kind === "record" && inFolder ? (
            <MenuItem id="add" className="menu-item">
              Add to folder…
            </MenuItem>
          ) : null}
          {item.kind === "folder" ? (
            <MenuItem id="rename" className="menu-item">
              Rename…
            </MenuItem>
          ) : null}
          {item.kind === "record" && inFolder ? (
            <MenuItem id="remove" className="menu-item">
              Remove from this folder
            </MenuItem>
          ) : null}
          {item.kind === "folder" ? (
            <>
              <Separator className="menu-separator" />
              <MenuItem id="delete" className="menu-item menu-item-danger">
                Delete…
              </MenuItem>
            </>
          ) : null}
        </Menu>
      </Popover>
    </MenuTrigger>
  );
}

/** The folder you're in's ⋯ menu. */
function FolderMenu({
  label,
  onAction,
}: {
  label: string;
  onAction: (action: "rename" | "move" | "delete") => void;
}) {
  return (
    <MenuTrigger>
      <AriaButton className="button button-icon" aria-label={label}>
        <MoreIcon />
      </AriaButton>
      <Popover className="menu-popover" placement="bottom end">
        <Menu
          className="menu"
          aria-label={label}
          onAction={(action) => {
            onAction(action as "rename" | "move" | "delete");
          }}
        >
          <MenuItem id="rename" className="menu-item">
            Rename…
          </MenuItem>
          <MenuItem id="move" className="menu-item">
            Move to…
          </MenuItem>
          <Separator className="menu-separator" />
          <MenuItem id="delete" className="menu-item menu-item-danger">
            Delete…
          </MenuItem>
        </Menu>
      </Popover>
    </MenuTrigger>
  );
}

function MoreIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <circle cx="5" cy="12" r="1.6" />
      <circle cx="12" cy="12" r="1.6" />
      <circle cx="19" cy="12" r="1.6" />
    </svg>
  );
}
