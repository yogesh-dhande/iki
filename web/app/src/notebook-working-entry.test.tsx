/**
 * Working tables, named values and file blocks, written in an entry's page (ADR 0335, 62v),
 * against a fake API: the grid from the keyboard, copying and pasting with a spreadsheet,
 * formulas as they're typed, records in cells, Iki's calculation after a pause, what a
 * signature pinned and a refused one; a file block's earlier files and replacing its file;
 * and the later entries that used what an entry made (62aj).
 */

import type { Schemas } from "@ikisci/sdk";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as apps from "./apps";
import { CLEAN_SCAN } from "./test-server";
import { entity, field, KINASE, NO_FACTS, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import { draftTiming } from "./notebook-draft";
import type { ServerBlock } from "./notebook";
import { workingTiming } from "./pages/notebook-working";
import { answer, calls, page, problem, type Sent } from "./test-server";

const ENTRY_ID = "00000000-0000-7000-8000-00000000eb01";
const DRAFT = `/api/v1/notebook-entries/${ENTRY_ID}/draft`;
const CHECKPOINTS = `/api/v1/notebook-entries/${ENTRY_ID}/checkpoints`;
const PREVIEW = `/api/v1/notebook-entries/${ENTRY_ID}/working-tables/preview`;
const REFERENCES = `/api/v1/notebook-entries/${ENTRY_ID}/references`;
const TABLE = "00000000-0000-4000-8000-0000000000b1";
const ROW_1 = "00000000-0000-4000-8000-0000000000d1";
const ROW_2 = "00000000-0000-4000-8000-0000000000d2";
const LYSATE_ID = "00000000-0000-7000-8000-00000000a001";

const NOTEBOOK_TYPE: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "iki/core.NotebookEntry",
  plugin: "iki/core",
  label: "Notebook entry",
  label_plural: "Notebook entries",
  description: "A dated record of lab work.",
  ancestors: ["iki/core.Entity"],
  hrid_prefix: "NBK",
  identity: [],
  fields: [
    field({ name: "title", label: "Title", type: "string", required: true }),
    field({ name: "body", label: "Body", type: "list" }),
  ],
};

const SAMPLE_TYPE: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "acme/lims.Sample",
  label: "Sample",
  label_plural: "Samples",
  fields: [
    field({ name: "label", label: "Label", type: "string" }),
    field({ name: "concentration", label: "Concentration", type: "quantity", unit: "mg/mL" }),
  ],
};

const UNITS: Schemas["WorkingUnitKindOut"][] = [
  {
    label: "Volume",
    units: [
      { code: "uL", symbol: "μL", factor: "1/1000000000" },
      { code: "mL", symbol: "mL", factor: "1/1000000" },
    ],
  },
  { label: "Mass concentration", units: [{ code: "mg/mL", symbol: "mg/mL", factor: "1000" }] },
];

/** A master mix: how much of each reagent per reaction, the total, and what was pipetted. */
const MIX: ServerBlock = {
  block_id: TABLE,
  kind: "working_table",
  working_table: {
    columns: [
      { name: "reagent", label: "Reagent" },
      { name: "per_rxn", label: "Per reaction", unit: "uL" },
      { name: "total", label: "Total", unit: "uL", formula: "per_rxn * reactions" },
      { name: "pipetted", label: "Pipetted", unit: "uL", planned: "total" },
    ],
    rows: [
      { id: ROW_1, cells: { per_rxn: 2, total: 24, pipetted: 25 }, differences: { pipetted: 1 } },
      { id: ROW_2, cells: { per_rxn: 0.5, total: 6 } },
    ],
  },
};
const REACTIONS: ServerBlock = {
  block_id: "00000000-0000-4000-8000-0000000000b2",
  kind: "working_values",
  working_values: { reactions: { value: 12 } },
};

function draft(overrides: Partial<Schemas["NotebookDraftOut"]> = {}): Schemas["NotebookDraftOut"] {
  return {
    id: ENTRY_ID,
    revision: 3,
    edit: 4,
    pending: false,
    needs_signing_checkpoint: false,
    body: [REACTIONS, MIX],
    correction: null,
    ...overrides,
  };
}

/** Iki's answer to a draft saved: new blocks given IDs, the edit one on. */
function saving() {
  let edit = 4;
  let n = 0;
  return (call: Sent) => {
    edit += 1;
    const body = (call.body as { body: ServerBlock[] }).body.map((b) =>
      b.block_id
        ? b
        : {
            ...b,
            block_id: `00000000-0000-4000-8000-00000000c${String((n += 1)).padStart(3, "0")}`,
          },
    );
    return draft({ edit, pending: true, body });
  };
}

/** Iki's preview, for this test's formulas: `per_rxn * reactions`, `amount * 2`. A row
 * without what its formula needs isn't calculated, and its problem says so, as Iki's do. */
