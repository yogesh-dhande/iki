/**
 * A sequence's hand annotation, changed a feature at a time, as Benchling's and SnapGene's
 * feature editors change it: what the field's schema allows of a feature, the checks its
 * kind and place get before anything is sent, and the list that's sent.
 *
 * A feature keeps what the editor doesn't edit. Its parts (a join's or an order's), its
 * operator and its qualifiers go back as they came, and so does every other feature in the
 * list, byte for byte: changing one feature's name never reformats another's.
 */

import type { FeatureEditRequest } from "@ikisci/science/sequence-viewer";

import type { Entity, EntityType, FieldDef } from "./entities";
import { propertySchema } from "./entity-values";
import { writableFields } from "./requests";

export type { FeatureEditRequest };

/** The strands a feature the editor writes can be on. Mixed is for a feature whose parts lie
 * on both strands, which only its parts can say. */
export type Strand = "forward" | "reverse" | "none";

const STRANDS: readonly Strand[] = ["forward", "reverse", "none"];

/** What a features field's schema allows of one feature. */
export interface FeatureShape {
  /** The longest type it takes. */
  typeMax: number;
  /** The longest name, or null if its features have no names. */
  nameMax: number | null;
  /** The strands it takes of forward, reverse and none: none if it has no strands. */
  strands: Strand[];
  /** The most features the list holds, if it says. */
  maxItems: number | null;
}

/** What a feature is placed against: its sequence's length, if it's known yet, whether the
 * sequence is a circle (so a feature may run across its origin), and what its residues are
 * called, for messages. */
export interface Bounds {
  length: number | null;
  circular: boolean;
  noun: "bases" | "residues";
}

/** A feature as the editor's fields hold it, as typed. */
export interface FeatureDraft {
  type: string;
  name: string;
  start: string;
  end: string;
  strand: Strand;
}

export type FeatureErrors = Partial<Record<keyof FeatureDraft | "list", string>>;

/** Feature keys labs use most, from the INSDC feature table and the Sequence Ontology, as
 * GenBank files, SnapGene and Benchling name them; any other key up to the field's limit
 * can be typed. */
export const FEATURE_TYPES: readonly { key: string; label: string }[] = [
  { key: "CDS", label: "Coding sequence" },
  { key: "gene", label: "Gene" },
  { key: "promoter", label: "Promoter" },
  { key: "terminator", label: "Terminator" },
  { key: "rep_origin", label: "Origin of replication" },
  { key: "primer_bind", label: "Primer binding site" },
  { key: "misc_feature", label: "Other feature" },
  { key: "RBS", label: "Ribosome binding site" },
  { key: "polyA_signal", label: "Polyadenylation signal" },
  { key: "enhancer", label: "Enhancer" },
  { key: "protein_bind", label: "Protein binding site" },
  { key: "LTR", label: "Long terminal repeat" },
  { key: "sig_peptide", label: "Signal peptide" },
  { key: "mat_peptide", label: "Mature peptide" },
  { key: "exon", label: "Exon" },
  { key: "intron", label: "Intron" },
  { key: "mRNA", label: "Messenger RNA" },
  { key: "5'UTR", label: "5′ untranslated region" },
  { key: "3'UTR", label: "3′ untranslated region" },
  { key: "regulatory", label: "Regulatory region" },
  { key: "oriT", label: "Origin of transfer" },
  { key: "repeat_region", label: "Repeat region" },
  { key: "mobile_element", label: "Mobile element" },
  { key: "misc_binding", label: "Other binding site" },
  { key: "misc_recomb", label: "Recombination site" },
  { key: "stem_loop", label: "Stem loop" },
  { key: "ncRNA", label: "Non-coding RNA" },
  { key: "misc_RNA", label: "Other RNA" },
];

interface ItemSchema {
  maxLength?: number;
  enum?: unknown[];
}

interface ListSchema {
  maxItems?: number;
  items?: {
    properties?: Record<string, ItemSchema | undefined>;
    additionalProperties?: unknown;
  };
}

/** What `field`'s schema allows of a feature: its limits, whether features have names, and
 * which of the three strands they take. */
