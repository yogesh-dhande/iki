/**
 * A project's notebook (ADR 0335): its entries, most recently written first, with their
 * review state, who started each, who saved it last and whether its latest writing is in a
 * revision yet. New entries for those who write in the project; the rest read it. An
 * experiment is a notebook entry, so it's here too.
 *
 * Entries are filed in the project's folders (ADR 0337) beside its other records, and
 * browsed by folder on the Folders tab, filtered to notebook entries: one place where
 * folders are seen and changed, so a folder never reads differently in two tabs. The
 * notebook keeps what only it shows: a journal of the writing, newest first.
 */

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useId, useState } from "react";

import { type VersionName } from "../amendments";
import { problemOf } from "../api";
import { personName, typesQuery, type EntityType } from "../entities";
import { usePageTitle } from "../layout";
import { entryPagesQuery, NOTEBOOK_ENTRY, entryTypes, type NotebookRow } from "../notebook";
import { type NotebookSearch } from "../notebook-search";
import { HELP } from "../help";
import { useProject } from "../project";
import { Badge, Button, Loading, ProblemAlert, RelativeTime, SelectField } from "../ui";
import { MatchList } from "../notebook-matches";
import { FolderIcon } from "./folder-dialogs";
import { AmendmentHit } from "./notebook-amendments";
import { NotebookNav } from "./notebook-nav";
import { NewEntryDialog, NewEntryMenu } from "./notebook-start";

/** "Entries", "Archived experiments": what the list shows. */
export function listTitle(kind: NotebookSearch["kind"], archived: boolean): string {
  const what = kind === "experiment" ? "experiments" : kind === "note" ? "notes" : "entries";
  return archived ? `Archived ${what}` : what.charAt(0).toUpperCase() + what.slice(1);
}

/** The page's address without one of its settings. */
function withoutKey(search: NotebookSearch, key: keyof NotebookSearch): NotebookSearch {
  return Object.fromEntries(Object.entries(search).filter(([k]) => k !== key));
}

