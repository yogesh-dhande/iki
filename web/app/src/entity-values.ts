/**
 * Entity forms' values: what each kind of field holds while people type
 * (a draft), the checks the browser makes before sending, and the JSON the
 * API takes. The API checks everything again; these checks give the same
 * answers sooner, in plain words.
 */

import { OTHER_UNIT, type QuantityDraft } from "@ikisci/science/quantity-input";

export { OTHER_UNIT, type QuantityDraft } from "@ikisci/science/quantity-input";

import {
  enteredUnit,
  formatDate,
  inSentence,
  isA,
  type Entity,
  type EntityType,
  type FieldDef,
} from "./entities";
import {
  browserZone,
  clockChange,
  instantsAt,
  isoText,
  offsetAt,
  offsetText,
  readInstant,
  readWall,
  wallText,
  type Instant,
  type WallTime,
} from "./time-zone";

/** A referenced entity, as a picker shows it; or a person, with their email in `hrid`. */
export interface Picked {
  id: string;
  hrid: string;
  title: string;
  /** In a picker's list, the project whose record it is, where two share its ID (one
   * registry entry's records in two projects, each named as its project names it), or
   * where it's another project's than the form's. */
  project?: string;
  /** In a project's form, a record outside the project: a run's input it would add there. */
  elsewhere?: boolean;
  /** Editing it needs the operator’s reason: after an unlock, or to lapse a pending
   * signature (ADR 0392). */
  editReasonRequired?: boolean;
  /** A signature is given on its revision: a run's change lapses it. */
  lapsesSignature?: boolean;
  /** In a regulated project or under a regulated flow, its fields holding saved values:
   * changing one needs a reason. */
  savedFields?: string[];
  /** A file still uploading: the form waits for it. */
  uploading?: boolean;
  /** A file chosen from this computer with others, which its input starts uploading. */
  file?: File;
  /** When that file's data was acquired, if the person said: a day, or "" (ADR 0177). */
  acquiredAt?: string;
  /** A file's size in bytes, where it's known, said beside its name. */
  size?: number;
  /** A lab list's option (ADR 0270) no dropdown offers any more, which a record that
   * names it keeps: archived, or superseded by another. */
  retired?: "archived" | "superseded";
  /** A lab list's option: its code, and its description, as a long list's search shows
   * them. */
  code?: string;
  note?: string;
}

/** A list's row (ADR 0137): each of its fields' drafts, by name. */
export interface RowDraft {
  cells: Record<string, Draft>;
  /** The row it was read from, and its fields' drafts then: a field whose draft is still
   * that is sent as it was stored, byte for byte, as the whole row is sent when another
   * of its fields changes. None for a row added in the form. */
  read?: { cells: Record<string, Draft>; values: Record<string, unknown> } | undefined;
}

/** What a field held as a form read it: its draft then, and its stored value. Where a
 * list's items are still drafts it read, those items are sent as they were stored, byte for
 * byte: an item added beside them never trims or reformats them. */
export interface Read {
  draft: Draft;
  value: unknown;
}

/**
 * A date and time, as the browser's clocks show it (ADR 0035). One read from a value keeps
 * that value, which is sent back exactly as it was while what's typed still shows it: an
 * edit to something else never moves it, nor rounds its fraction of a second.
 */
export interface DateTimeDraft {
  /** As a `datetime-local` input has it: "2026-11-01T01:30", seconds and a fraction where
   * given. */
  wall: string;
  /** Where the clocks go back and `wall` happens twice, which: its offset from UTC in
   * minutes, as chosen (or as the value read had it). */
  offset?: number | undefined;
  /** The value it was read from, and how it showed then. */
  stored?: { value: string; wall: string; offset: number; fraction: string } | undefined;
}

export type Draft = string | QuantityDraft | Picked | RowDraft | DateTimeDraft | null | Draft[];

/** The fields people fill in: actions set computed ones. */
/** What a form's fields are checked against: an entity type's values, or an action's params. */
export interface Schemaed {
  values_schema: EntityType["values_schema"];
}

