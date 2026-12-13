/**
 * The Export card in a project's settings: a project's Admins export a collection, with every
 * revision of its entities, the files they name and who made them, in a signed bundle for
 * another Iki deployment (ADR 0096). It's written in the background and kept for a week.
 */
import { unwrap, type Schemas } from "@ikisci/sdk";
import {
  infiniteQueryOptions,
  queryOptions,
  useInfiniteQuery,
  useQuery,
  type InfiniteData,
  type UseInfiniteQueryResult,
} from "@tanstack/react-query";
import { useState, type ReactNode, type SubmitEvent } from "react";

import { iki, problemOf, useApiMutation, type Project } from "../api";
import { ENTITIES, formatSize, searchEntities } from "../entities";
import { exactFirst } from "../exact-first";
import { required, useForm } from "../forms";
import { SearchPicker, type Matches } from "../search-picker";
import {
  Badge,
  Button,
  Loading,
  ProblemAlert,
  RelativeTime,
  TextField,
  Time,
  useMessages,
} from "../ui";
import { COLLECTION } from "./collections";
import { BUNDLE_EXPORT_STATE } from "../status-words";

type Export = Schemas["ExportOut"];

/** The project's exports, newest first, a page at a time ("Show older"). */
function exportsQuery(projectId: string) {
  return infiniteQueryOptions({
    queryKey: ["projects", projectId, "bundles"],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/projects/{project_id}/bundles", {
          params: {
            path: { project_id: projectId },
            query: { limit: 25, ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    // Until each is written, look again every few seconds.
    refetchInterval: (query) =>
      query.state.data?.pages.some((p) =>
        p.items.some((e) => e.state === "queued" || e.state === "writing"),
      )
        ? 2000
        : false,
  });
}

/** A collection the Export card offers. */
interface Offered {
  id: string;
  hrid: string;
  title: string;
}

/** How many collections the picker lists for what's typed: the best matches. */
const COLLECTIONS_SHOWN = 20;

/**
 * The project's collections whose ID or name has `typed` in it, the one whose ID or whole
 * name is `typed` first, then the latest changed:
 * the first {@link COLLECTIONS_SHOWN}, and whether more match, for a picker that narrows as
 * people type. Any of them is found, however many the project has; with nothing typed, the
 * answer also says whether it has any. Its own collections only, of any collection type, as
 * those are what an export of the project takes.
 */
function collectionsQuery(projectId: string, typed: string) {
  const q = typed.trim();
  return queryOptions({
    queryKey: [...ENTITIES, "export-collections", projectId, q],
    queryFn: async ({ signal }): Promise<Matches<Offered>> => {
      const found = unwrap(
        await searchEntities(
          {
            project: projectId,
            type: COLLECTION,
            exact_type: false,
            archived: false,
            limit: COLLECTIONS_SHOWN,
            sort: { field: "updated_at", descending: true },
            ...(q ? { q } : {}),
          },
          signal,
        ),
      );
      return {
        // The one whose ID or name is what's typed first, then the latest changed.
        items: exactFirst(
          found.items,
          q,
          (e) => e.hrid,
          (e) => e.title,
        ).map((e) => ({ id: e.id, hrid: e.hrid, title: e.title })),
        more: Boolean(found.next_cursor),
      };
    },
    staleTime: 30_000,
  });
}

/** A collection as the box shows it once it's chosen: "Validated kinases (COL-000001)". */
function collectionText(c: Offered): string {
  return c.title && c.title !== c.hrid ? `${c.title} (${c.hrid})` : c.hrid;
}

/** A collection as the picker lists it. */
function collectionOption(c: Offered): ReactNode {
  return (
    <>
      <span>{c.title || c.hrid}</span>
      {c.title && c.title !== c.hrid ? <span className="muted"> {c.hrid}</span> : null}
    </>
  );
}

function noneMatch(typed: string): string {
  return typed ? `No collection here matches “${typed}”.` : "None yet.";
}

function plural(count: number, one: string, many: string): string {
  return `${count.toLocaleString()} ${count === 1 ? one : many}`;
}

function holds(made: Export): string {
  const c = made.counts;
  if (!c) return "";
  return [
    plural(c.entities, "entity", "entities"),
    plural(c.revisions, "revision", "revisions"),
    plural(c.files, "file", "files"),
  ].join(", ");
}

export function Exports({ project }: { project: Project }) {
  const { say } = useMessages();
  const exports = useInfiniteQuery(exportsQuery(project.id));
  // With nothing typed, the picker's own first answer: whether there's any to export.
  const collections = useQuery(collectionsQuery(project.id, ""));
  const [collection, setCollection] = useState<Offered | null>(null);
  const [reason, setReason] = useState("");
  const start = useApiMutation(async (body: { collection: string; reason: string }) =>
    unwrap(
      await iki.POST("/api/v1/projects/{project_id}/bundles", {
        params: { path: { project_id: project.id } },
        // A collection, never the whole project: that's a move's (ADR 0378).
        body: { ...body, whole_project: false },
      }),
    ),
  );
  const form = useForm(start.error, start.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const checks = {
      collection: required(collection?.id ?? "", "Choose the collection to export."),
      reason: required(reason, "Say why you’re exporting it."),
    };
    if (!form.validate(checks) || !collection) return;
    start.mutate(
      // By its ID, which names it alone.
      { collection: collection.id, reason: reason.trim() },
      {
        onSuccess: (made) => {
          setReason("");
          setCollection(null);
          say(`Exporting ${made.selection}. It’s listed below once it’s written.`);
        },
      },
    );
  }

  let picker: ReactNode;
  if (collections.isError) {
    picker = <ProblemAlert problem={problemOf(collections.error)} />;
  } else if (!collections.data) {
    picker = <Loading label="Finding its collections…" />;
  } else if (collections.data.items.length === 0) {
    picker = (
      <p className="muted">
        Make a collection of what you want to send first: from a search, or by adding entities to
        one.
      </p>
    );
  } else {
    picker = (
      <>
        {form.alert}
        <form {...form.props} onSubmit={submit}>
          <SearchPicker
            label="Collection"
            required
            value={collection}
            onChange={setCollection}
            find={{ query: (typed) => collectionsQuery(project.id, typed) }}
            textOf={collectionText}
            render={collectionOption}
            emptyText={noneMatch}
            error={form.errors["collection"]}
            help="Type its ID or name to find it. Its members go with it, with what they refer to in this project. For a collection kept by a search, what the search finds for you now."
          />
          <TextField
            label="Why"
            value={reason}
            onChange={setReason}
            error={form.errors["reason"]}
            maxLength={2000}
            help="Such as “Validated primers, for production”. The bundle and the audit log keep it."
          />
          <Button type="submit" variant="primary" busy={start.isPending} busyText="Exporting…">
            Export
          </Button>
        </form>
      </>
    );
  }

  return (
    // Its list is a table: it gets the whole row once there's one.
    <section className={exports.data?.pages[0]?.items.length ? "card card-wide" : "card"}>
      <h2 className="section-title">Export</h2>
      <p>
        A bundle carries entities to another Iki deployment, such as from staging to production,
        with every revision, the files they name and who made each change. This deployment signs it,
        and keeps it here for a week.
      </p>
      {picker}
      <ExportList query={exports} />
    </section>
  );
}

function ExportList({
  query,
}: {
  query: UseInfiniteQueryResult<InfiniteData<Schemas["Page_ExportOut_"]>>;
}) {
  if (query.isError) return <ProblemAlert problem={problemOf(query.error)} />;
  if (!query.data) return <Loading label="Finding its exports…" />;
  const items: Export[] = query.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return null;
  return (
    <>
      <table className="table">
        <caption className="visually-hidden">Exports, newest first</caption>
        <thead>
          <tr>
            <th scope="col">Asked for</th>
            <th scope="col">What, and why</th>
            <th scope="col">Bundle</th>
          </tr>
        </thead>
        <tbody>
          {items.map((made) => (
            <tr key={made.id}>
              <td>
                <Time value={made.created_at} />
                <br />
                <span className="muted">by {made.requested_by.name}</span>
              </td>
              <td>
                {made.selection}
                <br />
                <span className="muted">{made.reason}</span>
              </td>
              <td>
                <Badge muted={made.state !== "ready"}>{BUNDLE_EXPORT_STATE[made.state]}</Badge>
                {made.state === "ready" ? (
                  <>
                    {" "}
                    <a href={`/api/v1/bundles/${made.id}/content`} download={made.file_name}>
                      Download <span className="visually-hidden">{made.file_name}</span>
                    </a>
                    <br />
                    <span className="muted">
                      {holds(made)}
                      {made.size === null ? "" : ` · ${formatSize(made.size)}`}
                    </span>
                    <br />
                    <span className="muted">
                      SHA-256 <code title={made.sha256}>{made.sha256.slice(0, 12)}…</code>
                      {made.expires_at ? (
                        <>
                          {" "}
                          · deleted <RelativeTime value={made.expires_at} />
                        </>
                      ) : null}
                    </span>
                  </>
                ) : null}
                {made.state === "failed" ? <p className="muted">{made.error}</p> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {query.hasNextPage ? (
        <div className="actions">
          <Button
            busy={query.isFetchingNextPage}
            busyText="Loading…"
            label="Show older exports"
            onClick={() => void query.fetchNextPage()}
          >
            Show older
          </Button>
        </div>
      ) : null}
    </>
  );
}
