/**
 * Working tables (ADR 0335, 62v) as the editor checks them before Iki does: the formula
 * language Iki reads, names, cells typed in many hands, what a formula can name as it's
 * typed, copying and pasting with spreadsheets, and putting what Iki calculated in place.
 */

import { describe, expect, it } from "vitest";

import { sameContent, savable, serialize, type Block } from "./notebook";
import {
  errorsByBlock,
  formulaProblem,
  fromTsv,
  nameFrom,
  nameProblem,
  numberOf,
  parseFormula,
  previewOf,
  shownDifference,
  shownNumber,
  suggest,
  tableProblem,
  toTsv,
  unitIndex,
  unknownNames,
  withCalculated,
  workingProblems,
  type SuggestContext,
  type WorkingTable,
} from "./notebook-working";
import { renameIn } from "./pages/notebook-working";

const ROW_A = "00000000-0000-4000-8000-0000000000a1";
const ROW_B = "00000000-0000-4000-8000-0000000000a2";
const SAMPLE = "00000000-0000-7000-8000-00000000d001";

/** A sample's row: 50 μg/mL from stock, 10 μL calculated, 10.5 μL taken. */
const FIRST: WorkingTable["rows"][number] = {
  id: ROW_A,
  cells: { sample: { record_id: SAMPLE }, final: 50, stock_volume: 10, taken: 10.5 },
};

/** A dilution series: stock and final concentration, the volume to take, and what was. */
const DILUTION: WorkingTable = {
  columns: [
    { name: "sample", label: "Sample" },
    { name: "final", label: "Final concentration", unit: "ug/mL" },
    { name: "stock_volume", label: "Stock volume", unit: "uL", formula: "final * volume / stock" },
    { name: "taken", label: "Taken", unit: "uL", planned: "stock_volume" },
  ],
  rows: [FIRST, { id: ROW_B, cells: { final: 25 } }],
};

const UNITS = unitIndex([
  {
    label: "Volume",
    units: [
      { code: "uL", symbol: "μL" },
      { code: "mL", symbol: "mL" },
    ],
  },
  { label: "Mass concentration", units: [{ code: "ug/mL", symbol: "μg/mL" }] },
]);

describe("the formula language", () => {
  it.each([
    "final * volume / stock",
    "round(stock * dilution, 2)",
    "sum(a, b, c) - mean(a, b)",
    "sd(r1, r2, r3)",
    "-x + +y",
    "sample.concentration * 1e-3",
    "(a + b) / 2.5",
    ".5 * reactions",
  ])("reads %s as Iki does", (formula) => {
    expect(formulaProblem(formula)).toBeNull();
  });

  it.each([
    ["", "Write a formula."],
    ["a ** 2", "Use numbers, names, record fields, + − × ÷, sum, mean, sd or round."],
    ["a // 2", "Use numbers, names, record fields, + − × ÷, sum, mean, sd or round."],
    ["max(a, b)", "There’s no function “max”."],
    ["sd(a)", "sd takes two or more values."],
    ["round(a, 1, 2)", "round takes a value, and the number of places if not 0."],
    ["(a + b", "Close the bracket."],
    ["a + b)", "There’s a closing bracket without an opening one."],
    ["a b", "Join the values with + − * or /."],
    ["a × b", "Type * for ×."],
    ["a + # note", "Use one line of plain arithmetic."],
    ["lambda + 1", "“lambda” can’t be used in a formula."],
    ["True + 1", "Use a decimal number."],
    ["a +", "The formula ends too soon."],
    ["sample.", "Name the record’s field after the dot."],
    ["a, b", "Commas separate a function’s values: sum(a, b)."],
    ["x".repeat(241), "Shorten the formula to 240 characters."],
  ])("refuses %j: %s", (formula, message) => {
    expect(formulaProblem(formula)?.message).toContain(message);
  });

  it("says where in the formula it went wrong", () => {
    expect(formulaProblem("a + b)")?.at).toBe(5);
  });

  it("reads multiplication before addition, and a record's field as one name", () => {
    expect(parseFormula("a + b * c")).toEqual({
      kind: "binary",
      op: "+",
      left: { kind: "name", name: "a" },
      right: {
        kind: "binary",
        op: "*",
        left: { kind: "name", name: "b" },
        right: { kind: "name", name: "c" },
      },
    });
    expect(parseFormula("sample.mw")).toEqual({ kind: "field", name: "sample", field: "mw" });
  });

  it("names what the table and entry don't have before Iki calculates", () => {
    expect(unknownNames("final * volume", DILUTION, new Set(["volume"]))).toBeNull();
    expect(unknownNames("final * dilution", DILUTION, new Set())).toBe(
      "Nothing in the table or the entry is named dilution.",
    );
    expect(unknownNames("final.mw", DILUTION, new Set())).toBe(
      "Final concentration holds numbers, not records.",
    );
    expect(unknownNames("sample.mw", DILUTION, new Set())).toBeNull();
  });

  it("follows a column's new name, but not a record's field of the same name", () => {
    expect(renameIn("final * 2 + sample.final + finals", "final", "target")).toBe(
      "target * 2 + sample.final + finals",
    );
  });
});

