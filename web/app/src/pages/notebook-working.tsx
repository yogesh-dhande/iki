/**
 * Working tables and named values, written in an entry (ADR 0335, 62v): a grid that works
 * as a spreadsheet does (arrows, Enter, Tab, Escape, and copying and pasting ranges with
 * Excel or Sheets), columns with units and formulas, actual amounts beside planned ones,
 * and records in cells, chosen as @ mentions are.
 *
 * Iki calculates. Once someone changes a table, the editor waits for a pause, sends the
 * entry's working blocks to the server's preview, and puts what it calculated in the
 * document, which then saves as any typing does. Nothing is recalculated just because the
 * page opened: a signed table's values stay as they were signed until someone changes the
 * table, or asks for it with Recalculate. A signature's checkpoint calculates again from the
 * records as they are, and refuses values that differ, saying where.
 */

import { unwrap } from "@ikisci/sdk";
import { queryOptions, useQuery } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import {
  Button as AriaButton,
  Dialog,
  Heading,
  Menu,
  MenuItem,
  MenuTrigger,
  Modal,
  ModalOverlay,
  Popover,
  Separator,
} from "react-aria-components";

import { iki, problemOf } from "../api";
import type { Block } from "../notebook";
import type { DraftController } from "../notebook-draft";
import { useReferences, type Choice } from "../notebook-references";
import {
  cellText,
  columnKind,
  entryValues,
  errorsByBlock,
  checkGrammar,
  checkWorking,
  grammarInput,
  readFormula,
  fromTsv,
  isRecord,
  MAX_COLUMNS,
  MAX_ROWS,
  MAX_VALUES,
  amountOf,
  amountProblem,
  nameFrom,
  nameProblem,
  newRowId,
  newValue,
  noErrors,
  numberOf,
  numberProblem,
  previewOf,
  readsTwoWays,
  sameKind,
  sameTable,
  shownDifference,
  shownNumber,
  suggest,
  takesRecords,
  textOf,
  toTsv,
  unitIndex,
  unitText,
  unknownNames,
  omit,
  withCalculated,
  withoutPins,
  workingProblems,
  type ColumnKind,
  type NamedValue,
  type PreviewBlock,
  type SuggestContext,
  type Suggestion,
  type UnitInfo,
  type UnitKind,
  type WorkingColumn,
  type WorkingCell,
  type WorkingCellProblem,
  type WorkingErrors,
  type WorkingRow,
  type WorkingTable,
} from "../notebook-working";
import { Button, ConfirmDialog, RadioField, SelectField, TextField, useMessages } from "../ui";
import { useEntryContext } from "./notebook-context";
import { ChoiceText, useMentionSearch } from "./notebook-mention";
import { TOOK_TOO_LONG, TOOK_TOO_LONG_PARTLY } from "../search";
import { TookTooLong } from "../search-slow";

export function workingUnitsQuery() {
  return queryOptions({
    queryKey: ["notebook", "working-units"],
    queryFn: async ({ signal }) =>
      unwrap(await iki.GET("/api/v1/notebook-working-units", { signal })).kinds,
    staleTime: Infinity,
  });
}

const NO_KINDS: readonly UnitKind[] = [];

/** The units a table can take, by code, once read: empty until then. */
export function useUnits(enabled = true): {
  kinds: readonly UnitKind[];
  index: ReadonlyMap<string, UnitInfo>;
} {
  const kinds = useQuery({ ...workingUnitsQuery(), enabled }).data;
  const index = useMemo(() => unitIndex(kinds), [kinds]);
  return { kinds: kinds ?? NO_KINDS, index };
}

/** Whether Iki couldn't calculate a cell only because its row, or a value it names, isn't
 * filled in yet: shown as waiting, not as a fault. Every other kind is a fault, and so is a
 * checkpoint's refusal, which carries none (ADR 0335). */
function waiting(problems: readonly WorkingCellProblem[]): boolean {
  return problems.length > 0 && problems.every((p) => p.kind === "needs_input");
}

/** How to put right a calculation that a selected record's empty field stopped. */
const FILL_IN_RECORD = "Fill it in on the record, or choose a different record.";

/** What a cell's problems say: what its row still needs, or why it can't be calculated.
 * With `fix`, as the formula bar says it, how to put a missing record value right too. */
function problemNote(problems: readonly WorkingCellProblem[], fix = false): string {
  const shown = waiting(problems) ? problems : problems.filter((p) => p.kind !== "needs_input");
  const said = shown.map((p) =>
    fix && p.kind === "missing_entity_value" ? `${p.detail} ${FILL_IN_RECORD}` : p.detail,
  );
  return [...new Set(said)].join(" ");
}

// --- Calculating, for the whole entry --------------------------------------------------------

export interface WorkingState {
  units: ReadonlyMap<string, UnitInfo>;
  unitKinds: readonly UnitKind[];
  /** What the last calculation found wrong, by block key. */
  errors: ReadonlyMap<string, WorkingErrors>;
  /** What a refused checkpoint found, by block key. */
  refused: ReadonlyMap<string, WorkingErrors>;
  refusedMessage: string | null;
  /** Problems that hold a block back from saving, by block key. */
  problems: ReadonlyMap<string, string>;
  calculating: boolean;
  /** A calculation that couldn't be made (Iki couldn't be reached, say). */
  failed: string | null;
  /** Calculates again now, from the records as they are. */
  recalculate: () => void;
  values: readonly { name: string; unit: string | null }[];
  projectId: string;
}

const NO_WORKING: WorkingState = {
  units: new Map(),
  unitKinds: [],
  errors: new Map(),
  refused: new Map(),
  refusedMessage: null,
  problems: new Map(),
  calculating: false,
  failed: null,
  recalculate: () => undefined,
  values: [],
  projectId: "",
};

export const WorkingContext = createContext<WorkingState>(NO_WORKING);

/** Waits this long after the last change before asking Iki to calculate. Tests shorten it. */
export const workingTiming = { quiet: 450 };

/**
 * Calculates the entry's working tables as they change: after a pause, never a request
 * per keystroke, and only when what's sent would differ. What Iki calculates goes in the
 * document. A row it can't calculate keeps no stale result.
 */
