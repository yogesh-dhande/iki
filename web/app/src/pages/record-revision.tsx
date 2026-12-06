/**
 * A record, or a registry entry, as it was at one of its revisions, read only (ADR 0189):
 * what a witness opens from the evidence they sign, and what an audit trail's row opens.
 * It's what the revision API gives the person, as the trail shows a revision: who made it,
 * how, when and why, its signatures and holds, then every value it had, then what it
 * changed. It says plainly that it isn't the record as it is now, and links to that and
 * to the revision as JSON.
 */

import type { Schemas } from "@ikisci/sdk";
import { useQuery, useSuspenseQuery } from "@tanstack/react-query";
import { Link, useParams, useRouterState } from "@tanstack/react-router";
import { useEffect, useId, useMemo, useState, type ReactNode } from "react";

import { meQuery, problemOf } from "../api";
import {
  apiRef,
  personName,
  recordSearch,
  revisionQuery,
  typesQuery,
  type Entity,
  type EntityType,
  type RevisionDetail,
} from "../entities";
import { usePageTitle } from "../layout";
import { TopBar } from "../page-top";
import { entryQuery, entryRevisionQuery, type Entry } from "../registries";
import { RevisionFacts, revisionTitle } from "./revision-facts";
import { ChangesTable } from "./revision-changes";
import { ExportButton } from "./entity-export";
import { useEntity, useRecordAddress } from "./entity-header";
import { InspectionDialog } from "./inspection-dialog";
import { Value } from "./entity-value";
import { NotFound } from "./errors";
import { UtcTime } from "./revision-text";
import { NotebookDocument } from "./notebook-document";
import { WithReferences } from "./notebook-mention";
import { lazyPart } from "../lazy-part";
import {
  isNotebookType,
  protocolRunQuery,
  recentRevisionsQuery,
  stepOutcomes,
  type ServerBlock,
} from "../notebook";
import { AMENDMENT_ANCHOR, REASON_ANCHOR } from "../notebook-matches";
import { outcomesOf } from "./notebook-run";
import { Button, buttonClass, Loading, PageHeader, PageTitle, ProblemAlert } from "../ui";

/** Where a signed entry stands (ADR 0361): loaded only for a notebook entry's revision. */
const AmendmentStatus = lazyPart(
  () => import("./notebook-amendment-status").then((m) => m.AmendmentStatus),
  "Whether this is the current version couldn’t load.",
);
/** A revision's number from its address: a whole number from 1, or null. */
export function revisionNumber(param: string): number | null {
  return /^[1-9][0-9]{0,14}$/.test(param) ? Number(param) : null;
}

/** The record at `/entities/$ref/revisions/$number/`. */
export function RecordRevision() {
  const { entity, type, page } = useEntity();
  const { number } = useParams({ from: "/entities/$ref/revisions/$number" });
  const n = revisionNumber(number);
  if (n === null) return <NotFound />;
  return (
    <RecordAt entity={entity} type={type} number={n} signatures={page.signatures.signatures} />
  );
}