function calculating(call: Sent) {
  const blocks = (call.body as Schemas["NotebookWorkingPreview"]).blocks;
  let reactions = 0;
  for (const block of blocks) {
    if (block.kind === "working_values") reactions = block.working_values["reactions"]?.value ?? 0;
  }
  const problems: Schemas["NotebookWorkingProblem"][] = [];
  const out = blocks.map((block, i) => {
    if (block.kind !== "working_table") return block;
    return {
      ...block,
      working_table: {
        ...block.working_table,
        rows: block.working_table.rows.map((row) => {
          const cells = { ...row.cells };
          for (const column of block.working_table.columns) {
            if (!column.formula) continue;
            const [input, by] = column.formula.split(" * ");
            const value = cells[input ?? ""];
            if (typeof value !== "number") {
              const label = block.working_table.columns.find((c) => c.name === input)?.label;
              problems.push({
                pointer: `#/blocks/${String(i)}/working_table/rows/${row.id}/${column.name}`,
                kind: "needs_input",
                detail: `Enter a number for ${label ?? ""}.`,
              });
              continue;
            }
            cells[column.name] = value * (by === "reactions" ? reactions : Number(by));
          }
          const differences: Record<string, number> = {};
          for (const column of block.working_table.columns) {
            const actual = cells[column.name];
            const planned = column.planned ? cells[column.planned] : undefined;
            if (typeof actual === "number" && typeof planned === "number") {
              differences[column.name] = actual - planned;
            }
          }
          return { ...row, cells, ...(Object.keys(differences).length ? { differences } : {}) };
        }),
      },
    };
  });
  return { blocks: out, problems };
}

/** Iki's preview, with these problems in the Total column in place of what it found: a
 * cell with a problem isn't calculated. */
function answerProblems(
  problems: readonly { row: string; kind: Schemas["WorkingProblemKind"]; detail: string }[],
): void {
  const rows = new Set(problems.map((p) => p.row));
  answer(`POST ${PREVIEW}`, (call: Sent) => ({
    blocks: calculating(call).blocks.map((block) =>
      block.kind === "working_table"
        ? {
            ...block,
            working_table: {
              ...block.working_table,
              rows: block.working_table.rows.map((row) =>
                rows.has(row.id)
                  ? {
                      ...row,
                      cells: Object.fromEntries(
                        Object.entries(row.cells).filter(([name]) => name !== "total"),
                      ),
                    }
                  : row,
              ),
            },
          }
        : block,
    ),
    problems: problems.map(({ row, kind, detail }) => ({
      pointer: `#/blocks/1/working_table/rows/${row}/total`,
      kind,
      detail,
    })),
  }));
}

function notebookEntry(): Schemas["EntityOut"] {
  return entity({
    id: ENTRY_ID,
    hrid: "NBK-000001",
    title: "qPCR master mix",
    type: "iki/core.NotebookEntry",
    revision: 3,
    values: { title: "qPCR master mix", body: [] },
  });
}

