/**
 * A project's Inspection tab (ADR 0343): the inspection exports you asked for here, and,
 * for its Admins, a pack of chosen records; and each export's own page, which watches it
 * being written, says what it holds and what it left out, downloads it, and checks a
 * downloaded file against what Iki wrote.
 *
 * This page and its words are this module's; other features that freeze something into
 * an export add how it's said to OMISSIONS in ../inspection.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions, useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "@tanstack/react-router";
import { useId, useState, type ReactNode, type SubmitEvent } from "react";

import { iki, problemOf, useApiMutation, type Project } from "../api";
import { ENTITIES, formatSize, searchEntities } from "../entities";
import { exactFirst } from "../exact-first";
import { required, useForm } from "../forms";
import {
  complete,
  INSPECTIONS,
  inspectionQuery,
  inspectionsQuery,
  kindText,
  omissionText,
  selectionText,
  verifyCommand,
  writing,
  type Inspection,
  type InspectionListed,
} from "../inspection";
import { usePageTitle } from "../layout";
import { useProject } from "../project";
import { SearchPicker, type Matches } from "../search-picker";
import { BUNDLE_EXPORT_STATE } from "../status-words";
import { sha256Of } from "../uploads";
import {
  Badge,
  Button,
  buttonClass,
  CheckboxField,
  CopyValue,
  Loading,
  ProblemAlert,
  RelativeTime,
  TextField,
} from "../ui";
import { UtcTime } from "./revision-text";

function plural(count: number, one: string, many: string): string {
  return `${count.toLocaleString()} ${count === 1 ? one : many}`;
}

/** The Inspection tab at `/projects/$slug/inspection/`. */
export function ProjectInspection() {
  const project = useProject();
  usePageTitle(`Inspection · ${project.name}`);
  return (
    <div className="columns">
      <section aria-labelledby="inspection-about" className="card">
        <h2 className="section-title" id="inspection-about">
          Inspection exports
        </h2>
        <p>
          A readable copy is a PDF of one revision of a record, with its signatures, revision
          history, audit trail and comments. An inspection pack holds readable copies of several
          records inside a signed bundle with their original files, so the two can’t disagree. Each
          freezes its revisions when you ask for it, and lists what it had to leave out.
        </p>
        <p className="muted">
          For a readable copy, open the record and choose Export for inspection from its ⋯ menu.
        </p>
      </section>
      {project.can.export ? <PackForm project={project} /> : null}
      <InspectionList project={project} />
    </div>
  );
}

/** A record the pack form offers. */
interface Offered {
  id: string;
  hrid: string;
  title: string;
}

const RECORDS_SHOWN = 20;