/** For an input that's no type's field, such as a run's: no rules but the field's own. */
export const NO_RULES: Schemaed = { values_schema: { type: "object", properties: {} } };

/** The fields people type in: not computed ones, nor a detached plugin's, which keep their
 * values, nor state fields, which are set on their own (ADR 0125). */
/** A notebook entry's document is written in its editor, and where it started from is set
 * as it's started (ADR 0335): neither is a form's. */
const WRITTEN_ELSEWHERE = new Set(["body", "started_from"]);

export function formFields(type: EntityType): FieldDef[] {
  const notebook = isA(type, "iki/core.NotebookEntry");
  return type.fields.filter(
    (f) =>
      !f.computed &&
      !f.detached &&
      f.type !== "state" &&
      !(notebook && WRITTEN_ELSEWHERE.has(f.name)),
  );
}

export function itemField(field: FieldDef): FieldDef {
  return { ...field, type: field.items ?? "string", required: false };
}

/** A list of rows' fields (ADR 0137) a form gives, in order: none for other fields. A
 * quantity's entered unit isn't one: it's set with the quantity (ADR 0316). */
export function rowFields(field: FieldDef): FieldDef[] {
  return (field.row?.fields ?? []).filter((c) => c.made_by !== "quantity.units");
}

function isRow(draft: Draft): draft is RowDraft {
  return draft !== null && typeof draft === "object" && "cells" in draft;
}

function isDateTime(draft: Draft): draft is DateTimeDraft {
  return draft !== null && typeof draft === "object" && "wall" in draft;
}

// --- JSON → draft -----------------------------------------------------------------

/** A stored time ("2026-03-01T09:30:00Z") as a draft: shown in the browser's time zone,
 * and kept, to be sent back as it is unless it's changed. */
export function dateTimeDraft(value: string): DateTimeDraft {
  const read = readInstant(value);
  if (!read) return { wall: value, stored: { value, wall: value, offset: 0, fraction: "" } };
  const wall = wallText(read.ms);
  const offset = offsetAt(read.ms);
  return { wall, offset, stored: { value, wall, offset, fraction: read.fraction } };
}

/** The draft once its time is typed as `wall`: which of two instants it is, where the
 * clocks go back, is asked again, unless it's back to the value it was read from. */
export function typedDateTime(draft: DateTimeDraft | null, wall: string): DateTimeDraft {
  const stored = draft?.stored;
  return {
    wall,
    offset: wall === stored?.wall ? stored.offset : undefined,
    ...(stored ? { stored } : {}),
  };
}

/** The unit a quantity is typed in at first: the one people read it in. */
export function defaultUnit(field: FieldDef): string {
  return field.input_units[0]?.code ?? field.unit ?? "";
}

export function emptyDraft(field: FieldDef): Draft {
  if (field.type === "list") return [];
  if (field.type === "row") {
    return { cells: Object.fromEntries(rowFields(field).map((c) => [c.name, emptyDraft(c)])) };
  }
  if (field.type === "quantity") return { number: "", unit: defaultUnit(field), other: "" };
  if (field.type === "ref" || field.type === "file" || field.type === "person") return null;
  if (field.type === "datetime") return { wall: "" };
  return "";
}

/** A new item's draft for a list: a row's fields start at their defaults (ADR 0137). */
export function newItem(field: FieldDef, type: Schemaed): Draft {
  const item = itemField(field);
  if (item.type !== "row") return emptyDraft(item);
  const properties = propertySchema(type, field.name).items?.properties ?? {};
  const none = { refs: {}, files: {}, people: {} };
  return {
    cells: Object.fromEntries(
      rowFields(field).map((c) => {
        const given = properties[c.name]?.default;
        return [
          c.name,
          given === undefined || given === null ? emptyDraft(c) : toDraft(c, given, none),
        ];
      }),
    ),
  };
}

/** A field's draft from its default, for a new entity. */
export function initialDraft(field: FieldDef, type: Schemaed): Draft {
  const schema = propertySchema(type, field.name);
  if (schema.default === undefined || schema.default === null) return emptyDraft(field);
  return toDraft(field, schema.default, { refs: {}, files: {}, people: {} });
}

