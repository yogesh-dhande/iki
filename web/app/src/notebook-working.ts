/**
 * Working tables and named values in a notebook entry (ADR 0335, 62v): the bench arithmetic
 * an entry records but that isn't data, such as a dilution series or a master mix. Named
 * columns with units, rows kept by their own IDs, cells that hold a number, a label or a
 * record, a column calculated by a formula from its row and from values named in the entry,
 * and an actual amount beside its planned one, with the difference.
 *
 * Iki calculates: the editor sends its tables to the server's preview, which runs the same
 * arithmetic a signature checks, and copies what it calculated into the document. What's
 * here checks only what a save would be refused for (names, the formula language, units of
 * one kind), so a table is never sent as Iki wouldn't take it, and offers what a formula can
 * name as it's typed.
 */

import type { Schemas } from "@ikisci/sdk";

import limits from "../../../spec/src/iki_spec/working_limits.json";
import { expressionRenderer } from "./apps";

export type WorkingTable = Schemas["WorkingTable"];
export type WorkingColumn = Schemas["WorkingColumn"];
export type WorkingRow = Schemas["WorkingRow"];
export type WorkingCell = WorkingRow["cells"][string];
export type UnitKind = Schemas["WorkingUnitKindOut"];
export type WorkingRecordPin = Schemas["NotebookEntityPin"];

/** As many columns, rows and named values as Iki keeps in one table or block. */
export const MAX_COLUMNS = limits.columns;
export const MAX_ROWS = limits.rows;
export const MAX_VALUES = limits.values;

/** A named value as the editor holds it: its name and number as typed. */
export interface NamedValue {
  key: string;
  name: string;
  value: string;
  unit: string | null;
}

let counter = 0;
function newKey(): string {
  counter += 1;
  return `value-${Date.now().toString(36)}-${String(counter)}`;
}

/** A row's ID: a UUID the row keeps however it moves, made here. */
export function newRowId(): string {
  return crypto.randomUUID();
}

// --- Names ---------------------------------------------------------------------------------

/** Why a name can't be used in a formula, or null. */
export async function nameProblem(name: string, signal?: AbortSignal): Promise<string | null> {
  const answer = await checkGrammar([name], [], signal);
  return answer.names[0] ?? null;
}

/** A name a formula can use, made from a label: “Final volume (µL)” → final_volume. */
export async function nameFrom(
  label: string,
  taken: ReadonlySet<string> = new Set(),
  signal?: AbortSignal,
): Promise<string> {
  const words = label
    .normalize("NFKD")
    .replace(/[^\x20-\x7e]/g, "")
    .toLowerCase()
    .replace(/\([^)]*\)/g, " ")
    .split(/[^a-z0-9]+/)
    .filter(Boolean);
  let base = words.join("_").slice(0, 56) || "column";
  if (/^\d/.test(base)) base = `c_${base}`;
  if (await nameProblem(base, signal)) base = `${base}_`;
  let name = base;
  for (let n = 2; taken.has(name); n++) name = `${base}_${String(n)}`;
  return name;
}

// --- Cells ---------------------------------------------------------------------------------

const DECIMAL = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;

/** A comma with three digits after it and none before them that start with 0: 1,234 is
 * 1234 with a comma between thousands, or 1.234 with a decimal comma. */
