/**
 * A result table in a notebook entry (ADR 0335, 62v): bound to a record type, its chosen
 * fields as columns, a row typed for each result. Iki checks each cell as it's typed, as it
 * checks a spreadsheet import, and the problem shows on the cell. Submitting makes a record
 * of each row that passes; a row that doesn't stays to be put right and sent again, under
 * the same submission, and a row that made one links to it and can't change here again: a
 * result is corrected on its record.
 *
 * Like a spreadsheet: Enter goes down a row, adding one at the end, and a block copied from
 * a spreadsheet pastes across the cells from where it's pasted.
 */

import { ifMatch, isStale, unwrap } from "@ikisci/sdk";
import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useId, useMemo, useRef, useState, type ClipboardEvent } from "react";

import { iki, problemOf, useApiMutation } from "../api";
import { NOTEBOOK, type EntityType } from "../entities";
import { resultColumnsQuery } from "../notebook-library";
import {
  blankRow,
  cellOf,
  cellText,
  columnHeading,
  emptyRow,
  hasUnits,
  inputUnits,
  MAX_COLUMNS,
  MAX_ROWS,
  newRowId,
  newTable,
  pastedGrid,
  pasteInto,
  problemsOf,
  submissionText,
  submittedRows,
  unitSymbol,
  withColumns,
  type Capture,
  type FieldTarget,
  type ResultColumn,
  type ResultTable,
} from "../notebook-tables";
import { SearchPicker } from "../search-picker";
import { Button, ConfirmDialog, Loading, ProblemAlert, useMessages } from "../ui";
import { cellAnchor } from "../notebook-matches";
import { useEntryContext } from "./notebook-context";

/** How long typing stops before the table is checked: shortened in tests. */
export const tableTiming = { quiet: 600 };

/** The types a table can make records of: concrete, of an attached plugin, not a lab
 * list's options and not the notebook's own. */
export function tableTypes(types: readonly EntityType[]): EntityType[] {
  return types
    .filter(
      (t) =>
        !t.abstract &&
        !t.detached &&
        !t.lab_list &&
        t.name !== "iki/core.Entity" &&
        !t.ancestors.includes("iki/core.NotebookEntry") &&
        !t.name.startsWith("iki/core.Notebook"),
    )
    .sort((a, b) => a.label.localeCompare(b.label));
}

function typeLabel(types: readonly EntityType[], name: string): string {
  return types.find((t) => t.name === name)?.label ?? name;
}

interface TypeChoice {
  id: string;
  type: EntityType;
}

function matchTypes(options: readonly TypeChoice[], typed: string): TypeChoice[] {
  const q = typed.trim().toLowerCase();
  return q
    ? options.filter(
        (o) => o.type.label.toLowerCase().includes(q) || o.type.name.toLowerCase().includes(q),
      )
    : [...options];
}

function renderType(choice: TypeChoice) {
  return (
    <span>
      {choice.type.label} <span className="muted">{choice.type.plugin}</span>
    </span>
  );
}

// --- Choosing columns ----------------------------------------------------------------------

/** The fields chosen as columns, in order, each quantity with the unit its cells are read
 * in; and the fields not chosen, to add. A field that can't be set from a cell says why. */
