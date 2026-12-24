/**
 * When a change to a record needs the person's reason (ADR 0392), and what the forms say
 * about it. A record in a regulated project, whatever its type, or reviewed under a regulated
 * flow needs one to change or clear a saved value, and to archive or restore it. Filling an empty field doesn't, nor does adding to a
 * list that keeps every saved item, unchanged and in order. In any flow, a change that
 * lapses a signature given on the record's revision needs one, as does a change after its
 * lock was lifted: an addition too. The server checks again when it saves, since someone can
 * sign meanwhile.
 */

import type { Problem, Schemas } from "@ikisci/sdk";

import { type Entity, type FieldDef } from "./entities";
import { itemsToStore, same, type Draft, type Read, type Schemaed } from "./entity-values";
import { listed } from "./requests";

/** Why a change needs a reason: it lapses a pending signature, it changes a saved value
 * of a regulated record, or the record was reopened after a lock. `unknown` is a change
 * Iki refused for want of one, where what the page read doesn't say why. */
export type ChangeReason = "lapse" | "correction" | "reopened" | "unknown";

/** What a record says about the reasons its changes need, as a picker keeps it. */
export interface ReasonFlags {
  /** A value edit needs a reason: after an unlock, or to lapse a pending signature. */
  editReasonRequired?: boolean;
  /** A signature is given on its revision: a change lapses it. */
  lapsesSignature?: boolean;
  /** In a regulated project or under a regulated flow, the fields holding saved values:
   * changing one needs a reason, unless it's a list that's only added to. */
  savedFields?: string[];
}

/** A saved value, as a regulated correction reads one: anything but nothing, an empty
 * string, an empty list or an empty object. Zero and false are values. */
export function hasSavedValue(value: unknown): boolean {
  if (value === null || value === undefined || value === "") return false;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return true;
}

/**
 * Whether a list keeps every saved item, unchanged and in the same order, wherever others
 * are added: each saved item, duplicates too, is matched by an item of its own.
 *
 * This is the server's rule, `preserves_items` in
 * server/src/iki_server/entities/corrections.py: change them together. It's for list fields
 * only. A JSON field is one value, even when it holds an array.
 */
export function keepsItems(saved: readonly unknown[], next: readonly unknown[]): boolean {
  const rest = next.values();
  return saved.every((item) => {
    for (const each of rest) if (same(each, item)) return true;
    return false;
  });
}

/** Whether a form's draft of a field only adds items to its saved list, so it corrects
 * nothing. Where the form can't tell that an item is still the saved one, it doesn't. */
export function onlyAdds(field: FieldDef, draft: Draft, type: Schemaed, read: Read): boolean {
  if (field.type !== "list") return false;
  const saved = Array.isArray(read.value) ? (read.value as unknown[]) : [];
  return keepsItems(saved, itemsToStore(field, draft, type, read));
}

/** A pending signature: given on the record's revision, for the state it would set. */
export interface Pending {
  signer: string;
  to: string;
}

/** The signatures given on the record's revision, which a change to it lapses. */
export function pendingSignatures(entity: Entity): Pending[] {
  return entity.can.sign.flatMap((change) =>
    change.signatures.flatMap((slot) =>
      slot.given ? [{ signer: slot.given.signer.name, to: change.to_label }] : [],
    ),
  );
}

/** What a record's changes need, from what it says it allows. */
export function reasonFlags(entity: Entity): ReasonFlags {
  const flags: ReasonFlags = {};
  if (entity.can.edit_reason_required) {
    flags.editReasonRequired = true;
    if (pendingSignatures(entity).length) flags.lapsesSignature = true;
  }
  if (entity.can.correction_reason_required) {
    flags.savedFields = Object.keys(entity.values).filter((name) =>
      hasSavedValue(entity.values[name]),
    );
  }
  return flags;
}

/** Why changing `fields`, and only adding to the lists in `appends`, needs a reason, or null
 * when it doesn't. */