describe("names and cells", () => {
  it("takes names a formula can use, and makes one from a label", () => {
    expect(nameProblem("stock_volume")).toBeNull();
    expect(nameProblem("2x")).toBe(
      "Use letters, digits and underscores in the name, starting with a letter.",
    );
    expect(nameProblem("for")).toBe("“for” is a word formulas keep: choose another name.");
    expect(nameFrom("Final volume (µL)")).toBe("final_volume");
    expect(nameFrom("2× buffer", new Set(["c_2_buffer"]))).toBe("c_2_buffer_2");
    expect(nameFrom("In")).toBe("in_");
  });

  it.each([
    ["12", 12],
    ["  -0.5 ", -0.5],
    ["−2", -2],
    ["1,5", 1.5],
    ["1 000", 1000],
    ["2.5e3", 2500],
    ["", null],
    ["12 µL", undefined],
    ["1,000,000", undefined],
    ["abc", undefined],
  ])("reads %j as %s", (typed, value) => {
    expect(numberOf(typed)).toBe(value);
  });

  it("shows numbers to six significant digits and differences signed", () => {
    expect(shownNumber(12)).toBe("12");
    expect(shownNumber(1 / 3)).toBe("0.333333");
    expect(shownNumber(0.0000123456)).toBe("1.23456e-5");
    expect(shownDifference(0.5)).toBe("+0.5");
    expect(shownDifference(-2)).toBe("−2");
    expect(shownDifference(0)).toBe("0");
  });
});

describe("what a formula can name, offered as it's typed", () => {
  const context: SuggestContext = {
    table: DILUTION,
    self: "stock_volume",
    values: [
      { name: "stock", unit: "ug/mL" },
      { name: "volume", unit: "uL" },
    ],
    fields: (column) =>
      column === "sample" ? [{ name: "concentration", label: "Concentration", unit: "mg/mL" }] : [],
    units: UNITS,
  };

  it("offers columns, named values and functions that start as typed", () => {
    const found = suggest("fin", 3, context);
    expect(found?.items.map((s) => s.insert)).toEqual(["final"]);
    expect(found?.items[0]?.detail).toBe("Column: Final concentration (μg/mL)");
    expect(suggest("s", 1, context)?.items.map((s) => s.insert)).toEqual([
      "sample",
      "stock",
      "sum(",
      "sd(",
    ]);
    expect(suggest("round(st", 8, context)?.start).toBe(6);
  });

  it("offers names that start as typed before those found by their label", () => {
    expect(suggest("fina", 4, context)?.items.map((s) => s.insert)).toEqual(["final"]);
    expect(suggest("conc", 4, context)?.items.map((s) => s.insert)).toEqual(["final"]);
    expect(suggest("vol", 3, { ...context, self: null })?.items.map((s) => s.insert)).toEqual([
      "volume",
      "stock_volume",
    ]);
  });

  it("never offers the column itself, nor anything after a number", () => {
    expect(suggest("stock_v", 7, context)).toBeNull();
    expect(suggest("2e", 2, context)).toBeNull();
  });

  it("offers a record column's numeric fields after its name and a dot", () => {
    const found = suggest("sample.c", 8, context);
    expect(found?.items).toEqual([
      {
        insert: "concentration",
        label: "concentration",
        detail: "Concentration (mg/mL)",
        kind: "field",
      },
    ]);
    expect(found?.start).toBe(7);
  });
});