function onEntry(body: ServerBlock[] = [REACTIONS, MIX]): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE, SAMPLE_TYPE]));
  answer("GET /api/v1/entities/NBK-000001", notebookEntry());
  answer("GET /api/v1/entities/NBK-000001/provenance", {});
  answer("GET /api/v1/entities/NBK-000001/projects", page([]));
  answer("GET /api/v1/entities/NBK-000001/signatures", { signatures: [], missing: [] });
  answer(`GET ${DRAFT}`, draft({ body }));
  answer(`PUT ${DRAFT}`, saving());
  answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/children`, page([]));
  answer("GET /api/v1/notebook-working-units", { kinds: UNITS });
  answer(`POST ${PREVIEW}`, calculating);
  answer(`GET ${REFERENCES}`, page([]));
}

function lastBody(): ServerBlock[] | undefined {
  return (calls("PUT", DRAFT).at(-1)?.body as { body: ServerBlock[] } | undefined)?.body;
}

function savedTable(): Schemas["WorkingTable"] | undefined {
  const block = lastBody()?.find((b) => b.kind === "working_table");
  return block?.kind === "working_table" ? block.working_table : undefined;
}

const timing = { ...draftTiming };
const working = { ...workingTiming };
beforeEach(() => {
  Object.assign(draftTiming, { quiet: 5, most: 50, backup: 1 });
  Object.assign(workingTiming, { quiet: 20 });
  window.localStorage.clear();
});
afterEach(() => {
  Object.assign(draftTiming, timing);
  Object.assign(workingTiming, working);
});

async function grid() {
  return screen.findByRole("grid", { name: "Working table" });
}

/** The grid moves focus on the next frame, after the cell it moves to has rendered. */
async function focused(element: HTMLElement, where = "") {
  await waitFor(() => {
    expect(element, where).toHaveFocus();
  });
}

function cell(table: HTMLElement, row: number, column: string): HTMLElement {
  const [head, ...rows] = within(table).getAllByRole("row");
  if (!head) throw new Error("No header row");
  const headers = within(head).getAllByRole("columnheader");
  const at = headers.findIndex((h) => h.textContent.startsWith(column));
  const line = rows[row - 1];
  const found = line ? within(line).getAllByRole("gridcell")[at - 1] : undefined;
  if (!found) throw new Error(`No cell ${column}, row ${String(row)}`);
  return found;
}

describe("a working table", () => {
  it("is added from the Insert menu and typed in from the keyboard as a spreadsheet is", async () => {
    onEntry([]);
    const { user } = await renderApp("/entities/NBK-000001/");
    await user.click(await screen.findByRole("button", { name: "Insert" }));
    await user.click(await screen.findByRole("menuitem", { name: /^Working table/ }));
    const table = await grid();
    // One stop in the tab order: the first cell, where typing starts.
    const first = cell(table, 1, "Item");
    await waitFor(() => {
      expect(first).toHaveFocus();
    });
    expect(
      within(table)
        .getAllByRole("gridcell")
        .filter((c) => c.tabIndex === 0),
    ).toEqual([first]);
    await user.keyboard("{ArrowRight}");
    await focused(cell(table, 1, "Amount"));
    // Typing starts editing; Enter keeps it and goes down, Tab goes across.
    await user.keyboard("12{Enter}");
    await focused(cell(table, 2, "Amount"), "after enter");
    await user.keyboard("{ArrowLeft}abc{Tab}");
    await focused(cell(table, 2, "Amount"));
    // Escape leaves a cell as it was.
    await user.keyboard("99{Escape}");
    await focused(cell(table, 2, "Amount"), "after escape");
    expect(cell(table, 2, "Amount")).toHaveTextContent("");
    // The first column is a label: it takes text as typed.
    await waitFor(() => {
      expect(savedTable()?.rows.map((r) => r.cells)).toEqual([{ amount: 12 }, { item: "abc" }, {}]);
    });
    expect(cell(table, 2, "Item")).toHaveTextContent("abc");
    // Text that isn't a number is held in a number column, and says so, until it is one.
    const ambiguous = cell(table, 3, "Amount");
    await user.click(ambiguous);
    await focused(ambiguous);
    await user.keyboard("1");
    const editor = within(ambiguous).getByRole("textbox");
    await focused(editor, "editing the ambiguous amount");
    await user.keyboard(",234");
    expect(editor).toHaveValue("1,234");
    // Commit from the focused editor, then wait for focus to move to the cell above it.
    await user.keyboard("{Shift>}{Enter}{/Shift}");
    await focused(cell(table, 2, "Amount"), "after committing the ambiguous amount");
    expect(cell(table, 3, "Amount")).toHaveTextContent("1,234");
    expect(cell(table, 3, "Amount")).toHaveAccessibleDescription(
      "“1,234” reads as 1234 or 1.234: type it without the comma, or with a decimal point.",
    );
    const rows = savedTable()?.rows ?? [];
    expect(new Set(rows.map((r) => r.id)).size).toBe(3);
  });

  it("copies a range as a spreadsheet does, and pastes one in, adding rows it needs", async () => {
    onEntry([REACTIONS, MIX]);
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 1, "Per reaction"));
    await user.keyboard("{Shift>}{ArrowDown}{ArrowRight}{/Shift}");
    expect(cell(table, 2, "Total")).toHaveAttribute("aria-selected", "true");
    // As the browser's Edit menu copies: from the cell that has focus. (Keyboard copy and
    // paste go through the browser itself, as the browser tests check.)
    const copied = new Map<string, string>();
    fireEvent.copy(cell(table, 2, "Total"), {
      clipboardData: {
        setData: (type: string, text: string) => copied.set(type, text),
        getData: (type: string) => copied.get(type) ?? "",
      },
    });
    expect(copied.get("text/plain")).toBe("2\t24\n0.5\t6");

    await user.click(cell(table, 2, "Per reaction"));
    await user.paste("1.5\t\n0.25\t\n3\t");
    await waitFor(() => {
      expect(savedTable()?.rows.map((r) => r.cells["per_rxn"])).toEqual([2, 1.5, 0.25, 3]);
    });
    // Calculated columns keep their formulas: Iki works them out for the new rows.
    expect(
      screen.getByText(/^Pasted 3 cells\. Calculated columns keep their formulas\./),
    ).toBeVisible();
    await waitFor(() => {
      expect(savedTable()?.rows.map((r) => r.cells["total"])).toEqual([24, 18, 3, 36]);
    });
    // Each new row has an ID of its own, which it keeps however it moves.
    expect(new Set(savedTable()?.rows.map((r) => r.id)).size).toBe(4);
  });

  it("asks Iki once typing pauses, never for each key, and keeps what it calculated", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    // Opening the entry calculates nothing: its values stay as they were saved.
    expect(cell(table, 1, "Total")).toHaveTextContent("24 μL");
    expect(calls("POST", PREVIEW)).toEqual([]);
    await user.click(cell(table, 2, "Per reaction"));
    await user.keyboard("{Enter}{Backspace}{Backspace}{Backspace}0.75{Enter}");
    await waitFor(() => {
      expect(cell(table, 2, "Total")).toHaveTextContent("9 μL");
    });
    expect(calls("POST", PREVIEW)).toHaveLength(1);
    await waitFor(() => {
      expect(savedTable()?.rows[1]?.cells).toEqual({ per_rxn: 0.75, total: 9 });
    });
    // The actual amount against its plan, and the difference, in the column's unit.
    expect(cell(table, 1, "Pipetted")).toHaveTextContent("25 μLDifference from planned: Δ +1 μL");
  });

  it("calculates an edit made before its formulas' checker has loaded", async () => {
    onEntry();
    const checker = apps.expressionRenderer();
    let load: () => void = () => undefined;
    const loaded = new Promise<void>((resolve) => {
      load = resolve;
    });
    const slow = vi.spyOn(apps, "expressionRenderer").mockReturnValue(
      Object.assign(Object.create(checker) as typeof checker, {
        working: async (request: string) => {
          await loaded;
          return checker.working(request);
        },
      }),
    );
    try {
      const { user } = await renderApp("/entities/NBK-000001/");
      const table = await grid();
      await user.click(cell(table, 2, "Per reaction"));
      await user.keyboard("{Enter}{Backspace}{Backspace}{Backspace}0.75{Enter}");
      expect(cell(table, 2, "Per reaction")).toHaveTextContent("0.75");
      expect(calls("POST", PREVIEW)).toEqual([]);
      load();
      await waitFor(() => {
        expect(cell(table, 2, "Total")).toHaveTextContent("9 μL");
      });
      expect(calls("POST", PREVIEW)).toHaveLength(1);
    } finally {
      slow.mockRestore();
    }
  });

  it("leaves a row it can't calculate yet empty, and says what it waits for", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 2, "Per reaction"));
    await user.keyboard("{Delete}");
    await waitFor(() => {
      expect(cell(table, 2, "Total")).toHaveAccessibleDescription(
        "Enter a number for Per reaction.",
      );
    });
    // Waiting isn't a fault: a dash, not an invalid cell.
    expect(cell(table, 2, "Total")).not.toHaveAttribute("aria-invalid");
    expect(cell(table, 2, "Total")).toHaveTextContent(/^—/);
    // The row that can be still was, in the same answer.
    expect(calls("POST", PREVIEW)).toHaveLength(1);
    expect(cell(table, 1, "Total")).toHaveTextContent("24 μL");
    await waitFor(() => {
      expect(savedTable()?.rows[1]?.cells).toEqual({});
    });
    expect(screen.getByText("1 row needs values to calculate.")).toHaveAttribute("role", "status");
    // The formula bar says what the selected row waits for, as a note rather than an error.
    await user.click(cell(table, 2, "Total"));
    const bar = screen.getByRole("combobox", { name: "Formula for Total" });
    expect(bar).toHaveAccessibleDescription("Enter a number for Per reaction.");
    expect(document.getElementById(bar.getAttribute("aria-describedby") ?? "")).toHaveClass(
      "nb-formula-waiting",
    );
  });

  it("waits for a row's record as it waits for its numbers, rather than calling it wrong", async () => {
    onEntry();
    answerProblems([{ row: ROW_2, kind: "needs_input", detail: "Choose a record for Reagent." }]);
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 1, "Per reaction"));
    await user.keyboard("3{Enter}");
    await waitFor(() => {
      expect(cell(table, 2, "Total")).toHaveAccessibleDescription("Choose a record for Reagent.");
    });
    expect(cell(table, 2, "Total")).not.toHaveAttribute("aria-invalid");
    expect(cell(table, 1, "Total")).toHaveTextContent("36 μL");
    expect(screen.getByText("1 row needs values to calculate.")).toBeVisible();
  });

  it("can't calculate from a chosen record whose field is empty, and says how to fix it", async () => {
    // Nothing in the table can fill the record's field: it isn't waiting on the row.
    const missing = "The referenced record has no value for concentration.";
    onEntry();
    answerProblems([{ row: ROW_2, kind: "missing_entity_value", detail: missing }]);
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 1, "Per reaction"));
    await user.keyboard("3{Enter}");
    await waitFor(() => {
      expect(cell(table, 2, "Total")).toHaveAttribute("aria-invalid", "true");
    });
    expect(cell(table, 2, "Total")).toHaveAccessibleDescription(missing);
    expect(screen.getByText("1 value can’t be calculated.")).toHaveAttribute("role", "status");
    expect(screen.queryByText(/values to calculate/)).toBeNull();
    await user.click(cell(table, 2, "Total"));
    const bar = screen.getByRole("combobox", { name: "Formula for Total" });
    expect(bar).toHaveAccessibleDescription(
      `${missing} Fill it in on the record, or choose a different record.`,
    );
    expect(document.getElementById(bar.getAttribute("aria-describedby") ?? "")).not.toHaveClass(
      "nb-formula-waiting",
    );
  });

  it("marks a value it can't calculate, and says why where it is", async () => {
    onEntry();
    answerProblems([
      { row: ROW_1, kind: "calculation_fault", detail: "Cannot divide by zero." },
      {
        row: ROW_2,
        kind: "bad_formula",
        detail: "Calculated columns cannot depend on each other in a cycle.",
      },
    ]);
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 1, "Per reaction"));
    await user.keyboard("3{Enter}");
    await waitFor(() => {
      expect(screen.getByText("2 values can’t be calculated.")).toHaveAttribute("role", "status");
    });
    expect(cell(table, 1, "Total")).toHaveAttribute("aria-invalid", "true");
    expect(cell(table, 1, "Total")).toHaveAccessibleDescription("Cannot divide by zero.");
    expect(cell(table, 2, "Total")).toHaveAttribute("aria-invalid", "true");
    expect(cell(table, 2, "Total")).toHaveAccessibleDescription(
      "Calculated columns cannot depend on each other in a cycle.",
    );
    await user.click(cell(table, 1, "Total"));
    expect(screen.getByRole("combobox", { name: "Formula for Total" })).toHaveAccessibleDescription(
      "Cannot divide by zero.",
    );
  });

  it("counts values it can't calculate and rows still to fill in, each by its kind", async () => {
    onEntry();
    answerProblems([
      // The kind decides, never the words: this detail once read as waiting.
      { row: ROW_1, kind: "missing_entity_value", detail: "Enter a number." },
      { row: ROW_2, kind: "needs_input", detail: "Enter a number for Per reaction." },
    ]);
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 1, "Per reaction"));
    await user.keyboard("3{Enter}");
    await waitFor(() => {
      expect(
        screen.getByText("1 value can’t be calculated. 1 row needs values to calculate."),
      ).toHaveAttribute("role", "status");
    });
    expect(cell(table, 1, "Total")).toHaveAttribute("aria-invalid", "true");
    expect(cell(table, 2, "Total")).not.toHaveAttribute("aria-invalid");
  });

  it("says what's wrong with a column's formula by the formula bar", async () => {
    const detail = "Reagent holds text, which a formula can't calculate with.";
    onEntry();
    answer(`POST ${PREVIEW}`, (call: Sent) => ({
      blocks: (call.body as Schemas["NotebookWorkingPreview"]).blocks,
      problems: [{ pointer: "#/blocks/1/working_table/columns", kind: "bad_formula", detail }],
    }));
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 1, "Per reaction"));
    await user.keyboard("3{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(detail);
    await user.click(cell(table, 1, "Total"));
    expect(screen.getByRole("combobox", { name: "Formula for Total" })).toHaveAccessibleDescription(
      detail,
    );
  });

  it("offers what a formula can name as it's typed, and says what's wrong with it", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 1, "Total"));
    const bar = screen.getByRole("combobox", { name: "Formula for Total" });
    expect(bar).toHaveValue("per_rxn * reactions");
    await user.keyboard("{Enter}");
    await focused(bar);
    await user.clear(bar);
    await user.type(bar, "round(per");
    const list = await screen.findByRole("listbox", { name: "Names and functions" });
    const [option] = within(list).getAllByRole("option");
    expect(option).toHaveTextContent("per_rxnColumn: Per reaction (μL)");
    expect(bar).toHaveAttribute("aria-activedescendant", option?.id);
    await user.keyboard("{Tab} * reac{Enter}, 1))");
    expect(bar).toHaveValue("round(per_rxn * reactions, 1))");
    await waitFor(() => {
      expect(bar).toHaveAccessibleDescription(
        "There’s a closing bracket without an opening one. (at “)”)",
      );
    });
    await user.keyboard("{Backspace}{Enter}");
    await waitFor(() => {
      expect(savedTable()?.columns.find((c) => c.name === "total")?.formula).toBe(
        "round(per_rxn * reactions, 1)",
      );
    });
  });

  it("adds a column with a unit chosen by what it measures, shown as people write it", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    await grid();
    await user.click(screen.getByRole("button", { name: "Add column" }));
    const dialog = await screen.findByRole("dialog", { name: "Add a column" });
    await user.type(within(dialog).getByRole("textbox", { name: "Label" }), "Stock (mg/mL)");
    expect(within(dialog).getByRole("textbox", { name: "Name in formulas" })).toHaveValue("stock");
    const unit = within(dialog).getByRole("combobox", { name: /^Unit/ });
    expect(within(unit).getByRole("group", { name: "Volume" })).toBeInTheDocument();
    await user.selectOptions(unit, "mg/mL");
    await user.click(within(dialog).getByRole("button", { name: "Add column" }));
    const table = await grid();
    expect(within(table).getByRole("columnheader", { name: /^Stock \(mg\/mL\)/ })).toBeVisible();
    await waitFor(() => {
      expect(savedTable()?.columns.at(-1)).toEqual({
        name: "stock",
        label: "Stock (mg/mL)",
        unit: "mg/mL",
      });
    });
  });

  it("takes an amount typed with its unit before the units are read, once they are", async () => {
    onEntry();
    let release = (): void => undefined;
    const read = new Promise<void>((resolve) => {
      release = resolve;
    });
    answer("GET /api/v1/notebook-working-units", async () => {
      await read;
      return { kinds: UNITS };
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 2, "Pipetted"));
    await user.keyboard("0.006 mL{Enter}");
    expect(cell(table, 2, "Pipetted")).toHaveAttribute("aria-invalid", "true");
    release();
    await waitFor(() => {
      expect(savedTable()?.rows[1]?.cells["pipetted"]).toBe(6);
    });
    expect(cell(table, 2, "Pipetted")).not.toHaveAttribute("aria-invalid");
    expect(cell(table, 2, "Pipetted")).toHaveTextContent(/^6 μL/);
  });

  it("takes a suggestion with Tab in the column dialog, without leaving the formula", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    await grid();
    await user.click(screen.getByRole("button", { name: "Add column" }));
    const dialog = await screen.findByRole("dialog", { name: "Add a column" });
    await user.type(within(dialog).getByRole("textbox", { name: "Label" }), "Final");
    await user.click(within(dialog).getByRole("radio", { name: /^Calculated/ }));
    const formula = within(dialog).getByRole("combobox", { name: "Formula" });
    await user.click(formula);
    await user.keyboard("per");
    await within(dialog).findByRole("listbox", { name: "Names and functions" });
    await user.keyboard("{Tab} / 2");
    expect(formula).toHaveFocus();
    expect(formula).toHaveValue("per_rxn / 2");
  });

  it("says a cell's record search took too long, and Enter searches again", async () => {
    onEntry();
    const lysate = {
      kind: "entity" as const,
      id: LYSATE_ID,
      hrid: "SMP-000001",
      title: "HEK293 lysate",
      detail: "Sample",
      type: "acme/lims.Sample",
      projects: [{ id: KINASE.id, name: KINASE.name, slug: KINASE.slug }],
      href: "/entities/SMP-000001/",
      query: null,
    };
    let asked = 0;
    answer("GET /api/v1/search", (call: Sent) => {
      const q = call.query.get("q") ?? "";
      if (q) asked += 1;
      // The first search ran out of time (ADR 0176): no count, nothing found.
      const ranOut = q !== "" && asked === 1;
      return {
        q,
        groups: q
          ? [
              {
                kind: "entities",
                label: "Entities",
                total: ranOut ? null : 1,
                more_than_total: false,
                href: null,
                results: ranOut ? [] : [lysate],
              },
            ]
          : [],
        searched_entities: Boolean(q),
        recent: [],
        projects_readable: 1,
      };
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 1, "Reagent"));
    await user.keyboard("@HEK");
    expect(await screen.findByText("The search took too long.")).toBeInTheDocument();
    expect(screen.queryByText("No record you can open matches.")).toBeNull();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    // Enter searches again, rather than putting "@HEK" in the cell.
    await user.keyboard("{Enter}");
    const choices = await screen.findByRole("listbox", { name: "Choose a record" });
    await within(choices).findByRole("option", { name: /HEK293 lysate/ });
    expect(savedTable()?.rows[0]?.cells["reagent"]).toBeUndefined();
  });

  it("puts a record in a cell with @, once Iki says the project can use it", async () => {
    onEntry();
    answer("GET /api/v1/search", {
      q: "HEK",
      groups: [
        {
          kind: "entities",
          label: "Entities",
          total: 1,
          more_than_total: false,
          href: null,
          results: [
            {
              kind: "entity",
              id: LYSATE_ID,
              hrid: "SMP-000001",
              title: "HEK293 lysate",
              detail: "Sample",
              type: "acme/lims.Sample",
              projects: [{ id: KINASE.id, name: KINASE.name, slug: KINASE.slug }],
              href: "/entities/SMP-000001/",
              query: null,
            },
          ],
        },
      ],
      searched_entities: true,
      recent: [],
      projects_readable: 1,
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(cell(table, 1, "Reagent"));
    await user.keyboard("@HEK");
    const choices = await screen.findByRole("listbox", { name: "Choose a record" });
    await within(choices).findByRole("option", { name: /HEK293 lysate/ });
    await waitFor(() => {
      expect(choices).toHaveAttribute("aria-busy", "false");
    });
    await user.keyboard("{Enter}");
    await waitFor(() => {
      expect(cell(table, 1, "Reagent")).toHaveTextContent("HEK293 lysate");
    });
    // Checked first, by itself, so a record the project can't use never stops the saving.
    const check = calls("POST", PREVIEW)[0]?.body as Schemas["NotebookWorkingPreview"];
    expect(check.blocks).toEqual([
      {
        kind: "working_table",
        working_table: {
          columns: [{ name: "reagent", label: "Reagent" }],
          rows: [{ id: ROW_1, cells: { reagent: { entity_id: LYSATE_ID } } }],
        },
      },
    ]);
    await waitFor(() => {
      expect(savedTable()?.rows[0]?.cells["reagent"]).toEqual({ entity_id: LYSATE_ID });
    });

    // One it can't use is never put in.
    answer(`POST ${PREVIEW}`, (call: Sent) => ({
      ...(call.body as Schemas["NotebookWorkingPreview"]),
      problems: [
        {
          pointer: `#/blocks/0/working_table/rows/${ROW_2}/reagent`,
          kind: "calculation_fault",
          detail: "Choose a record this project can use.",
        },
      ],
    }));
    await user.click(cell(table, 2, "Reagent"));
    await user.keyboard("@HEK");
    const secondChoices = await screen.findByRole("listbox", { name: "Choose a record" });
    await within(secondChoices).findByRole("option", { name: /HEK293 lysate/ });
    await waitFor(() => {
      expect(secondChoices).toHaveAttribute("aria-busy", "false");
    });
    await user.keyboard("{Enter}");
    expect(
      await screen.findByText(
        "HEK293 lysate can’t go in this table. Choose a record this project can use.",
      ),
    ).toBeInTheDocument();
    expect(cell(table, 2, "Reagent")).toHaveTextContent("");
  });

  it("shows the record revisions a signature recalculated from", async () => {
    const signed: ServerBlock = {
      ...MIX,
      working_table: {
        columns: [
          { name: "sample", label: "Sample" },
          { name: "total", label: "Total", unit: "uL", formula: "sample.concentration * 2" },
        ],
        rows: [
          {
            id: ROW_1,
            cells: { sample: { entity_id: LYSATE_ID }, total: 3 },
            pins: { sample: { entity_id: LYSATE_ID, entity_revision: 3, entry_revision: null } },
          },
        ],
      },
    };
    onEntry([signed]);
    answer(
      `GET ${REFERENCES}`,
      page([
        {
          block_id: TABLE,
          kind: "mention",
          entity_id: LYSATE_ID,
          target: {
            id: LYSATE_ID,
            title: "HEK293 lysate",
            hrid: "SMP-000001",
            type: "acme/lims.Sample",
            revision: 4,
            entry_revision: null,
            pinned: false,
            newer_version_available: false,
            run_snapshot: null,
            values: [],
            files: [],
          },
        },
      ]),
    );
    await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await waitFor(() => {
      expect(cell(table, 1, "Sample")).toHaveTextContent("HEK293 lysate · revision 3");
    });
    expect(
      screen.getByText(
        "Iki recalculated these values at the signing checkpoint, from the revision of each record shown in its cell.",
      ),
    ).toBeVisible();
  });

  it("says where a refused signature found other values, and Recalculate takes Iki's", async () => {
    onEntry();
    answer(`GET ${DRAFT}`, draft({ pending: true }));
    answer(`POST ${CHECKPOINTS}`, () =>
      problem(422, "validation_failed", "Some values are invalid.", [
        {
          pointer: `#/values/body/1/working_table/rows/${ROW_2}/total`,
          detail: "The calculated value is 7.2. Refresh the table before signing.",
        },
      ]),
    );
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await grid();
    await user.click(screen.getByRole("button", { name: "Checkpoint now" }));
    const refused = await screen.findByRole("alert");
    expect(refused).toHaveTextContent(
      "Iki didn’t sign or submit the entry: the records this table names now give different values. Total, row 2: The calculated value is 7.2. Refresh the table before signing.",
    );
    expect(cell(table, 2, "Total")).toHaveAccessibleDescription(
      "The calculated value is 7.2. Refresh the table before signing.",
    );
    // Writing carries on: a refused signature isn't a stop to saving.
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    answer("POST " + PREVIEW, async (call: Sent) => {
      // Answered a moment later, as Iki is: a request the page gave up on meanwhile fails,
      // as fetch's does.
      await new Promise((resolve) => setTimeout(resolve, 20));
      if (call.signal.aborted) throw new DOMException("The request was aborted.", "AbortError");
      const answered = calculating(call);
      const mix = answered.blocks[1];
      if (mix?.kind === "working_table") {
        const second = mix.working_table.rows[1];
        if (second) second.cells["total"] = 7.2;
      }
      return answered;
    });
    await user.click(within(refused).getByRole("button", { name: "Recalculate" }));
    await waitFor(() => {
      expect(cell(table, 2, "Total")).toHaveTextContent("7.2 μL");
    });
    expect(screen.queryByRole("alert")).toBeNull();
    await waitFor(() => {
      expect(savedTable()?.rows[1]?.cells["total"]).toBe(7.2);
    });
  });
});

