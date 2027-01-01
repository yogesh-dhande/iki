/**
 * Where a search found its words in a notebook entry (ADR 0363): the passage around them,
 * with what matched marked, the block and section it's in, and a link that opens the entry
 * at the revision it was found in, on that block. What the entry says beside its document
 * is found too: a protocol step's deviation or skip opens on its step, an amendment's
 * reason on the amendment, a return's reason on the revision that returned it. The search
 * palette, a project's notebook and the records list show them alike.
 *
 * Every part of a passage is the server's plain text, shown as text: never as markup. Where
 * the text mentions a record, the passage says "record mention": it doesn't say which, as a
 * record's name is shown to each reader as they can open it.
 */

import type { Schemas } from "@ikisci/sdk";
import { Link } from "@tanstack/react-router";
import { Fragment, type ReactNode } from "react";

import type { EntityType } from "./entities";
import { blockKindLabel } from "./notebook";

export type NotebookMatch = Schemas["NotebookSearchMatchOut"];

/** A result table's cell, as a link names it: a row's ID is unique in its entry. */
export function cellAnchor(row: string, field: string): string {
  return `cell-${row}-${field}`;
}

/** Where an amendment's reason, and the reason a revision was made, show on its page. */
export const AMENDMENT_ANCHOR = "amendment";
export const REASON_ANCHOR = "revision-reason";

/** Where a match opens on its entry's revision page: its block, a captured value's cell, a
 * step's outcome on its step, or a reason the entry gives above its document. */
export function blockAnchor(match: NotebookMatch): string {
  if (match.row_id && match.field) return cellAnchor(match.row_id, match.field);
  if (match.block_id) return `block-${match.block_id}`;
  return match.note === "amendment" ? AMENDMENT_ANCHOR : REASON_ANCHOR;
}

/** Its address, for a link that's a plain href (the palette's options). */
export function matchHref(ref: string, match: NotebookMatch): string {
  return `/entities/${encodeURIComponent(ref)}/revisions/${String(match.revision)}/#${blockAnchor(match)}`;
}

/** A captured value's field, as its result's type labels it, else as the server names it. */
function fieldLabel(match: NotebookMatch, types: readonly EntityType[] | undefined): string {
  const type = types?.find((t) => t.name === match.result?.type);
  return type?.fields.find((f) => f.name === match.field)?.label ?? match.field ?? "";
}

/**
 * Where it is, in a phrase: "Text in “Day 1: transfection”", "Section “Day 1”", for a
 * captured value "Purity of SMP-000012, in a result table", or for what the entry says
 * beside its document "Deviation from a protocol step in “Lysis”".
 */
export function matchPlace(match: NotebookMatch, types?: readonly EntityType[]): string {
  const within = match.section ? ` in “${match.section}”` : "";
  switch (match.note) {
    case "deviation":
      return `Deviation from a protocol step${within}`;
    case "skip":
      return `Skipped protocol step${within}`;
    case "amendment":
      return "Reason for the amendment";
    case "return":
      return "Reason for returning it for correction";
    default:
      break;
  }
  if (match.result) {
    return `${fieldLabel(match, types)} of ${match.result.hrid}, in a result table${within}`;
  }
  const kind = blockKindLabel(match.block_kind ?? "");
  if (match.block_kind === "section") return match.section ? `${kind} “${match.section}”` : kind;
  return `${kind}${within}`;
}

/** The end of the text before a match, at most `length` long, from a word's start. */
export function leadIn(before: string, length: number): string {
  if (before.length <= length) return before;
  const cut = before.slice(-length);
  const word = cut.indexOf(" ");
  return `…${word >= 0 && word < cut.length - 1 ? cut.slice(word + 1) : cut}`;
}

/** What stands for a mention in a passage's text: an object replacement character. */
const MENTION = "\uFFFC";

/** A part of a passage as text, each mention in it said as a record mention. */
function passageText(text: string): ReactNode {
  if (!text.includes(MENTION)) return text;
  return text.split(MENTION).map((part, index) => (
    <Fragment key={index}>
      {index > 0 ? <span className="search-mention">record mention</span> : null}
      {part}
    </Fragment>
  ));
}

/**
 * The passage, its match marked: each part as text. `lead` shortens what comes before
 * the match, so the match shows where there's room for little.
 */
export function Passage({ match, lead }: { match: NotebookMatch; lead?: number }) {
  const excerpt = match.excerpt;
  if (!excerpt) return null;
  return (
    <span className="search-passage">
      {passageText(lead === undefined ? excerpt.before : leadIn(excerpt.before, lead))}
      <mark>{passageText(excerpt.match)}</mark>
      {passageText(excerpt.after)}
    </span>
  );
}

/**
 * One match, as a link to where it is: its place, then its passage. `compact`, for a
 * grid's one-line cell, shows the passage from just before the match, its place said to
 * screen readers and in the cell's whole text, which pointing at it shows.
 */
export function MatchLink({
  entry,
  match,
  types,
  compact = false,
}: {
  /** The entry's HRID. */
  entry: string;
  match: NotebookMatch;
  types?: readonly EntityType[] | undefined;
  compact?: boolean;
}) {
  return (
    <Link
      to="/entities/$ref/revisions/$number/"
      params={{ ref: entry, number: String(match.revision) }}
      hash={blockAnchor(match)}
      className="search-match"
    >
      <span className={compact ? "visually-hidden" : "search-match-place"}>
        {matchPlace(match, types)}, revision {match.revision}
        {compact ? ": " : ""}
      </span>
      {compact ? null : " "}
      <Passage match={match} {...(compact ? { lead: 24 } : {})} />
    </Link>
  );
}

/** Each match in an entry, in document order, as links. */
export function MatchList({
  entry,
  matches,
  types,
}: {
  entry: string;
  matches: readonly NotebookMatch[];
  types?: readonly EntityType[] | undefined;
}) {
  if (!matches.length) return null;
  return (
    <ul className="search-matches" aria-label={`Found in ${entry}`}>
      {/* A step's deviation can match twice, in what was done and in why: in order. */}
      {matches.map((m, i) => (
        <li key={`${String(i)}:${m.block_id ?? m.note ?? ""}:${m.row_id ?? ""}:${m.field ?? ""}`}>
          <MatchLink entry={entry} match={m} types={types} />
          {/* A captured value's result, as it was pinned, opens on its own too. */}
          {m.result ? (
            <>
              {" · "}
              <Link
                to="/entities/$ref/revisions/$number/"
                params={{ ref: m.result.hrid, number: String(m.result.revision) }}
                className="search-match search-match-result"
              >
                {m.result.hrid}, revision {m.result.revision}
              </Link>
            </>
          ) : null}
        </li>
      ))}
    </ul>
  );
}