export function featureShape(type: Pick<EntityType, "values_schema">, field: string): FeatureShape {
  const schema = propertySchema(type, field) as ListSchema;
  const props = schema.items?.properties ?? {};
  const open = schema.items?.additionalProperties !== false;
  const strands = props["strand"]?.enum;
  return {
    typeMax: props["type"]?.maxLength ?? 64,
    nameMax: props["name"] ? (props["name"].maxLength ?? 200) : open ? 200 : null,
    strands: props["strand"]
      ? STRANDS.filter((s) => !strands || strands.includes(s))
      : open
        ? [...STRANDS]
        : [],
    maxItems: schema.maxItems ?? null,
  };
}

/** The features field a type's sequence viewer names, with that viewer. */
export function featuresViewer(
  type: Pick<EntityType, "viewers">,
): Extract<EntityType["viewers"][number], { viewer: "sequence" }> | null {
  for (const viewer of type.viewers) {
    if (viewer.viewer === "sequence" && viewer.features) return viewer;
  }
  return null;
}

/** Whether people may hand-edit `field`: a field of its own (not computed, set once, a
 * registry entry's or a detached plugin's), on their side of a request, of a record they may
 * change now (not archived or locked). */
export function canEditFeatures(
  entity: Entity,
  type: EntityType,
  field: string | null | undefined,
): boolean {
  const def: FieldDef | undefined = type.fields.find((f) => f.name === field);
  if (def?.type !== "json" || def.computed || def.immutable || def.detached) return false;
  if (def.registry !== null && def.registry !== undefined) return false;
  if (entity.archived || entity.locked || !entity.can.edit) return false;
  return writableFields(type, entity).some((f) => f.name === def.name);
}

/** A record's sequence, as a features field's viewer reads it. */
export function boundsOf(
  values: Record<string, unknown>,
  viewer: Extract<EntityType["viewers"][number], { viewer: "sequence" }>,
): Bounds {
  const bases = values[viewer.sequence];
  return {
    length: typeof bases === "string" && bases.length ? bases.length : null,
    circular: viewer.topology !== null && values[viewer.topology] === "circular",
    noun: viewer.alphabet === "protein" ? "residues" : "bases",
  };
}

/** The features a field holds, as stored: none if it holds none, or isn't a list. */
export function featureList(value: unknown): readonly unknown[] {
  return Array.isArray(value) ? value : [];
}

function record(item: unknown): Record<string, unknown> {
  return typeof item === "object" && item !== null && !Array.isArray(item)
    ? (item as Record<string, unknown>)
    : {};
}

/** Whether a feature's place and strand are its parts' (a join or an order, a site between
 * two bases, an end that goes on beyond what's known, or parts on both strands), which the
 * editor can't change without losing what they say: only its type and name. */
export function placedByParts(item: unknown): boolean {
  const f = record(item);
  return f["parts"] !== undefined || f["strand"] === "mixed";
}

/** A stored feature as the editor's fields show it. */
export function draftOf(item: unknown): FeatureDraft {
  const f = record(item);
  const whole = (v: unknown) => (Number.isInteger(v) ? String(v) : "");
  return {
    type: typeof f["type"] === "string" ? f["type"] : "",
    name: typeof f["name"] === "string" ? f["name"] : "",
    start: whole(f["start"]),
    end: whole(f["end"]),
    strand: f["strand"] === "forward" || f["strand"] === "reverse" ? f["strand"] : "none",
  };
}

/** A new feature's fields: over a selected range, if there's one. */
export function newDraft(range: { start: number | null; end: number | null }): FeatureDraft {
  return {
    type: "",
    name: "",
    start: range.start === null ? "" : String(range.start),
    end: range.end === null ? "" : String(range.end),
    strand: "none",
  };
}

const count = new Intl.NumberFormat();

/** A base's position as typed, allowing thousands separators: 1,234. */
function position(typed: string): number | null {
  const text = typed.replace(/[\s,]/g, "");
  return /^\d+$/.test(text) ? Number(text) : null;
}

/**
 * What's wrong with a feature as typed, by field, against its sequence and its field's
 * schema. `placed`: its place is its parts', so start and end aren't checked (or sent).
 * `adding`: the list must have room for one more.
 */
