/**
 * A signed notebook entry's amendments (ADR 0361), wherever a version of one shows: on its
 * page, which says first of all whether it's the current conclusion and links the versions
 * it's chained to, both ways; on one of its revisions; as a search hit; and as the version a
 * run used. Saying where a version stands on its page is in `notebook-amendment-status`, and
 * starting an addendum in `notebook-addendum`: each loaded only when it shows.
 *
 * The words are the ones a QA reviewer checks: a released addendum "amends" the version it
 * corrects and that version is "superseded by" it; an addendum not yet signed and released
 * is "in review"; the last released version in the chain is "the current conclusion".
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";

import { projectQuery } from "../api";
import {
  amendable,
  amendmentsQuery,
  amendsValue,
  linkedIds,
  standing,
  useVersionNames,
  versionText,
  type AmendmentChain,
  type AmendmentVersion,
  type VersionName,
} from "../amendments";
import { type Entity } from "../entities";

/** An entry's links: as its read gives them for one in a chain, or else read, for a locked
 * entry that may be the released conclusion, or an addendum whose links the reader can't
 * open. Undefined while they're read; null for an entry with none, or when they can't be. */
export function useChain(entity: Entity): AmendmentChain | null | undefined {
  const given = entity.amendment_chain ?? null;
  const addendum = amendsValue(entity.values) !== undefined;
  const ask =
    !given && !entity.archived && (addendum || (entity.locked && entity.owner_project !== null));
  // A failed read isn't asked again as each part of the page that wants it is drawn.
  const read = useQuery({ ...amendmentsQuery(entity.id), enabled: ask, retryOnMount: false });
  if (given) return given;
  if (!ask || read.isError) return null;
  return read.data;
}

/**
 * Whether this person can start an addendum to the entry now, as the server would let them
 * (ADR 0361): it's the current released conclusion, none is in review, and they edit in
 * its project. A locked record isn't editable as itself, so its project says whether they
 * edit there. Undefined while that's worked out.
 */
export function useAmendable(entity: Entity): boolean | undefined {
  const chain = useChain(entity);
  const candidate =
    entity.locked &&
    !entity.archived &&
    entity.owner_project !== null &&
    amendable(entity.id, chain);
  const project = useQuery({
    ...projectQuery(entity.owner_project?.slug ?? ""),
    enabled: candidate,
    retryOnMount: false,
  });
  if (chain === undefined) return undefined;
  if (!candidate || project.isError) return false;
  if (!project.data) return undefined;
  return project.data.can.edit && !project.data.archived;
}

// --- Links to exact versions ------------------------------------------------------------

/** A version at its exact revision: "NBK-000012 · Corrected thermal shift, revision 5". */
export function ExactVersion({
  version,
  name,
  self,
  short,
}: {
  version: AmendmentVersion;
  name: VersionName | undefined;
  /** It's the version whose page this is. */
  self?: boolean;
  /** By its HRID alone, as a line in a list has room for. */
  short?: boolean;
}) {
  const text = self ? "This entry" : short ? (name?.hrid ?? "an entry") : versionText(name);
  return (
    <Link
      to="/entities/$ref/revisions/$number/"
      params={{ ref: name?.hrid ?? version.id, number: String(version.revision) }}
    >
      {text}, revision {version.revision}
    </Link>
  );
}

/** An addendum still in review, as it is now: it has no signed release to point to yet. */
export function PendingVersion({
  version,
  name,
  short,
}: {
  version: AmendmentVersion;
  name: VersionName | undefined;
  short?: boolean;
}) {
  return (
    <Link to="/entities/$ref/" params={{ ref: name?.hrid ?? version.id }}>
      {short ? (name?.hrid ?? "an addendum") : versionText(name, "An addendum")}
    </Link>
  );
}

export function hridOf(name: VersionName | undefined, fallback: string): string {
  return name?.hrid ?? fallback;
}
// --- In lists and search ----------------------------------------------------------------

/**
 * Under a search hit or a list row for a version in a chain: whether a newer released
 * conclusion supersedes it, with both exact revisions linked, the hit's and the current
 * one's, or that an addendum to it is in review. The hit itself keeps its own text.
 */