export function ProjectNotebook() {
  const project = useProject();
  usePageTitle(`Notebook · ${project.name}`);
  const search = useSearch({ from: "/projects/$slug/notebook" });
  const navigate = useNavigate({ from: "/projects/$slug/notebook" });
  const types = useQuery(typesQuery).data ?? [];
  const writes = project.can.edit && !project.archived;
  const [typed, setTyped] = useState(search.q ?? "");
  const archived = search.show === "archived";
  const kind = search.kind;
  const filter = {
    q: search.q ?? "",
    archived: search.show === "archived",
    kind,
  };
  const entries = useInfiniteQuery(entryPagesQuery(project.id, filter));
  const rows = entries.data?.pages.flatMap((p) => p.items) ?? [];
  // The entries listed, so an amendment chain among them names them without reading them.
  const listed = new Map(rows.map((r) => [r.id, { hrid: r.hrid, title: r.title }]));
  const [first, setFirst] = useState(false);
  const tableId = useId();
  return (
    <div className="nb-page">
      <NotebookNav slug={project.slug} current="entries" />
      <section className="nb-list" aria-labelledby={`${tableId}-title`}>
        <div className="nb-list-head">
          <div>
            <h2 className="nb-list-title" id={`${tableId}-title`}>
              {listTitle(kind, archived)}
            </h2>
            <p className="nb-views">
              <Link
                to="/projects/$slug/notebook/"
                params={{ slug: project.slug }}
                search={archived ? {} : { show: "archived" }}
              >
                {archived ? "Show the active entries" : "Show archived entries"}
              </Link>
              <Link
                to="/projects/$slug/folders/"
                params={{ slug: project.slug }}
                search={{ type: NOTEBOOK_ENTRY }}
                className="nb-by-folder"
              >
                <FolderIcon />
                Browse by folder
              </Link>
            </p>
          </div>
          <div className="actions nb-list-actions">
            {writes ? (
              <NewEntryMenu
                project={project}
                types={types}
                opened={search.new === "entry"}
                onClosed={() => {
                  if (search.new) {
                    void navigate({ search: (prev) => withoutKey(prev, "new"), replace: true });
                  }
                }}
              />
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
          <div className="nb-kind-filter">
            <SelectField
              label="Show"
              compact
              value={kind ?? "all"}
              onChange={(value) => {
                void navigate({
                  search: (prev) =>
                    value === "all" ? withoutKey(prev, "kind") : { ...prev, kind: value },
                });
              }}
              options={[
                { value: "all", label: "All entries" },
                { value: "experiment", label: "Experiments" },
                { value: "note", label: "Notes" },
              ]}
            />
          </div>
        </form>
        {entries.error ? <ProblemAlert problem={problemOf(entries.error)} /> : null}
        {entries.isPending ? <Loading label="Loading entries…" /> : null}
        {entries.isSuccess && !rows.length ? (
          <div className="nb-empty-list">
            <p>
              {search.q
                ? `No entry here matches “${search.q}”.`
                : kind
                  ? `No ${archived ? "archived " : ""}${kind === "experiment" ? "experiments" : "notes"} here.`
                  : archived
                    ? "No archived entries."
                    : "No entries yet."}
            </p>
            {writes && !search.q && !archived && !kind ? (
              <>
                <Button
                  variant="primary"
                  onClick={() => {
                    setFirst(true);
                  }}
                >
                  Write the first entry
                </Button>
                <p className="muted">
                  <a href={HELP.href} target="_blank" rel="noreferrer">
                    Record an experiment{" "}
                    <span className="visually-hidden">(opens in a new tab)</span>
                  </a>{" "}
                  takes you from a new entry to a witnessed one.
                </p>
              </>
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
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <EntryRow key={row.id} row={row} types={types} listed={listed} />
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
      {first ? (
        <NewEntryDialog
          projectId={project.id}
          type={entryTypes(types)[0]?.name ?? NOTEBOOK_ENTRY}
          types={types}
          onClose={() => {
            setFirst(false);
          }}
        />
      ) : null}
    </div>
  );
}

function EntryRow({
  row,
  types,
  listed,
}: {
  row: NotebookRow;
  types: EntityType[];
  listed: ReadonlyMap<string, VersionName>;
}) {
  const type = types.find((t) => t.name === row.type);
  return (
    <tr>
      <td className="list-fill">
        <Link to="/entities/$ref/" params={{ ref: row.hrid }} className="nb-row-title">
          {row.title}
        </Link>
        <span className="cell-meta">
          <span className="grid-id">{row.hrid}</span>
          {type && type.name !== NOTEBOOK_ENTRY ? ` · ${type.label}` : ""}
          {row.entry_kind === "experiment" ? " · Experiment" : ""}
          {row.part_of ? " · part of another entry" : ""}
        </span>
        {/* Found by what it says: where, each a link to that place (ADR 0363). */}
        <MatchList entry={row.hrid} matches={row.notebook_matches ?? []} types={types} />
        {row.amendment_chain ? (
          <AmendmentHit
            id={row.id}
            revision={row.revision}
            chain={row.amendment_chain}
            known={listed}
          />
        ) : null}
      </td>
      <td data-label="Review">
        {row.review_label ? (
          <Badge muted={!row.signed}>{row.review_label}</Badge>
        ) : (
          <span className="muted">Not reviewed</span>
        )}
        {row.locked ? <span className="cell-meta">Locked</span> : null}
      </td>
      <td data-label="Started by">{personName(row.created_by)}</td>
      <td data-label="Last saved">
        <RelativeTime value={row.edited_at} />
        {row.edited_by ? <span className="cell-meta">by {personName(row.edited_by)}</span> : null}
      </td>
      <td data-label="Revision">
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
    </tr>
  );
}
