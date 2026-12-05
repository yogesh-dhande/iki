/**
 * A signed notebook entry's amendments (ADR 0361), wherever a version of one shows: on its
 * page, which says first of all whether it's the current conclusion and links the versions
 * it's chained to, both ways; on one of its revisions; as a search hit; and as the version a
 * run used. And starting an addendum to the current conclusion, with the reason for it.
 *
 * The words are the ones a QA reviewer checks: a released addendum "amends" the version it
 * corrects and that version is "superseded by" it; an addendum not yet signed and released
 * is "in review"; the last released version in the chain is "the current conclusion".
 */

import { isStale, unwrap } from "@ikisci/sdk";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useId, useState, type ReactNode } from "react";

import { iki, problemOf, projectQuery, useApiMutation } from "../api";
import {
  amendable,
  amendmentsQuery,
  amendsValue,
  linkedIds,
  standing,
  useVersionNames,
  useVersionNamesNow,
  versionText,
  type AmendmentChain,
  type AmendmentVersion,
  type VersionName,
} from "../amendments";
import { ENTITIES, type Entity } from "../entities";
import { changedProblem, useRevisioned, type IfMatch } from "../revisioned";
import { buttonClass, ConfirmDialog, TextField, useMessages } from "../ui";

/** The most a title can be. */
const TITLE_MAX = 200;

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
function ExactVersion({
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
function PendingVersion({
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

function hridOf(name: VersionName | undefined, fallback: string): string {
  return name?.hrid ?? fallback;
}

// --- On the entry's page ----------------------------------------------------------------

/**
 * Above everything else on an entry's page, or one of its revisions: whether this version
 * is the current conclusion, and if not, which is, then each version it's chained to. A
 * superseded version says so before anything it signed, so it can't be read as current.
 */
export function AmendmentStatus({ entity, at }: { entity: Entity; at?: number }) {
  const chain = useChain(entity);
  // Drawn once, with every version named, so nothing below it moves as names come.
  const names = useVersionNamesNow(linkedIds(chain, entity.id));
  names.set(entity.id, { hrid: entity.hrid, title: entity.title });
  const titleId = useId();
  const own = amendsValue(entity.values);
  if (!chain || (!chain.amends && !chain.amended_by && !chain.pending && !own)) return null;
  const where = standing(entity.id, chain);
  const name = (v: AmendmentVersion | null) => (v ? names.get(v.id) : undefined);
  const amends = chain.amends;
  const by = chain.amended_by;
  const pending = chain.pending;
  const current = chain.current;
  const currentIsSelf = current?.id === entity.id;
  const reason = chain.reason ?? (amends ? own?.reason : undefined);
  const writing = entity.can.edit && !entity.locked && !entity.archived;

  const heading =
    where === "superseded"
      ? `Superseded by ${hridOf(name(by), "a later addendum")}`
      : where === "current"
        ? pending
          ? "The current conclusion, with an addendum in review"
          : "The current conclusion"
        : "An addendum in review: not the current conclusion";

  const facts: [string, ReactNode][] = [];
  if (amends) facts.push(["Amends", <ExactVersion version={amends} name={name(amends)} />]);
  else if (own) facts.push(["Amends", <span className="muted">An entry you can’t open</span>]);
  if (reason) facts.push(["Reason for the amendment", <q>{reason}</q>]);
  if (by) facts.push(["Superseded by", <ExactVersion version={by} name={name(by)} />]);
  if (pending) {
    facts.push(["Addendum in review", <PendingVersion version={pending} name={name(pending)} />]);
  }
  if (
    current &&
    !(where === "superseded" && current.id === by?.id && current.revision === by.revision)
  ) {
    facts.push([
      "Current conclusion",
      <ExactVersion version={current} name={name(current)} self={currentIsSelf} />,
    ]);
  } else if (!current) {
    facts.push(["Current conclusion", <span className="muted">An entry you can’t open</span>]);
  }

  const currentName = current ? hridOf(name(current), "the current conclusion") : undefined;
  return (
    <div
      className={
        where === "current"
          ? "alert alert-info amendment-status"
          : "alert alert-warning amendment-status"
      }
      role="note"
      aria-labelledby={titleId}
    >
      <h2 className="alert-title" id={titleId}>
        {heading}
      </h2>
      {where === "superseded" ? (
        <p>
          <strong>This version isn’t the current conclusion.</strong> {entity.hrid} was signed and
          released, and {hridOf(name(by), "a later addendum")} amends it
          {current && by && current.id !== by.id
            ? `; ${hridOf(name(by), "that addendum")} has since been superseded too`
            : ""}
          . The current conclusion is {currentName ?? "an entry you can’t open"}
          {current ? `, revision ${String(current.revision)}` : ""}. What’s below is kept exactly as
          it was signed, with its own signatures.
        </p>
      ) : where === "current" ? (
        <p>
          {entity.hrid} is the current signed conclusion
          {at !== undefined && at === current?.revision
            ? `, as released at this revision, ${String(at)}`
            : current && at !== undefined
              ? `, as released at revision ${String(current.revision)}`
              : ""}
          .
          {amends
            ? ` It amends ${hridOf(name(amends), "an earlier entry")}, revision ${String(amends.revision)}, which it supersedes.`
            : ""}
          {pending
            ? ` ${hridOf(name(pending), "An addendum")} amends it and is in review: until that addendum is signed and released, ${entity.hrid} stays the current conclusion.`
            : ""}
        </p>
      ) : (
        <p>
          <strong>{entity.hrid} isn’t the current conclusion yet.</strong>{" "}
          {amends
            ? `It amends ${hridOf(name(amends), "an earlier entry")}, revision ${String(amends.revision)}, and is signed under the same review procedure. `
            : "It amends an entry you can’t open, and is signed under that entry’s review procedure. "}
          It becomes the current conclusion once it’s signed and released
          {currentName
            ? `; until then, the current conclusion is ${currentName}, revision ${String(current?.revision ?? "")}`
            : ""}
          .
          {writing
            ? " Write what changed and the corrected conclusion in the entry, then sign it."
            : ""}
        </p>
      )}
      <dl className="rail-facts amendment-facts" aria-label="Amendment chain">
        {facts.map(([label, value]) => (
          <div key={label} className="amendment-fact">
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {where !== "current" && current && !currentIsSelf ? (
        <p className="actions">
          <Link
            className={buttonClass("primary")}
            to="/entities/$ref/"
            params={{ ref: hridOf(name(current), current.id) }}
          >
            Open the current conclusion, {currentName}
          </Link>
        </p>
      ) : null}
    </div>
  );
}

/** Starts an addendum to the released entry the person read: a new entry, amending that
 * exact revision, with the reason for it, reviewed and signed under the entry's procedure. */
export function StartAddendumDialog({ entity, onClose }: { entity: Entity; onClose: () => void }) {
  const [title, setTitle] = useState(() =>
    `Addendum to ${entity.hrid}: ${entity.title}`.slice(0, TITLE_MAX),
  );
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState<{ title?: boolean; reason?: boolean }>({});
  const navigate = useNavigate();
  const { say } = useMessages();
  const start = useApiMutation(
    async ({ header, title, reason }: { header: IfMatch; title: string; reason: string }) =>
      unwrap(
        await iki.POST("/api/v1/notebook-entries/{ref}/amendments", {
          params: { path: { ref: entity.id }, header },
          body: { title, reason },
        }),
      ),
  );
  // From the revision they read: one signed or amended meanwhile is refused (ADR 0300).
  const rev = useRevisioned(entity, { error: start.error, refresh: ENTITIES });
  const project = entity.owner_project?.name ?? "its project";
  const problem = rev.changed
    ? changedProblem(
        `${entity.hrid} changed while this was open. The page now shows it as it is: check it, then start the addendum again.`,
      )
    : start.error && !isStale(start.error)
      ? problemOf(start.error)
      : undefined;
  return (
    <ConfirmDialog
      isOpen
      title={`Amend ${entity.hrid} with a signed addendum`}
      confirmLabel="Start the addendum"
      confirmVariant="primary"
      busy={start.isPending || rev.rereading}
      problem={problem}
      onCancel={onClose}
      onConfirm={() => {
        const shown = { title: title.trim(), reason: reason.trim() };
        if (!shown.title || !shown.reason) {
          setMissing({ title: !shown.title, reason: !shown.reason });
          return;
        }
        rev.submit((header, read) => {
          start.mutate(
            { header, ...shown },
            {
              onSuccess: (made) => {
                onClose();
                // Said on the addendum's page, where it's written and signed.
                void navigate({ to: "/entities/$ref/", params: { ref: made.hrid } }).then(() => {
                  say(
                    `Started ${made.hrid}, an addendum to ${read.hrid}, revision ${String(read.revision)}.`,
                  );
                });
              },
            },
          );
        });
      }}
    >
      <p>
        {entity.hrid}, revision {rev.read.revision}, stays exactly as it was signed, with its
        signatures. The addendum is a new entry in {project}: in it you write what changed and the
        corrected conclusion. It’s reviewed and signed under the same procedure as {entity.hrid},
        with fresh signatures.
      </p>
      <p>
        Once the addendum is signed and released, it’s the current conclusion, and {entity.hrid} is
        shown as superseded by it. Until then, {entity.hrid} stays the current conclusion.
      </p>
      <TextField
        label="Addendum title"
        value={title}
        onChange={(value) => {
          setTitle(value);
          setMissing((m) => ({ ...m, title: false }));
        }}
        error={missing.title ? "Give the addendum a title." : undefined}
        maxLength={TITLE_MAX}
      />
      <TextField
        label="Reason for the amendment"
        value={reason}
        onChange={(value) => {
          setReason(value);
          setMissing((m) => ({ ...m, reason: false }));
        }}
        error={missing.reason ? "Say why the signed conclusion needs amending." : undefined}
        maxLength={2000}
        multiline
        help="What was wrong in the signed version. It’s part of what the addendum’s signers sign, and it can’t be changed."
      />
    </ConfirmDialog>
  );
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