describe("named values", () => {
  it("are named and typed in, and two of one name in the entry are held", async () => {
    onEntry([REACTIONS]);
    const { user } = await renderApp("/entities/NBK-000001/");
    await screen.findByRole("textbox", { name: "Name, value 1" });
    await user.click(screen.getByRole("button", { name: "Insert" }));
    await user.click(await screen.findByRole("menuitem", { name: /^Named values/ }));
    // The new block's first name has focus, ready to type.
    const added = await waitFor(() => {
      const names = screen.getAllByRole<HTMLInputElement>("textbox", { name: "Name, value 1" });
      expect(names).toHaveLength(2);
      const empty = names.find((input) => input.value === "");
      if (!empty) throw new Error("No new value to name");
      expect(empty).toHaveFocus();
      return empty;
    });
    await user.type(added, "reactions");
    const row = added.closest("tr") as HTMLElement;
    await user.type(within(row).getByRole("textbox", { name: "Value of reactions" }), "8");
    expect(
      await screen.findAllByText("Another named value in the entry has this name."),
    ).toHaveLength(2);
    await user.clear(added);
    await user.type(added, "overage");
    await user.selectOptions(within(row).getByRole("combobox", { name: "Unit of overage" }), "uL");
    await waitFor(() => {
      expect(lastBody()?.at(-1)).toMatchObject({
        kind: "working_values",
        working_values: { overage: { value: 8, unit: "uL" } },
      });
    });
  });
});

