/**
 * A notebook entry's result tables (ADR 0335, 62v): a table bound to a record type, its
 * fields as columns in the order chosen, each quantity column read in the unit chosen, and
 * rows typed into it. Iki checks the cells as they're typed, the way it checks a spreadsheet
 * import, and submitting makes a record of each row that passes: those that don't stay to
 * be put right and sent again under the same submission.
 *
 * Each row has its own ID, made here, which stays with it through autosaves and retries: a
 * row's problems, its record and its place in a submission all go by it.
 */

import type { Schemas } from "@ikisci/sdk";

export type ResultTable = Schemas["NotebookResultTable"];
export type ResultRow = ResultTable["rows"][number];
export type ResultColumn = ResultTable["columns"][number];
export type Cell = ResultRow["cells"][number];
export type FieldTarget = Schemas["FieldTargetOut"];
export type Capture = Schemas["NotebookCaptureOut"];
export type CaptureRow = Capture["rows"][number];

/** As many rows and columns as a table can have. */
export const MAX_ROWS = 100;
export const MAX_COLUMNS = 50;

/** A row ID of the shape Iki takes (a UUID), made here. */
export function newRowId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
  bytes[6] = ((bytes[6] ?? 0) & 0x0f) | 0x40;
  bytes[8] = ((bytes[8] ?? 0) & 0x3f) | 0x80;
  const hex = [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function emptyRow(columns: number): ResultRow {
  return { id: newRowId(), cells: Array.from({ length: columns }, () => null) };
}

/** A new table of `type`, with its columns and one empty row to type in. */
export function newTable(type: string, columns: ResultColumn[], rows = 1): ResultTable {
  return {
    type,
    columns,
    rows: Array.from({ length: rows }, () => emptyRow(columns.length)),
  };
}

/** A cell as its box shows it. */
export function cellText(cell: Cell | undefined): string {
  if (cell === null || cell === undefined) return "";
  if (Array.isArray(cell))
    return cell.map((item) => (item === null ? "" : String(item))).join(", ");
  return String(cell);
}

/** What's typed in a box, as the cell Iki reads: blank is null; text is sent as typed, for
 * Iki to read as the field's type and the column's unit, as a spreadsheet's cell is. */
export function cellOf(text: string): Cell {
  const clean = text.replaceAll("\u0000", "");
  return clean.trim() ? clean : null;
}

/** Whether a row has nothing typed in it. */
export function blankRow(row: ResultRow): boolean {
  return row.cells.every((cell) => cellText(cell).trim() === "");
}

/** The table with `columns` in place of its own, each row's cells moved with their field:
 * changed before any row is submitted. */
export function withColumns(table: ResultTable, columns: ResultColumn[]): ResultTable {
  const at = new Map(table.columns.map((c, i) => [c.field, i]));
  return {
    ...table,
    columns,
    rows: table.rows.map((row) => ({
      ...row,
      cells: columns.map((c) => {
        const i = at.get(c.field);
        return i === undefined ? null : (row.cells[i] ?? null);
      }),
    })),
  };
}

/** Text copied from a spreadsheet, as its rows of cells: tab-separated, a line a row. */
export function pastedGrid(text: string): string[][] {
  const lines = text.replace(/\r\n?/g, "\n").replace(/\n$/, "").split("\n");
  return lines.map((line) => line.split("\t"));
}

/**
 * The rows with `grid` pasted in from the cell at (`row`, `column`): across the columns
 * after it and down the rows after it, adding rows as it needs them. Submitted rows aren't
 * changed: pasting stops before the first. What didn't fit (columns past the last, rows
 * past the most a table holds) is counted.
 */
export function pasteInto(
  table: ResultTable,
  row: number,
  column: number,
  grid: readonly (readonly string[])[],
  locked: ReadonlySet<string>,
): { rows: ResultRow[]; cut: boolean } {
  const rows = table.rows.map((r) => ({ ...r, cells: [...r.cells] }));
  let cut = false;
  for (const [i, values] of grid.entries()) {
    const at = row + i;
    if (at >= MAX_ROWS) {
      cut = true;
      break;
    }
    let target = rows[at];
    if (!target) {
      target = emptyRow(table.columns.length);
      rows.push(target);
    }
    if (locked.has(target.id)) {
      cut = true;
      break;
    }
    for (const [j, value] of values.entries()) {
      const to = column + j;
      if (to >= table.columns.length) {
        cut = true;
        break;
      }
      target.cells[to] = cellOf(value);
    }
  }
  return { rows, cut };
}

export interface RowProblems {
  /** Problems with a cell, by its column's position. */
  cells: Map<number, string[]>;
  /** Problems with the row as a whole: a duplicate, a record that already exists. */
  row: string[];
}

/** Each row's problems, by its ID, from Iki's check or submission. */
export function problemsOf(rows: readonly CaptureRow[]): Map<string, RowProblems> {
  const out = new Map<string, RowProblems>();
  for (const row of rows) {
    if (!row.problems.length) continue;
    const found: RowProblems = { cells: new Map(), row: [] };
    for (const problem of row.problems) {
      if (problem.column === null) {
        found.row.push(problem.detail);
      } else {
        const list = found.cells.get(problem.column) ?? [];
        list.push(problem.detail);
        found.cells.set(problem.column, list);
      }
    }
    out.set(row.id, found);
  }
  return out;
}

/** The rows Iki made records of, by ID, with the records. */
export function submittedRows(capture: Capture | undefined): Map<string, CaptureRow> {
  return new Map(
    (capture?.rows ?? []).filter((r) => r.status === "submitted").map((r) => [r.id, r]),
  );
}

/** What a submission came to, in a sentence. */
export function submissionText(capture: Capture): string {
  const made = capture.rows.filter((r) => r.status === "submitted").length;
  const failed = capture.rows.filter((r) => r.status === "invalid").length;
  const rows = (n: number) => `${String(n)} ${n === 1 ? "row" : "rows"}`;
  if (capture.complete) return `All ${rows(made)} submitted.`;
  if (!failed) return `${rows(made)} submitted.`;
  return `${rows(made)} submitted. ${rows(failed)} ${failed === 1 ? "needs" : "need"} correcting: fix the highlighted cells and submit again.`;
}

/** A column's heading: its field's label, and the unit its cells are read in, as its
 * symbol. */
export function columnHeading(
  column: ResultColumn,
  target: Pick<FieldTarget, "label" | "unit"> | undefined,
  units: readonly Schemas["UnitOption"][] = [],
): string {
  const label = target?.label ?? column.field;
  const unit = column.unit ?? target?.unit;
  return unit ? `${label} (${unitSymbol(units, unit)})` : label;
}

/** Whether the field holds a quantity, whose column can be read in another unit. */
export function hasUnits(target: FieldTarget | undefined): boolean {
  return Boolean(target && (target.unit ?? target.units.length));
}

type UnitOption = Schemas["UnitOption"];

/** A field's units as its type gives them: each UCUM code with the symbol people write. */
export function inputUnits(
  types: readonly {
    name: string;
    fields: readonly { name: string; input_units: UnitOption[] }[];
  }[],
  type: string,
  field: string,
): readonly UnitOption[] {
  return (
    types.find((t) => t.name === type)?.fields.find((f) => f.name === field)?.input_units ?? []
  );
}

/** A unit as people read it, µg/mL for ug/mL, from its field's units; the code itself for a
 * unit the field doesn't list. The code stays what's saved. */
export function unitSymbol(units: readonly UnitOption[], code: string): string {
  return units.find((u) => u.code === code)?.symbol ?? code;
}