function recordsQuery(projectId: string, typed: string) {
  const q = typed.trim();
  return queryOptions({
    queryKey: [...ENTITIES, "inspection-records", projectId, q],
    queryFn: async ({ signal }): Promise<Matches<Offered>> => {
      const found = unwrap(
        await searchEntities(
          {
            project: projectId,
            exact_type: false,
            archived: false,
            limit: RECORDS_SHOWN,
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

function recordText(r: Offered): string {
  return r.title && r.title !== r.hrid ? `${r.title} (${r.hrid})` : r.hrid;
}

function recordOption(r: Offered): ReactNode {
  return (
    <>
      <span>{r.title || r.hrid}</span>
      {r.title && r.title !== r.hrid ? <span className="muted"> {r.hrid}</span> : null}
    </>
  );
}

function noneMatch(typed: string): string {
  return typed ? `No record here matches “${typed}”.` : "No records yet.";
}

/** An Admin's pack of chosen records, or of one record and everything linked to it. */
function PackForm({ project }: { project: Project }) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const [picked, setPicked] = useState<Offered[]>([]);
  const [adding, setAdding] = useState<Offered | null>(null);
  const [linked, setLinked] = useState(true);
  const [reason, setReason] = useState("");
  const start = useApiMutation(async (body: Schemas["InspectionIn"]) =>
    unwrap(
      await iki.POST("/api/v1/projects/{project_id}/inspection-exports", {
        params: { path: { project_id: project.id } },
        body,
      }),
    ),
  );
  const form = useForm(start.error, start.isPending);
  const one = picked.length === 1;

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const checks = {
      records: picked.length ? "" : "Choose the records to pack.",
      reason: required(reason, "Say why it’s needed."),
    };
    if (!form.validate(checks)) return;
    start.mutate(
      {
        kind: "pack",
        linked: one && linked,
        records: picked.map((r) => ({ record: r.id })),
        reason: reason.trim(),
      },
      {
        onSuccess: (made) => {
          client.setQueryData([...INSPECTIONS, made.id], made);
          void navigate({
            to: "/projects/$slug/inspection/$exportId/",
            params: { slug: project.slug, exportId: made.id },
          });
        },
      },
    );
  }

  return (
    <section aria-labelledby="inspection-pack" className="card">
      <h2 className="section-title" id="inspection-pack">
        Pack records for an inspection
      </h2>
      {form.alert}
      <form {...form.props} onSubmit={submit}>
        <SearchPicker
          label="Record"
          value={adding}
          onChange={setAdding}
          find={{ query: (typed) => recordsQuery(project.id, typed) }}
          textOf={recordText}
          render={recordOption}
          emptyText={noneMatch}
          error={form.errors["records"]}
          help="Type its ID or name, such as a lot, an entry or a result, then add it. Each goes in at its current revision."
        />
        <div className="actions">
          <Button
            disabled={adding === null}
            onClick={() => {
              if (adding && !picked.some((r) => r.id === adding.id)) {
                setPicked([...picked, adding]);
              }
              setAdding(null);
            }}
          >
            Add to the pack
          </Button>
        </div>
        {picked.length ? (
          <ul className="inspection-picked" aria-label="Records to pack">
            {picked.map((r) => (
              <li key={r.id}>
                <span>{recordText(r)}</span>
                <Button
                  variant="quiet"
                  label={`Remove ${r.hrid}`}
                  onClick={() => {
                    setPicked(picked.filter((p) => p.id !== r.id));
                  }}
                >
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        ) : null}
        {one ? (
          <CheckboxField
            label="Include everything linked to it"
            checked={linked}
            onChange={setLinked}
            help="Such as the entries that mention or used it, the results they pinned and the records it refers to, with their signatures and audit history."
          />
        ) : null}
        <TextField
          label="Why"
          value={reason}
          onChange={setReason}
          error={form.errors["reason"]}
          maxLength={2000}
          help="Such as “FDA pre-approval inspection, lot release evidence”. The pack and the audit log keep it."
        />
        <Button type="submit" variant="primary" busy={start.isPending} busyText="Freezing…">
          Export pack
        </Button>
      </form>
    </section>
  );
}

function InspectionList({ project }: { project: Project }) {
  const query = useInfiniteQuery(inspectionsQuery(project.id));
  let body: ReactNode;
  if (query.isError) body = <ProblemAlert problem={problemOf(query.error)} />;
  else if (!query.data) body = <Loading label="Finding your inspection exports…" />;
  else {
    const items: InspectionListed[] = query.data.pages.flatMap((p) => p.items);
    body = items.length ? (
      <>
        <table className="table">
          <caption className="visually-hidden">Your inspection exports, newest first</caption>
          <thead>
            <tr>
              <th scope="col">Frozen</th>
              <th scope="col">What, and why</th>
              <th scope="col">Export</th>
            </tr>
          </thead>
          <tbody>
            {items.map((made) => (
              <tr key={made.id}>
                <td>
                  <UtcTime value={made.frozen_at} />
                </td>
                <td>
                  <Link
                    to="/projects/$slug/inspection/$exportId/"
                    params={{ slug: project.slug, exportId: made.id }}
                  >
                    {kindText(made)}: {selectionText(made)}
                  </Link>
                  <br />
                  <span className="muted">{made.reason}</span>
                </td>
                <td>
                  <Badge muted={made.state !== "ready"}>{BUNDLE_EXPORT_STATE[made.state]}</Badge>
                  {made.state === "ready" && made.result && !complete(made.result) ? (
                    <>
                      {" "}
                      <Badge muted>Incomplete</Badge>
                    </>
                  ) : null}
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
              label="Show older inspection exports"
              onClick={() => void query.fetchNextPage()}
            >
              Show older
            </Button>
          </div>
        ) : null}
      </>
    ) : (
      <p className="muted">You haven’t asked for any here yet.</p>
    );
  }
  return (
    <section
      aria-labelledby="inspection-yours"
      className={query.data?.pages[0]?.items.length ? "card card-wide" : "card"}
    >
      <h2 className="section-title" id="inspection-yours">
        Yours
      </h2>
      {body}
    </section>
  );
}

/** One export's page at `/projects/$slug/inspection/$exportId/`. */
export function InspectionPage() {
  const project = useProject();
  const { exportId } = useParams({ from: "/projects/$slug/inspection/$exportId" });
  const found = useQuery(inspectionQuery(exportId));
  const made = found.data;
  const title = made ? `${kindText(made)}: ${selectionText(made)}` : "Inspection export";
  usePageTitle(`${title} · ${project.name}`);
  const back = (
    <p className="eyebrow">
      <Link to="/projects/$slug/inspection/" params={{ slug: project.slug }}>
        Inspection
      </Link>
    </p>
  );
  if (found.isError) {
    return (
      <>
        {back}
        <ProblemAlert problem={problemOf(found.error)} />
      </>
    );
  }
  if (!made) return <Loading label="Loading the inspection export…" />;
  return (
    <>
      {back}
      <h2>
        {title} <Badge muted={made.state !== "ready"}>{BUNDLE_EXPORT_STATE[made.state]}</Badge>
      </h2>
      {writing(made) ? (
        <Loading
          label={
            made.state === "queued"
              ? "Waiting its turn to be written…"
              : "Iki is writing it from the frozen revisions…"
          }
        />
      ) : null}
      {made.state === "failed" ? (
        <div className="alert alert-error" role="alert">
          <p>{made.error}</p>
        </div>
      ) : null}
      {made.state === "expired" ? (
        <p className="muted">It was deleted after its week. Ask for it again to get it.</p>
      ) : null}
      <div className="columns">
        <Summary made={made} />
        {made.state === "ready" && made.result ? (
          <>
            <Completeness result={made.result} />
            <Download made={made} />
            <Verify made={made} />
          </>
        ) : null}
        <Contents made={made} />
      </div>
    </>
  );
}

function Summary({ made }: { made: Inspection }) {
  return (
    <section aria-labelledby="inspection-asked" className="card">
      <h3 className="section-title" id="inspection-asked">
        What was asked for
      </h3>
      <dl className="summary">
        <dt>Export</dt>
        <dd>{kindText(made)}</dd>
        <dt>Picked</dt>
        <dd>
          {made.selected.length ? (
            <ul className="inspection-picked-list">
              {made.selected.map((r) => (
                <li key={r.id}>
                  <RecordLink record={r} />
                </li>
              ))}
            </ul>
          ) : (
            "Records you can no longer read"
          )}
        </dd>
        <dt>Why</dt>
        <dd>{made.reason}</dd>
        <dt>Frozen</dt>
        <dd>
          <UtcTime value={made.frozen_at} seconds />. Later changes, signatures and comments stay
          out.
        </dd>
      </dl>
    </section>
  );
}

function RecordLink({ record }: { record: Schemas["InspectionRecordOut"] }) {
  return (
    <>
      <Link
        to="/entities/$ref/revisions/$number/"
        params={{ ref: record.hrid, number: String(record.revision) }}
      >
        {record.hrid}, revision {record.revision}
      </Link>
      {record.title && record.title !== record.hrid ? (
        <span className="muted"> {record.title}</span>
      ) : null}
    </>
  );
}

function Completeness({ result }: { result: Schemas["InspectionResult"] }) {
  const omissions = Object.keys(result.omissions).sort();
  return (
    <section className="card" aria-labelledby="inspection-completeness">
      <h3 className="section-title" id="inspection-completeness">
        Completeness
      </h3>
      {complete(result) ? (
        <p>Nothing was withheld or left out.</p>
      ) : (
        <>
          <p>It’s incomplete, and says so on every copy:</p>
          <ul>
            {result.withheld ? (
              <li>
                {plural(result.withheld, "record or selection", "records or selections")} you
                couldn’t read {result.withheld === 1 ? "is" : "are"} withheld. The export doesn’t
                say which.
              </li>
            ) : null}
            {omissions.map((key) => (
              <li key={key}>{omissionText(key)}</li>
            ))}
          </ul>
        </>
      )}
      <p className="muted">
        It holds {plural(result.copies, "readable copy", "readable copies")} of{" "}
        {plural(result.records, "record", "records")}.
      </p>
    </section>
  );
}

function Download({ made }: { made: Inspection }) {
  return (
    <section className="card">
      <h3 className="section-title">Download</h3>
      <p className="actions">
        <a
          className={buttonClass("primary")}
          href={`/api/v1/inspection-exports/${made.id}/content`}
          download={made.file_name}
        >
          {made.kind === "copy" ? "Download PDF" : "Download pack"}
        </a>
      </p>
      <dl className="summary">
        <dt>File</dt>
        <dd className="inspection-file">
          {made.file_name}
          {made.size === null ? "" : `, ${formatSize(made.size)}`}
        </dd>
        <dt>SHA-256</dt>
        <dd>
          <CopyValue value={made.sha256} label="SHA-256" />
        </dd>
        {made.expires_at ? (
          <>
            <dt>Kept</dt>
            <dd>
              Deleted <RelativeTime value={made.expires_at} />, unless the project’s retention
              policy holds it.
            </dd>
          </>
        ) : null}
      </dl>
      <p className="muted">Each download is in the audit log.</p>
    </section>
  );
}

type Checked =
  | { state: "idle" }
  | { state: "checking"; name: string }
  | { state: "done"; name: string; sha256: string };

/** Checks a downloaded file in the browser, without sending it: its SHA-256 against the
 * one Iki recorded when it wrote it. A pack is also verified offline, with its key. */
function Verify({ made }: { made: Inspection }) {
  const id = useId();
  const [checked, setChecked] = useState<Checked>({ state: "idle" });
  const command = verifyCommand(made);
  return (
    <section className="card" aria-labelledby={`${id}-title`}>
      <h3 className="section-title" id={`${id}-title`}>
        Verify a download
      </h3>
      <div className="field">
        <label htmlFor={`${id}-file`}>Downloaded file</label>
        <input
          id={`${id}-file`}
          type="file"
          aria-describedby={`${id}-help`}
          onChange={(event) => {
            const chosen = event.target.files?.[0];
            event.target.value = "";
            if (!chosen) return;
            setChecked({ state: "checking", name: chosen.name });
            void sha256Of(chosen).then((sha256) => {
              setChecked({ state: "done", name: chosen.name, sha256 });
            });
          }}
        />
        <p className="field-help" id={`${id}-help`}>
          Iki checks it here, in your browser, against the SHA-256 it recorded when it wrote the
          export. Nothing is sent.
        </p>
      </div>
      <div role="status">
        {checked.state === "checking" ? <p>Checking {checked.name}…</p> : null}
        {checked.state === "done" && checked.sha256 === made.sha256 ? (
          <p>
            <Badge>Matches</Badge> {checked.name} is the file Iki wrote, unchanged.
          </p>
        ) : null}
        {checked.state === "done" && checked.sha256 !== made.sha256 ? (
          <p>
            <Badge muted>Doesn’t match</Badge> {checked.name} isn’t the file Iki wrote: its SHA-256
            is <code>{checked.sha256}</code>.
          </p>
        ) : null}
      </div>
      {command ? (
        <>
          <p>
            Anyone can verify the pack offline with Iki’s command line: its signature, every file in
            it against its checksum, and each electronic signature. This deployment signed it with
            the key below.
          </p>
          <CopyValue value={command} label="the verify command" />
        </>
      ) : null}
    </section>
  );
}

function Contents({ made }: { made: Inspection }) {
  if (made.state !== "ready") return null;
  return (
    <section className="card card-wide" aria-labelledby="inspection-contents">
      <h3 className="section-title" id="inspection-contents">
        What it holds
      </h3>
      {made.contents.length ? (
        <table className="table">
          <caption className="visually-hidden">Record revisions in the export</caption>
          <thead>
            <tr>
              <th scope="col">Record and revision</th>
            </tr>
          </thead>
          <tbody>
            {made.contents.map((r) => (
              <tr key={`${r.id}-${String(r.revision)}-${String(r.entry_revision ?? 0)}`}>
                <td>
                  <RecordLink record={r} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {made.unreadable ? (
        <p className="muted">
          It also holds {plural(made.unreadable, "revision", "revisions")} of records you can no
          longer read.
        </p>
      ) : null}
    </section>
  );
}