/**
 * A value from the API as a draft. Quantities show in the unit people read them in: the
 * one each was entered in (ADR 0316), which `values`, the record's or the row's, say.
 */
export function toDraft(
  field: FieldDef,
  value: unknown,
  entity: Pick<Entity, "refs" | "files" | "people">,
  values?: Record<string, unknown>,
): Draft {
  if (value === null || value === undefined) return emptyDraft(field);
  if (field.type === "list") {
    const item = itemField(field);
    return (value as unknown[]).map((v) => toDraft(item, v, entity));
  }
  if (field.type === "row") {
    const row = value as Record<string, unknown>;
    const cells = Object.fromEntries(
      rowFields(field).map((c) => [c.name, toDraft(c, row[c.name] ?? null, entity, row)]),
    );
    return { cells, read: { cells, values: row } };
  }
  switch (field.type) {
    case "quantity": {
      const number = value as number;
      const entered = enteredUnit(field, values);
      if (entered?.scale != null) {
        const shown = number * entered.scale + (entered.offset ?? 0);
        return { number: String(Number(shown.toPrecision(12))), unit: entered.code, other: "" };
      }
      const unit = defaultUnit(field);
      if (unit !== field.unit && field.display_unit === unit && field.display_scale != null) {
        const shown = number * field.display_scale + (field.display_offset ?? 0);
        return { number: String(Number(shown.toPrecision(12))), unit, other: "" };
      }
      return { number: String(number), unit: field.unit ?? unit, other: "" };
    }
    case "ref": {
      const id = value as string;
      const found = entity.refs[id];
      const title = found?.title ?? "An entity you can’t read";
      const retired = found?.code
        ? found.superseded
          ? "superseded"
          : found.archived
            ? "archived"
            : undefined
        : undefined;
      return {
        id,
        hrid: found?.hrid ?? title,
        title,
        ...(found?.code ? { code: found.code } : {}),
        ...(retired ? { retired } : {}),
      };
    }
    case "file": {
      const id = value as string;
      const found = entity.files[id];
      return found
        ? { id, hrid: "", title: found.name, size: found.size }
        : { id, hrid: "", title: "A file you can’t read" };
    }
    case "person": {
      const id = value as string;
      const found = entity.people?.[id];
      return { id, hrid: found?.email ?? "", title: found?.name ?? "Someone you can’t see" };
    }
    case "bool":
      return value === true ? "true" : "false";
    case "datetime":
      return dateTimeDraft(value as string);
    case "json":
      return JSON.stringify(value, null, 2);
    default:
      return typeof value === "string" ? value : JSON.stringify(value);
  }
}

// --- Checks -----------------------------------------------------------------------

interface PropertySchema {
  default?: unknown;
  minimum?: number;
  maximum?: number;
  minLength?: number;
  maxLength?: number;
  pattern?: string;
  allOf?: { pattern?: string }[];
  minItems?: number;
  maxItems?: number;
  items?: PropertySchema;
  properties?: Record<string, PropertySchema>;
  "x-iki-format"?: string;
  /** What its pattern asks for, in words, finishing "Use …". */
  "x-iki-pattern-help"?: string;
  "x-iki-media-types"?: string[];
  "x-iki-max-size"?: number;
  anyOf?: PropertySchema[];
}

/** The field's JSON Schema, without the `null` its optional fields allow. */
export function propertySchema(type: Schemaed, name: string): PropertySchema {
  const properties = (type.values_schema["properties"] ?? {}) as Record<string, PropertySchema>;
  const found = properties[name] ?? {};
  const value = found.anyOf?.find((s) => (s as { type?: string }).type !== "null");
  return value ? { ...value, default: found.default } : found;
}