const FILE_BLOCK = "00000000-0000-4000-8000-0000000000f1";
const CURRENT = "00000000-0000-7000-8000-0000000f0002";
const EARLIER = "00000000-0000-7000-8000-0000000f0001";

function fileDetail(id: string, name: string): Schemas["FileDetailOut"] {
  return {
    id,
    name,
    media_type: "text/csv",
    size: 2048,
    sha256: "b".repeat(64),
    project: { id: KINASE.id, name: KINASE.name, slug: KINASE.slug },
    created_by: null,
    agent: null,
    created_at: "2026-11-30T09:00:00Z",
    external: false,
    scan: CLEAN_SCAN,
    acquired: null,
    facts: NO_FACTS,
    unused: false,
    used_by: { entities: 0, runs: 0 },
    origin: null,
    read_groups: [],
    cleanup_after: null,
  } as unknown as Schemas["FileDetailOut"];
}

describe("a file block", () => {
  function onFileEntry() {
    onEntry([
      { block_id: FILE_BLOCK, kind: "file", file: CURRENT, caption: "Plate reader export" },
    ]);
    for (const [id, name] of [
      [CURRENT, "plate-7-rerun.csv"],
      [EARLIER, "plate-7.csv"],
    ] as const) {
      answer(`GET /api/v1/files/${id}`, fileDetail(id, name));
      answer(`GET /api/v1/files/${id}/runs`, page([]));
      answer(`GET /api/v1/files/${id}/actions`, page([]));
    }
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/file-blocks/${FILE_BLOCK}/entities`, page([]));
    answer(
      `GET /api/v1/notebook-entries/${ENTRY_ID}/file-blocks/${FILE_BLOCK}/versions`,
      page([
        {
          file_id: CURRENT,
          file: {
            id: CURRENT,
            name: "plate-7-rerun.csv",
            media_type: "text/csv",
            size: 2048,
            sha256: "b".repeat(64),
          },
          edit: 6,
          saved_at: "2026-12-01T10:00:00Z",
          revision: null,
        },
        {
          file_id: EARLIER,
          file: {
            id: EARLIER,
            name: "plate-7.csv",
            media_type: "text/csv",
            size: 1024,
            sha256: "a".repeat(64),
          },
          edit: 2,
          saved_at: "2026-11-30T09:00:00Z",
          revision: 2,
        },
      ]),
    );
  }

  it("lists its earlier files, newest first, and puts one back keeping its caption", async () => {
    onFileEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    const block = await screen.findByRole("group", { name: "File" });
    expect(await within(block).findByRole("link", { name: "plate-7-rerun.csv" })).toBeVisible();
    expect(within(block).getByText("bbbbbbbbbbbb…")).toBeVisible();
    await within(block).findByText("No records imported, no runs.");
    await user.click(within(block).getByRole("button", { name: "Actions for this file" }));
    await user.click(await screen.findByRole("menuitem", { name: "Earlier files…" }));
    const dialog = await screen.findByRole("dialog", { name: "The block’s files" });
    const files = await within(dialog).findByRole("list", { name: "Files, newest first" });
    const [current, earlier] = within(files).getAllByRole("listitem");
    if (!current || !earlier) throw new Error("Expected two files");
    expect(current).toHaveTextContent(/^plate-7-rerun\.csv Current/);
    expect(current).toHaveTextContent("not in a revision yet");
    expect(earlier).toHaveTextContent("first kept in revision 2");
    await user.click(within(earlier).getByRole("button", { name: "Use again: plate-7.csv" }));
    await waitFor(() => {
      expect(lastBody()).toEqual([
        { block_id: FILE_BLOCK, kind: "file", file: EARLIER, caption: "Plate reader export" },
      ]);
    });
    expect(
      screen.getByText(
        "Replaced the file with plate-7.csv. The earlier file is kept with the block.",
      ),
    ).toBeInTheDocument();
  });
});

describe("files dropped on an entry", () => {
  it("are uploaded as drafts, each a file block captioned with its name", async () => {
    const DROPPED = "00000000-0000-7000-8000-0000000a0001";
    const EMPTY = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";
    onEntry([{ block_id: "00000000-0000-4000-8000-0000000000e1", kind: "prose", prose: [] }]);
    answer("POST /api/v1/uploads", {
      id: "00000000-0000-7000-8000-0000000b0001",
      project: KINASE.id,
      name: "plate-7.csv",
      media_type: "text/csv",
      size: 0,
      sha256: EMPTY,
      state: "ready",
      file: { ...fileDetail(DROPPED, "plate-7.csv"), size: 0, sha256: EMPTY },
      parts: [],
      part_size: 0,
      part_count: 0,
      error: "",
      created_at: "2026-12-01T09:00:00Z",
      expires_at: "2026-12-02T09:00:00Z",
    });
    await renderApp("/entities/NBK-000001/");
    const doc = await screen.findByRole("region", { name: "qPCR master mix: Entry" });
    const target = doc.querySelector(".nb-doc");
    if (!(target instanceof HTMLElement)) throw new Error("No document to drop on");
    const dropped = new File([], "plate-7.csv", { type: "text/csv" });
    fireEvent.dragOver(target, { dataTransfer: { types: ["Files"], files: [dropped] } });
    expect(target).toHaveClass("nb-doc-dropping");
    fireEvent.drop(target, { dataTransfer: { types: ["Files"], files: [dropped] } });
    expect(target).not.toHaveClass("nb-doc-dropping");
    await waitFor(() => {
      expect(lastBody()?.at(-1)).toMatchObject({
        kind: "file",
        file: DROPPED,
        caption: "plate 7",
      });
    });
    // A draft upload: Iki keeps it only once a save holds it.
    expect(calls("POST", "/api/v1/uploads")[0]?.body).toMatchObject({ draft: true });
  });
});

describe("an entry's later uses", () => {
  it("lists the later entries that used what it made, and what each used", async () => {
    onEntry([]);
    answer(`GET /api/v1/entities/${ENTRY_ID}/overview`, {
      bundles: [],
      entry_entities: [],
      makings: [],
      mentioned_in: { items: [], next_cursor: null },
      origins: [],
      projects: [],
      provenance: {},
      used_by: {
        items: [
          {
            id: "00000000-0000-7000-8000-00000000eb09",
            hrid: "NBK-000009",
            title: "Kinase assay",
            revision: 1,
            used: [
              { id: LYSATE_ID, hrid: "SMP-000001", title: "HEK293 lysate" },
              { id: "00000000-0000-7000-8000-00000000a002", hrid: "SMP-000002", title: "Spare" },
            ],
            used_count: 3,
          },
        ],
        next_cursor: "more",
      },
    });
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/used-by`, page([]));
    const { user } = await renderApp("/entities/NBK-000001/");
    const card = await screen.findByRole("region", { name: "Used by later entries" });
    expect(within(card).getByRole("link", { name: "NBK-000009 · Kinase assay" })).toHaveAttribute(
      "href",
      "/entities/NBK-000009/",
    );
    expect(card).toHaveTextContent("Used HEK293 lysate, Spare and 1 more");
    await user.click(
      within(card).getByRole("button", {
        name: "Show all the later entries that used what it made",
      }),
    );
    await waitFor(() => {
      expect(calls("GET", `/api/v1/notebook-entries/${ENTRY_ID}/used-by`)).toHaveLength(1);
    });
  });
});