function RecordAt({
  entity,
  type,
  number,
  signatures,
}: {
  entity: Entity;
  type: EntityType | undefined;
  number: number;
  signatures: Schemas["SignatureOut"][];
}) {
  const { search: address } = useRecordAddress();
  const [inspecting, setInspecting] = useState(false);
  const inspectFrom = address.project ?? entity.owner_project?.slug;
  const detail = useQuery(revisionQuery(apiRef(entity), number));
  // Named as it was then, never by what it's called now.
  const then = detail.data?.title;
  usePageTitle(
    then && then !== entity.hrid
      ? `Revision ${String(number)} of ${then} (${entity.hrid})`
      : `Revision ${String(number)} of ${entity.hrid}`,
  );
  const search = recordSearch(entity);
  const project = entity.owner_project;
  const entry = entity.entry;
  return (
    <>
      <TopBar
        crumbs={[
          <Link to="/entities/">Entities</Link>,
          <Link to="/entities/types/$/" params={{ _splat: entity.type }} search={{}}>
            {type?.label_plural ?? type?.label ?? entity.type}
          </Link>,
          <Link to="/entities/$ref/" params={{ ref: entity.hrid }} search={search}>
            {entity.hrid}
          </Link>,
          `Revision ${String(number)}`,
        ]}
      />
      <div className="record-heading">
        <div className="record-title">
          <PageTitle>
            Revision {number} of {entity.hrid}
          </PageTitle>
        </div>
        <p className="record-meta">
          {type?.label ?? <code>{entity.type}</code>}
          {project ? ` · ${project.name}` : null}
        </p>
      </div>
      <PastNote
        what={entity.hrid}
        number={number}
        latest={entity.revision}
        detail={detail.data}
        current={
          <>
            <Link
              className={buttonClass("primary")}
              to="/entities/$ref/"
              params={{ ref: entity.hrid }}
              search={search}
            >
              Open {entity.hrid} as it is now
            </Link>
            {inspectFrom ? (
              <Button
                onClick={() => {
                  setInspecting(true);
                }}
              >
                Export for inspection
              </Button>
            ) : null}
          </>
        }
        json={`/api/v1/entities/${entity.id}/revisions/${String(number)}`}
      />
      {/* A signed entry's revision says too whether the entry is the current conclusion. */}
      {isNotebookType(type) ? <AmendmentStatus entity={entity} at={number} /> : null}
      <FoundOnPage />
      {inspectFrom && inspecting ? (
        <InspectionDialog
          entity={entity}
          project={inspectFrom}
          signatures={signatures}
          revision={number}
          isOpen
          onClose={() => {
            setInspecting(false);
          }}
        />
      ) : null}
      {detail.error ? <ProblemAlert problem={problemOf(detail.error)} /> : null}
      {detail.isPending ? <Loading label={`Loading revision ${String(number)}…`} /> : null}
      {detail.data ? (
        <RevisionBody
          detail={detail.data}
          type={type}
          owner={project}
          entity={entity}
          actions={
            <ExportButton
              entity={entity}
              type={type}
              revision={number}
              change={
                detail.data.state
                  ? { field: detail.data.state.field.name, to: detail.data.state.to.name }
                  : null
              }
            />
          }
          note={
            entry ? (
              <p className="muted">
                These are {project?.name ?? "this project"}’s record’s values. The values every
                project with it shares are registry entry {entry.hrid}’s, in{" "}
                <Link to="/entries/$ref/" params={{ ref: entry.hrid }}>
                  the entry’s own revisions
                </Link>
                .
              </p>
            ) : null
          }
        />
      ) : null}
    </>
  );
}

/** The registry entry at `/entries/$ref/revisions/$number/`. */
export function EntryRevision() {
  const { ref, number } = useParams({ from: "/entries/$ref/revisions/$number" });
  const entry = useSuspenseQuery(entryQuery(ref)).data;
  const types = useSuspenseQuery(typesQuery).data;
  const n = revisionNumber(number);
  if (n === null) return <NotFound />;
  return <EntryAt entry={entry} type={types.find((t) => t.name === entry.type)} number={n} />;
}

function EntryAt({
  entry,
  type,
  number,
}: {
  entry: Entry;
  type: EntityType | undefined;
  number: number;
}) {
  usePageTitle(`Revision ${String(number)} of ${entry.hrid}`);
  const detail = useQuery(entryRevisionQuery(entry.id, number));
  return (
    <>
      <PageHeader
        crumbs={[
          <Link to="/entries/$ref/" params={{ ref: entry.hrid }}>
            {entry.hrid}
          </Link>,
          `Revision ${String(number)}`,
        ]}
        title={`Revision ${String(number)} of ${entry.hrid}`}
        description={
          <>
            {type?.label ?? entry.type} · {entry.registry.name}
            {type?.lab_list ? " list" : " registry"}
          </>
        }
      />
      <PastNote
        what={entry.hrid}
        number={number}
        latest={entry.revision}
        detail={detail.data}
        current={
          <Link className={buttonClass("primary")} to="/entries/$ref/" params={{ ref: entry.hrid }}>
            Open {entry.hrid} as it is now
          </Link>
        }
        json={`/api/v1/entries/${entry.id}/revisions/${String(number)}`}
      />
      {detail.error ? <ProblemAlert problem={problemOf(detail.error)} /> : null}
      {detail.isPending ? <Loading label={`Loading revision ${String(number)}…`} /> : null}
      {detail.data ? (
        <RevisionBody
          detail={detail.data}
          type={type}
          owner={null}
          entity={undefined}
          note={
            <p className="muted">
              Every project with {entry.hrid} had these. Each project’s own values are in its
              record.
            </p>
          }
        />
      ) : null}
    </>
  );
}

