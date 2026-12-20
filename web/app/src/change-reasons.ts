/**
 * When a change to a record needs the person's reason (ADR 0392), and what the forms say
 * about it. A record reviewed under a regulated flow needs one to change or clear a saved
 * value, and to archive or restore it: a first fill doesn't. In any flow, a change that
 * lapses a signature given on the record's revision needs one, as does a change after its
 * lock was lifted. The server checks again when it saves, since someone can sign meanwhile.
 */

import { type Entity } from "./entities";
import { listed } from "./requests";

/** Why a change needs a reason: it lapses a pending signature, it changes a saved value
 * of a regulated record, or the record was reopened after a lock. */
export type ChangeReason = "lapse" | "correction" | "reopened";

/** What a record says about the reasons its changes need, as a picker keeps it. */
export interface ReasonFlags {
  /** A value edit needs a reason: after an unlock, or to lapse a pending signature. */
  editReasonRequired?: boolean;
  /** A signature is given on its revision: a change lapses it. */
  lapsesSignature?: boolean;
  /** Under a regulated flow, the fields holding saved values: changing one needs a reason. */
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

/** Why changing `fields` needs a reason, or null when it doesn't. */
export function reasonFor(flags: ReasonFlags, fields: readonly string[]): ChangeReason | null {
  if (!fields.length) return null;
  if (flags.lapsesSignature) return "lapse";
  if (flags.savedFields?.some((name) => fields.includes(name))) return "correction";
  if (flags.editReasonRequired) return "reopened";
  return null;
}

/** Why changing these fields of the record needs a reason, or null. */
export function changeReason(entity: Entity, fields: readonly string[]): ChangeReason | null {
  return reasonFor(reasonFlags(entity), fields);
}

/** What a form says when the reason it needs is missing. */
export const MISSING_REASON: Record<ChangeReason, string> = {
  lapse: "Give a reason for this change. A pending signature will lapse.",
  correction: "Give a reason for changing a saved value.",
  reopened: "Give a reason for this correction.",
};

/** The Reason field's help for a regulated record's correction. */
export const CORRECTION_HELP =
  "Changing a saved value on a regulated record needs a reason. It’s kept in its history.";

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