const TWO_WAYS = /^[+-]?[1-9]\d{0,2},\d{3}$/;
/** Thousands apart by commas, with or without a decimal point: 12,345,678 or 1,234.5. */
const GROUPED = /^[+-]?[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?$/;

function typedNumber(text: string): string {
  return text.trim().replace(/−/g, "-");
}

/** A cell's number from what's typed: null for nothing, undefined for what isn't one, or
 * reads two ways. A working table shows its numbers with a decimal point, so a point is
 * always one: 1.234 is 1.234. A comma is a decimal comma where it can only be one, as in
 * 12,5 and 0,811, and is between thousands where it can only be that, as in 1,234.5. */
export function numberOf(text: string): number | null | undefined {
  const plain = plainNumber(text);
  if (plain == null) return plain;
  const value = Number(plain);
  return Number.isFinite(value) ? value : undefined;
}

/** What's typed as a number as JavaScript reads one, with a decimal point and no commas:
 * null for nothing, undefined for what isn't one (`numberOf`). */
function plainNumber(text: string): string | null | undefined {
  const t = typedNumber(text);
  if (!t) return null;
  if (TWO_WAYS.test(t)) return undefined;
  const plain = GROUPED.test(t)
    ? t.replace(/,/g, "")
    : /^[+-]?\d+,\d+$/.test(t)
      ? t.replace(",", ".")
      : t.replace(/[\s_]/g, "");
  return DECIMAL.test(plain) ? plain : undefined;
}

/** A number then a unit, as “25 uL”, “0.5mL” or “1,5 mL”: the number as `numberOf` reads
 * it, and the unit as written. */
const WITH_UNIT = /^([+\-−]?(?:\d[\d,]*(?:\.\d*)?|\.\d+)(?:[eE][+\-−]?\d+)?)\s*(\D.*)$/su;

function splitUnit(text: string): { number: string; unit: string } | null {
  const found = WITH_UNIT.exec(text.trim());
  if (!found?.[1] || !found[2]) return null;
  return { number: found[1], unit: found[2].trim() };
}

/** Whether what's typed reads as two numbers, as 1,234 does. */
export function readsTwoWays(text: string): boolean {
  return TWO_WAYS.test(typedNumber(text));
}

/** Why what's typed for a number isn't one, said for its cell. */
export function numberProblem(text: string): string {
  const t = typedNumber(text);
  if (TWO_WAYS.test(t)) {
    const [whole, part] = t.split(",");
    return `“${t}” reads as ${whole ?? ""}${part ?? ""} or ${whole ?? ""}.${part ?? ""}: type it without the comma, or with a decimal point.`;
  }
  return `“${t}” isn’t a number.`;
}

export function isRecord(cell: WorkingCell | undefined): cell is { entity_id: string } {
  return typeof cell === "object" && cell !== null;
}

/** A number as a working table shows it: up to 6 significant digits, as typed otherwise. */
export function shownNumber(value: number): string {
  if (Number.isInteger(value) && Math.abs(value) < 1e15) return String(value);
  const short = Number(value.toPrecision(6));
  return Math.abs(short) >= 1e-4 && Math.abs(short) < 1e15
    ? String(short)
    : short.toExponential().replace("e+", "e");
}

/** A difference, signed: +5, −0.2. */
export function shownDifference(value: number): string {
  const text = shownNumber(Math.abs(value));
  return value > 0 ? `+${text}` : value < 0 ? `−${text}` : "0";
}

/** A cell as text, to copy or edit: a number as it's kept, a record as its name. */
export function cellText(cell: WorkingCell | undefined, recordName?: (id: string) => string) {
  if (cell == null) return "";
  if (typeof cell === "number") return String(cell);
  if (typeof cell === "string") return cell;
  return recordName ? recordName(cell.entity_id) : "";
}

// --- Columns ---------------------------------------------------------------------------------

/** What a column holds: numbers typed in, text (labels such as a fraction's name), a
 * formula's result, or an actual amount beside the planned one in another column. */
export type ColumnKind = "typed" | "text" | "formula" | "actual";

export function columnKind(column: WorkingColumn): ColumnKind {
  if (column.type === "text") return "text";
  return column.formula ? "formula" : column.planned ? "actual" : "typed";
}

/** Whether a column's cells can hold a record: text, or numbers typed with no unit. */
export function takesRecords(column: WorkingColumn): boolean {
  const kind = columnKind(column);
  return kind === "text" || (kind === "typed" && !column.unit);
}

/** Text as a text cell keeps it: on one line, at most 200 characters. */
export const MAX_TEXT = 200;
export function textOf(text: string): string {
  return (
    text
      // eslint-disable-next-line no-control-regex -- line breaks and tabs, pasted, are spaces
      .replace(/[\x00-\x1f\x7f-\x9f]+/g, " ")
      .trim()
      .slice(0, MAX_TEXT)
  );
}

/** A new table: a label for what's measured out, a column for how much, and three rows. */
export function newWorkingTable(): WorkingTable {
  return {
    columns: [
      { name: "item", label: "Item", type: "text" },
      { name: "amount", label: "Amount" },
    ],
    rows: [0, 1, 2].map(() => ({ id: newRowId(), cells: {} })),
  };
}

export function newValue(): NamedValue {
  return { key: newKey(), name: "", value: "", unit: null };
}

export function valuesFrom(values: Schemas["WorkingValuesBlock"]["working_values"]): NamedValue[] {
  return Object.entries(values).map(([name, v]) => ({
    key: newKey(),
    name,
    value: v.value == null ? "" : String(v.value),
    unit: v.unit ?? null,
  }));
}

export function valuesOf(
  values: readonly NamedValue[],
): Schemas["WorkingValuesBlock"]["working_values"] {
  return Object.fromEntries(
    values
      .filter((v) => v.name.trim())
      .map((v) => [
        v.name.trim(),
        { value: numberOf(v.value) ?? null, ...(v.unit ? { unit: v.unit } : {}) },
      ]),
  );
}

/** The table without what Iki works out on each save: pins and differences. */
export function withoutDerived(table: WorkingTable): WorkingTable {
  return { ...table, rows: table.rows.map((r) => ({ id: r.id, cells: r.cells })) };
}

// --- Units ----------------------------------------------------------------------------------

export interface UnitInfo {
  symbol: string;
  /** What it measures, such as Volume: units of a kind convert to each other. */
  kind: string;
  /** Its size in UCUM's base units, exactly: numerator and denominator. */
  factor: Fraction | null;
}

/** An exact number: numerator and denominator, the denominator positive. */
type Fraction = readonly [bigint, bigint];

/** A factor as Iki gives it, “1/1000” or “86400”; null for one that isn't. */
function fractionOf(text: string): Fraction | null {
  const found = /^(-?\d+)(?:\/(\d+))?$/.exec(text);
  if (!found?.[1]) return null;
  const d = BigInt(found[2] ?? "1");
  return d > 0n ? [BigInt(found[1]), d] : null;
}

export function unitIndex(kinds: readonly UnitKind[] | undefined): ReadonlyMap<string, UnitInfo> {
  const index = new Map<string, UnitInfo>();
  for (const kind of kinds ?? []) {
    for (const unit of kind.units) {
      index.set(unit.code, {
        symbol: unit.symbol,
        kind: kind.label,
        factor: fractionOf(unit.factor),
      });
    }
  }
  return index;
}

/** How a unit is compared with what's typed: μ for µ, and without spaces, as “mm Hg”. */
function unitKey(text: string): string {
  return text.replace(/\u00b5/g, "\u03bc").replace(/\s/g, "");
}

/** The listed unit a typed one is, by its code or its symbol, as “uL” or “μL”; a litre
 * may be written l, as in “ul” or “mg/ml”. Undefined for one Iki doesn't list. */
export function unitFrom(typed: string, units: ReadonlyMap<string, UnitInfo>): string | undefined {
  const key = unitKey(typed);
  const litres = key.replace(/(^|[/(.])([munpkμ]?)l(?=$|[/).])/g, "$1$2L");
  for (const wanted of key === litres ? [key] : [key, litres]) {
    for (const [code, info] of units) {
      if (code === wanted || unitKey(info.symbol) === wanted) return code;
    }
  }
  return undefined;
}

function gcd(a: bigint, b: bigint): bigint {
  let [x, y] = [a < 0n ? -a : a, b];
  while (y) [x, y] = [y, x % y];
  return x;
}

/** A plain decimal (`plainNumber`) exactly, or null where its exponent is too far out to
 * work with exactly. */
function exactly(plain: string): Fraction | null {
  const found = /^([+-]?)(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/.exec(plain);
  if (!found) return null;
  const part = found[3] ?? "";
  const exponent = Number(found[4] ?? "0");
  if (Math.abs(exponent) > 400) return null;
  let n = BigInt(`${found[2] ?? ""}${part}` || "0") * (found[1] === "-" ? -1n : 1n);
  let d = 10n ** BigInt(part.length);
  if (exponent >= 0) n *= 10n ** BigInt(exponent);
  else d *= 10n ** BigInt(-exponent);
  return [n, d];
}

/**
 * An amount typed in one unit, in another of its kind, worked out exactly and rounded once:
 * 0.5 mL is 500 μL, 90 min is 1.5 h. Undefined when the two don't convert, or Iki doesn't
 * know how.
 */
export function converted(
  plain: string,
  from: string,
  to: string,
  units: ReadonlyMap<string, UnitInfo>,
): number | undefined {
  const a = units.get(from);
  const b = units.get(to);
  const value = exactly(plain);
  if (!a?.factor || !b?.factor || a.kind !== b.kind || !value || !b.factor[0]) return undefined;
  let n = value[0] * a.factor[0] * b.factor[1];
  let d = value[1] * a.factor[1] * b.factor[0];
  if (d < 0n) [n, d] = [-n, -d];
  const common = gcd(n, d) || 1n;
  const result = Number(n / common) / Number(d / common);
  return Number.isFinite(result) ? result : undefined;
}

/**
 * What's typed in a column of numbers: a number, as `numberOf` reads it; or an amount with
 * a unit that converts to the column's, such as 0.5 mL in a column of μL, in the column's
 * unit. Null for nothing, undefined for what's neither (`amountProblem` says why).
 */
export function amountOf(
  text: string,
  column: WorkingColumn,
  units: ReadonlyMap<string, UnitInfo>,
): number | null | undefined {
  const value = numberOf(text);
  if (value !== undefined || !column.unit) return value;
  const split = splitUnit(text);
  const plain = split ? plainNumber(split.number) : undefined;
  if (!split || !plain) return undefined;
  const unit = unitFrom(split.unit, units);
  if (unit === column.unit) return Number(plain);
  return unit === undefined ? undefined : converted(plain, unit, column.unit, units);
}

/** Why what's typed in a column of numbers isn't an amount it takes (`amountOf`). */
export function amountProblem(
  text: string,
  column: WorkingColumn,
  units: ReadonlyMap<string, UnitInfo>,
): string {
  if (readsTwoWays(text)) return numberProblem(text);
  const split = splitUnit(text);
  if (split && readsTwoWays(split.number)) return numberProblem(split.number);
  if (!split || plainNumber(split.number) == null) {
    return takesRecords(column)
      ? "Enter a number, or type @ to choose a record."
      : "Enter a number.";
  }
  if (!column.unit)
    return "Numbers only: set this column’s unit under Column actions → Edit column.";
  const unit = unitFrom(split.unit, units);
  const wanted = unitText(column.unit, units);
  if (unit === undefined)
    return `Enter the amount in ${wanted}: Iki doesn’t know the unit “${split.unit}”.`;
  return `${unitText(unit, units)} doesn’t convert to ${wanted}: enter the amount in ${wanted}, or change the column’s unit under Column actions → Edit column.`;
}

/** A unit as people write it, μL for uL; the code itself for one Iki doesn't list. */
export function unitText(code: string | null | undefined, units: ReadonlyMap<string, UnitInfo>) {
  if (!code) return "";
  return units.get(code)?.symbol ?? code;
}

/** Whether two units convert to each other: false only when both are known and differ. */
export function sameKind(
  a: string | null | undefined,
  b: string | null | undefined,
  units: ReadonlyMap<string, UnitInfo>,
): boolean {
  if (!a || !b) return !a && !b;
  const x = units.get(a);
  const y = units.get(b);
  return !x || !y || x.kind === y.kind;
}

// --- Formulas -------------------------------------------------------------------------------

/** The functions a formula can call. */
export const FUNCTIONS: readonly { name: string; detail: string }[] = [
  { name: "sum", detail: "Adds its values" },
  { name: "mean", detail: "The mean of its values" },
  { name: "sd", detail: "Sample standard deviation of two or more values" },
  { name: "round", detail: "Rounds half to even, to a number of places" },
];
export type Formula =
  | { kind: "number"; value: string }
  | { kind: "name"; name: string }
  | { kind: "field"; name: string; field: string }
  | { kind: "unary"; op: "+" | "-"; of: Formula }
  | { kind: "binary"; op: "+" | "-" | "*" | "/"; left: Formula; right: Formula }
  | { kind: "call"; name: string; args: Formula[] };

interface FormulaProblem {
  message: string;
  at: number;
}
type FormulaReading = { formula: Formula } | { problem: FormulaProblem };
interface GrammarAnswer {
  names: (string | null)[];
  formulas: FormulaReading[];
}

/** Checks names and formulas in one request to the shared Wasm parser. */
export async function checkGrammar(
  names: readonly string[],
  formulas: readonly string[],
  signal?: AbortSignal,
): Promise<GrammarAnswer> {
  signal?.throwIfAborted();
  if (!names.length && !formulas.length) return { names: [], formulas: [] };
  const answer = (await expressionRenderer().working(
    JSON.stringify({ names, formulas }),
  )) as GrammarAnswer;
  signal?.throwIfAborted();
  if (answer.names.length !== names.length || answer.formulas.length !== formulas.length)
    throw new Error("Incomplete working-table grammar response.");
  return answer;
}

/** The parsed formula or its diagnostic, with an offset into the input. */
export async function readFormula(text: string, signal?: AbortSignal): Promise<FormulaReading> {
  const [reading] = (await checkGrammar([], [text], signal)).formulas;
  if (!reading) throw new Error("Missing formula reading.");
  return reading;
}

/** What a formula names: row and entry names, and record fields. */
export function namesIn(formula: Formula): { names: Set<string>; fields: [string, string][] } {
  const names = new Set<string>();
  const fields: [string, string][] = [];
  const walk = (f: Formula) => {
    switch (f.kind) {
      case "name":
        names.add(f.name);
        return;
      case "field":
        fields.push([f.name, f.field]);
        return;
      case "unary":
        walk(f.of);
        return;
      case "binary":
        walk(f.left);
        walk(f.right);
        return;
      case "call":
        f.args.forEach(walk);
        return;
      case "number":
        return;
    }
  };
  walk(formula);
  return { names, fields };
}

function textInFormula(column: WorkingColumn): string {
  return `${column.label} holds text, which a formula can’t calculate with. Name a record’s field in it (${column.name}.field), or a number column.`;
}

/** What a formula names that its table and entry don't have: said before Iki calculates. */
export function unknownNames(
  parsed: Formula,
  table: WorkingTable,
  entryNames: ReadonlySet<string>,
): string | null {
  const columns = new Map(table.columns.map((c) => [c.name, c]));
  const { names, fields } = namesIn(parsed);
  for (const name of names) {
    const column = columns.get(name);
    if (!column && !entryNames.has(name)) {
      return `Nothing in the table or the entry is named ${name}.`;
    }
    if (column && columnKind(column) === "text") return textInFormula(column);
  }
  for (const [name] of fields) {
    const column = columns.get(name);
    if (!column) return `No column is named ${name}.`;
    if (!takesRecords(column)) return `${column.label} holds numbers, not records.`;
  }
  return null;
}

// --- Suggestions while typing a formula ------------------------------------------------------

export interface Suggestion {
  /** What it puts in the formula. */
  insert: string;
  label: string;
  detail: string;
  kind: "column" | "value" | "field" | "function";
}

/** The name being typed where the caret is: where it starts, and the record column it's a
 * field of, after a dot. */
export function typedName(
  text: string,
  caret: number,
): { start: number; prefix: string; of: string | null } | null {
  const before = text.slice(0, caret);
  const match = /(?:([A-Za-z_][A-Za-z_0-9]*)\.)?([A-Za-z_][A-Za-z_0-9]*)?$/.exec(before);
  if (!match || (!match[1] && !match[2])) return null;
  const prefix = match[2] ?? "";
  const start = caret - prefix.length;
  // A number's digits aren't a name: 1e5, 2.5.
  if (/[0-9.]$/.test(text.slice(0, start - (match[1] ? match[1].length + 1 : 0)))) {
    if (!match[1]) return null;
  }
  return { start, prefix, of: match[1] ?? null };
}

export interface SuggestContext {
  table: WorkingTable;
  /** The column whose formula it is, which can't name itself. */
  self: string | null;
  values: readonly { name: string; unit: string | null }[];
  /** A record column's numeric fields, from the types of the records in it. */
  fields: (column: string) => readonly { name: string; label: string; unit: string }[];
  units: ReadonlyMap<string, UnitInfo>;
}

/** What could be typed where the caret is, best first, and what it replaces. */
export function suggest(
  text: string,
  caret: number,
  context: SuggestContext,
): { start: number; end: number; items: Suggestion[] } | null {
  const typed = typedName(text, caret);
  if (!typed) return null;
  const lower = typed.prefix.toLowerCase();
  const fits = (name: string, label = "") =>
    name.toLowerCase().startsWith(lower) || (lower && label.toLowerCase().includes(lower));
  const rest = /^[A-Za-z_0-9]*/.exec(text.slice(caret))?.[0] ?? "";
  const end = caret + rest.length;
  if (typed.of) {
    const items = context
      .fields(typed.of)
      .filter((f) => fits(f.name, f.label))
      .map((f): Suggestion => ({
        insert: f.name,
        label: f.name,
        detail: `${f.label}${f.unit ? ` (${unitText(f.unit, context.units)})` : ""}`,
        kind: "field",
      }));
    return items.length ? { start: typed.start, end, items } : null;
  }
  if (!typed.prefix) return null;
  const columns = context.table.columns
    .filter((c) => c.name !== context.self && fits(c.name, c.label))
    .map((c): Suggestion => ({
      insert: c.name,
      label: c.name,
      detail:
        columnKind(c) === "text"
          ? `Text column: ${c.label}, for its records’ fields`
          : `Column: ${c.label}${c.unit ? ` (${unitText(c.unit, context.units)})` : ""}`,
      kind: "column",
    }));
  const values = context.values
    .filter((v) => v.name && fits(v.name))
    .map((v): Suggestion => ({
      insert: v.name,
      label: v.name,
      detail: `Named value${v.unit ? ` (${unitText(v.unit, context.units)})` : ""}`,
      kind: "value",
    }));
  const functions = FUNCTIONS.filter((f) => f.name.startsWith(lower)).map((f): Suggestion => ({
    insert: `${f.name}(`,
    label: `${f.name}( )`,
    detail: f.detail,
    kind: "function",
  }));
  // Names that start as typed before those found by their label: "reac" offers reactions
  // before per_rxn, labelled Per reaction.
  const items = [...columns, ...values, ...functions]
    .filter((s) => s.insert !== typed.prefix)
    .sort(
      (a, b) =>
        Number(!a.insert.toLowerCase().startsWith(lower)) -
        Number(!b.insert.toLowerCase().startsWith(lower)),
    );
  return items.length ? { start: typed.start, end, items: items.slice(0, 12) } : null;
}

// --- Checking a block before it's saved -------------------------------------------------------

/** The working blocks of a document, as the editor holds them. */
export type WorkingBlock =
  | {
      key: string;
      kind: "working_table";
      working_table: WorkingTable;
      typed?: Record<string, string>;
    }
  | { key: string; kind: "working_values"; values: NamedValue[] };

/** The names an entry's named values give, each with the blocks that name it. */
function namedIn(blocks: readonly { kind: string }[]): Map<string, number> {
  const counts = new Map<string, number>();
  for (const block of blocks as readonly WorkingBlock[]) {
    if (block.kind !== "working_values") continue;
    for (const v of block.values) {
      const name = v.name.trim();
      if (name) counts.set(name, (counts.get(name) ?? 0) + 1);
    }
  }
  return counts;
}

/** The named values an entry has, with their units. */
export function entryValues(
  blocks: readonly { kind: string }[],
): { name: string; unit: string | null }[] {
  return (blocks as readonly WorkingBlock[]).flatMap((b) =>
    b.kind === "working_values"
      ? b.values.filter((v) => v.name.trim()).map((v) => ({ name: v.name.trim(), unit: v.unit }))
      : [],
  );
}

/** Why a named values block can't be saved, or null. */
function valuesProblem(
  values: readonly NamedValue[],
  names: ReadonlyMap<string, number>,
  nameIssues: ReadonlyMap<string, string | null | undefined>,
) {
  if (values.filter((v) => v.name.trim()).length > MAX_VALUES) {
    return `A block holds at most ${String(MAX_VALUES)} named values.`;
  }
  for (const [i, v] of values.entries()) {
    const name = v.name.trim();
    const which = name ? `“${name}”` : `value ${String(i + 1)}`;
    if (!name) {
      if (v.value.trim()) return `Name value ${String(i + 1)}.`;
      continue;
    }
    const problem = nameIssues.get(name);
    if (problem) return `${which}: ${problem}`;
    if ((names.get(name) ?? 0) > 1) return `Another named value in the entry is ${which}.`;
    if (numberOf(v.value) === undefined) {
      return readsTwoWays(v.value)
        ? `${which}: ${numberProblem(v.value)}`
        : `Enter a number for ${which}.`;
    }
  }
  return null;
}

/** Why a table can't be saved, or null. */
export function tableProblem(
  table: WorkingTable,
  typed: Readonly<Record<string, string>> | undefined,
  names: ReadonlyMap<string, number>,
  units: ReadonlyMap<string, UnitInfo>,
  grammar: WorkingGrammar,
): string | null {
  const { columns, rows } = table;
  if (!columns.length) return "Keep at least one column.";
  if (columns.length > MAX_COLUMNS) return `A table has at most ${String(MAX_COLUMNS)} columns.`;
  if (rows.length > MAX_ROWS) return `A table has at most ${String(MAX_ROWS)} rows.`;
  const seen = new Set<string>();
  for (const column of columns) {
    const label = column.label.trim();
    if (!label) return "Give each column a label.";
    if (label.length > 200) return "Shorten the column’s label to 200 characters.";
    const problem = grammar.names.get(column.name);
    if (problem) return `${label}: ${problem}`;
    if (seen.has(column.name)) return `Two columns are named ${column.name}.`;
    seen.add(column.name);
    if (names.has(column.name)) return `${label}: a named value is ${column.name} too.`;
    if ((column.unit ?? "").length > 80) return `${label}: the unit is too long.`;
    if (columnKind(column) === "text" && (column.unit || column.formula || column.planned)) {
      return `${label} holds text: give it no unit, formula or planned column.`;
    }
    if (column.formula != null) {
      const reading = grammar.formulas.get(column.formula);
      if (!reading) throw new Error("Missing formula reading.");
      if ("problem" in reading) return `${label}’s formula: ${reading.problem.message}`;
      const { names } = namesIn(reading.formula);
      const text = columns.find((c) => columnKind(c) === "text" && names.has(c.name));
      if (text) return `${label}’s formula: ${textInFormula(text)}`;
    }
  }
  for (const column of columns) {
    if (!column.planned) continue;
    const planned = columns.find((c) => c.name === column.planned);
    if (!planned || planned.name === column.name) {
      return `${column.label}: choose the column with its planned amount.`;
    }
    if (columnKind(planned) === "text") {
      return `${column.label}: choose a number column for the planned amount, not ${planned.label}.`;
    }
    if (!sameKind(column.unit, planned.unit, units)) {
      return `${column.label} and ${planned.label} need units of one kind to compare.`;
    }
  }
  const byName = new Map(columns.map((c) => [c.name, c]));
  for (const [r, row] of rows.entries()) {
    for (const [name, cell] of Object.entries(row.cells)) {
      const column = byName.get(name);
      if (column && isRecord(cell) && !takesRecords(column)) {
        return `${column.label}, row ${String(r + 1)}: enter a number, not a record.`;
      }
      if (column && typeof cell === "string" && columnKind(column) !== "text") {
        return `${column.label}, row ${String(r + 1)}: enter a number, not text.`;
      }
      if (column && typeof cell === "number" && columnKind(column) === "text") {
        return `${column.label}, row ${String(r + 1)}: it holds text, not a number.`;
      }
    }
  }
  for (const [key, text] of Object.entries(typed ?? {})) {
    const [rowId, name] = key.split(":");
    const r = rows.findIndex((row) => row.id === rowId);
    const column = byName.get(name ?? "");
    if (r < 0 || !column || !text.trim()) continue;
    return `${column.label}, row ${String(r + 1)}: ${amountProblem(text, column, units)}`;
  }
  return null;
}

export function grammarInput(blocks: readonly { kind: string }[]) {
  const names = new Set(namedIn(blocks).keys());
  const formulas = new Set<string>();
  for (const block of blocks as readonly WorkingBlock[]) {
    if (block.kind !== "working_table") continue;
    for (const column of block.working_table.columns) {
      names.add(column.name);
      if (column.formula != null) formulas.add(column.formula);
    }
  }
  return { names: [...names], formulas: [...formulas] };
}

interface WorkingGrammar {
  names: ReadonlyMap<string, string | null | undefined>;
  formulas: ReadonlyMap<string, FormulaReading | undefined>;
}

export async function checkWorking(
  input: ReturnType<typeof grammarInput>,
  signal?: AbortSignal,
): Promise<WorkingGrammar> {
  const answer = await checkGrammar(input.names, input.formulas, signal);
  return {
    names: new Map(input.names.map((name, i) => [name, answer.names[i]])),
    formulas: new Map(input.formulas.map((formula, i) => [formula, answer.formulas[i]])),
  };
}

/** Each working block that can't be saved as it is, by its key, and why. */
export function workingProblems(
  blocks: readonly { key: string; kind: string }[],
  grammar: WorkingGrammar,
  units: ReadonlyMap<string, UnitInfo> = new Map(),
): Map<string, string> {
  const names = namedIn(blocks);
  const out = new Map<string, string>();
  for (const block of blocks) {
    const working = block as WorkingBlock;
    const problem =
      block.kind === "working_values" && working.kind === "working_values"
        ? valuesProblem(working.values, names, grammar.names)
        : block.kind === "working_table" && working.kind === "working_table"
          ? tableProblem(working.working_table, working.typed, names, units, grammar)
          : null;
    if (problem) out.set(block.key, problem);
  }
  return out;
}

// --- Calculating on the server -----------------------------------------------------------------

export type PreviewBlock = Schemas["NotebookWorkingPreview"]["blocks"][number];

/** What the preview is sent: each working block that can be, in the document's order, and
 * the key of each. A block with a problem stays out: its problem is said where it is. */
export function previewOf(
  blocks: readonly { key: string; kind: string }[],
  problems: ReadonlyMap<string, string>,
): { blocks: PreviewBlock[]; keys: string[] } {
  const sent: PreviewBlock[] = [];
  const keys: string[] = [];
  for (const each of blocks) {
    if (problems.has(each.key) || !each.kind.startsWith("working_")) continue;
    const block = each as WorkingBlock;
    if (block.kind === "working_values") {
      sent.push({ kind: "working_values", working_values: valuesOf(block.values) });
      keys.push(block.key);
    } else {
      const table = withoutDerived(block.working_table);
      const formulas = new Set(table.columns.filter((c) => c.formula).map((c) => c.name));
      sent.push({
        kind: "working_table",
        working_table: {
          ...table,
          // A calculated cell is what Iki says it is: what it said before isn't sent.
          rows: table.rows.map((r) => ({ id: r.id, cells: omit(r.cells, formulas) })),
        },
      });
      keys.push(block.key);
    }
  }
  return { blocks: sent, keys };
}

/** Problems the preview found, by block key: each cell's, by `rowId:column`, each row's,
 * the columns', and each named value's. */
export interface WorkingCellProblem {
  detail: string;
  kind?: Schemas["WorkingProblemKind"];
}

export interface WorkingErrors {
  block: string[];
  columns: string[];
  cells: Map<string, WorkingCellProblem[]>;
  values: Map<string, string[]>;
}

export function noErrors(): WorkingErrors {
  return { block: [], columns: [], cells: new Map(), values: new Map() };
}

/** Where a problem's pointer says it is: `#/blocks/3/working_table/rows/<id>/total` from
 * the preview, `#/values/body/3/…` from a checkpoint. */
export function errorsByBlock(
  errors: readonly (WorkingCellProblem & { pointer?: string | null })[],
  keyAt: (index: number) => string | undefined,
): Map<string, WorkingErrors> {
  const out = new Map<string, WorkingErrors>();
  for (const error of errors) {
    const match = /\/(?:blocks|body)\/(\d+)(?:\/(.*))?$/.exec(error.pointer ?? "");
    if (!match) continue;
    const key = keyAt(Number(match[1]));
    if (!key) continue;
    const found = out.get(key) ?? noErrors();
    out.set(key, found);
    const rest = (match[2] ?? "").split("/");
    if (rest[0] === "working_table" && rest[1] === "rows" && rest[2]) {
      const where = rest[3] ? `${rest[2]}:${rest[3]}` : `${rest[2]}:`;
      found.cells.set(where, [...(found.cells.get(where) ?? []), error]);
    } else if (rest[0] === "working_table" && rest[1] === "columns") {
      found.columns.push(error.detail);
    } else if (rest[0] === "working_values" && rest[1]) {
      found.values.set(rest[1], [...(found.values.get(rest[1]) ?? []), error.detail]);
    } else {
      found.block.push(error.detail);
    }
  }
  return out;
}

/** The table with what Iki calculated put in: each formula's cells and each difference, for
 * the rows it calculated. Rows it didn't keep what they had, with calculated cells cleared
 * when `clear` names them. */
export function withCalculated(
  table: WorkingTable,
  calculated: WorkingTable | undefined,
  clear: ReadonlySet<string> = new Set(),
): WorkingTable {
  const formulas = table.columns.filter((c) => c.formula).map((c) => c.name);
  const answers = new Map((calculated?.rows ?? []).map((r) => [r.id, r]));
  return {
    ...table,
    rows: table.rows.map((row) => {
      const answer = answers.get(row.id);
      if (!answer) {
        if (!clear.has(row.id)) return row;
        return rowOf(row.id, omit(row.cells, formulas), { pins: row.pins });
      }
      const cells = omit(row.cells, formulas);
      for (const name of formulas) {
        const value = answer.cells[name];
        if (typeof value === "number") cells[name] = value;
      }
      return rowOf(row.id, cells, { pins: row.pins, differences: answer.differences });
    }),
  };
}

/** Whether two tables hold the same, calculated cells and differences included. */
export function sameTable(a: WorkingTable, b: WorkingTable): boolean {
  return JSON.stringify(withoutPins(a)) === JSON.stringify(withoutPins(b));
}

/** The table without the record revisions a signature pinned. */
export function withoutPins(table: WorkingTable): WorkingTable {
  return {
    ...table,
    rows: table.rows.map((r) => rowOf(r.id, r.cells, { differences: r.differences })),
  };
}

/** A row, with what Iki worked out for it where there's any. */
export function rowOf(
  id: string,
  cells: WorkingRow["cells"],
  worked: { pins?: WorkingRow["pins"]; differences?: WorkingRow["differences"] } = {},
): WorkingRow {
  return {
    id,
    cells,
    ...(worked.differences && Object.keys(worked.differences).length
      ? { differences: worked.differences }
      : {}),
    ...(worked.pins && Object.keys(worked.pins).length ? { pins: worked.pins } : {}),
  };
}

/** A copy without the keys named. */
export function omit<T>(
  record: Readonly<Record<string, T>>,
  keys: Iterable<string>,
): Record<string, T> {
  const gone = new Set(keys);
  return Object.fromEntries(Object.entries(record).filter(([k]) => !gone.has(k)));
}

// --- Copy and paste ----------------------------------------------------------------------------

/** Cells as a spreadsheet copies them: tab between columns, a line per row, and a value with
 * a tab, a line break or a quote in quotes. */
export function toTsv(grid: readonly (readonly string[])[]): string {
  const cell = (v: string) => (/[\t\n\r"]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);
  return grid.map((row) => row.map(cell).join("\t")).join("\n");
}

/** What a spreadsheet copied, as rows of cells: quoted values may hold tabs and lines. */
export function fromTsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  const t = text.replace(/\r\n?/g, "\n");
  for (let i = 0; i < t.length; i++) {
    const c = t.charAt(i);
    if (quoted) {
      if (c === '"' && t.charAt(i + 1) === '"') {
        cell += '"';
        i++;
      } else if (c === '"') {
        quoted = false;
      } else {
        cell += c;
      }
    } else if (c === '"' && cell === "") {
      quoted = true;
    } else if (c === "\t") {
      row.push(cell);
      cell = "";
    } else if (c === "\n") {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else {
      cell += c;
    }
  }
  if (cell !== "" || row.length) {
    row.push(cell);
    rows.push(row);
  }
  return rows;
}