/** What says, above all else, that this is a past revision, not the record as it is now. */
function PastNote({
  what,
  number,
  latest,
  detail,
  current,
  json,
}: {
  what: string;
  number: number;
  /** The revision it's at now. */
  latest: number;
  detail: RevisionDetail | undefined;
  current: ReactNode;
  json: string;
}) {
  const saved = detail?.created_at;
  const later = latest - number;
  return (
    <div className="alert alert-warning" role="note" aria-label="A past revision">
      <p>
        <strong>
          You’re reading revision {number} of {what}
          {later === 0 ? ", its latest," : ""} as it was
          {saved ? (
            <>
              {" "}
              saved on <UtcTime value={saved} />
            </>
          ) : null}
          .
        </strong>{" "}
        Nothing on this page can be changed.
        {later > 0
          ? ` It’s at revision ${String(latest)} now: ${String(later)} ${later === 1 ? "revision" : "revisions"} later.`
          : ""}
      </p>
      <p className="actions">
        {current}
        <a className={buttonClass()} href={json}>
          Revision {number} as JSON
        </a>
      </p>
    </div>
  );
}

/** A revision as the trail tells it, every value it had, and what it changed. */
function RevisionBody({
  detail,
  type,
  owner,
  entity,
  actions,
  note,
}: {
  detail: RevisionDetail;
  type: EntityType | undefined;
  /** Whose records its references open: the record's project's. */
  owner: { slug: string } | null | undefined;
  /** The record, whose signatures set its states: none for a registry entry. */
  entity: Entity | undefined;
  actions?: ReactNode;
  note: ReactNode;
}) {
  const ids = useId();
  const labels = new Map((type?.fields ?? []).map((f) => [f.name, f.label]));
  const number = String(detail.number);
  return (
    <>
      <section className="card" aria-labelledby={`${ids}-about`}>
        <div className="trail-title">
          <h2 className="section-title" id={`${ids}-about`}>
            Revision {number}: {revisionTitle(detail, labels, detail.entry)}
          </h2>
          {actions ? <span className="trail-actions">{actions}</span> : null}
        </div>
        <RevisionFacts entity={entity} revision={detail} labels={labels} reasonId={REASON_ANCHOR} />
      </section>
      <section className="card record-section" aria-labelledby={`${ids}-values`}>
        <div className="section-head">
          <h2 className="section-title" id={`${ids}-values`}>
            Values at revision {number}
          </h2>
          {note}
        </div>
        <RevisionValues detail={detail} type={type} owner={owner} entryId={entity?.id} />
      </section>
      <section className="card" aria-labelledby={`${ids}-changes`}>
        <h2 className="section-title" id={`${ids}-changes`}>
          What revision {number} changed
        </h2>
        <ChangesTable
          detail={detail}
          type={type}
          owner={owner}
          {...(entity ? { entryId: entity.id } : {})}
        />
      </section>
    </>
  );
}

/** The anchors a search match's link names, beside a block's and a cell's. */
const NOTED = new Set([AMENDMENT_ANCHOR, REASON_ANCHOR]);

/**
 * What a link names, as a search match opens it (notebook-matches.tsx): a block
 * (#block-…), a captured value's cell in a result table (#cell-…), an amendment's reason
 * (#amendment) or the reason the revision was made (#revision-reason). Once it's shown,
 * it's scrolled to the middle of the screen, focused, and marked as the one found, its
 * block too, each time the link is followed. What's drawn later, as the amendment is once
 * its chain is read, is waited for.
 */
function FoundOnPage() {
  const hash = useRouterState({ select: (state) => state.location.hash });
  useEffect(() => {
    if (!hash.startsWith("block-") && !hash.startsWith("cell-") && !NOTED.has(hash)) return;
    const show = (): boolean => {
      const found = document.getElementById(hash);
      if (!found) return false;
      for (const was of document.querySelectorAll(
        ".nb-block-found, .nb-cell-found, .search-found",
      )) {
        was.classList.remove("nb-block-found", "nb-cell-found", "search-found");
      }
      if (NOTED.has(hash)) found.classList.add("search-found");
      else found.closest(".nb-block")?.classList.add("nb-block-found");
      if (hash.startsWith("cell-")) {
        found.classList.add("nb-cell-found");
        found.closest("tr")?.classList.add("nb-cell-found");
      }
      found.tabIndex = -1;
      found.scrollIntoView({ block: "center" });
      found.focus({ preventScroll: true });
      return true;
    };
    if (show()) return;
    const watching = new MutationObserver(() => {
      if (show()) watching.disconnect();
    });
    watching.observe(document.body, { childList: true, subtree: true });
    return () => {
      watching.disconnect();
    };
  }, [hash]);
  return null;
}