export function useWorkingCalculation(
  controller: DraftController,
  blocks: readonly Block[],
  projectId: string,
  checkpointProblem: {
    errors: { pointer?: string | null; detail: string }[];
    keys: string[];
    message: string;
  } | null,
): WorkingState {
  const has = blocks.some((b) => b.kind === "working_table" || b.kind === "working_values");
  const { kinds, index } = useUnits(has);
  useEffect(() => {
    controller.useUnits(index);
  }, [controller, index]);
  const input = useMemo(() => grammarInput(blocks), [blocks]);
  const validation = useQuery({
    queryKey: ["notebook", "working-validation", input],
    queryFn: ({ signal }) => checkWorking(input, signal),
    enabled: has,
    staleTime: Infinity,
    gcTime: 0,
  });
  const grammar = validation.data;
  const problems = useMemo(
    () => (grammar ? workingProblems(blocks, grammar, index) : null),
    [blocks, grammar, index],
  );
  const sent = useMemo(() => (problems ? previewOf(blocks, problems) : null), [blocks, problems]);
  const key = sent && JSON.stringify(sent.blocks);
  // What was last calculated, or what the page opened with: not calculated again unasked.
  const last = useRef<string | null>(null);
  // The working blocks as they were first shown, and as they are.
  const opened = useRef<readonly Block[] | null>(null);
  const shown = useRef(blocks);
  const [errors, setErrors] = useState<ReadonlyMap<string, WorkingErrors>>(new Map());
  const [calculating, setCalculating] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  // Recalculate asks again however the document stands: each press is counted, and the one
  // last answered remembered, so a press isn't lost to the re-render it causes.
  const [force, setForce] = useState(0);
  const forced = useRef(0);
  const latest = useRef(sent);
  useEffect(() => {
    latest.current = sent;
    shown.current = blocks;
    if (has) opened.current ??= blocks;
  });

  useEffect(() => {
    if (!has || key === null) return;
    // The grammar can load after the first edit: that one is calculated too.
    last.current ??= sameWorking(opened.current ?? shown.current, shown.current) ? key : "";
    const asked = force !== forced.current;
    if (key === last.current && !asked) return;
    const abort = new AbortController();
    const timer = setTimeout(
      () => {
        if (!latest.current) return;
        setCalculating(key);
        void calculate(controller, latest.current, abort.signal)
          .then((found) => {
            if (abort.signal.aborted) return;
            last.current = key;
            forced.current = force;
            setErrors(found);
            setFailed(null);
          })
          .catch((error: unknown) => {
            if (abort.signal.aborted) return;
            last.current = key;
            forced.current = force;
            setFailed(problemOf(error).detail);
          })
          .finally(() => {
            if (!abort.signal.aborted) setCalculating(null);
          });
      },
      asked ? 0 : workingTiming.quiet,
    );
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [key, force, has, controller]);

  const refused = useMemo(
    () =>
      checkpointProblem
        ? errorsByBlock(checkpointProblem.errors, (i) => checkpointProblem.keys[i])
        : new Map<string, WorkingErrors>(),
    [checkpointProblem],
  );
  const recalculate = useCallback(() => {
    setForce((n) => n + 1);
  }, []);
  const values = useMemo(() => entryValues(blocks), [blocks]);
  const refusedMessage = checkpointProblem?.message ?? null;
  const busy = key !== null && calculating === key;
  const failure = validation.error ? problemOf(validation.error).detail : failed;
  // The editor draws again as its save status changes, with nothing here changed: the tables
  // that read this are drawn again only when something in it is.
  const working = useMemo(
    () => ({
      units: index,
      unitKinds: kinds,
      errors,
      refused,
      refusedMessage,
      problems: problems ?? NO_WORKING.problems,
      calculating: busy,
      failed: failure,
      recalculate,
      values,
      projectId,
    }),
    [
      index,
      kinds,
      errors,
      refused,
      refusedMessage,
      problems,
      busy,
      failure,
      recalculate,
      values,
      projectId,
    ],
  );
  return has ? working : NO_WORKING;
}

/** Whether two states of an entry would be calculated alike. */
function sameWorking(a: readonly Block[], b: readonly Block[]): boolean {
  const content = (blocks: readonly Block[]) =>
    JSON.stringify(previewOf(blocks, NO_WORKING.problems).blocks);
  return a === b || content(a) === content(b);
}

/** Asks Iki to calculate: every row that can be is, and the problems say where the rest
 * can't be. Puts the results in the document and says what's wrong where. */
async function calculate(
  controller: DraftController,
  sent: { blocks: PreviewBlock[]; keys: string[] },
  signal: AbortSignal,
): Promise<Map<string, WorkingErrors>> {
  if (!sent.blocks.length) return new Map();
  const answer = unwrap(
    await iki.POST("/api/v1/notebook-entries/{ref}/working-tables/preview", {
      params: { path: { ref: controller.entityId } },
      body: { blocks: sent.blocks },
      signal,
    }),
  );
  const found = errorsByBlock(answer.problems, (i) => sent.keys[i]);
  const calculated = new Map<string, WorkingTable>();
  answer.blocks.forEach((block, i) => {
    const key = sent.keys[i];
    const wrong = key ? found.get(key) : undefined;
    // A table whose columns or block Iki couldn't read wasn't calculated at all.
    if (wrong && (wrong.block.length || wrong.columns.length)) return;
    if (key && block.kind === "working_table") calculated.set(key, block.working_table);
  });
  apply(controller, calculated, found, new Set(sent.keys));
  return found;
}

/** Puts what Iki calculated in the document as it is now: a table changed since keeps what
 * it had for rows that aren't in the answer. Nothing's changed if nothing differs. */
function apply(
  controller: DraftController,
  calculated: ReadonlyMap<string, WorkingTable>,
  found: ReadonlyMap<string, WorkingErrors>,
  sentKeys: ReadonlySet<string>,
): void {
  const blocks = controller.getSnapshot().blocks;
  const next = blocks.map((block) => {
    if (block.kind !== "working_table" || !sentKeys.has(block.key)) return block;
    const failed = new Set(
      [...(found.get(block.key)?.cells.keys() ?? [])].map((k) => k.split(":")[0] ?? ""),
    );
    const table = withCalculated(block.working_table, calculated.get(block.key), failed);
    if (sameTable(table, block.working_table)) return block;
    // Values changed since a signature read the records: what it pinned no longer says how
    // these were calculated.
    return { ...block, working_table: withoutPins(table) };
  });
  if (next.some((block, i) => block !== blocks[i])) controller.change(next);
}

// --- Formulas, as they're typed ---------------------------------------------------------------

/** A formula's text box: what it can name offered as it's typed (ARIA's combobox pattern),
 * and what's wrong with it said under it. */
function FormulaInput({
  id,
  label,
  value,
  context,
  onChange,
  onCommit,
  onCancel,
  describedBy,
  inputRef,
}: {
  id: string;
  label: string;
  value: string;
  context: SuggestContext;
  onChange: (text: string) => void;
  /** Taken, and where focus goes next: down a row, right a cell, or back, where Shift+Tab
   * takes it in the page's order. */
  onCommit?: (text: string, move?: "down" | "right" | "back") => void;
  onCancel?: () => void;
  describedBy?: string | undefined;
  inputRef?: (el: HTMLInputElement | null) => void;
}) {
  const own = useRef<HTMLInputElement | null>(null);
  const [caret, setCaret] = useState<number | null>(null);
  const [index, setIndex] = useState(0);
  const [closed, setClosed] = useState(false);
  const found = caret === null || closed ? null : suggest(value, caret, context);
  const listId = `${id}-list`;
  const open = Boolean(found?.items.length);
  // The caret goes after what was taken as the text changes, before anything else is typed.
  const placing = useRef<number | null>(null);
  useLayoutEffect(() => {
    if (placing.current === null) return;
    own.current?.setSelectionRange(placing.current, placing.current);
    placing.current = null;
  }, [value]);
  const take = (item: Suggestion) => {
    if (!found) return;
    const text = value.slice(0, found.start) + item.insert + value.slice(found.end);
    const at = found.start + item.insert.length;
    placing.current = at;
    onChange(text);
    setIndex(0);
    setCaret(at);
  };
  return (
    <div className="nb-formula-input">
      <input
        id={id}
        ref={(el) => {
          own.current = el;
          inputRef?.(el);
        }}
        type="text"
        className="nb-formula-text"
        value={value}
        spellCheck={false}
        autoComplete="off"
        maxLength={240}
        aria-label={label}
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open ? `${listId}-${String(index)}` : undefined}
        aria-describedby={describedBy}
        onChange={(event) => {
          onChange(event.target.value);
          setCaret(event.target.selectionStart);
          setClosed(false);
          setIndex(0);
        }}
        onSelect={(event) => {
          setCaret(event.currentTarget.selectionStart);
        }}
        onBlur={() => {
          setCaret(null);
        }}
        onKeyDown={(event) => {
          if (open && found) {
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              const by = event.key === "ArrowDown" ? 1 : -1;
              setIndex((i) => (i + by + found.items.length) % found.items.length);
              return;
            }
            if (event.key === "Enter" || event.key === "Tab") {
              const item = found.items[index];
              if (item) {
                // Taken, not moved on from: a dialog's focus trap doesn't see this Tab, nor
                // a form this Enter.
                event.preventDefault();
                event.stopPropagation();
                take(item);
                return;
              }
            }
            if (event.key === "Escape") {
              event.preventDefault();
              event.stopPropagation();
              setClosed(true);
              return;
            }
          }
          if (event.key === "Enter" && onCommit) {
            event.preventDefault();
            onCommit(value, event.shiftKey ? undefined : "down");
          } else if (event.key === "Tab" && onCommit) {
            // Back goes where the page's order takes it, as from any other text box.
            if (!event.shiftKey) event.preventDefault();
            onCommit(value, event.shiftKey ? "back" : "right");
          } else if (event.key === "Escape" && onCancel) {
            event.preventDefault();
            event.stopPropagation();
            onCancel();
          }
        }}
      />
      {open && found ? (
        <div className="nb-slash nb-formula-list menu">
          <div id={listId} role="listbox" aria-label="Names and functions">
            {found.items.map((item, i) => (
              <div
                key={`${item.kind}:${item.insert}`}
                id={`${listId}-${String(i)}`}
                role="option"
                tabIndex={-1}
                aria-selected={i === index}
                className="menu-item"
                data-focused={i === index ? "true" : undefined}
                onMouseDown={(event) => {
                  event.preventDefault();
                  take(item);
                }}
              >
                <span className="nb-menu-label">
                  <code>{item.label}</code>
                </span>
                <span className="nb-menu-hint">{item.detail}</span>
              </div>
            ))}
          </div>
          <p className="visually-hidden" role="status">
            {`${String(found.items.length)} ${found.items.length === 1 ? "suggestion" : "suggestions"}. Up and down to choose, Enter or Tab to use.`}
          </p>
        </div>
      ) : null}
    </div>
  );
}

function useFormulaReading(formula: string) {
  return useQuery({
    queryKey: ["notebook", "working-formula", formula],
    queryFn: ({ signal }) => readFormula(formula, signal),
    enabled: Boolean(formula.trim()),
    staleTime: Infinity,
    gcTime: 0,
  });
}

/** What's wrong with a formula as typed, settled for a moment before it's said: one that
 * goes is unsaid at once. */
function useFormulaMessage(
  formula: string,
  table: WorkingTable,
  values: readonly { name: string }[],
): string | null {
  const reading = useFormulaReading(formula).data;
  let now: string | null = null;
  if (reading) {
    if ("problem" in reading) {
      const wrong = reading.problem;
      const near = formula.slice(wrong.at, wrong.at + 12).trim();
      now = near && wrong.at < formula.length ? `${wrong.message} (at “${near}”)` : wrong.message;
    } else {
      now = unknownNames(reading.formula, table, new Set(values.map((v) => v.name)));
    }
  }
  const [said, setSaid] = useState(now);
  useEffect(() => {
    const timer = setTimeout(
      () => {
        setSaid(now);
      },
      now === null ? 0 : 500,
    );
    return () => {
      clearTimeout(timer);
    };
  }, [now]);
  return now === null ? null : said;
}

// --- A working table -----------------------------------------------------------------------

interface Place {
  r: number;
  c: number;
}

interface Editing extends Place {
  text: string;
}

type ColumnDialogState = { mode: "edit"; index: number } | { mode: "add"; at: number };

function key(rowId: string, column: string): string {
  return `${rowId}:${column}`;
}

