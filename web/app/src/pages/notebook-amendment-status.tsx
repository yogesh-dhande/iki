/**
 * What a signed notebook entry's page says first of all (ADR 0361): whether this version is
 * the current conclusion, and the versions it's chained to, both ways. Loaded with a notebook
 * entry's page, not with every record's.
 */

import { Link } from "@tanstack/react-router";
import { useId, type ReactNode } from "react";

import {
  amendsValue,
  linkedIds,
  standing,
  useVersionNamesNow,
  type AmendmentVersion,
} from "../amendments";
import { type Entity } from "../entities";
import { AMENDMENT_ANCHOR } from "../notebook-matches";
import { buttonClass } from "../ui";
import { ExactVersion, hridOf, PendingVersion, useChain } from "./notebook-amendments";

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
      // What a search for an amendment's reason opens on (notebook-matches.tsx).
      id={AMENDMENT_ANCHOR}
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

export default AmendmentStatus;