export function ColumnPicker({
  type,
  types: given,
  fields,
  value,
  onChange,
}: {
  /** The record type the table makes, whose fields say how each unit is written. */
  type: string;
  /** The installed types: the entry's, where none are given. */
  types?: readonly EntityType[];
  fields: readonly FieldTarget[];
  value: readonly ResultColumn[];
  onChange: (columns: ResultColumn[]) => void;
}) {
  const id = useId();
  const context = useEntryContext();
  const types = given ?? context?.types ?? [];
  // Each unit chosen by its code, and shown as people write it: µg/mL, not ug/mL.
  const symbol = (field: string, code: string) => unitSymbol(inputUnits(types, type, field), code);
  const byName = new Map(fields.map((f) => [f.name, f]));
  const chosen = new Set(value.map((c) => c.field));
  const rest = fields.filter((f) => !chosen.has(f.name));
  // A button that adds or removes a column goes with it: focus moves to the control that
  // takes its place, never back to the top of the dialog.
  const root = useRef<HTMLDivElement>(null);
  const focusTo = useRef<string | null>(null);
  useEffect(() => {
    const name = focusTo.current;
    if (!name) return;
    focusTo.current = null;
    const button = root.current?.querySelector<HTMLElement>(
      `button[aria-label="${CSS.escape(name)}"]`,
    );
    (button ?? root.current?.querySelector<HTMLElement>(".nb-columns-title"))?.focus();
  }, [value]);
  const move = (index: number, by: -1 | 1) => {
    const next = [...value];
    const [moved] = next.splice(index, 1);
    if (!moved) return;
    next.splice(index + by, 0, moved);
    onChange(next);
  };
  return (
    <div className="nb-columns" ref={root}>
      <h3 className="nb-columns-title" id={`${id}-chosen`} tabIndex={-1}>
        Columns, in order
      </h3>
      {value.length ? (
        <ol className="nb-columns-list" aria-labelledby={`${id}-chosen`}>
          {value.map((column, index) => {
            const field = byName.get(column.field);
            const label = field?.label ?? column.field;
            return (
              <li key={column.field} className="nb-column">
                <span className="nb-column-name">
                  {label}
                  {field?.required ? <span className="muted"> (required)</span> : null}
                </span>
                {hasUnits(field) ? (
                  <span className="nb-column-unit">
                    <label htmlFor={`${id}-${column.field}-unit`}>Unit</label>
                    <select
                      id={`${id}-${column.field}-unit`}
                      value={column.unit ?? ""}
                      onChange={(event) => {
                        const unit = event.target.value || null;
                        onChange(value.map((c, i) => (i === index ? { ...c, unit } : c)));
                      }}
                    >
                      <option value="">
                        {field?.unit ? symbol(column.field, field.unit) : "The type’s unit"}
                      </option>
                      {(field?.units ?? [])
                        .filter((u) => u !== field?.unit)
                        .map((u) => (
                          <option key={u} value={u}>
                            {symbol(column.field, u)}
                          </option>
                        ))}
                    </select>
                  </span>
                ) : null}
                <span className="nb-column-actions">
                  <Button
                    variant="quiet"
                    label={`Move ${label} left`}
                    disabled={index === 0}
                    onClick={() => {
                      move(index, -1);
                    }}
                  >
                    <span aria-hidden="true">↑</span>
                  </Button>
                  <Button
                    variant="quiet"
                    label={`Move ${label} right`}
                    disabled={index === value.length - 1}
                    onClick={() => {
                      move(index, 1);
                    }}
                  >
                    <span aria-hidden="true">↓</span>
                  </Button>
                  <Button
                    variant="quiet"
                    label={`Remove ${label}`}
                    onClick={() => {
                      onChange(value.filter((_, i) => i !== index));
                      focusTo.current = `Add ${label}`;
                    }}
                  >
                    <span aria-hidden="true">×</span>
                  </Button>
                </span>
              </li>
            );
          })}
        </ol>
      ) : (
        <p className="muted">Add at least one column.</p>
      )}
      {rest.length ? (
        <>
          <h3 className="nb-columns-title" id={`${id}-more`}>
            Fields to add
          </h3>
          <ul className="nb-columns-list" aria-labelledby={`${id}-more`}>
            {rest.map((field, index) => (
              <li key={field.name} className="nb-column">
                <span className="nb-column-name">
                  {field.label}
                  {field.required ? <span className="muted"> (required)</span> : null}
                  {field.why_not ? (
                    <span className="nb-column-why" id={`${id}-${field.name}-why`}>
                      {field.why_not}
                    </span>
                  ) : null}
                </span>
                <span className="nb-column-actions">
                  <Button
                    label={`Add ${field.label}`}
                    disabled={Boolean(field.why_not) || value.length >= MAX_COLUMNS}
                    describedBy={field.why_not ? `${id}-${field.name}-why` : undefined}
                    onClick={() => {
                      onChange([...value, { field: field.name, unit: null }]);
                      const next = rest[index + 1] ?? rest[index - 1];
                      focusTo.current = next ? `Add ${next.label}` : `Remove ${field.label}`;
                    }}
                  >
                    Add
                  </Button>
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  );
}

/** The fields a table starts with: those a record needs, as they're listed. */
function startingColumns(fields: readonly FieldTarget[]): ResultColumn[] {
  return fields.filter((f) => f.required && !f.why_not).map((f) => ({ field: f.name, unit: null }));
}

/**
 * Adding a result table: the type of record its rows make, then its columns. `on` is
 * where its columns are asked: the entry, or for a template's table, its project.
 */
export function NewTableDialog({
  on,
  types,
  onAdd,
  onClose,
}: {
  on: { entry: string } | { project: string };
  types: readonly EntityType[];
  onAdd: (table: ResultTable) => void;
  onClose: () => void;
}) {
  const options = useMemo(() => tableTypes(types).map((t) => ({ id: t.name, type: t })), [types]);
  const [type, setType] = useState<TypeChoice | null>(null);
  const [columns, setColumns] = useState<ResultColumn[] | null>(null);
  const read = useQuery({ ...resultColumnsQuery(on, type?.id ?? ""), enabled: Boolean(type) });
  const fields = read.data?.fields ?? [];
  const shown = columns ?? startingColumns(fields);
  return (
    <ConfirmDialog
      isOpen
      title="Add a result table"
      confirmLabel="Add table"
      confirmVariant="primary"
      confirmDisabled={!type || !read.data || !shown.length}
      busy={false}
      problem={read.error ? problemOf(read.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        if (!type) return;
        // A template's table has columns only; an entry's has a first row to type in.
        onAdd(newTable(type.id, shown, "entry" in on ? 1 : 0));
      }}
    >
      <p>Each row you submit becomes a record of this type, linked to the row it came from.</p>
      <SearchPicker
        label="Record type"
        required
        help="The kind of record each row makes, such as a sample or a measurement."
        value={type}
        onChange={(value) => {
          setType(value);
          setColumns(null);
        }}
        find={{ options, match: matchTypes }}
        textOf={(choice) => choice.type.label}
        render={renderType}
        emptyText={(typed) => (typed ? `No type matches “${typed}”.` : "No types to choose.")}
      />
      {type && read.isPending ? <Loading label="Reading its fields…" /> : null}
      {type && read.data ? (
        <ColumnPicker
          type={type.id}
          types={types}
          fields={fields}
          value={shown}
          onChange={setColumns}
        />
      ) : null}
    </ConfirmDialog>
  );
}

function EditColumnsDialog({
  entryId,
  table,
  onSave,
  onClose,
}: {
  entryId: string;
  table: ResultTable;
  onSave: (columns: ResultColumn[]) => void;
  onClose: () => void;
}) {
  const read = useQuery(resultColumnsQuery({ entry: entryId }, table.type));
  const [columns, setColumns] = useState<ResultColumn[]>(table.columns);
  return (
    <ConfirmDialog
      isOpen
      title="Edit the table’s columns"
      confirmLabel="Save columns"
      confirmVariant="primary"
      confirmDisabled={!columns.length}
      busy={false}
      problem={read.error ? problemOf(read.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        onSave(columns);
      }}
    >
      <p>What’s typed in a column you keep stays with it.</p>
      {read.data ? (
        <ColumnPicker
          type={table.type}
          fields={read.data.fields}
          value={columns}
          onChange={setColumns}
        />
      ) : (
        <Loading label="Reading its fields…" />
      )}
    </ConfirmDialog>
  );
}

// --- Submission state ----------------------------------------------------------------------

function captureQuery(entryId: string, blockId: string) {
  return queryOptions({
    queryKey: [...NOTEBOOK, "capture", entryId, blockId],
    queryFn: async ({ signal }) =>
      unwrap(
        await iki.GET("/api/v1/notebook-entries/{ref}/result-tables/{block_id}", {
          params: { path: { ref: entryId, block_id: blockId } },
          signal,
        }),
      ),
  });
}

/** What a check is sent, as text: the rows with something in them, not yet submitted. Its
 * answer counts for the rows only as they were sent. */
/** The decimal marks a table's typed numbers can be read with. */
const MARKS = [
  { value: "point", label: "A decimal point: 1,234.5" },
  { value: "comma", label: "A decimal comma: 1.234,5" },
] as const;

function checkKeyOf(table: ResultTable, locked: ReadonlySet<string>): string {
  const rows = table.rows.filter((r) => !blankRow(r) && !locked.has(r.id));
  return rows.length ? JSON.stringify({ ...table, rows }) : "";
}

function keyName(entryId: string, blockId: string): string {
  return `iki.notebook-capture.${entryId}.${blockId}`;
}

/** A retry of this saved edit keeps its key. A correction submits a new edit. */
function submissionKey(entryId: string, blockId: string, edit: number): string {
  const name = keyName(entryId, blockId);
  const prefix = String(edit) + ":";
  const key = newRowId();
  try {
    const saved = window.localStorage.getItem(name);
    if (saved?.startsWith(prefix)) return saved.slice(prefix.length);
    window.localStorage.setItem(name, prefix + key);
  } catch {
    // Browser storage may be unavailable. Iki also identifies submitted rows by ID.
  }
  return key;
}

// --- The table, read ------------------------------------------------------------------------

function RecordLink({ hrid }: { hrid: string }) {
  return (
    <Link to="/entities/$ref/" params={{ ref: hrid }}>
      {hrid}
    </Link>
  );
}

/** A table as it reads, each submitted row linked to the record it made. */
export function ResultTableView({
  table,
  blockId,
}: {
  table: ResultTable;
  blockId?: string | null | undefined;
}) {
  const context = useEntryContext();
  const entryId = context?.entryId ?? "";
  const capture = useQuery({
    ...captureQuery(entryId, blockId ?? ""),
    enabled: Boolean(entryId && blockId && table.rows.length),
  }).data;
  const types = context?.types ?? [];
  const type = types.find((t) => t.name === table.type);
  const label = (field: string) => type?.fields.find((f) => f.name === field)?.label ?? field;
  const made = submittedRows(capture);
  return (
    <div className="table-scroll nb-table-wrap">
      <table className="table nb-result-table">
        <caption>
          Result table · {typeLabel(types, table.type)}
          {capture ? <span className="muted"> · {submissionText(capture)}</span> : null}
        </caption>
        <thead>
          <tr>
            {table.columns.map((column) => (
              <th key={column.field} scope="col">
                {column.unit
                  ? `${label(column.field)} (${unitSymbol(inputUnits(types, table.type, column.field), column.unit)})`
                  : label(column.field)}
              </th>
            ))}
            {capture ? <th scope="col">Record</th> : null}
          </tr>
        </thead>
        <tbody>
          {table.rows.length ? (
            table.rows.map((row) => {
              const record = made.get(row.id)?.entity;
              return (
                <tr key={row.id}>
                  {table.columns.map((column, index) => (
                    // A captured value a search found opens at its cell (notebook-matches.tsx).
                    <td key={column.field} id={cellAnchor(row.id, column.field)}>
                      {cellText(row.cells[index])}
                    </td>
                  ))}
                  {capture ? (
                    <td>
                      {record ? (
                        <RecordLink hrid={record.hrid} />
                      ) : (
                        <span className="muted">Not submitted</span>
                      )}
                    </td>
                  ) : null}
                </tr>
              );
            })
          ) : (
            <tr>
              <td colSpan={table.columns.length} className="muted">
                No rows yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

// --- The table, written -----------------------------------------------------------------------

function CellInput({
  field,
  value,
  label,
  invalid,
  describedBy,
  onChange,
  onPaste,
  onEnter,
  inputRef,
}: {
  field: FieldTarget | undefined;
  value: string;
  label: string;
  invalid: boolean;
  describedBy: string | undefined;
  onChange: (text: string) => void;
  onPaste: (event: ClipboardEvent<HTMLElement>) => void;
  onEnter: (back: boolean) => void;
  inputRef: (el: HTMLElement | null) => void;
}) {
  const shared = {
    "aria-label": label,
    "aria-invalid": invalid ? ("true" as const) : undefined,
    "aria-describedby": describedBy,
    className: "nb-cell-input",
  };
  if (field?.choices.length) {
    return (
      <select
        {...shared}
        ref={inputRef}
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      >
        <option value="">—</option>
        {field.choices.map((choice) => (
          <option key={choice} value={choice}>
            {field.choice_labels[choice] ?? choice}
          </option>
        ))}
        {value && !field.choices.includes(value) ? <option value={value}>{value}</option> : null}
      </select>
    );
  }
  return (
    <input
      {...shared}
      ref={inputRef}
      type="text"
      value={value}
      maxLength={10000}
      autoComplete="off"
      placeholder={field?.to.length ? "ID or name" : undefined}
      onChange={(event) => {
        onChange(event.target.value);
      }}
      onPaste={onPaste}
      onKeyDown={(event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          onEnter(event.shiftKey);
        }
      }}
    />
  );
}

/**
 * A result table, typed in: each cell checked as it's typed, the table submitted when its
 * rows are ready. `onChange` puts a changed table in the draft, which autosaves it.
 */
export function ResultTableInput({
  table,
  blockKey,
  blockId,
  onChange,
  onRemove,
}: {
  table: ResultTable;
  /** Its block's key in the editor, to find the ID Iki gives it on its first save. */
  blockKey: string;
  blockId: string | undefined;
  onChange: (table: ResultTable) => void;
  onRemove: () => void;
}) {
  const id = useId();
  const context = useEntryContext();
  const entryId = context?.entryId ?? "";
  const controller = context?.controller;
  const { say } = useMessages();
  const client = useQueryClient();
  const columns = useQuery({
    ...resultColumnsQuery({ entry: entryId }, table.type),
    enabled: Boolean(entryId),
  });
  const fields = new Map((columns.data?.fields ?? []).map((f) => [f.name, f]));
  const status = useQuery({
    ...captureQuery(entryId, blockId ?? ""),
    enabled: Boolean(entryId && blockId),
  });
  /** The latest check or submission: the problems shown are its. */
  const [checked, setChecked] = useState<{ key: string; capture: Capture } | null>(null);
  const [submitted, setSubmitted] = useState<Capture | null>(null);
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const cells = useRef(new Map<string, HTMLElement>());
  const [focusCell, setFocusCell] = useState<string | null>(null);
  const capture = submitted ?? status.data;
  const made = submittedRows(capture);
  const locked = new Set(made.keys());
  const anySubmitted = locked.size > 0;
  const complete = Boolean(capture?.complete);
  // The rows with something in them, not yet submitted, as Iki would read them: what's
  // checked once typing stops. A check's answer counts only for the rows as they were sent.
  const pending = table.rows.filter((r) => !blankRow(r) && !locked.has(r.id));
  const checkKey = checkKeyOf(table, locked);
  const shown = checked?.key === checkKey ? checked.capture : null;
  const problems = problemsOf((shown?.rows ?? []).filter((r) => !locked.has(r.id)));
  // A number such as 1,234 reads two ways until the table says its decimal mark: asked
  // here, where it's typed, never guessed from the browser (ADR 0178).
  const twoWays = (shown?.rows ?? []).some(
    (r) => !locked.has(r.id) && r.problems.some((p) => p.kind === "ambiguous"),
  );
  const types = context?.types ?? [];

  useEffect(() => {
    if (!focusCell) return;
    const el = cells.current.get(focusCell);
    if (el) {
      el.focus();
      setFocusCell(null);
    }
  }, [focusCell, table.rows]);

  // Each cell checked as it's typed, once typing stops.
  useEffect(() => {
    if (!entryId || !checkKey) return;
    const abort = new AbortController();
    const timer = setTimeout(() => {
      const check = async () => {
        const answer = await iki.POST("/api/v1/notebook-entries/{ref}/result-tables/check", {
          params: { path: { ref: entryId } },
          body: {
            table: JSON.parse(checkKey) as ResultTable,
            ...(blockId ? { block_id: blockId } : {}),
          },
          signal: abort.signal,
        });
        if (abort.signal.aborted || !answer.data) return;
        setChecked({ key: checkKey, capture: answer.data });
      };
      // A check that fails says nothing: the submission checks again, and says.
      check().catch(() => undefined);
    }, tableTiming.quiet);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [entryId, blockId, checkKey]);

  const submit = useApiMutation(async () => {
    if (!controller) throw new Error("The entry isn’t being written here.");
    // Rows with nothing in them aren't results: they go before it's sent.
    const kept = table.rows.filter((r) => !blankRow(r) || locked.has(r.id));
    if (kept.length !== table.rows.length) onChange({ ...table, rows: kept });
    if (!(await controller.flush())) {
      throw new Error("Save the entry first: its latest changes aren’t in Iki yet.");
    }
    const id = blockId ?? controller.getSnapshot().blocks.find((b) => b.key === blockKey)?.block_id;
    if (!id) throw new Error("Save the entry first: the table isn’t in Iki yet.");
    for (let tries = 0; ; tries++) {
      const draft = controller.getSnapshot();
      try {
        return unwrap(
          await iki.POST("/api/v1/notebook-entries/{ref}/result-tables/{block_id}/submit", {
            params: {
              path: { ref: entryId, block_id: id },
              header: {
                ...ifMatch(draft.revision),
                "Idempotency-Key": submissionKey(entryId, id, draft.edit),
              },
            },
            body: { edit: draft.edit, reason: draft.reason },
          }),
        );
      } catch (error) {
        const stale = isStale(error) || problemOf(error).code === "stale_notebook_draft";
        if (!stale || tries >= 2) throw error;
        await controller.refresh();
        if (!(await controller.flush())) throw error;
      }
    }
  });

  const setDecimal = (decimal: "point" | "comma") => {
    onChange({ ...table, decimal });
    say(
      `Numbers in this table are read with ${decimal === "point" ? "a decimal point" : "a decimal comma"}.`,
    );
  };

  const rowsAfter = (rows: ResultTable["rows"]) => {
    onChange({ ...table, rows });
  };
  const setCell = (rowId: string, column: number, text: string) => {
    rowsAfter(
      table.rows.map((r) =>
        r.id === rowId
          ? { ...r, cells: r.cells.map((c, i) => (i === column ? cellOf(text) : c)) }
          : r,
      ),
    );
  };
  const addRow = (focusColumn = 0) => {
    if (table.rows.length >= MAX_ROWS) {
      say(`A table can have at most ${String(MAX_ROWS)} rows. Add another table for more.`);
      return;
    }
    const row = emptyRow(table.columns.length);
    rowsAfter([...table.rows, row]);
    setFocusCell(`${row.id}:${String(focusColumn)}`);
  };
  const removeRow = (rowId: string, number: number) => {
    rowsAfter(table.rows.filter((r) => r.id !== rowId));
    say(`Removed row ${String(number)}.`);
  };
  const paste = (event: ClipboardEvent<HTMLElement>, row: number, column: number) => {
    const text = event.clipboardData.getData("text/plain");
    if (!/[\t\n]/.test(text.replace(/\n$/, ""))) return;
    event.preventDefault();
    const grid = pastedGrid(text);
    const { rows, cut } = pasteInto(table, row, column, grid, locked);
    rowsAfter(rows);
    say(
      `Pasted ${String(grid.length)} ${grid.length === 1 ? "row" : "rows"}.${cut ? " Some of it didn’t fit the table and was left out." : ""}`,
    );
  };

  const typed = pending.length;
  const failing = [...problems.keys()].filter((key) => table.rows.some((r) => r.id === key)).length;
  const label = typeLabel(types, table.type);
  const captionId = `${id}-caption`;
  return (
    <div className="nb-result" role="group" aria-labelledby={captionId}>
      <div className="nb-result-head">
        <p className="nb-result-title" id={captionId}>
          Result table · {label}
        </p>
        <p className="nb-result-status muted" role="status">
          {capture && (anySubmitted || capture.submission_id)
            ? submissionText(capture)
            : typed
              ? failing
                ? `${String(failing)} of ${String(typed)} ${typed === 1 ? "row needs" : "rows need"} correcting.`
                : `${String(typed)} ${typed === 1 ? "row" : "rows"}, not submitted yet.`
              : "No rows yet."}
        </p>
        <div className="nb-result-actions">
          {!anySubmitted ? (
            <>
              <Button
                variant="quiet"
                label={`Edit columns: ${label}`}
                onClick={() => {
                  setEditing(true);
                }}
              >
                Edit columns
              </Button>
              <Button
                variant="quiet"
                label={`Remove table: ${label}`}
                onClick={() => {
                  if (table.rows.some((r) => !blankRow(r))) setRemoving(true);
                  else onRemove();
                }}
              >
                Remove table
              </Button>
            </>
          ) : null}
        </div>
      </div>
      <div className="table-scroll nb-table-wrap">
        <table className="table nb-result-table" aria-labelledby={captionId}>
          <thead>
            <tr>
              <th scope="col" className="nb-row-number">
                <span className="visually-hidden">Row</span>
              </th>
              {table.columns.map((column) => (
                <th key={column.field} scope="col">
                  {columnHeading(
                    column,
                    fields.get(column.field),
                    inputUnits(types, table.type, column.field),
                  )}
                  {fields.get(column.field)?.required ? <span aria-hidden="true"> *</span> : null}
                </th>
              ))}
              <th scope="col">Record</th>
              <th scope="col" className="nb-row-actions">
                <span className="visually-hidden">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {table.rows.map((row, r) => {
              const record = made.get(row.id)?.entity;
              const done = locked.has(row.id);
              const found = problems.get(row.id);
              const number = r + 1;
              const rowNote = `${id}-${row.id}-row`;
              return (
                <tr
                  key={row.id}
                  className={found ? "nb-row-invalid" : done ? "nb-row-done" : undefined}
                >
                  <th scope="row" className="nb-row-number">
                    {number}
                  </th>
                  {table.columns.map((column, c) => {
                    const field = fields.get(column.field);
                    const heading = field?.label ?? column.field;
                    const errors = found?.cells.get(c) ?? [];
                    const noteId = `${id}-${row.id}-${String(c)}`;
                    if (done) {
                      return <td key={column.field}>{cellText(row.cells[c])}</td>;
                    }
                    return (
                      <td
                        key={column.field}
                        className={errors.length ? "nb-cell-invalid" : undefined}
                      >
                        <CellInput
                          field={field}
                          value={cellText(row.cells[c])}
                          label={`${heading}, row ${String(number)}`}
                          invalid={errors.length > 0}
                          describedBy={
                            [errors.length ? noteId : "", found?.row.length ? rowNote : ""]
                              .filter(Boolean)
                              .join(" ") || undefined
                          }
                          inputRef={(el) => {
                            const key = `${row.id}:${String(c)}`;
                            if (el) cells.current.set(key, el);
                            else cells.current.delete(key);
                          }}
                          onChange={(text) => {
                            setCell(row.id, c, text);
                          }}
                          onPaste={(event) => {
                            paste(event, r, c);
                          }}
                          onEnter={(back) => {
                            const next = table.rows[r + (back ? -1 : 1)];
                            if (next) setFocusCell(`${next.id}:${String(c)}`);
                            else if (!back) addRow(c);
                          }}
                        />
                        {errors.length ? (
                          <span className="nb-cell-error" id={noteId}>
                            {errors.join(" ")}
                          </span>
                        ) : null}
                      </td>
                    );
                  })}
                  <td className="nb-row-record">
                    {record ? (
                      <>
                        <span className="visually-hidden">Submitted as </span>
                        <RecordLink hrid={record.hrid} />
                      </>
                    ) : done ? (
                      <span className="muted">Submitted</span>
                    ) : found?.row.length ? (
                      <span className="nb-cell-error" id={rowNote}>
                        {found.row.join(" ")}
                      </span>
                    ) : null}
                  </td>
                  <td className="nb-row-actions">
                    {done ? null : (
                      <Button
                        variant="quiet"
                        label={`Remove row ${String(number)}`}
                        onClick={() => {
                          removeRow(row.id, number);
                        }}
                      >
                        <span aria-hidden="true">×</span>
                      </Button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {twoWays && !table.decimal ? (
        <div className="nb-result-decimal" role="group" aria-labelledby={`${id}-decimal`}>
          <p id={`${id}-decimal`}>
            Some numbers read two ways. Which decimal mark do this table’s numbers use?
          </p>
          <div className="nb-result-decimal-choices">
            {MARKS.map((mark) => (
              <Button
                key={mark.value}
                onClick={() => {
                  setDecimal(mark.value);
                }}
              >
                {mark.label}
              </Button>
            ))}
          </div>
        </div>
      ) : null}
      {table.decimal ? (
        <p className="nb-result-help muted nb-result-decimal-said">
          Numbers are read with{" "}
          {MARKS.find((mark) => mark.value === table.decimal)?.label.toLowerCase()}.{" "}
          {!anySubmitted ? (
            <Button
              variant="quiet"
              onClick={() => {
                setDecimal(table.decimal === "point" ? "comma" : "point");
              }}
            >
              {table.decimal === "point" ? "Use a decimal comma" : "Use a decimal point"}
            </Button>
          ) : null}
        </p>
      ) : null}
      <ProblemAlert
        problem={submit.error ? problemOf(submit.error) : undefined}
        pending={submit.isPending}
      />
      <div className="nb-result-foot">
        {!complete ? (
          <Button
            variant="quiet"
            disabled={table.rows.length >= MAX_ROWS}
            onClick={() => {
              addRow();
            }}
          >
            Add row
          </Button>
        ) : null}
        {!complete ? (
          <Button
            variant="primary"
            busy={submit.isPending}
            busyText="Submitting…"
            disabled={!typed && !anySubmitted}
            onClick={() => {
              submit.mutate(undefined, {
                onSuccess: (result) => {
                  setSubmitted(result);
                  // Its problems are for the rows left to correct, as they are now.
                  const now = new Set([...locked, ...submittedRows(result).keys()]);
                  setChecked({ key: checkKeyOf(table, now), capture: result });
                  void client.invalidateQueries({ queryKey: [...NOTEBOOK, "capture", entryId] });
                  say(submissionText(result));
                },
              });
            }}
          >
            {anySubmitted ? "Submit the corrected rows" : "Submit results"}
          </Button>
        ) : null}
        <span className="muted nb-result-help">
          {complete
            ? "Correct a submitted result on its record."
            : "Each row becomes a record. Rows that need correcting stay here to fix and submit again."}
        </span>
      </div>
      {editing && entryId ? (
        <EditColumnsDialog
          entryId={entryId}
          table={table}
          onClose={() => {
            setEditing(false);
          }}
          onSave={(next) => {
            onChange(withColumns(table, next));
            setEditing(false);
            say("Saved the table’s columns.");
          }}
        />
      ) : null}
      <ConfirmDialog
        isOpen={removing}
        title="Remove this result table?"
        confirmLabel="Remove table"
        busy={false}
        onCancel={() => {
          setRemoving(false);
        }}
        onConfirm={() => {
          setRemoving(false);
          onRemove();
        }}
      >
        <p>
          Its rows haven’t been submitted, so no records are lost. The entry’s history keeps them.
        </p>
      </ConfirmDialog>
    </div>
  );
}