describe("copying and pasting with a spreadsheet", () => {
  it("copies cells as Excel and Sheets do, quoting what needs it", () => {
    expect(
      toTsv([
        ["Sample", "Note"],
        ["A1", 'said "hi"'],
        ["B1", "two\tparts"],
      ]),
    ).toBe('Sample\tNote\nA1\t"said ""hi"""\nB1\t"two\tparts"');
  });

  it("reads what a spreadsheet copied, quoted lines and its trailing line break included", () => {
    expect(fromTsv("1\t2\r\n3\t4\r\n")).toEqual([
      ["1", "2"],
      ["3", "4"],
    ]);
    expect(fromTsv('"two\nlines"\tx\n')).toEqual([["two\nlines", "x"]]);
    expect(
      fromTsv(
        toTsv([
          ["a\tb", 'q"'],
          ["", "z"],
        ]),
      ),
    ).toEqual([
      ["a\tb", 'q"'],
      ["", "z"],
    ]);
  });
});

describe("what holds a table back from saving", () => {
  it("is nothing for a table Iki would take", () => {
    expect(tableProblem(DILUTION, {}, new Map(), UNITS)).toBeNull();
  });

  it.each<[string, WorkingTable, string]>([
    [
      "two columns of one name",
      { ...DILUTION, columns: [...DILUTION.columns, { name: "final", label: "Again" }] },
      "Two columns are named final.",
    ],
    [
      "a column without a label",
      { ...DILUTION, columns: [{ name: "x", label: " " }] },
      "Give each column a label.",
    ],
    [
      "a formula Iki can't read",
      { ...DILUTION, columns: [{ name: "x", label: "X", formula: "a **" }] },
      "X’s formula: Use numbers, names, record fields",
    ],
    [
      "an actual amount in another kind of unit than its plan",
      {
        ...DILUTION,
        columns: DILUTION.columns.map((c) => (c.name === "taken" ? { ...c, unit: "ug/mL" } : c)),
      },
      "Taken and Stock volume need units of one kind to compare.",
    ],
    [
      "a record in a column with a unit",
      { ...DILUTION, rows: [{ id: ROW_A, cells: { final: { record_id: SAMPLE } } }] },
      "Final concentration, row 1: enter a number, not a record.",
    ],
  ])("is %s", (_, table, message) => {
    expect(tableProblem(table, {}, new Map(), UNITS)).toContain(message);
  });

  it("holds text that isn't a number yet, and a column a named value also names", () => {
    expect(tableProblem(DILUTION, { [`${ROW_B}:final`]: "25 ug" }, new Map(), UNITS)).toBe(
      "Enter a number in Final concentration, row 2: “25 ug” isn’t one.",
    );
    expect(tableProblem(DILUTION, {}, new Map([["final", 1]]), UNITS)).toBe(
      "Final concentration: a named value is final too.",
    );
  });

  it("holds both named values of one name, wherever they are in the entry", () => {
    const blocks: Block[] = [
      {
        key: "v1",
        kind: "working_values",
        values: [{ key: "a", name: "stock", value: "1", unit: null }],
      },
      { key: "t", kind: "working_table", working_table: DILUTION },
      {
        key: "v2",
        kind: "working_values",
        values: [{ key: "b", name: "stock", value: "2", unit: null }],
      },
    ];
    const problems = workingProblems(blocks, UNITS);
    expect(problems.get("v1")).toBe("Another named value in the entry is “stock”.");
    expect(problems.get("v2")).toBe("Another named value in the entry is “stock”.");
    expect(problems.has("t")).toBe(false);
    // Held back, a saved block is sent as it was saved, and a new one not at all.
    const { body, held } = savable(blocks, new Map());
    expect(held).toEqual(["v1", "v2"]);
    expect(body.map((b) => b.kind)).toEqual(["working_table"]);
  });
});