const FORMAT_HELP: Record<string, string> = {
  dna_sequence: "Use DNA bases only: A, C, G, T, or IUPAC codes such as N.",
  rna_sequence: "Use RNA bases only: A, C, G, U, or IUPAC codes such as N.",
  protein_sequence: "Use one-letter amino acid codes only, such as MKV.",
  helm: "Enter HELM: its polymers, then four “$”, such as RNA1{R(A)P.R(C)}$$$$V2.0.",
  email: "Enter an email address, such as name@example.com.",
  uri: "Enter an address with its scheme, such as https://example.com.",
  hostname: "Enter a host name in lower case, such as lims.example.com.",
};

/** A string field's: it's one line. */
const ONE_LINE = "^[^\\r\\n]*$";

function patterns(schema: PropertySchema): string[] {
  return [
    ...(schema.pattern ? [schema.pattern] : []),
    ...(schema.allOf ?? []).flatMap((s) => (s.pattern ? [s.pattern] : [])),
  ];
}

function matches(pattern: string, value: string): boolean {
  try {
    return new RegExp(pattern, "u").test(value);
  } catch {
    // A pattern JavaScript can't read: the server still checks it.
    return true;
  }
}

const number = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 20 });

function textProblem(schema: PropertySchema, value: string): string | undefined {
  // Code points, as the server counts them (Python's len).
  // eslint-disable-next-line @typescript-eslint/no-misused-spread
  const length = [...value].length;
  if (schema.minLength != null && schema.minLength > 1 && length < schema.minLength) {
    return `Enter at least ${String(schema.minLength)} characters.`;
  }
  if (schema.maxLength != null && length > schema.maxLength) {
    return `Use at most ${number.format(schema.maxLength)} characters: this is ${number.format(length)}.`;
  }
  const all = patterns(schema);
  const format = schema["x-iki-format"];
  const help = schema["x-iki-pattern-help"];
  // More than one line is the plainest thing wrong, whatever else is.
  if (all.includes(ONE_LINE) && !matches(ONE_LINE, value)) return "Keep it to one line.";
  for (const pattern of all) {
    if (!matches(pattern, value)) {
      // A format's pattern comes first, then the field's own.
      const formatHelp = format ? FORMAT_HELP[format] : undefined;
      if (formatHelp && (pattern === all[0] || !help)) return formatHelp;
      return help ? `Use ${help}.` : `It must match the pattern ${pattern}.`;
    }
  }
  return undefined;
}

function rangeProblem(schema: PropertySchema, value: number, unit = ""): string | undefined {
  const suffix = unit ? ` ${unit}` : "";
  if (schema.minimum != null && value < schema.minimum) {
    return `It must be at least ${number.format(schema.minimum)}${suffix}.`;
  }
  if (schema.maximum != null && value > schema.maximum) {
    return `It must be at most ${number.format(schema.maximum)}${suffix}.`;
  }
  return undefined;
}

/** "1,5" and "1 000" are ambiguous between locales: numbers are written 1.5 and 1000. */
const DECIMAL = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;
const WHOLE = /^[+-]?\d+$/;

export type Encoded = { ok: true; value: unknown } | { ok: false; error: string };

const ok = (value: unknown): Encoded => ({ ok: true, value });
const fail = (error: string): Encoded => ({ ok: false, error });

export function isBlank(field: FieldDef, draft: Draft): boolean {
  if (draft === null) return true;
  if (Array.isArray(draft)) return draft.every((d) => isBlank(itemField(field), d));
  if (isRow(draft)) {
    return rowFields(field).every((c) => isBlank(c, draft.cells[c.name] ?? null));
  }
  if (typeof draft === "string") return draft.trim() === "";
  if (isDateTime(draft)) return draft.wall.trim() === "";
  if ("number" in draft) return draft.number.trim() === "";
  return false;
}

/**
 * The JSON the API takes for a draft, or what's wrong with it. Blank is null:
 * whether a field can be blank is the caller's check.
 */
export function encode(field: FieldDef, draft: Draft, type: Schemaed, read?: Read): Encoded {
  return encodeWith(field, draft, propertySchema(type, field.name), read);
}

/** What's sent for a draft that's checked: its stored value where it's still as read. */
function keeping(one: Encoded, stored: Kept): Encoded {
  return one.ok && stored.found ? ok(stored.value) : one;
}