export function AmendmentHit({
  id,
  revision,
  chain,
  known,
}: {
  id: string;
  /** The hit's own revision: the one whose text it matched. */
  revision: number;
  chain: AmendmentChain | null | undefined;
  /** Rows the list has already, named without reading them again. */
  known?: ReadonlyMap<string, VersionName>;
}) {
  const names = useVersionNames(linkedIds(chain, id), known);
  if (!chain) return null;
  const where = standing(id, chain);
  const name = (v: AmendmentVersion | null) => (v ? names.get(v.id) : undefined);
  const current = chain.current;
  if (where === "superseded") {
    return (
      <span className="amendment-hit" role="group" aria-label="Superseded">
        <span className="state-pill state-pill-warning">Superseded</span>{" "}
        <span>
          This hit is{" "}
          <Link
            to="/entities/$ref/revisions/$number/"
            params={{ ref: id, number: String(revision) }}
          >
            revision {revision}
          </Link>
          {current ? (
            <>
              . The current conclusion is{" "}
              <ExactVersion version={current} name={name(current)} short />
            </>
          ) : null}
          .
        </span>
      </span>
    );
  }
  if (where === "unreleased") {
    return (
      <span className="amendment-hit" role="group" aria-label="Addendum in review">
        <span className="state-pill state-pill-muted">Addendum in review</span>{" "}
        <span>
          Not the current conclusion yet
          {current ? (
            <>
              : that’s <ExactVersion version={current} name={name(current)} short />
            </>
          ) : null}
          .
        </span>
      </span>
    );
  }
  if (!chain.amends && !chain.pending) return null;
  return (
    <span className="amendment-hit" role="group" aria-label="Current conclusion">
      <span className="state-pill">Current conclusion</span>{" "}
      <span>
        {chain.amends ? (
          <>
            Amends <ExactVersion version={chain.amends} name={name(chain.amends)} short />.
          </>
        ) : null}
        {chain.amends && chain.pending ? " " : null}
        {chain.pending ? (
          <>
            An addendum to it is in review:{" "}
            <PendingVersion version={chain.pending} name={name(chain.pending)} short />.
          </>
        ) : null}
      </span>
    </span>
  );
}

/** In a grid's row, where there's room for a word: a superseded hit links the current
 * conclusion's exact revision, an addendum in review says so. Nothing is read for it. */
export function AmendmentPill({
  id,
  chain,
}: {
  id: string;
  chain: AmendmentChain | null | undefined;
}) {
  if (!chain) return null;
  const where = standing(id, chain);
  const current = chain.current;
  if (where === "superseded" && current) {
    return (
      <Link
        className="state-pill state-pill-warning amendment-pill"
        to="/entities/$ref/revisions/$number/"
        params={{ ref: current.id, number: String(current.revision) }}
        aria-label={`Superseded: open the current conclusion, revision ${String(current.revision)}`}
      >
        Superseded
      </Link>
    );
  }
  if (where === "unreleased") {
    return <span className="state-pill state-pill-muted amendment-pill">Addendum in review</span>;
  }
  return null;
}

/** The words an `AmendmentPill` shows, for measuring a column. */
export function amendmentPillText(id: string, chain: AmendmentChain | null | undefined): string {
  if (!chain) return "";
  const where = standing(id, chain);
  return where === "superseded" && chain.current
    ? "Superseded"
    : where === "unreleased"
      ? "Addendum in review"
      : "";
}

// --- The version a run used ---------------------------------------------------------------

/**
 * Beside a run's input, or a record it read, at the exact revision it used, which never
 * changes: when that's a notebook entry with readable amendments, the current conclusion
 * as it is today, and any addendum to it in review. Nothing for a record in no chain.
 */
export function UsedVersionNote({
  entity,
  revision,
  chain,
}: {
  /** The ID of the entry used, which its chain's links are compared with. */
  entity: string;
  /** The revision used. */
  revision: number;
  chain: AmendmentChain | null | undefined;
}) {
  const names = useVersionNames(linkedIds(chain));
  if (!chain) return null;
  const current = chain.current;
  const name = (v: AmendmentVersion) => names.get(v.id);
  const where = standing(entity, chain);
  const used =
    current?.id === entity && current.revision === revision
      ? "The version used is the current conclusion."
      : where === "superseded"
        ? "The version used is superseded."
        : where === "unreleased"
          ? "The version used is an addendum that isn’t released."
          : null;
  return (
    <span className="amendment-used">
      {used}
      {current && !(current.id === entity && current.revision === revision) ? (
        <>
          {used ? " " : ""}The current conclusion is{" "}
          <ExactVersion version={current} name={name(current)} short />.
        </>
      ) : null}
      {chain.pending ? (
        <>
          {" "}
          An addendum to it is in review:{" "}
          <PendingVersion version={chain.pending} name={name(chain.pending)} short />.
        </>
      ) : null}
    </span>
  );
}

/** The exact revision a run used, which its page opens: never the record as it is now. */
export function UsedRevision({ hrid, revision }: { hrid: string; revision: number | null }) {
  if (revision === null) return <>a revision that wasn’t recorded</>;
  return (
    <Link to="/entities/$ref/revisions/$number/" params={{ ref: hrid, number: String(revision) }}>
      revision {revision}
    </Link>
  );
}