export function checkFeature(
  draft: FeatureDraft,
  shape: FeatureShape,
  bounds: Bounds,
  { placed = false, adding = false, listed = 0 } = {},
): FeatureErrors {
  const errors: FeatureErrors = {};
  const type = draft.type.trim();
  if (!type) errors.type = "Enter its type, such as CDS or promoter.";
  else if (type.length > shape.typeMax)
    errors.type = `Use at most ${String(shape.typeMax)} characters.`;
  if (shape.nameMax !== null && draft.name.trim().length > shape.nameMax) {
    errors.name = `Use at most ${String(shape.nameMax)} characters.`;
  }
  if (adding && shape.maxItems !== null && listed >= shape.maxItems) {
    errors.list = `It has ${count.format(listed)} features, the most it can hold.`;
  }
  if (placed) return errors;
  const { length, noun } = bounds;
  const check = (typed: string, which: "first" | "last"): [number | null, string | undefined] => {
    if (!typed.trim()) {
      return [null, `Enter the ${which} of its ${noun}, counting from 1.`];
    }
    const at = position(typed);
    if (at === null) return [null, "Enter a whole number, such as 146."];
    if (at < 1) return [null, `Its ${noun} count from 1.`];
    if (length !== null && at > length) {
      return [
        null,
        `It has ${count.format(length)} ${noun}: enter ${count.format(length)} or less.`,
      ];
    }
    return [at, undefined];
  };
  const [start, startError] = check(draft.start, "first");
  const [end, endError] = check(draft.end, "last");
  if (startError) errors.start = startError;
  if (endError) errors.end = endError;
  if (start !== null && end !== null && end < start && !bounds.circular) {
    errors.end =
      "The end can’t come before the start: only a circular sequence’s features run across its origin.";
  }
  if (!shape.strands.includes(draft.strand) && shape.strands.length) {
    errors.strand = "Choose a strand.";
  }
  return errors;
}

/** The feature `draft` makes, from the one stored at `was` (none for a new one): only what
 * the editor edits changes, and its parts, operator and qualifiers are kept. */
function made(
  draft: FeatureDraft,
  shape: FeatureShape,
  was: unknown,
  placed: boolean,
): Record<string, unknown> {
  const old = record(was);
  const out: Record<string, unknown> = { ...old, type: draft.type.trim() };
  const name = draft.name.trim();
  if (shape.nameMax !== null) {
    if (name) out["name"] = name;
    else delete out["name"];
  }
  if (!placed) {
    out["start"] = position(draft.start);
    out["end"] = position(draft.end);
    if (shape.strands.length) out["strand"] = draft.strand;
  }
  // A new one's keys in the order GenBank's feature table reads: what, then where.
  return was === undefined
    ? Object.fromEntries(
        ["type", "name", "start", "end", "strand"].flatMap((k) =>
          k in out ? [[k, out[k]] as const] : [],
        ),
      )
    : out;
}

/**
 * The list with `draft` saved: in place of the feature at `at`, or, for a new one (`at`
 * null), before the first that starts after it, so the list reads along the sequence as a
 * GenBank file's does. Says where the feature is in it.
 */
export function withFeature(
  list: readonly unknown[],
  at: number | null,
  draft: FeatureDraft,
  shape: FeatureShape,
): { list: unknown[]; index: number } {
  const next = [...list];
  if (at !== null) {
    next[at] = made(draft, shape, list[at], placedByParts(list[at]));
    return { list: next, index: at };
  }
  const feature = made(draft, shape, undefined, false);
  const start = feature["start"] as number;
  const after = next.findIndex((item) => {
    const s = record(item)["start"];
    return typeof s === "number" && s > start;
  });
  const index = after === -1 ? next.length : after;
  next.splice(index, 0, feature);
  return { list: next, index };
}

/** The list without the feature at `at`. */
export function withoutFeature(list: readonly unknown[], at: number): unknown[] {
  return list.filter((_, i) => i !== at);
}

/** JSON with its objects' keys in order, so two copies of one value compare equal however
 * they were written. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (typeof value === "object" && value !== null) {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      a < b ? -1 : a > b ? 1 : 0,
    );
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

/**
 * Where `feature`, as it was read at `at`, is in `list` now, which someone else may have
 * changed meanwhile: at the same place if it's still there, else wherever it moved to.
 * Null if it was changed or removed: then there's nothing to edit.
 */
export function findFeature(list: readonly unknown[], at: number, feature: unknown): number | null {
  const want = canonical(feature);
  if (at < list.length && canonical(list[at]) === want) return at;
  const found = list.findIndex((item) => canonical(item) === want);
  return found === -1 ? null : found;
}