export function reasonFor(
  flags: ReasonFlags,
  fields: readonly string[],
  appends: readonly string[] = [],
): ChangeReason | null {
  if (!fields.length && !appends.length) return null;
  if (flags.lapsesSignature) return "lapse";
  if (flags.savedFields?.some((name) => fields.includes(name))) return "correction";
  if (flags.editReasonRequired) return "reopened";
  return null;
}

/** Why changing these fields of the record, and only adding to these lists, needs a reason,
 * or null. */
export function changeReason(
  entity: Entity,
  fields: readonly string[],
  appends: readonly string[] = [],
): ChangeReason | null {
  return reasonFor(reasonFlags(entity), fields, appends);
}

/** A record that one action changes with others: what it needs, and what changes on it. */
export interface RecordChange {
  record: ReasonFlags & { hrid: string };
  fields: readonly string[];
  appends?: readonly string[];
}

/** The records whose changes need a reason, by why, each named once for each. */
export function recordsNeeding(changes: Iterable<RecordChange>): Map<ChangeReason, string[]> {
  const needing = new Map<ChangeReason, string[]>();
  for (const { record, fields, appends } of changes) {
    const why = reasonFor(record, fields, appends);
    if (!why) continue;
    const named = needing.get(why) ?? [];
    if (!named.includes(record.hrid)) needing.set(why, [...named, record.hrid]);
  }
  return needing;
}

/** What an action's or a workflow's declared updates change on the records chosen for each
 * input: `fields` it may replace, `appends` it only adds to. */
export function* updatedRecords(
  updates: readonly Schemas["UpdatesOut"][],
  chosen: (input: string) => readonly RecordChange["record"][],
): Generator<RecordChange> {
  for (const { input, fields, appends } of updates) {
    for (const record of chosen(input)) yield { record, fields, appends };
  }
}

/** Why the changes need a reason, record by record: “Changing LOT-000012 lapses its
 * pending signature.” `what` changes them, such as “This run”. */
export function recordsReasonText(
  needing: ReadonlyMap<ChangeReason, string[]>,
  what: string,
): string {
  const said: string[] = [];
  const lapsing = needing.get("lapse");
  if (lapsing) {
    const one = lapsing.length === 1;
    said.push(
      `Changing ${listed(lapsing)} lapses ${one ? "its pending signature" : "their pending signatures"}.`,
    );
  }
  const corrected = needing.get("correction");
  if (corrected) {
    said.push(
      `${what} changes saved values on ${listed(corrected)}, which ${corrected.length === 1 ? "is" : "are"} regulated.`,
    );
  }
  const reopened = needing.get("reopened");
  if (reopened) {
    said.push(`Changes to ${listed(reopened)} need a reason.`);
  }
  return said.join(" ");
}

/** What Iki says a notebook entry's changes need, with its draft and its protocol run. */
export type ChangeReasons = Schemas["ChangeReasons"];

/** What a notebook entry's changes need, from what Iki says with its draft or protocol run,
 * and whether its lock was lifted, as review returning it does. A value edit that needs a
 * reason on an entry still locked lapses a pending signature. Whether a change to what's
 * written in a regulated entry needs one, Iki says when it refuses it (see `reasonCauses`). */
export function entryFlags(can: ChangeReasons | undefined, returned: boolean): ReasonFlags {
  const flags: ReasonFlags = {};
  if (returned || can?.edit_reason_required) flags.editReasonRequired = true;
  if (can?.edit_reason_required && !returned) flags.lapsesSignature = true;
  return flags;
}

/** Why changing one value needs a reason, or null, for a value the record's own values
 * don't show as it's saved, such as an entry's document or its protocol's steps: `saved`
 * when it holds one. */
export function valueReason(flags: ReasonFlags, saved: boolean): ChangeReason | null {
  const field = ["value"];
  return reasonFor(
    flags.savedFields ? { ...flags, savedFields: saved ? field : [] } : flags,
    field,
  );
}