/** A working table being written: its grid, its formula bar and its columns. */
export function WorkingTableInput({
  block,
  onChange,
  onRemove,
  onBlockKeys,
  registerFocus,
}: {
  block: Extract<Block, { kind: "working_table" }>;
  onChange: (make: (b: Block) => Block) => void;
  onRemove: () => void;
  /** Keys every block takes, such as moving it. */
  onBlockKeys?: (event: KeyboardEvent) => boolean;
  registerFocus: (focus: ((at?: "start" | "end") => void) | null) => void;
}) {
  const id = useId();
  const { say } = useMessages();
  const working = useContext(WorkingContext);
  const refs = useReferences();
  const entry = useEntryContext();
  const types = entry?.types;
  const entryId = entry?.entryId ?? "";
  const table = block.working_table;
  const typed = useMemo(() => block.typed ?? {}, [block.typed]);
  const { columns, rows } = table;
  const units = working.units;
  const errors = working.errors.get(block.key) ?? noErrors();
  const refused = working.refused.get(block.key);
  const problem = working.problems.get(block.key);
  const [active, setActive] = useState<Place>({ r: 0, c: 0 });
  const [anchor, setAnchor] = useState<Place | null>(null);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [pickIndex, setPickIndex] = useState(0);
  const [columnDialog, setColumnDialog] = useState<ColumnDialogState | null>(null);
  const [removing, setRemoving] = useState<number | null>(null);
  const [removingTable, setRemovingTable] = useState(false);
  const [barText, setBarText] = useState<string | null>(null);
  const [checkingRecord, setCheckingRecord] = useState(false);
  const cells = useRef(new Map<string, HTMLElement>());
  const gridRef = useRef<HTMLTableElement>(null);
  const editRef = useRef<HTMLInputElement | null>(null);
  /** Where copy, cut and paste from the keyboard go: a cell isn't text a browser can copy
   * from or paste into, and not every browser tells a page of either without some. */
  const clipRef = useRef<HTMLTextAreaElement>(null);
  const clipFor = useRef<{ kind: "copy" | "cut" | "paste"; at: Place } | null>(null);
  const captionId = `${id}-caption`;
  const barId = `${id}-bar`;
  const barNote = `${id}-bar-note`;
  const columnNote = `${id}-column-note`;

  const r = Math.min(active.r, Math.max(rows.length - 1, 0));
  const c = Math.min(active.c, Math.max(columns.length - 1, 0));
  const column = columns[c];
  const row = rows[r];

  const recordName = useCallback(
    (recordId: string) => {
      const target = refs.targets.get(recordId);
      if (target) return target.hrid ?? target.title;
      const picked = refs.picked.get(recordId);
      return picked ? (picked.hrid ?? picked.title) : "Record";
    },
    [refs],
  );
  const recordTitle = (recordId: string) => {
    const target = refs.targets.get(recordId);
    if (target) return target.title;
    if (target === null) return "A record you can’t open";
    return refs.picked.get(recordId)?.title ?? "Record";
  };

  const context: SuggestContext = useMemo(
    () => ({
      table,
      self: column && columnKind(column) === "formula" ? column.name : null,
      values: working.values,
      units,
      fields: (name: string) => {
        const seen = new Map<string, { name: string; label: string; unit: string }>();
        for (const each of rows) {
          const cell = each.cells[name];
          if (!isRecord(cell)) continue;
          const type = refs.targets.get(cell.entity_id)?.type;
          const fields = types?.find((t) => t.name === type)?.fields ?? [];
          for (const f of fields) {
            if (["int", "float", "quantity", "decimal"].includes(f.type) && !seen.has(f.name)) {
              seen.set(f.name, { name: f.name, label: f.label, unit: f.unit ?? "" });
            }
          }
        }
        return [...seen.values()];
      },
    }),
    [table, column, working.values, units, rows, refs, types],
  );

  const focusCell = (place: Place) => {
    const at = `${String(place.r)}:${String(place.c)}`;
    const from = document.activeElement;
    // From cell to cell, at once, so typing straight after an arrow lands in the cell it
    // went to. From anywhere else (a cell's text box, the formula bar, a new row), once the
    // cell has rendered, and after what's left has had its blur.
    if (from instanceof HTMLElement && [...cells.current.values()].includes(from)) {
      cells.current.get(at)?.focus();
      return;
    }
    requestAnimationFrame(() => {
      cells.current.get(at)?.focus();
    });
  };

  useEffect(() => {
    registerFocus((at) => {
      const place = at === "end" ? { r: rows.length - 1, c: columns.length - 1 } : { r: 0, c: 0 };
      setActive(place);
      focusCell(place);
    });
    return () => {
      registerFocus(null);
    };
  });

  const change = (next: WorkingTable, nextTyped: Record<string, string> = typed) => {
    onChange((b) =>
      b.kind === "working_table"
        ? {
            ...b,
            // A change to the table: what a signature pinned no longer describes it.
            working_table: withoutPins(next),
            ...(Object.keys(nextTyped).length ? { typed: nextTyped } : { typed: {} }),
          }
        : b,
    );
  };

  /** What text typed or pasted in a cell puts there: a number, nothing, a record copied
   * from a table where records go, or text held until it's a number. */
  const placed = (
    col: WorkingColumn,
    text: string,
  ): { cell: WorkingCell | undefined; held: string | undefined } => {
    const trimmed = text.trim();
    if (takesRecords(col) && trimmed) {
      // A record copied from a cell is its ID: one the entry names, or was just chosen.
      const named = (t: { hrid?: string | null; title: string } | null | undefined) =>
        Boolean(t && (t.hrid === trimmed || t.title === trimmed));
      const known =
        [...refs.targets.entries()].find(([, t]) => named(t)) ??
        [...refs.picked.entries()].find(([, t]) => named(t));
      if (known) return { cell: { entity_id: known[0] }, held: undefined };
    }
    if (columnKind(col) === "text") {
      const label = textOf(text);
      return { cell: label || undefined, held: undefined };
    }
    const value = amountOf(text, col, units);
    if (value === undefined) return { cell: undefined, held: text };
    return { cell: value ?? undefined, held: undefined };
  };

  /** The row's cells and the table's held text, with `col` in `rowId` set to `text`. */
  const put = (
    cellsNow: WorkingRow["cells"],
    typedNow: Record<string, string>,
    rowId: string,
    col: WorkingColumn,
    text: string,
  ): [WorkingRow["cells"], Record<string, string>] => {
    const k = key(rowId, col.name);
    const { cell, held } = placed(col, text);
    const cells = omit(cellsNow, [col.name]);
    if (cell !== undefined) cells[col.name] = cell;
    const nextTyped = omit(typedNow, [k]);
    if (held !== undefined) nextTyped[k] = held;
    return [cells, nextTyped];
  };

  const setCell = (rowIndex: number, colIndex: number, text: string) => {
    const target = rows[rowIndex];
    const col = columns[colIndex];
    if (!target || !col || columnKind(col) === "formula") return;
    const [nextCells, nextTyped] = put(target.cells, typed, target.id, col, text);
    change(
      {
        ...table,
        rows: rows.map((each, i) => (i === rowIndex ? { ...each, cells: nextCells } : each)),
      },
      nextTyped,
    );
  };

  // An amount typed with its unit before Iki had read the units goes in once it has them.
  const unitsRead = useRef(units);
  useEffect(() => {
    if (unitsRead.current === units) return;
    unitsRead.current = units;
    let nextTyped = typed;
    const nextRows = rows.map((each) => {
      let cells = each.cells;
      for (const col of columns) {
        const text = typed[key(each.id, col.name)];
        if (text === undefined || !col.unit || ["text", "formula"].includes(columnKind(col)))
          continue;
        if (amountOf(text, col, units) === undefined) continue;
        [cells, nextTyped] = put(cells, nextTyped, each.id, col, text);
      }
      return cells === each.cells ? each : { ...each, cells };
    });
    if (nextTyped !== typed) change({ ...table, rows: nextRows }, nextTyped);
  }, [units]); // eslint-disable-line react-hooks/exhaustive-deps -- once the units are read

  const setRecord = async (rowIndex: number, colIndex: number, choice: Choice) => {
    const target = rows[rowIndex];
    const col = columns[colIndex];
    if (!target || !col) return;
    refs.onPick?.(choice);
    // Asked first, so a record the project can't use never stops the entry saving.
    setCheckingRecord(true);
    try {
      const answer = unwrap(
        await iki.POST("/api/v1/notebook-entries/{ref}/working-tables/preview", {
          params: { path: { ref: entryId } },
          body: {
            blocks: [
              {
                kind: "working_table",
                working_table: {
                  columns: [{ name: col.name, label: col.label }],
                  rows: [{ id: target.id, cells: { [col.name]: { entity_id: choice.id } } }],
                },
              },
            ],
          },
        }),
      );
      if (answer.problems.length) {
        const detail = answer.problems.map((each) => each.detail).join(" ");
        say(`${choice.title} can’t go in this table. ${detail}`);
        return;
      }
    } catch (error) {
      say(problemOf(error).detail);
      return;
    } finally {
      setCheckingRecord(false);
    }
    const nextTyped = omit(typed, [key(target.id, col.name)]);
    change(
      {
        ...table,
        rows: rows.map((each, i) =>
          i === rowIndex
            ? { ...each, cells: { ...each.cells, [col.name]: { entity_id: choice.id } } }
            : each,
        ),
      },
      nextTyped,
    );
    say(`Put ${choice.title} in ${col.label}, row ${String(rowIndex + 1)}.`);
  };

  const selection = (): { top: number; left: number; bottom: number; right: number } => {
    const from = anchor ?? { r, c };
    return {
      top: Math.min(from.r, r),
      bottom: Math.max(from.r, r),
      left: Math.min(from.c, c),
      right: Math.max(from.c, c),
    };
  };
  const selected = (rowIndex: number, colIndex: number) => {
    if (!anchor) return false;
    const s = selection();
    return rowIndex >= s.top && rowIndex <= s.bottom && colIndex >= s.left && colIndex <= s.right;
  };

  const textAt = (rowIndex: number, colIndex: number): string => {
    const each = rows[rowIndex];
    const col = columns[colIndex];
    if (!each || !col) return "";
    const held = typed[key(each.id, col.name)];
    if (held !== undefined) return held;
    return cellText(each.cells[col.name], recordName);
  };

  const move = (to: Place, extend = false) => {
    const next = {
      r: Math.max(0, Math.min(rows.length - 1, to.r)),
      c: Math.max(0, Math.min(columns.length - 1, to.c)),
    };
    if (extend) setAnchor((a) => a ?? { r, c });
    else setAnchor(null);
    setActive(next);
    setBarText(null);
    focusCell(next);
  };

  const startEdit = (text?: string) => {
    if (!row || !column) return;
    if (columnKind(column) === "formula") {
      // Calculated: its column's formula is what's written, in the bar.
      setBarText(column.formula ?? "");
      requestAnimationFrame(() => document.getElementById(barId)?.focus());
      return;
    }
    setEditing({ r, c, text: text ?? textAt(r, c) });
    setPickIndex(0);
  };

  const commit = (move_?: "down" | "right" | "left" | "up") => {
    if (!editing) return;
    setCell(editing.r, editing.c, editing.text);
    setEditing(null);
    const at = { r: editing.r, c: editing.c };
    if (move_ === "down") {
      if (at.r + 1 < rows.length) move({ r: at.r + 1, c: at.c });
      else move(at);
    } else if (move_ === "up") move({ r: at.r - 1, c: at.c });
    else if (move_ === "right") move(nextAcross(at, 1));
    else if (move_ === "left") move(nextAcross(at, -1));
    else move(at);
  };

  const nextAcross = (at: Place, by: 1 | -1): Place => {
    const n = at.c + by;
    if (n >= columns.length) return at.r + 1 < rows.length ? { r: at.r + 1, c: 0 } : at;
    if (n < 0) return at.r > 0 ? { r: at.r - 1, c: columns.length - 1 } : at;
    return { r: at.r, c: n };
  };

  const clearSelection = () => {
    const s = selection();
    const names = columns
      .slice(s.left, s.right + 1)
      .filter((col) => columnKind(col) !== "formula")
      .map((col) => col.name);
    const inRange = rows.slice(s.top, s.bottom + 1);
    const typedGone = inRange.flatMap((each) => names.map((name) => key(each.id, name)));
    const cleared =
      inRange.reduce(
        (n, each) => n + names.filter((name) => each.cells[name] !== undefined).length,
        0,
      ) + typedGone.filter((k) => typed[k] !== undefined).length;
    if (!cleared) return;
    const nextRows = rows.map((each, i) =>
      i < s.top || i > s.bottom ? each : { ...each, cells: omit(each.cells, names) },
    );
    change({ ...table, rows: nextRows }, omit(typed, typedGone));
    say(cleared === 1 ? "Cleared the cell." : `Cleared ${String(cleared)} cells.`);
  };

  const copied = (): string => {
    const s = selection();
    const grid: string[][] = [];
    for (let i = s.top; i <= s.bottom; i++) {
      const line: string[] = [];
      for (let j = s.left; j <= s.right; j++) line.push(textAt(i, j));
      grid.push(line);
    }
    return toTsv(grid);
  };

  const pasteAt = (text: string, at: Place) => {
    const grid = fromTsv(text);
    if (!grid.length) return;
    let nextTyped = { ...typed };
    const nextRows = rows.map((each) => ({ ...each, cells: { ...each.cells } }));
    let cut = false;
    let wrote = 0;
    for (const [i, values] of grid.entries()) {
      const at_r = at.r + i;
      if (at_r >= MAX_ROWS) {
        cut = true;
        break;
      }
      while (nextRows.length <= at_r) nextRows.push({ id: newRowId(), cells: {} });
      const target = nextRows[at_r];
      if (!target) continue;
      for (const [j, value] of values.entries()) {
        const col = columns[at.c + j];
        if (!col) {
          if (value.trim()) cut = true;
          continue;
        }
        if (columnKind(col) === "formula") continue;
        [target.cells, nextTyped] = put(target.cells, nextTyped, target.id, col, value);
        wrote += 1;
      }
    }
    change({ ...table, rows: nextRows }, nextTyped);
    const height = Math.min(grid.length, MAX_ROWS - at.r);
    const width = Math.max(...grid.map((g) => g.length));
    setAnchor({ r: at.r + height - 1, c: Math.min(at.c + width - 1, columns.length - 1) });
    say(
      `Pasted ${String(wrote)} ${wrote === 1 ? "cell" : "cells"}.` +
        (cut ? " What didn’t fit in the table was left out." : "") +
        (columns.slice(at.c, at.c + width).some((col) => columnKind(col) === "formula")
          ? " Calculated columns keep their formulas."
          : ""),
    );
  };

  const addRow = (at = rows.length, focus = true) => {
    if (rows.length >= MAX_ROWS) {
      say(`A working table has at most ${String(MAX_ROWS)} rows.`);
      return;
    }
    const next = [...rows];
    next.splice(at, 0, { id: newRowId(), cells: {} });
    change({ ...table, rows: next });
    if (focus) {
      setActive({ r: at, c: 0 });
      setAnchor(null);
      focusCell({ r: at, c: 0 });
    }
  };

  const removeRow = (index: number) => {
    const gone = rows[index];
    if (!gone) return;
    const nextTyped = Object.fromEntries(
      Object.entries(typed).filter(([k]) => !k.startsWith(`${gone.id}:`)),
    );
    const next = rows.filter((_, i) => i !== index);
    change({ ...table, rows: next.length ? next : [{ id: newRowId(), cells: {} }] }, nextTyped);
    say(`Removed row ${String(index + 1)}.`);
    move({ r: Math.min(index, next.length - 1), c });
  };

  const moveRow = (index: number, by: -1 | 1) => {
    const to = index + by;
    if (to < 0 || to >= rows.length) return;
    const next = [...rows];
    const [moved] = next.splice(index, 1);
    if (!moved) return;
    next.splice(to, 0, moved);
    change({ ...table, rows: next });
    say(`Moved row ${String(index + 1)} ${by < 0 ? "up" : "down"}.`);
    move({ r: to, c });
  };

  const moveColumn = (index: number, by: -1 | 1) => {
    const to = index + by;
    if (to < 0 || to >= columns.length) return;
    const next = [...columns];
    const [moved] = next.splice(index, 1);
    if (!moved) return;
    next.splice(to, 0, moved);
    change({ ...table, columns: next });
    say(`Moved ${moved.label} ${by < 0 ? "left" : "right"}.`);
  };

  const removeColumn = (index: number) => {
    const gone = columns[index];
    if (!gone) return;
    const next = columns
      .filter((_, i) => i !== index)
      .map((col) => (col.planned === gone.name ? { ...col, planned: null } : col));
    const nextTyped = Object.fromEntries(
      Object.entries(typed).filter(([k]) => !k.endsWith(`:${gone.name}`)),
    );
    change(
      {
        columns: next,
        rows: rows.map((each) => ({ ...each, cells: omit(each.cells, [gone.name]) })),
      },
      nextTyped,
    );
    setRemoving(null);
    say(`Removed ${gone.label}.`);
    move({ r, c: Math.min(c, next.length - 1) });
  };

  const saveColumn = (state: ColumnDialogState, made: WorkingColumn) => {
    if (state.mode === "add") {
      const next = [...columns];
      next.splice(state.at, 0, made);
      change({ ...table, columns: next });
      say(`Added ${made.label}.`);
      setActive({ r, c: state.at });
      return;
    }
    const was = columns[state.index];
    if (!was) return;
    const renamed = was.name !== made.name;
    const nextColumns = columns.map((col, i) => {
      if (i === state.index) return made;
      if (!renamed) return col;
      return {
        ...col,
        ...(col.formula ? { formula: renameIn(col.formula, was.name, made.name) } : {}),
        ...(col.planned === was.name ? { planned: made.name } : {}),
      };
    });
    const nextRows = renamed
      ? rows.map((each) => {
          const value = each.cells[was.name];
          const rest = omit(each.cells, [was.name]);
          return { ...each, cells: value === undefined ? rest : { ...rest, [made.name]: value } };
        })
      : rows;
    const nextTyped = renamed
      ? Object.fromEntries(
          Object.entries(typed).map(([k, v]) => [
            k.endsWith(`:${was.name}`) ? `${k.slice(0, -was.name.length)}${made.name}` : k,
            v,
          ]),
        )
      : typed;
    // A column that's calculated now holds nothing typed. One that's turned to text, or
    // from it, holds what was typed in it as its new kind reads it: 12.5 as the label
    // "12.5", and a label as a number if it is one, or as text to correct if not.
    const textNow = columnKind(made) === "text";
    const retyped = textNow !== (columnKind(was) === "text");
    let cleaned = nextRows;
    let retypedHeld = nextTyped;
    if (columnKind(made) === "formula" && columnKind(was) !== "formula") {
      cleaned = nextRows.map((each) => ({ ...each, cells: omit(each.cells, [made.name]) }));
    } else if (retyped) {
      cleaned = nextRows.map((each) => {
        const k = key(each.id, made.name);
        const value = each.cells[made.name];
        const text = nextTyped[k] ?? (isRecord(value) ? null : cellText(value));
        if (text === null) return each;
        let cells: WorkingRow["cells"];
        [cells, retypedHeld] = put(each.cells, retypedHeld, each.id, made, text);
        return { ...each, cells };
      });
    } else if (made.unit !== was.unit) {
      // An amount typed with a unit the column didn't take is read again in its new one.
      cleaned = nextRows.map((each) => {
        const text = nextTyped[key(each.id, made.name)];
        if (text === undefined) return each;
        let cells: WorkingRow["cells"];
        [cells, retypedHeld] = put(each.cells, retypedHeld, each.id, made, text);
        return { ...each, cells };
      });
    }
    change({ columns: nextColumns, rows: cleaned }, retypedHeld);
    say(`Saved ${made.label}.` + (renamed ? ` Formulas now name it ${made.name}.` : ""));
  };

  const setFormula = (index: number, formula: string) => {
    const col = columns[index];
    if (!col) return;
    const text = formula.trim();
    if (!text) {
      say("A calculated column needs its formula. To type values instead, edit the column.");
      return;
    }
    change({
      ...table,
      columns: columns.map((each, i) => (i === index ? { ...each, formula: text } : each)),
    });
  };

  // Typing @ in a cell that takes records: the records it finds, as a mention would.
  const editingColumn = editing ? columns[editing.c] : undefined;
  const picking =
    editing && editingColumn && takesRecords(editingColumn) ? /^@(.*)$/.exec(editing.text) : null;
  const search = useMentionSearch(picking ? (picking[1] ?? "") : null, working.projectId);
  const choices = search.choices.filter((choice) => choice.kind === "entity");

  const gridKeys = (event: KeyboardEvent<HTMLTableElement>) => {
    if (editing || event.target !== cells.current.get(`${String(r)}:${String(c)}`)) return;
    if (onBlockKeys?.(event)) {
      event.preventDefault();
      return;
    }
    const mod = event.metaKey || event.ctrlKey;
    const extend = event.shiftKey;
    switch (event.key) {
      case "ArrowUp":
        event.preventDefault();
        move({ r: mod ? 0 : r - 1, c }, extend);
        return;
      case "ArrowDown":
        event.preventDefault();
        move({ r: mod ? rows.length - 1 : r + 1, c }, extend);
        return;
      case "ArrowLeft":
        event.preventDefault();
        move({ r, c: mod ? 0 : c - 1 }, extend);
        return;
      case "ArrowRight":
        event.preventDefault();
        move({ r, c: mod ? columns.length - 1 : c + 1 }, extend);
        return;
      case "Home":
        event.preventDefault();
        move(mod ? { r: 0, c: 0 } : { r, c: 0 }, extend);
        return;
      case "End":
        event.preventDefault();
        move(
          mod ? { r: rows.length - 1, c: columns.length - 1 } : { r, c: columns.length - 1 },
          extend,
        );
        return;
      case "Tab": {
        const next = nextAcross({ r, c }, event.shiftKey ? -1 : 1);
        // At either end of the table, Tab leaves it, as it leaves any grid.
        if (next.r === r && next.c === c) return;
        event.preventDefault();
        move(next);
        return;
      }
      case "Enter":
      case "F2":
        event.preventDefault();
        if (event.key === "Enter" && event.shiftKey) move({ r: r - 1, c });
        else startEdit();
        return;
      case "Escape":
        if (anchor) {
          event.preventDefault();
          event.stopPropagation();
          setAnchor(null);
        }
        return;
      case "Delete":
      case "Backspace":
        event.preventDefault();
        clearSelection();
        return;
      default:
        if (mod && !event.altKey && ["c", "x", "v"].includes(event.key.toLowerCase())) {
          // The browser's own copy, cut or paste, from text it can see: chosen here, so it
          // asks no permission and works alike in every browser.
          const clip = clipRef.current;
          if (!clip) return;
          const kind = ({ c: "copy", x: "cut", v: "paste" } as const)[
            event.key.toLowerCase() as "c" | "x" | "v"
          ];
          const s = selection();
          clipFor.current = { kind, at: anchor ? { r: s.top, c: s.left } : { r, c } };
          clip.value = kind === "paste" ? "" : copied();
          clip.focus();
          clip.select();
          // Back to the cell once the browser has done it, whether or not it said so.
          setTimeout(() => {
            if (document.activeElement === clip) {
              cells.current.get(`${String(r)}:${String(c)}`)?.focus();
            }
          }, 0);
          return;
        }
        if (mod && event.key.toLowerCase() === "a") {
          event.preventDefault();
          setAnchor({ r: 0, c: 0 });
          setActive({ r: rows.length - 1, c: columns.length - 1 });
          focusCell({ r: rows.length - 1, c: columns.length - 1 });
          return;
        }
        if (!mod && !event.altKey && event.key.length === 1) {
          event.preventDefault();
          startEdit(event.key);
        }
    }
  };

  useEffect(() => {
    if (editing) {
      const el = editRef.current;
      if (el && document.activeElement !== el) {
        el.focus();
        el.setSelectionRange(el.value.length, el.value.length);
      }
    }
  }, [editing]);

  const columnErrors = [...errors.columns, ...(refused?.columns ?? [])];
  const pinned = rows.some((each) => each.pins && Object.keys(each.pins).length);
  const refusedCells = refused ? [...refused.cells.entries()] : [];
  const activeKey = row && column ? key(row.id, column.name) : "";
  const activeErrors = [
    ...(refused?.cells.get(activeKey) ?? []),
    ...(errors.cells.get(activeKey) ?? []),
  ];
  const formulaColumn = column && columnKind(column) === "formula" ? column : null;
  const barValue =
    barText ?? (formulaColumn ? (formulaColumn.formula ?? "") : row ? textAt(r, c) : "");
  const barMessage = useFormulaMessage(formulaColumn ? barValue : "", table, working.values);
  const waitingRows = rows.filter((each) =>
    columns.some((col) => {
      const messages = errors.cells.get(key(each.id, col.name));
      return messages && waiting(messages);
    }),
  ).length;
  const faultCount = [...errors.cells.values()].filter((m) => !waiting(m)).length;
  const counted = [
    faultCount
      ? `${String(faultCount)} ${faultCount === 1 ? "value" : "values"} can’t be calculated.`
      : "",
    waitingRows
      ? `${String(waitingRows)} ${waitingRows === 1 ? "row needs" : "rows need"} values to calculate.`
      : "",
  ]
    .filter(Boolean)
    .join(" ");
  const barWaiting = barMessage === null && waiting(activeErrors);

  return (
    <div className="nb-working" data-refused={refused ? "" : undefined}>
      <div className="nb-result-head">
        <p className="nb-result-title" id={captionId}>
          Working table
        </p>
        <p className="nb-result-status muted" role="status">
          {checkingRecord
            ? "Checking the record…"
            : working.calculating
              ? "Calculating…"
              : working.failed
                ? `Couldn’t calculate: ${working.failed}`
                : counted}
        </p>
        <div className="nb-result-actions">
          <Button
            variant="quiet"
            label="Recalculate from the records as they are now"
            busy={working.calculating}
            busyText="Calculating…"
            onClick={() => {
              working.recalculate();
            }}
          >
            Recalculate
          </Button>
          <Button
            variant="quiet"
            disabled={columns.length >= MAX_COLUMNS}
            onClick={() => {
              setColumnDialog({ mode: "add", at: columns.length });
            }}
          >
            Add column
          </Button>
          <Button
            variant="quiet"
            onClick={() => {
              if (rows.some((each) => Object.keys(each.cells).length)) setRemovingTable(true);
              else onRemove();
            }}
          >
            Remove table
          </Button>
        </div>
      </div>
      {refused || working.refusedMessage ? (
        refused ? (
          <div className="alert alert-error nb-working-refused" role="alert">
            <p>
              Iki didn’t sign or submit the entry: the records this table names now give different
              values. {refusedCells.length ? describeRefused(refusedCells, rows, columns) : ""}{" "}
              Recalculate to take Iki’s values, check them, then checkpoint again.
            </p>
            <Button
              onClick={() => {
                working.recalculate();
              }}
            >
              Recalculate
            </Button>
          </div>
        ) : null
      ) : null}
      {columnErrors.length ? (
        <p className="nb-cell-error" id={columnNote} role="alert">
          {columnErrors.join(" ")}
        </p>
      ) : null}
      {problem ? (
        <p className="nb-block-note" role="status">
          {problem} Until then the table isn’t saved
          {block.block_id ? ", and the entry keeps it as it was last saved" : ""}.
        </p>
      ) : null}
      <div className="nb-formula-bar">
        <label className="nb-formula-where" htmlFor={barId}>
          {column ? (
            <>
              {column.label}
              {row ? `, row ${String(r + 1)}` : ""}
              <span className="visually-hidden">{formulaColumn ? ": formula" : ": value"}</span>
            </>
          ) : (
            "Cell"
          )}
        </label>
        <span className="nb-formula-fx" aria-hidden="true">
          {formulaColumn ? "fx" : ""}
        </span>
        {formulaColumn ? (
          <FormulaInput
            id={barId}
            label={`Formula for ${formulaColumn.label}`}
            value={barValue}
            context={context}
            describedBy={
              [
                barMessage || activeErrors.length ? barNote : "",
                columnErrors.length ? columnNote : "",
              ]
                .filter(Boolean)
                .join(" ") || undefined
            }
            onChange={setBarText}
            onCommit={(text, to) => {
              setFormula(c, text);
              setBarText(null);
              if (to !== "back") move({ r, c });
            }}
            onCancel={() => {
              setBarText(null);
              move({ r, c });
            }}
          />
        ) : (
          <input
            id={barId}
            type="text"
            className="nb-formula-text"
            value={barValue}
            disabled={!row || !column}
            autoComplete="off"
            aria-describedby={activeErrors.length ? barNote : undefined}
            onChange={(event) => {
              setBarText(event.target.value);
            }}
            onKeyDown={(event) => {
              // Shift+Tab goes back in the page's order, as from any text box: leaving
              // the bar puts in what's typed.
              if (event.key === "Tab" && event.shiftKey) return;
              if (event.key === "Enter" || event.key === "Tab") {
                event.preventDefault();
                if (barText !== null) setCell(r, c, barText);
                setBarText(null);
                move(
                  event.key === "Tab"
                    ? nextAcross({ r, c }, 1)
                    : { r: Math.min(r + 1, rows.length - 1), c },
                );
              } else if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                setBarText(null);
                move({ r, c });
              }
            }}
            onBlur={() => {
              if (barText !== null) setCell(r, c, barText);
              setBarText(null);
            }}
          />
        )}
      </div>
      <p
        className={barWaiting ? "nb-formula-note nb-formula-waiting" : "nb-formula-note"}
        id={barNote}
        aria-live="polite"
      >
        {barMessage ?? problemNote(activeErrors, true)}
      </p>
      <div className="table-scroll nb-table-wrap">
        <table
          ref={gridRef}
          className="table nb-result-table nb-working-grid"
          // The WAI-ARIA data grid: one stop in the tab order, arrows between cells.
          // eslint-disable-next-line jsx-a11y/no-noninteractive-element-to-interactive-role -- the APG pattern
          role="grid"
          aria-labelledby={captionId}
          aria-rowcount={rows.length + 1}
          aria-colcount={columns.length + 1}
          aria-multiselectable="true"
          onKeyDown={gridKeys}
          onCopy={(event: ClipboardEvent<HTMLTableElement>) => {
            if (editing) return;
            event.preventDefault();
            event.clipboardData.setData("text/plain", copied());
          }}
          onCut={(event: ClipboardEvent<HTMLTableElement>) => {
            if (editing) return;
            event.preventDefault();
            event.clipboardData.setData("text/plain", copied());
            clearSelection();
          }}
          onPaste={(event: ClipboardEvent<HTMLTableElement>) => {
            if (editing) return;
            event.preventDefault();
            pasteAt(
              event.clipboardData.getData("text/plain"),
              anchor ? { r: selection().top, c: selection().left } : { r, c },
            );
          }}
        >
          <thead>
            <tr aria-rowindex={1}>
              <th scope="col" className="nb-row-number" aria-colindex={1}>
                <span className="visually-hidden">Row</span>
              </th>
              {columns.map((col, j) => (
                <th key={col.name} scope="col" aria-colindex={j + 2} className="nb-working-head">
                  <ColumnHeading
                    column={col}
                    planned={columns.find((p) => p.name === col.planned)}
                    units={units}
                    canLeft={j > 0}
                    canRight={j < columns.length - 1}
                    full={columns.length >= MAX_COLUMNS}
                    onAction={(action) => {
                      if (action === "edit") setColumnDialog({ mode: "edit", index: j });
                      if (action === "left") moveColumn(j, -1);
                      if (action === "right") moveColumn(j, 1);
                      if (action === "insert-left") setColumnDialog({ mode: "add", at: j });
                      if (action === "insert-right") setColumnDialog({ mode: "add", at: j + 1 });
                      if (action === "remove") {
                        if (rows.some((each) => each.cells[col.name] !== undefined)) setRemoving(j);
                        else removeColumn(j);
                      }
                    }}
                  />
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((each, i) => (
              <tr key={each.id} aria-rowindex={i + 2}>
                <th scope="row" className="nb-row-number" aria-colindex={1}>
                  <RowMenu
                    number={i + 1}
                    canUp={i > 0}
                    canDown={i < rows.length - 1}
                    full={rows.length >= MAX_ROWS}
                    onAction={(action) => {
                      if (action === "above") addRow(i);
                      if (action === "below") addRow(i + 1);
                      if (action === "up") moveRow(i, -1);
                      if (action === "down") moveRow(i, 1);
                      if (action === "remove") removeRow(i);
                    }}
                  />
                </th>
                {columns.map((col, j) => {
                  const k = key(each.id, col.name);
                  const isActive = i === r && j === c;
                  const messages = [
                    ...(refused?.cells.get(k) ?? []),
                    ...(errors.cells.get(k) ?? []),
                  ];
                  const fault = messages.length > 0 && !waiting(messages);
                  const held = typed[k];
                  const value = each.cells[col.name];
                  const difference = each.differences?.[col.name];
                  const pin = each.pins?.[col.name];
                  const noteId = `${id}-${each.id}-${col.name}`;
                  const isEditing = editing?.r === i && editing.c === j;
                  return (
                    <td
                      key={col.name}
                      role="gridcell"
                      aria-colindex={j + 2}
                      aria-selected={selected(i, j) || isActive}
                      aria-readonly={columnKind(col) === "formula" ? true : undefined}
                      aria-invalid={fault || held !== undefined ? true : undefined}
                      aria-describedby={messages.length || held !== undefined ? noteId : undefined}
                      tabIndex={isActive && !isEditing ? 0 : -1}
                      ref={(el) => {
                        const at = `${String(i)}:${String(j)}`;
                        if (el) cells.current.set(at, el);
                        else cells.current.delete(at);
                      }}
                      className={[
                        "nb-working-cell",
                        columnKind(col) === "formula" ? "nb-working-calculated" : "",
                        fault || held !== undefined ? "nb-cell-invalid" : "",
                        selected(i, j) ? "nb-working-selected" : "",
                      ]
                        .filter(Boolean)
                        .join(" ")}
                      onMouseDown={(event) => {
                        if (isEditing) return;
                        if (event.shiftKey) {
                          event.preventDefault();
                          setAnchor((a) => a ?? { r, c });
                        } else {
                          setAnchor(null);
                        }
                        setActive({ r: i, c: j });
                        setBarText(null);
                      }}
                      onFocus={() => {
                        if (i !== r || j !== c) setActive({ r: i, c: j });
                      }}
                      onDoubleClick={() => {
                        setActive({ r: i, c: j });
                        if (columnKind(col) === "formula") startEdit();
                        else {
                          setEditing({ r: i, c: j, text: textAt(i, j) });
                        }
                      }}
                    >
                      {isEditing ? (
                        <div className="nb-working-edit">
                          <input
                            ref={editRef}
                            className="nb-cell-input"
                            type="text"
                            value={editing.text}
                            maxLength={200}
                            autoComplete="off"
                            aria-label={`${col.label}, row ${String(i + 1)}`}
                            role={picking ? "combobox" : undefined}
                            aria-expanded={picking ? choices.length > 0 : undefined}
                            aria-controls={picking && choices.length ? `${id}-pick` : undefined}
                            aria-activedescendant={
                              picking && search.settled && choices.length
                                ? `${id}-pick-${String(pickIndex)}`
                                : undefined
                            }
                            aria-autocomplete={picking ? "list" : undefined}
                            placeholder={
                              columnKind(col) === "text"
                                ? "Text, or @ for a record"
                                : takesRecords(col)
                                  ? "Number, or @ for a record"
                                  : undefined
                            }
                            onChange={(event) => {
                              setEditing({ ...editing, text: event.target.value });
                              setPickIndex(0);
                            }}
                            onBlur={() => {
                              if (!picking) commit();
                            }}
                            onPaste={(event) => {
                              const text = event.clipboardData.getData("text/plain");
                              if (/[\t\n]/.test(text.replace(/\n$/, ""))) {
                                // A range from a spreadsheet: pasted as one.
                                event.preventDefault();
                                setEditing(null);
                                pasteAt(text, { r: i, c: j });
                              }
                            }}
                            onKeyDown={(event) => {
                              // This text's records are still being found: Enter waits for
                              // them, never taking the last text's still on show.
                              if (
                                picking &&
                                !search.settled &&
                                (event.key === "Enter" || event.key === "Tab")
                              ) {
                                event.preventDefault();
                                return;
                              }
                              if (picking && choices.length) {
                                if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                                  event.preventDefault();
                                  const by = event.key === "ArrowDown" ? 1 : -1;
                                  setPickIndex((n) => (n + by + choices.length) % choices.length);
                                  return;
                                }
                                if (event.key === "Enter" || event.key === "Tab") {
                                  event.preventDefault();
                                  const choice = choices[pickIndex];
                                  setEditing(null);
                                  move({ r: i, c: j });
                                  if (choice) void setRecord(i, j, choice);
                                  return;
                                }
                              }
                              // Nothing listed because the search ran out of time: Enter
                              // searches again, rather than putting what's typed in the cell.
                              if (picking && search.ranOut && event.key === "Enter") {
                                event.preventDefault();
                                search.retry();
                                return;
                              }
                              if (event.key === "Enter") {
                                event.preventDefault();
                                commit(event.shiftKey ? "up" : "down");
                              } else if (event.key === "Tab") {
                                event.preventDefault();
                                commit(event.shiftKey ? "left" : "right");
                              } else if (event.key === "Escape") {
                                event.preventDefault();
                                event.stopPropagation();
                                setEditing(null);
                                move({ r: i, c: j });
                              }
                            }}
                          />
                          {picking ? (
                            // Over the page, not in the table: the table scrolls and would clip it.
                            <Popover
                              triggerRef={editRef}
                              isOpen
                              isNonModal
                              placement="bottom start"
                              className="menu-popover nb-mention-list menu"
                            >
                              {choices.length ? (
                                <div
                                  id={`${id}-pick`}
                                  role="listbox"
                                  aria-label="Choose a record"
                                  aria-busy={!search.settled}
                                >
                                  {choices.map((choice, n) => (
                                    <div
                                      key={choice.id}
                                      id={`${id}-pick-${String(n)}`}
                                      role="option"
                                      tabIndex={-1}
                                      aria-selected={search.settled && n === pickIndex}
                                      className="menu-item"
                                      data-focused={
                                        search.settled && n === pickIndex ? "true" : undefined
                                      }
                                      onMouseDown={(event) => {
                                        event.preventDefault();
                                        setEditing(null);
                                        move({ r: i, c: j });
                                        void setRecord(i, j, choice);
                                      }}
                                    >
                                      <ChoiceText choice={choice} />
                                    </div>
                                  ))}
                                </div>
                              ) : null}
                              {search.ranOut ? (
                                <p className="nb-mention-empty muted">
                                  <TookTooLong
                                    partly={choices.length > 0}
                                    onRetry={search.retry}
                                    keepFocus
                                  />
                                </p>
                              ) : !choices.length ? (
                                <p className="nb-mention-empty muted">
                                  {search.empty ?? "No record you can open matches."}
                                </p>
                              ) : null}
                              <p className="visually-hidden" role="status">
                                {choices.length
                                  ? `${String(choices.length)} ${choices.length === 1 ? "record" : "records"}. Up and down to choose, Enter to put it in the cell, Escape to close.${search.ranOut ? ` ${TOOK_TOO_LONG_PARTLY}` : ""}`
                                  : search.ranOut
                                    ? `${TOOK_TOO_LONG} Enter to search again, Escape to close.`
                                    : (search.empty ?? "")}
                              </p>
                            </Popover>
                          ) : null}
                        </div>
                      ) : held !== undefined ? (
                        <span className="nb-working-held">{held}</span>
                      ) : isRecord(value) ? (
                        <span className="nb-working-record" title={recordTitle(value.entity_id)}>
                          {recordTitle(value.entity_id)}
                          {pin ? (
                            <span className="nb-working-pin">
                              {" "}
                              · revision {pin.entity_revision}
                            </span>
                          ) : null}
                        </span>
                      ) : typeof value === "string" ? (
                        <span className="nb-working-text">{value}</span>
                      ) : typeof value === "number" ? (
                        <span className="nb-working-number">
                          {shownNumber(value)}
                          {col.unit ? (
                            <span className="nb-working-unit"> {unitText(col.unit, units)}</span>
                          ) : null}
                        </span>
                      ) : columnKind(col) === "formula" && messages.length && !fault ? (
                        <span className="muted" aria-hidden="true">
                          —
                        </span>
                      ) : null}
                      {typeof difference === "number" ? (
                        <span className="nb-working-delta">
                          <span className="visually-hidden">Difference from planned: </span>
                          <span aria-hidden="true">Δ </span>
                          {shownDifference(difference)}
                          {col.unit ? ` ${unitText(col.unit, units)}` : ""}
                        </span>
                      ) : null}
                      {held !== undefined ? (
                        <span className="nb-cell-error" id={noteId}>
                          {amountProblem(held, col, units)}
                        </span>
                      ) : messages.length ? (
                        <span className={fault ? "nb-cell-error" : "nb-cell-waiting"} id={noteId}>
                          {problemNote(messages)}
                        </span>
                      ) : null}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <textarea
        ref={clipRef}
        className="nb-working-clip"
        aria-hidden="true"
        tabIndex={-1}
        onCopy={(event) => {
          event.preventDefault();
          event.clipboardData.setData("text/plain", event.currentTarget.value);
          if (clipFor.current?.kind === "cut") clearSelection();
          clipFor.current = null;
          cells.current.get(`${String(r)}:${String(c)}`)?.focus();
        }}
        onCut={(event) => {
          event.preventDefault();
          event.clipboardData.setData("text/plain", event.currentTarget.value);
          clearSelection();
          clipFor.current = null;
          cells.current.get(`${String(r)}:${String(c)}`)?.focus();
        }}
        onPaste={(event) => {
          event.preventDefault();
          const at = clipFor.current?.at ?? { r, c };
          clipFor.current = null;
          pasteAt(event.clipboardData.getData("text/plain"), at);
          cells.current.get(`${String(r)}:${String(c)}`)?.focus();
        }}
      />
      {pinned ? (
        <p className="nb-working-pinned">
          Iki recalculated these values at the signing checkpoint, from the revision of each record
          shown in its cell.
        </p>
      ) : null}
      <div className="nb-result-foot">
        <Button
          variant="quiet"
          disabled={rows.length >= MAX_ROWS}
          onClick={() => {
            addRow();
          }}
        >
          Add row
        </Button>
        <p className="nb-result-help muted">
          Type in a cell, or paste cells from a spreadsheet. Type @ in a cell to put a record in it.
        </p>
      </div>
      {columnDialog ? (
        <ColumnDialog
          state={columnDialog}
          table={table}
          units={working.unitKinds}
          unitIndex={units}
          values={working.values}
          context={context}
          onClose={() => {
            setColumnDialog(null);
          }}
          onSave={(made) => {
            saveColumn(columnDialog, made);
            setColumnDialog(null);
          }}
        />
      ) : null}
      <ConfirmDialog
        isOpen={removing !== null}
        title={`Remove ${columns[removing ?? -1]?.label ?? "the column"}?`}
        confirmLabel="Remove column"
        busy={false}
        onCancel={() => {
          setRemoving(null);
        }}
        onConfirm={() => {
          if (removing !== null) removeColumn(removing);
        }}
      >
        <p>
          Its values go with it. Formulas that name it can’t be calculated until they’re changed.
        </p>
      </ConfirmDialog>
      <ConfirmDialog
        isOpen={removingTable}
        title="Remove this working table?"
        confirmLabel="Remove table"
        busy={false}
        onCancel={() => {
          setRemovingTable(false);
        }}
        onConfirm={() => {
          setRemovingTable(false);
          onRemove();
        }}
      >
        <p>Its rows go with it. Earlier revisions of the entry keep it.</p>
      </ConfirmDialog>
    </div>
  );
}

function describeRefused(
  cells: readonly [string, WorkingCellProblem[]][],
  rows: readonly { id: string }[],
  columns: readonly WorkingColumn[],
): string {
  const [first] = cells;
  if (!first) return "";
  const [where, messages] = first;
  const [rowId, name] = where.split(":");
  const number = rows.findIndex((each) => each.id === rowId) + 1;
  const label = columns.find((col) => col.name === name)?.label ?? name;
  const said = `${label ?? ""}, row ${String(number)}: ${messages.map((m) => m.detail).join(" ")}`;
  return cells.length > 1 ? `${said} And ${String(cells.length - 1)} more.` : said;
}

/** A name in a formula, swapped for another wherever it's a name: not a record's field. */
export function renameIn(formula: string, from: string, to: string): string {
  return formula.replace(new RegExp(`(?<![A-Za-z0-9_.])${from}(?![A-Za-z0-9_])`, "g"), to);
}

function ColumnHeading({
  column,
  planned,
  units,
  canLeft,
  canRight,
  full,
  onAction,
}: {
  column: WorkingColumn;
  planned: WorkingColumn | undefined;
  units: ReadonlyMap<string, UnitInfo>;
  canLeft: boolean;
  canRight: boolean;
  full: boolean;
  onAction: (action: string) => void;
}) {
  const kind = columnKind(column);
  const unit = unitText(column.unit, units);
  return (
    <div className="nb-working-heading">
      <span className="nb-working-label">
        {column.label}
        {unit ? <span className="nb-working-unit"> ({unit})</span> : null}
      </span>
      <code className="nb-working-name" title="Its name in formulas">
        {column.name}
      </code>
      {kind === "formula" ? (
        <span className="nb-working-kind">
          <span className="visually-hidden">Calculated: </span>
          <code>= {column.formula}</code>
        </span>
      ) : kind === "actual" ? (
        <span className="nb-working-kind">Actual, against {planned?.label ?? column.planned}</span>
      ) : kind === "text" ? (
        <span className="nb-working-kind">Text</span>
      ) : null}
      <MenuTrigger>
        <AriaButton
          className="button button-quiet button-icon nb-working-menu"
          aria-label={`Column ${column.label} actions`}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </AriaButton>
        <Popover className="menu-popover" placement="bottom start">
          <Menu
            className="menu"
            aria-label={`Column ${column.label} actions`}
            disabledKeys={[
              ...(canLeft ? [] : ["left"]),
              ...(canRight ? [] : ["right"]),
              ...(full ? ["insert-left", "insert-right"] : []),
            ]}
            onAction={(k) => {
              onAction(String(k));
            }}
          >
            <MenuItem id="edit" className="menu-item">
              Edit column…
            </MenuItem>
            <MenuItem id="insert-left" className="menu-item">
              Insert column left
            </MenuItem>
            <MenuItem id="insert-right" className="menu-item">
              Insert column right
            </MenuItem>
            <MenuItem id="left" className="menu-item">
              Move left
            </MenuItem>
            <MenuItem id="right" className="menu-item">
              Move right
            </MenuItem>
            <Separator className="menu-separator" />
            <MenuItem id="remove" className="menu-item menu-item-danger">
              Remove column
            </MenuItem>
          </Menu>
        </Popover>
      </MenuTrigger>
    </div>
  );
}

function RowMenu({
  number,
  canUp,
  canDown,
  full,
  onAction,
}: {
  number: number;
  canUp: boolean;
  canDown: boolean;
  full: boolean;
  onAction: (action: string) => void;
}) {
  return (
    <MenuTrigger>
      <AriaButton
        className="button button-quiet nb-working-row"
        aria-label={`Row ${String(number)} actions`}
      >
        {number}
      </AriaButton>
      <Popover className="menu-popover" placement="bottom start">
        <Menu
          className="menu"
          aria-label={`Row ${String(number)} actions`}
          disabledKeys={[
            ...(canUp ? [] : ["up"]),
            ...(canDown ? [] : ["down"]),
            ...(full ? ["above", "below"] : []),
          ]}
          onAction={(k) => {
            onAction(String(k));
          }}
        >
          <MenuItem id="above" className="menu-item">
            Insert row above
          </MenuItem>
          <MenuItem id="below" className="menu-item">
            Insert row below
          </MenuItem>
          <MenuItem id="up" className="menu-item">
            Move up
          </MenuItem>
          <MenuItem id="down" className="menu-item">
            Move down
          </MenuItem>
          <Separator className="menu-separator" />
          <MenuItem id="remove" className="menu-item menu-item-danger">
            Remove row
          </MenuItem>
        </Menu>
      </Popover>
    </MenuTrigger>
  );
}

/** A unit chosen from those Iki lists, shown as people write them and kept as their codes. */
function UnitSelect({
  label,
  value,
  kinds,
  only,
  onChange,
  error,
}: {
  label: string;
  value: string | null;
  kinds: readonly UnitKind[];
  /** Only units of this kind, as an actual amount takes its planned one's. */
  only?: string | undefined;
  onChange: (code: string | null) => void;
  error?: string | undefined;
}) {
  const id = useId();
  const shown = only ? kinds.filter((k) => k.label === only) : kinds;
  const known = kinds.some((k) => k.units.some((u) => u.code === value));
  return (
    <div className={error ? "field field-invalid" : "field"}>
      <label htmlFor={id}>
        {label} <span className="optional">(optional)</span>
      </label>
      {error ? (
        <p className="field-error" id={`${id}-error`}>
          {error}
        </p>
      ) : null}
      <select
        id={id}
        value={value ?? ""}
        aria-invalid={error ? "true" : undefined}
        aria-describedby={`${id}-help${error ? ` ${id}-error` : ""}`}
        onChange={(event) => {
          onChange(event.target.value || null);
        }}
      >
        <option value="">No unit</option>
        {value && !known ? <option value={value}>{value}</option> : null}
        {shown.map((kind) => (
          <optgroup key={kind.label} label={kind.label}>
            {kind.units.map((unit) => (
              <option key={unit.code} value={unit.code}>
                {unit.symbol === unit.code ? unit.symbol : `${unit.symbol} (${unit.code})`}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
      <p className="field-help" id={`${id}-help`}>
        {only
          ? `Units of ${only.toLowerCase()}, as its planned amount has.`
          : "Results are worked out in it. Units of one kind convert to each other."}
      </p>
    </div>
  );
}

function ColumnDialog({
  state,
  table,
  units,
  unitIndex: index,
  values,
  context,
  onClose,
  onSave,
}: {
  state: ColumnDialogState;
  table: WorkingTable;
  units: readonly UnitKind[];
  unitIndex: ReadonlyMap<string, UnitInfo>;
  values: readonly { name: string; unit: string | null }[];
  context: SuggestContext;
  onClose: () => void;
  onSave: (column: WorkingColumn) => void;
}) {
  const id = useId();
  const was = state.mode === "edit" ? table.columns[state.index] : undefined;
  const others = table.columns.filter((col) => col !== was);
  const taken = new Set([...others.map((col) => col.name), ...values.map((v) => v.name)]);
  const [label, setLabel] = useState(was?.label ?? "");
  const [name, setName] = useState(was?.name ?? "");
  const [named, setNamed] = useState(Boolean(was));
  const [kind, setKind] = useState<ColumnKind>(was ? columnKind(was) : "typed");
  const [formula, setFormula] = useState(was?.formula ?? "");
  const [planned, setPlanned] = useState(was?.planned ?? "");
  const [unit, setUnit] = useState<string | null>(was?.unit ?? null);
  const [tried, setTried] = useState(false);
  const generatedName = useQuery({
    queryKey: ["notebook", "working-generated-name", label, [...taken]],
    queryFn: ({ signal }) => nameFrom(label, taken, signal),
    enabled: !named,
    gcTime: 0,
  });
  const shownName = named ? name : (generatedName.data ?? "");
  const nameCheck = useQuery({
    queryKey: ["notebook", "working-name", shownName],
    queryFn: ({ signal }) => nameProblem(shownName, signal),
    enabled: named,
    gcTime: 0,
  });
  const formulaCheck = useFormulaReading(kind === "formula" ? formula : "");
  const plannedColumn = others.find((col) => col.name === planned);
  const plannedKind = plannedColumn?.unit ? index.get(plannedColumn.unit)?.kind : undefined;
  const formulaMessage = useFormulaMessage(kind === "formula" ? formula : "", table, values);

  const problems = {
    label: !label.trim() ? "Give the column a label." : undefined,
    name:
      nameCheck.data ??
      (taken.has(shownName)
        ? values.some((v) => v.name === shownName)
          ? `A named value in the entry is ${shownName}.`
          : `Another column is ${shownName}.`
        : undefined),
    formula:
      kind === "formula"
        ? formula.trim()
          ? formulaCheck.data && "problem" in formulaCheck.data
            ? formulaCheck.data.problem.message
            : undefined
          : "Write the formula."
        : undefined,
    planned:
      kind === "actual"
        ? !plannedColumn
          ? "Choose the column with the planned amount."
          : !sameKind(unit, plannedColumn.unit, index)
            ? `Choose a unit of ${(plannedKind ?? "the planned amount’s kind").toLowerCase()}, as the planned amount has.`
            : undefined
        : undefined,
  };
  const valid =
    !Object.values(problems).some(Boolean) &&
    (named ? nameCheck.isSuccess : generatedName.isSuccess) &&
    (kind !== "formula" || formulaCheck.isSuccess);
  const plannable = others.filter(
    (col) =>
      columnKind(col) !== "actual" &&
      columnKind(col) !== "text" &&
      (Boolean(col.unit) || !takesRecords(col) || Boolean(col.formula)),
  );

  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body" aria-labelledby={`${id}-title`}>
          <Heading slot="title" className="section-title" id={`${id}-title`}>
            {was ? `Edit ${was.label}` : "Add a column"}
          </Heading>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              setTried(true);
              if (!valid) return;
              onSave({
                name: shownName,
                label: label.trim(),
                ...(kind === "text" ? { type: "text" as const } : {}),
                ...(unit && kind !== "text" ? { unit } : {}),
                ...(kind === "formula" ? { formula: formula.trim() } : {}),
                ...(kind === "actual" ? { planned } : {}),
              });
            }}
          >
            <TextField
              label="Label"
              value={label}
              maxLength={200}
              // The dialog was just asked for: its first field takes focus.
              // eslint-disable-next-line jsx-a11y/no-autofocus
              autoFocus
              error={tried ? problems.label : undefined}
              onChange={setLabel}
            />
            <TextField
              label="Name in formulas"
              value={shownName}
              maxLength={64}
              help="Letters, digits and underscores, such as final_volume."
              error={
                (tried || named) && shownName ? problems.name : tried ? problems.name : undefined
              }
              onChange={(text) => {
                setNamed(true);
                setName(text);
              }}
            />
            <RadioField<ColumnKind>
              label="What it holds"
              value={kind}
              onChange={setKind}
              options={[
                {
                  value: "typed",
                  label: "Numbers typed in",
                  description: "Numbers, or records chosen with @.",
                },
                {
                  value: "text",
                  label: "Text",
                  description:
                    "Labels such as a fraction or a tube, or records chosen with @. Formulas can’t calculate with text.",
                },
                {
                  value: "formula",
                  label: "Calculated by a formula",
                  description: "Iki calculates each row.",
                },
                {
                  value: "actual",
                  label: "Actual amount, against a planned one",
                  description: "Shows each row’s difference from the planned column.",
                  disabled: !plannable.length,
                },
              ]}
            />
            {kind === "formula" ? (
              <div className={tried && problems.formula ? "field field-invalid" : "field"}>
                <label htmlFor={`${id}-formula`}>Formula</label>
                <FormulaInput
                  id={`${id}-formula`}
                  label="Formula"
                  value={formula}
                  context={{ ...context, self: was?.name ?? null }}
                  describedBy={`${id}-formula-help ${id}-formula-note`}
                  onChange={setFormula}
                />
                <p className="field-error" id={`${id}-formula-note`} aria-live="polite">
                  {tried ? (problems.formula ?? formulaMessage ?? "") : (formulaMessage ?? "")}
                </p>
                <p className="field-help" id={`${id}-formula-help`}>
                  Name columns, named values and a record column’s fields (sample.concentration).
                  Use + − * / and sum, mean, sd and round, such as round(stock * dilution, 2).
                </p>
              </div>
            ) : null}
            {kind === "actual" ? (
              <SelectField
                label="Planned amount"
                value={planned}
                error={tried ? problems.planned : undefined}
                onChange={(value) => {
                  setPlanned(value);
                  const target = others.find((col) => col.name === value);
                  if (target?.unit && !sameKind(unit, target.unit, index)) setUnit(target.unit);
                }}
                options={[
                  { value: "", label: "Choose a column" },
                  ...plannable.map((col) => ({ value: col.name, label: col.label })),
                ]}
              />
            ) : null}
            {kind !== "text" ? (
              <UnitSelect
                label="Unit"
                value={unit}
                kinds={units}
                only={kind === "actual" ? plannedKind : undefined}
                onChange={setUnit}
              />
            ) : null}
            <div className="actions">
              <Button type="submit" variant="primary">
                {was ? "Save column" : "Add column"}
              </Button>
              <Button variant="quiet" onClick={onClose}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

// --- Named values ------------------------------------------------------------------------------

/** An entry's named values, written: each a name formulas use, a number and a unit. */
export function WorkingValuesInput({
  block,
  onChange,
  onRemove,
  registerFocus,
}: {
  block: Extract<Block, { kind: "working_values" }>;
  onChange: (make: (b: Block) => Block) => void;
  onRemove: () => void;
  registerFocus: (focus: ((at?: "start" | "end") => void) | null) => void;
}) {
  const id = useId();
  const working = useContext(WorkingContext);
  const { say } = useMessages();
  const first = useRef<HTMLInputElement | null>(null);
  const errors = working.errors.get(block.key);
  const values = block.values;
  const names = values.map((value) => value.name.trim());
  const nameCheck = useQuery({
    queryKey: ["notebook", "working-names", names],
    queryFn: ({ signal }) => checkGrammar(names, [], signal),
    gcTime: 0,
  });
  useEffect(() => {
    registerFocus(() => {
      // After a menu that added it has given focus back to its button.
      requestAnimationFrame(() => {
        first.current?.focus();
      });
    });
    return () => {
      registerFocus(null);
    };
  }, [registerFocus]);
  const counts = new Map<string, number>();
  for (const name of working.values.map((v) => v.name))
    counts.set(name, (counts.get(name) ?? 0) + 1);
  const set = (key: string, patch: Partial<NamedValue>) => {
    onChange((b) =>
      b.kind === "working_values"
        ? { ...b, values: b.values.map((v) => (v.key === key ? { ...v, ...patch } : v)) }
        : b,
    );
  };
  const add = () => {
    if (values.length >= MAX_VALUES) {
      say(`A block holds at most ${String(MAX_VALUES)} named values.`);
      return;
    }
    const made = newValue();
    onChange((b) => (b.kind === "working_values" ? { ...b, values: [...b.values, made] } : b));
    requestAnimationFrame(() => document.getElementById(`${id}-${made.key}-name`)?.focus());
  };

  return (
    <div className="nb-working nb-working-values">
      <div className="nb-result-head">
        <p className="nb-result-title" id={`${id}-title`}>
          Named values
        </p>
        <p className="nb-result-help muted">
          Formulas in this entry’s working tables can name them.
        </p>
        <div className="nb-result-actions">
          <Button variant="quiet" label="Remove named values" onClick={onRemove}>
            Remove
          </Button>
        </div>
      </div>
      <div className="table-scroll nb-table-wrap">
        <table className="table nb-result-table" aria-labelledby={`${id}-title`}>
          <thead>
            <tr>
              <th scope="col">Name</th>
              <th scope="col">Value</th>
              <th scope="col">Unit</th>
              <th scope="col" className="nb-row-actions">
                <span className="visually-hidden">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {values.map((v, i) => {
              const name = v.name.trim();
              const nameMessage = name
                ? (nameCheck.data?.names[i] ??
                  ((counts.get(name) ?? 0) > 1
                    ? "Another named value in the entry has this name."
                    : null))
                : v.value.trim()
                  ? "Name it."
                  : null;
              const valueMessage =
                numberOf(v.value) === undefined
                  ? readsTwoWays(v.value)
                    ? numberProblem(v.value)
                    : "Enter a number."
                  : (errors?.values.get(name)?.join(" ") ?? null);
              const noteName = `${id}-${v.key}-name-note`;
              const noteValue = `${id}-${v.key}-value-note`;
              return (
                <tr key={v.key}>
                  <td className={nameMessage ? "nb-cell-invalid" : undefined}>
                    <input
                      id={`${id}-${v.key}-name`}
                      ref={i === 0 ? first : undefined}
                      className="nb-cell-input nb-working-name-input"
                      type="text"
                      value={v.name}
                      maxLength={64}
                      spellCheck={false}
                      autoComplete="off"
                      aria-label={`Name, value ${String(i + 1)}`}
                      aria-invalid={nameMessage ? true : undefined}
                      aria-describedby={nameMessage ? noteName : undefined}
                      placeholder="reactions"
                      onChange={(event) => {
                        set(v.key, { name: event.target.value });
                      }}
                    />
                    {nameMessage ? (
                      <span className="nb-cell-error" id={noteName}>
                        {nameMessage}
                      </span>
                    ) : null}
                  </td>
                  <td className={valueMessage ? "nb-cell-invalid" : undefined}>
                    <input
                      className="nb-cell-input"
                      type="text"
                      inputMode="decimal"
                      value={v.value}
                      maxLength={40}
                      autoComplete="off"
                      aria-label={`Value of ${name || `value ${String(i + 1)}`}`}
                      aria-invalid={valueMessage ? true : undefined}
                      aria-describedby={valueMessage ? noteValue : undefined}
                      onChange={(event) => {
                        set(v.key, { value: event.target.value });
                      }}
                      onKeyDown={(event) => {
                        if (event.key === "Enter" && i === values.length - 1) {
                          event.preventDefault();
                          add();
                        }
                      }}
                    />
                    {valueMessage ? (
                      <span className="nb-cell-error" id={noteValue}>
                        {valueMessage}
                      </span>
                    ) : null}
                  </td>
                  <td>
                    <ValueUnit
                      label={`Unit of ${name || `value ${String(i + 1)}`}`}
                      value={v.unit}
                      kinds={working.unitKinds}
                      onChange={(unit) => {
                        set(v.key, { unit });
                      }}
                    />
                  </td>
                  <td className="nb-row-actions">
                    <Button
                      variant="quiet"
                      label={`Remove ${name || `value ${String(i + 1)}`}`}
                      onClick={() => {
                        onChange((b) =>
                          b.kind === "working_values"
                            ? { ...b, values: b.values.filter((each) => each.key !== v.key) }
                            : b,
                        );
                        say(`Removed ${name || "the value"}.`);
                      }}
                    >
                      <span aria-hidden="true">×</span>
                    </Button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="nb-result-foot">
        <Button variant="quiet" disabled={values.length >= MAX_VALUES} onClick={add}>
          Add value
        </Button>
      </div>
    </div>
  );
}

function ValueUnit({
  label,
  value,
  kinds,
  onChange,
}: {
  label: string;
  value: string | null;
  kinds: readonly UnitKind[];
  onChange: (code: string | null) => void;
}) {
  const known = kinds.some((k) => k.units.some((u) => u.code === value));
  return (
    <select
      className="nb-cell-input"
      aria-label={label}
      value={value ?? ""}
      onChange={(event) => {
        onChange(event.target.value || null);
      }}
    >
      <option value="">No unit</option>
      {value && !known ? <option value={value}>{value}</option> : null}
      {kinds.map((kind) => (
        <optgroup key={kind.label} label={kind.label}>
          {kind.units.map((unit) => (
            <option key={unit.code} value={unit.code}>
              {unit.symbol}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

// --- As they read ---------------------------------------------------------------------------

/** A working table as it reads, at a revision or in a draft someone can't edit: units as
 * people write them, records by name, and what a signature pinned. */
export function WorkingTableView({ table }: { table: WorkingTable }): ReactNode {
  const id = useId();
  const { index: units } = useUnits();
  const refs = useReferences();
  const pinned = table.rows.some((row) => row.pins && Object.keys(row.pins).length);
  const name = (recordId: string) => {
    const target = refs.targets.get(recordId);
    if (target)
      return target.hrid && target.hrid !== target.title
        ? `${target.title} (${target.hrid})`
        : target.title;
    return target === null ? "A record you can’t open" : "Record";
  };
  return (
    <div className="nb-working nb-working-read">
      <div className="table-scroll">
        <table className="table nb-result-table" aria-labelledby={`${id}-caption`}>
          <caption id={`${id}-caption`} className="nb-table-caption">
            Working table
          </caption>
          <thead>
            <tr>
              {table.columns.map((column) => (
                <th key={column.name} scope="col">
                  {column.label}
                  {column.unit ? ` (${unitText(column.unit, units)})` : ""}
                  {column.formula ? (
                    <span className="nb-working-kind">
                      <span className="visually-hidden">Calculated: </span>
                      <code>= {column.formula}</code>
                    </span>
                  ) : column.planned ? (
                    <span className="nb-working-kind">
                      Actual, against{" "}
                      {table.columns.find((c) => c.name === column.planned)?.label ??
                        column.planned}
                    </span>
                  ) : null}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {table.rows.map((row) => (
              <tr key={row.id}>
                {table.columns.map((column) => {
                  const value = row.cells[column.name];
                  const pin = row.pins?.[column.name];
                  const delta = row.differences?.[column.name];
                  return (
                    <td key={column.name}>
                      {isRecord(value) ? (
                        <>
                          {name(value.entity_id)}
                          {pin ? (
                            <span className="nb-working-pin">
                              {" "}
                              · revision {pin.entity_revision}
                            </span>
                          ) : null}
                        </>
                      ) : typeof value === "number" ? (
                        shownNumber(value)
                      ) : typeof value === "string" ? (
                        value
                      ) : null}
                      {typeof delta === "number" ? (
                        <span className="nb-working-delta">
                          <span className="visually-hidden">Difference from planned: </span>
                          <span aria-hidden="true">Δ </span>
                          {shownDifference(delta)}
                          {column.unit ? ` ${unitText(column.unit, units)}` : ""}
                        </span>
                      ) : null}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {pinned ? (
        <p className="nb-working-pinned">
          Iki recalculated these values at the signing checkpoint, from the revision of each record
          shown in its cell.
        </p>
      ) : null}
    </div>
  );
}

/** Named values as they read. */
export function WorkingValuesView({
  values,
}: {
  values: Record<string, { value: number | null; unit?: string | null }>;
}) {
  const { index: units } = useUnits();
  return (
    <dl className="nb-working-values-read">
      <dt className="visually-hidden">Named values</dt>
      {Object.entries(values).map(([name, amount]) => (
        <div key={name}>
          <dt>
            <code>{name}</code>
          </dt>
          <dd>
            {amount.value == null ? "—" : shownNumber(amount.value)}
            {amount.unit ? ` ${unitText(amount.unit, units)}` : ""}
          </dd>
        </div>
      ))}
    </dl>
  );
}