/** A draft as a value to search for: as the API takes it, without the field's rules. */
export function encodeValue(field: FieldDef, draft: Draft): Encoded {
  return encodeWith(field, draft, {});
}

function encodeWith(field: FieldDef, draft: Draft, schema: PropertySchema, read?: Read): Encoded {
  if (field.type === "list") return encodeList(field, draft as Draft[], schema, read);
  return keeping(encodeOne(field, draft, schema), stillRead(field, draft, read));
}

/** A list's items as the API takes them, or what's wrong with each: those still as read as
 * they were stored. Blank items are left out, unless one was stored so. */
function* encodedItems(
  item: FieldDef,
  drafts: Draft[] | null,
  schema: PropertySchema,
  read: Read | undefined,
): Generator<{ draft: Draft; blank: boolean; sent: Encoded }> {
  const kept = keptItems(item, read);
  for (const draft of drafts ?? []) {
    const stored = kept(draft);
    if (isBlank(item, draft)) {
      if (stored.found) yield { draft, blank: true, sent: ok(stored.value) };
      continue;
    }
    const sent = keeping(encodeWith(item, draft, schema.items ?? {}), stored);
    yield { draft, blank: false, sent };
  }
}

/** A list as the API takes it: with no items left it's an empty list, which whether a field
 * can be is the caller's check. */
function encodeList(
  field: FieldDef,
  drafts: Draft[] | null,
  schema: PropertySchema,
  read: Read | undefined,
): Encoded {
  const item = itemField(field);
  const values: unknown[] = [];
  let index = 0;
  for (const { blank, sent } of encodedItems(item, drafts, schema, read)) {
    if (!blank) index += 1;
    const where = item.type === "row" ? "Row" : "Item";
    if (!sent.ok) return fail(`${where} ${String(index)}: ${sent.error}`);
    values.push(sent.value);
  }
  if (values.length === 0) return ok([]);
  if (schema.minItems != null && values.length < schema.minItems) {
    return fail(`Add at least ${String(schema.minItems)}.`);
  }
  if (schema.maxItems != null && values.length > schema.maxItems) {
    return fail(`Add at most ${String(schema.maxItems)}: there are ${String(values.length)}.`);
  }
  return ok(values);
}

/** A list's items as Iki would store them, to compare with those it has: a row with each of
 * its fields, defaults filled in, and the unit each quantity was entered in. One that can't
 * be saved as it's typed is undefined, which is no stored item. */
export function itemsToStore(field: FieldDef, draft: Draft, type: Schemaed, read: Read): unknown[] {
  const schema = propertySchema(type, field.name);
  const item = itemField(field);
  return Array.from(encodedItems(item, draft as Draft[] | null, schema, read), (each) => {
    if (!each.sent.ok) return undefined;
    if (item.type !== "row" || each.blank) return each.sent.value;
    return rowToStore(
      item,
      each.draft as RowDraft,
      each.sent.value as Record<string, unknown>,
      schema.items ?? {},
    );
  });
}

function rowToStore(
  field: FieldDef,
  draft: RowDraft,
  sent: Record<string, unknown>,
  schema: PropertySchema,
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const cell of rowFields(field)) {
    const value = sent[cell.name] ?? schema.properties?.[cell.name]?.default ?? null;
    out[cell.name] = value;
    if (!cell.entered_unit_field) continue;
    out[cell.entered_unit_field] = value === null ? null : (givenUnit(value) ?? cell.unit);
    // Sent in the unit it was entered in, which Iki converts back to the value it was.
    const read = draft.read;
    if (
      read &&
      givenUnit(value) !== undefined &&
      same(draft.cells[cell.name], read.cells[cell.name]) &&
      showsExactly(cell, value as { value: number }, read.values)
    ) {
      out[cell.name] = read.values[cell.name];
    }
  }
  return out;
}