/** A run entry's protocol steps' outcomes as they were at revision `number`, by the step's
 * block, each naming who recorded it: as the entry's page shows them now. */
function useOutcomesAt(entryId: string, number: number, body: readonly ServerBlock[]) {
  const steps = Boolean(entryId) && body.some((b) => b.kind === "step");
  const run = useQuery({ ...protocolRunQuery(entryId, number), enabled: steps }).data;
  const revisions = useQuery({ ...recentRevisionsQuery(entryId), enabled: Boolean(run) }).data;
  const me = useQuery({ ...meQuery, enabled: Boolean(run) }).data;
  return useMemo(() => {
    if (!run) return undefined;
    const names = new Map<string, string>();
    for (const r of revisions?.items ?? []) if (r.user) names.set(r.user.id, personName(r.user));
    if (me) names.set(me.id, "you");
    return outcomesOf({ ...run, steps: [...stepOutcomes(body, run.steps).values()] }, names);
  }, [run, revisions, me, body]);
}

/** Every value it had: the type's fields, then any since removed, as history keeps them. */
function RevisionValues({
  detail,
  type,
  owner,
  entryId,
}: {
  entryId: string | undefined;
  detail: RevisionDetail;
  type: EntityType | undefined;
  owner: { slug: string } | null | undefined;
}) {
  const values = detail.values;
  // A notebook entry's document reads as a document, beside its other values (ADR 0335).
  const notebook = isNotebookType(type);
  const body = useMemo(
    () => (notebook ? ((values["body"] ?? []) as ServerBlock[]) : []),
    [notebook, values],
  );
  const outcomes = useOutcomesAt(notebook ? (entryId ?? "") : "", detail.number, body);
  const known = (type?.fields ?? []).filter(
    (f) => f.name in values && !(notebook && f.name === "body"),
  );
  const names = new Set(known.map((f) => f.name));
  const removed = Object.keys(values).filter((n) => !names.has(n) && values[n] != null);
  const set = known.filter((f) => values[f.name] != null);
  const unset = known.filter((f) => values[f.name] == null);
  const shown = { ...detail, owner_project: owner ?? null };
  return (
    <>
      {set.length + removed.length === 0 ? (
        <p className="muted field-rows-empty">No values were set.</p>
      ) : null}
      <dl className="field-rows">
        {set.map((f) => (
          <div key={f.name} className="field-row">
            <dt>{f.label}</dt>
            <dd>
              <div className="field-value">
                <Value field={f} value={values[f.name]} entity={shown} values={values} />
              </div>
            </dd>
          </div>
        ))}
        {removed.map((name) => (
          <div key={name} className="field-row">
            <dt>
              <code>{name}</code>
              <span className="cell-meta">No longer one of its type’s fields</span>
            </dt>
            <dd>
              <div className="field-value">
                {/* Scrolled sideways when it's wide: so reachable from the keyboard. */}
                {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a scrollable region */}
                <pre className="code" tabIndex={0} role="region" aria-label={`${name} as JSON`}>
                  <code>{JSON.stringify(values[name], null, 2)}</code>
                </pre>
              </div>
            </dd>
          </div>
        ))}
      </dl>
      {unset.length ? (
        <p className="muted field-rows-unset">Not set: {unset.map((f) => f.label).join(", ")}.</p>
      ) : null}
      {notebook ? (
        <div className="nb-revision-body">
          <h3 className="section-title">The entry</h3>
          <WithReferences
            entryId={entryId ?? ""}
            document={{ revision: detail.number }}
            body={body}
          >
            <NotebookDocument
              body={body}
              fileContext={
                entryId ? { entry: entryId, draft: false, revision: detail.number } : undefined
              }
              {...(outcomes ? { outcomes } : {})}
            />
          </WithReferences>
        </div>
      ) : null}
    </>
  );
}