/** What a form says when the reason it needs is missing. */
export const MISSING_REASON: Record<ChangeReason, string> = {
  lapse: "Give a reason for this change. A pending signature will lapse.",
  correction: "Give a reason for changing a saved value.",
  reopened: "Give a reason for this correction.",
  unknown: "Give a reason for this change.",
};

/** The Reason field's help for a regulated record's correction. */
export const CORRECTION_HELP =
  "Changing a saved value on a regulated record needs a reason. It’s kept in its history.";

/** What the page says where Iki asks for a reason and what it read doesn't say why. */
export function unknownReason(what: string): string {
  return `Iki now needs a reason for changes to this ${what}.`;
}

const UNKNOWN_REASON = unknownReason("entry");

/** The help for the reason one change to an entry or a protocol version needs. A lapse says
 * what lapses above it (see `lapseText`). */
export const REASON_HELP: Record<ChangeReason, string> = {
  lapse: "Why, for the record. It’s kept in its history.",
  correction: CORRECTION_HELP,
  reopened: "It was returned for changes, so each change needs a reason.",
  unknown: UNKNOWN_REASON,
};

/** Why Iki refused to save an entry's draft, or to checkpoint it, without a reason, and the
 * blocks it's about: none for a cause that's the entry's as a whole, or for a block that has
 * no ID yet. Iki decides at each save; the page only says what it answered. */
export type ReasonCause = Schemas["NotebookReasonCause"];

/** The causes Iki gave with its refusal, or none if it gave no causes. */
export function reasonCauses(problem: Problem): ReasonCause[] {
  return problem.code === "notebook_reason_required" ? problem.causes : [];
}

/** Why Iki refused one change made on an entry's page without a reason, such as a step's
 * outcome: only a recorded outcome is a saved value, whoever recorded it and when. */
export function refusedReason(problem: Problem): ChangeReason {
  const causes = new Set(reasonCauses(problem).map((each) => each.cause));
  if (causes.has("pending_signature")) return "lapse";
  if (causes.has("reopened")) return "reopened";
  return causes.size ? "correction" : "unknown";
}

/** What each cause that's about what was written says. A pending signature and an entry
 * whose lock was lifted say whose signature lapses, and who returned it. */
export const CAUSE_TEXT = {
  recorded_content: "You changed content that’s already in a checkpoint.",
  other_author: "You changed something another person wrote.",
  draft_age: "You changed something written more than a day ago.",
} as const;

/** What a notebook entry's change says it needs, given once for the changes made on its page:
 * the reason goes with each save, checkpoint and step outcome after. */
export const ENTRY_MISSING_REASON: Record<ChangeReason, string> = {
  ...MISSING_REASON,
  reopened: "Give a reason for these changes.",
  unknown: "Give a reason for these changes.",
};

/** The help for a notebook entry's Reason field, for why it's asked. A lapse says what lapses
 * above it (see `lapseText`). */
export const ENTRY_REASON_HELP: Record<ChangeReason, string> = {
  reopened:
    "The entry was returned for correction, so each change needs a reason. It goes with your other changes in this round.",
  correction:
    "Changing what’s saved in a regulated entry needs a reason. It’s kept in its history.",
  lapse: "Your reason is saved with these changes in the entry’s history.",
  unknown: UNKNOWN_REASON,
};

/** What saving does to the record's pending signatures, said before it's saved: “Saving
 * lapses Dana Okafor’s signature for Approved…”. `doing` is what lapses them. */
export function lapseText(pending: readonly Pending[], doing = "Saving"): string {
  const first = pending[0];
  if (!first) {
    return `${doing} lapses a pending signature, so it must be given again. Say why you’re making this change.`;
  }
  if (pending.length === 1) {
    return `${doing} lapses ${first.signer}’s signature for ${first.to}. It was given on this revision, so it must be given again. Say why you’re making this change.`;
  }
  const states = listed([...new Set(pending.map((p) => p.to))]);
  return `${doing} lapses the ${String(pending.length)} signatures given for ${states}. They were given on this revision, so each must be given again. Say why you’re making this change.`;
}