/** The unit a quantity is sent in, or undefined for a bare number, in its field's own. */
function givenUnit(value: unknown): string | undefined {
  return typeof value === "object" && value !== null
    ? (value as { unit?: string }).unit
    : undefined;
}

/** Whether a quantity shown in the unit it was entered in is all of its stored value: a form
 * shows 12 digits, so one stored with more would be sent back rounded. */
function showsExactly(
  cell: FieldDef,
  shown: { value: number },
  values: Record<string, unknown>,
): boolean {
  const unit = enteredUnit(cell, values);
  const stored = values[cell.name];
  if (unit?.scale == null || typeof stored !== "number") return false;
  const offset = unit.offset ?? 0;
  const size = Math.max(Math.abs(stored * unit.scale), Math.abs(offset));
  return Math.abs(stored * unit.scale + offset - shown.value) <= 4 * Number.EPSILON * size;
}

/** A value that isn't a list's: a row, or one of a single kind. */
function encodeOne(field: FieldDef, draft: Draft, schema: PropertySchema): Encoded {
  if (isBlank(field, draft)) return ok(null);
  if (field.type === "row") return encodeRow(field, draft as RowDraft, schema);
  switch (field.type) {
    case "string": {
      const value = (draft as string).trim();
      const problem = textProblem(schema, value);
      return problem ? fail(problem) : ok(value);
    }
    case "text": {
      const value = draft as string;
      const problem = textProblem(schema, value);
      return problem ? fail(problem) : ok(value);
    }
    case "int": {
      const value = (draft as string).trim();
      if (!WHOLE.test(value)) return fail("Enter a whole number, such as 42.");
      const parsed = Number(value);
      if (!Number.isSafeInteger(parsed)) return fail("That number is too large.");
      const problem = rangeProblem(schema, parsed);
      return problem ? fail(problem) : ok(parsed);
    }
    case "float": {
      const value = (draft as string).trim();
      if (!DECIMAL.test(value)) return fail("Enter a number, such as 1.5 or 2e-3.");
      const parsed = Number(value);
      if (!Number.isFinite(parsed)) return fail("That number is too large.");
      const problem = rangeProblem(schema, parsed);
      return problem ? fail(problem) : ok(parsed);
    }
    case "quantity": {
      const q = draft as QuantityDraft;
      const value = q.number.trim();
      if (!DECIMAL.test(value)) return fail("Enter a number, such as 1.5 or 2e-3.");
      const parsed = Number(value);
      if (!Number.isFinite(parsed)) return fail("That number is too large.");
      const unit = q.unit === OTHER_UNIT ? q.other.trim() : q.unit;
      if (!unit) return fail("Enter the unit, as a UCUM code such as mg/mL.");
      if (unit !== field.unit) return ok({ value: parsed, unit });
      const problem = rangeProblem(schema, parsed, field.unit_symbol ?? unit);
      return problem ? fail(problem) : ok(parsed);
    }
    case "bool":
      return ok(draft === "true");
    case "enum":
      return ok(draft);
    case "date":
      return /^\d{4}-\d{2}-\d{2}$/.test(draft as string)
        ? ok(draft)
        : fail("Enter a date, such as 2026-03-01.");
    case "datetime":
      return encodeDateTime(draft as DateTimeDraft);
    case "ref":
    case "person":
      return ok((draft as Picked).id);
    case "file": {
      const file = draft as Picked;
      return file.uploading ? fail(`Wait for ${file.title} to finish uploading.`) : ok(file.id);
    }
    case "json":
      try {
        return ok(JSON.parse(draft as string));
      } catch {
        return fail('Enter valid JSON, such as {"key": 1}.');
      }
    default:
      return ok(draft);
  }
}

/** What a typed time reads as: the instant it names; the two it could be, where the clocks
 * go back, to choose from; or why it's none. */
export type WallReading =
  | { kind: "blank" }
  | { kind: "invalid"; message: string }
  | { kind: "one"; wall: WallTime; instant: Instant }
  | { kind: "two"; wall: WallTime; instants: [Instant, Instant]; message: string; clock: string }
  | { kind: "none"; message: string };