describe("between the editor and Iki", () => {
  it("never sends what Iki works out on a save, and doesn't count it as a change", () => {
    const worked: Block = {
      key: "t",
      kind: "working_table",
      working_table: {
        ...DILUTION,
        rows: [
          {
            ...FIRST,
            differences: { taken: 0.5 },
            pins: { sample: { record_id: SAMPLE, record_revision: 3 } },
          },
        ],
      },
    };
    const sent = serialize(worked);
    expect(sent.kind === "working_table" && sent.working_table.rows[0]).toEqual({
      id: ROW_A,
      cells: FIRST.cells,
    });
    const saved = {
      ...sent,
      working_table: { ...DILUTION, rows: [{ ...FIRST, differences: { taken: 0.5 } }] },
    };
    expect(sameContent(sent, saved)).toBe(true);
  });

  it("sends the preview each block that can be, without what a formula calculated", () => {
    const blocks: Block[] = [
      { key: "p", kind: "prose", prose: [], method: false },
      {
        key: "v",
        kind: "working_values",
        values: [{ key: "a", name: "volume", value: "200", unit: "uL" }],
      },
      { key: "t", kind: "working_table", working_table: DILUTION },
      {
        key: "bad",
        kind: "working_values",
        values: [{ key: "b", name: "1x", value: "2", unit: null }],
      },
    ];
    const sent = previewOf(blocks, workingProblems(blocks, UNITS));
    expect(sent.keys).toEqual(["v", "t"]);
    expect(sent.blocks[0]).toEqual({
      kind: "working_values",
      working_values: { volume: { value: 200, unit: "uL" } },
    });
    const table = sent.blocks[1];
    expect(table?.kind === "working_table" && table.working_table.rows[0]?.cells).toEqual({
      sample: { record_id: SAMPLE },
      final: 50,
      taken: 10.5,
    });
  });

  it("finds each problem's block, row and column, from the preview or a checkpoint", () => {
    const found = errorsByBlock(
      [
        {
          pointer: `#/values/blocks/1/working_table/rows/${ROW_A}/stock_volume`,
          detail: "Enter a number.",
        },
        {
          pointer: "#/values/blocks/1/working_table/columns",
          detail: "Each column needs a label.",
        },
        { pointer: "#/values/blocks/0/working_values/volume", detail: "Unknown unit." },
        {
          pointer: `#/values/body/1/working_table/rows/${ROW_B}/stock_volume`,
          detail: "The calculated value is 12. Refresh the table before signing.",
        },
      ],
      (i) => ["v", "t"][i],
    );
    expect(found.get("t")?.cells.get(`${ROW_A}:stock_volume`)).toEqual(["Enter a number."]);
    expect(found.get("t")?.cells.get(`${ROW_B}:stock_volume`)).toEqual([
      "The calculated value is 12. Refresh the table before signing.",
    ]);
    expect(found.get("t")?.columns).toEqual(["Each column needs a label."]);
    expect(found.get("v")?.values.get("volume")).toEqual(["Unknown unit."]);
  });

  it("puts in what Iki calculated, and clears a row it couldn't calculate", () => {
    const pinned = {
      ...DILUTION,
      rows: [
        { ...FIRST, pins: { sample: { record_id: SAMPLE, record_revision: 2 } } },
        { id: ROW_B, cells: { final: 25, stock_volume: 99 } },
      ],
    };
    const calculated: WorkingTable = {
      ...DILUTION,
      rows: [
        {
          id: ROW_A,
          cells: { ...FIRST.cells, stock_volume: 12 },
          differences: { taken: -1.5 },
        },
      ],
    };
    const table = withCalculated(pinned, calculated, new Set([ROW_B]));
    expect(table.rows[0]).toEqual({
      id: ROW_A,
      cells: { ...FIRST.cells, stock_volume: 12 },
      differences: { taken: -1.5 },
      pins: { sample: { record_id: SAMPLE, record_revision: 2 } },
    });
    expect(table.rows[1]).toEqual({ id: ROW_B, cells: { final: 25 } });
  });
});