function clockOf(wall: WallTime): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(wall.hour)}:${pad(wall.minute)}${wall.second ? `:${pad(wall.second)}` : ""}`;
}

function dayOf(wall: WallTime): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return formatDate(`${String(wall.year).padStart(4, "0")}-${pad(wall.month)}-${pad(wall.day)}`);
}

export function readDateTime(draft: DateTimeDraft): WallReading {
  if (!draft.wall.trim()) return { kind: "blank" };
  const wall = readWall(draft.wall);
  if (!wall) return { kind: "invalid", message: "Enter a date and time." };
  const found = instantsAt(wall);
  const change = clockChange(wall);
  const zone = browserZone();
  const clock = clockOf(wall);
  const [first, second] = found;
  if (first && !second) return { kind: "one", wall, instant: first };
  if (first && second) {
    const how = change ? `: the clocks go back from ${change.from} to ${change.to}` : "";
    return {
      kind: "two",
      wall,
      instants: [first, second],
      clock,
      message: `${clock} happens twice on ${dayOf(wall)} in ${zone}${how}. Choose which.`,
    };
  }
  const how = change ? `: the clocks go forward from ${change.from} to ${change.to}` : "";
  return {
    kind: "none",
    message:
      `${clock} doesn’t happen on ${dayOf(wall)} in ${zone}${how}. ` +
      "Enter the time the clocks showed.",
  };
}

/** One of the two instants a time names where the clocks go back, as a choice says it:
 * "01:30 at UTC-07:00 (08:30 UTC), before the clocks go back". */
export function instantChoice(clock: string, instant: Instant, first: boolean): string {
  const utc = new Date(instant.ms).toISOString().slice(11, 16);
  const when = first ? "before the clocks go back" : "after the clocks go back";
  return `${clock} at ${offsetText(instant.offset)} (${utc} UTC), ${when}`;
}

/**
 * A time as the API takes it. One read from a value, and not changed, is that value, byte
 * for byte. A changed one is the instant typed, to the fraction of a second typed; where
 * the seconds weren't changed, to the fraction the value had, which can be finer than an
 * input shows. A time the clocks show twice needs its choice; one they never show is
 * refused.
 */
export function encodeDateTime(draft: DateTimeDraft): Encoded {
  const stored = draft.stored;
  if (draft.wall.trim() === stored?.wall && draft.offset === stored.offset) {
    return ok(stored.value);
  }
  const reading = readDateTime(draft);
  switch (reading.kind) {
    case "blank":
      return ok(null);
    case "invalid":
    case "none":
      return fail(reading.message);
    default:
  }
  let instant: Instant;
  if (reading.kind === "two") {
    const chosen = reading.instants.find((i) => i.offset === draft.offset);
    if (!chosen) return fail(reading.message);
    instant = chosen;
  } else {
    instant = reading.instant;
  }
  const seconds = (text: string) => text.trim().slice(16);
  const fraction =
    stored && seconds(draft.wall) === seconds(stored.wall)
      ? stored.fraction
      : reading.wall.fraction;
  return ok(isoText(instant.ms, fraction));
}

/** What drafts have chosen, wherever it is in them (a list's, a row's): records, people and
 * files. */
export function pickedIn(drafts: Iterable<Draft>): Picked[] {
  const out: Picked[] = [];
  const visit = (draft: Draft) => {
    if (draft === null || typeof draft === "string" || isDateTime(draft)) return;
    if (Array.isArray(draft)) draft.forEach(visit);
    else if ("cells" in draft) Object.values(draft.cells).forEach(visit);
    else if ("title" in draft) out.push(draft);
  };
  for (const draft of drafts) visit(draft);
  return out;
}

/** The files drafts hold: each one still uploading, and each uploaded, by name. */
export function filesIn(drafts: Iterable<Draft>): { uploading: string[]; uploaded: string[] } {
  const picked = pickedIn(drafts);
  return {
    uploading: picked.filter((p) => p.uploading).map((p) => p.title),
    uploaded: picked
      .filter((p) => !p.uploading && p.id && p.size !== undefined)
      .map((p) => p.title),
  };
}

/** Whether a field's draft is still the one read, so it's sent as it was stored. Not a
 * list's or a row's, whose items and fields are each kept as read (below), nor a quantity
 * entered in its own units, which is given in that unit to keep it (ADR 0316). */
function stillRead(field: FieldDef, draft: Draft, read: Read | undefined): Kept {
  const value = read?.value;
  return value !== null &&
    value !== undefined &&
    field.type !== "row" &&
    !field.entered_unit_field &&
    same(draft, read?.draft)
    ? { found: true, value }
    : { found: false };
}

/** A stored value an item or field is still as read, if it is. */
type Kept = { found: true; value: unknown } | { found: false };

/**
 * For a list's items, each stored value whose draft an item still is: found once each, so
 * two items alike are each their own. A row isn't matched whole: its fields are, by the row
 * it was read from, which survives an edit to its other fields.
 */
function keptItems(item: FieldDef, read: Read | undefined): (draft: Draft) => Kept {
  const drafts = Array.isArray(read?.draft) ? read.draft : [];
  const values = Array.isArray(read?.value) ? (read.value as unknown[]) : [];
  const unused = new Set(drafts.keys());
  return (draft) => {
    if (item.type !== "row" && drafts.length === values.length) {
      for (const index of unused) {
        if (same(draft, drafts[index])) {
          unused.delete(index);
          return { found: true, value: values[index] };
        }
      }
    }
    return { found: false };
  };
}

/** A row's field still as it was read: its stored value, as the API takes it back. A
 * quantity entered in its own units is given in that unit, which sets its unit field
 * (ADR 0316), so it's encoded from its draft; so is a blank one, which is left out. */
function readCell(cell: FieldDef, draft: RowDraft, d: Draft): Kept {
  const read = draft.read;
  if (!read || !(cell.name in read.cells) || !same(d, read.cells[cell.name])) {
    return { found: false };
  }
  const value = read.values[cell.name];
  if (value === null || value === undefined) return { found: false };
  if (cell.type === "quantity" && enteredUnit(cell, read.values)) return { found: false };
  return { found: true, value };
}

/** A row (ADR 0137) as the API takes it: each field's value, a blank one left out. A field
 * still as it was read is sent as it was stored. */
function encodeRow(field: FieldDef, draft: RowDraft, schema: PropertySchema): Encoded {
  const out: Record<string, unknown> = {};
  for (const cell of rowFields(field)) {
    const d = draft.cells[cell.name] ?? null;
    const stored = readCell(cell, draft, d);
    if (isBlank(cell, d)) {
      const given = schema.properties?.[cell.name];
      const optional = given?.default !== undefined || !cell.required;
      if (!optional) return fail(`${cell.label}: ${blankMessage(cell)}`);
      // Left out, unless it was stored so (an empty text).
      if (stored.found) out[cell.name] = stored.value;
      continue;
    }
    const property = schema.properties?.[cell.name] ?? {};
    const value = property.anyOf?.find((s) => (s as { type?: string }).type !== "null");
    // Checked even as read, as the server checks it again; sent as stored.
    const one = keeping(
      encodeWith(cell, d, value ? { ...value, default: property.default } : property),
      stored,
    );
    if (!one.ok) return fail(`${cell.label}: ${one.error}`);
    out[cell.name] = one.value;
  }
  return ok(out);
}

/** Whether two JSON values are the same (an edit sends only what changed). */
export function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
}

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([k, v]) => [k, canonical(v)]),
    );
  }
  return value;
}

/** What to say of a required field left blank: enter text, choose a value, add items. */
export function blankMessage(field: FieldDef): string {
  switch (field.type) {
    case "enum":
    case "bool":
      return `Choose ${inSentence(field.label)}.`;
    case "ref":
    case "file":
    case "person":
      return `Choose ${inSentence(field.label)}.`;
    case "list":
      return `Add at least one ${inSentence(field.label)}.`;
    default:
      return `Enter ${inSentence(field.label)}.`;
  }
}
