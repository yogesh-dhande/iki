/**
 * Working tables (ADR 0335, 62v) as the editor checks them before Iki does: the formula
 * language Iki reads, names, cells typed in many hands, what a formula can name as it's
 * typed, copying and pasting with spreadsheets, and putting what Iki calculated in place.
 */

import { describe, expect, it } from "vitest";

import corpus from "../../../spec/tests/data/working-formulas.json";

import { sameContent, savable, serialize, type Block } from "./notebook";
import {
  amountOf,
  amountProblem,
  errorsByBlock,
  checkGrammar,
  checkWorking,
  grammarInput,
  readFormula,
  fromTsv,
  nameFrom,
  nameProblem,
  numberOf,
  numberProblem,
  previewOf,
  readsTwoWays,
  newWorkingTable,
  columnKind,
  takesRecords,
  textOf,
  cellText,
  shownDifference,
  shownNumber,
  suggest,
  tableProblem as checkedTableProblem,
  toTsv,
  unitFrom,
  unitIndex,
  unknownNames,
  withCalculated,
  workingProblems,
  type SuggestContext,
  type Formula,
  type UnitInfo,
  type WorkingTable,
} from "./notebook-working";
import { renameIn } from "./pages/notebook-working";

const ROW_A = "00000000-0000-4000-8000-0000000000a1";
const ROW_B = "00000000-0000-4000-8000-0000000000a2";
const SAMPLE = "00000000-0000-7000-8000-00000000d001";

/** A sample's row: 50 μg/mL from stock, 10 μL calculated, 10.5 μL taken. */
const FIRST: WorkingTable["rows"][number] = {
  id: ROW_A,
  cells: { sample: { entity_id: SAMPLE }, final: 50, stock_volume: 10, taken: 10.5 },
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
      { code: "uL", symbol: "μL", factor: "1/1000000000" },
      { code: "mL", symbol: "mL", factor: "1/1000000" },
    ],
  },
  { label: "Mass concentration", units: [{ code: "ug/mL", symbol: "μg/mL", factor: "1" }] },
]);

async function parseFormula(text: string): Promise<Formula> {
  const reading = await readFormula(text);
  if ("problem" in reading) throw new Error(reading.problem.message);
  return reading.formula;
}

async function tableProblem(
  table: WorkingTable,
  typed: Readonly<Record<string, string>>,
  names: ReadonlyMap<string, number>,
  units: ReadonlyMap<string, UnitInfo>,
) {
  const block: Block = { key: "table", kind: "working_table", working_table: table };
  const grammar = await checkWorking(grammarInput([block]));
  return checkedTableProblem(table, typed, names, units, grammar);
}

describe("the formula language", () => {
  it("matches the shared working-formula contract", async () => {
    const { names, formulas } = corpus;
    const checked = await checkGrammar(
      names.map((test) => test.name),
      formulas.map((test) => test.formula),
    );
    for (const [i, test] of names.entries()) {
      expect(checked.names[i] === null, test.name).toBe(test.valid);
    }
    for (const [i, test] of formulas.entries()) {
      expect(Object.hasOwn(checked.formulas[i] ?? {}, "formula"), test.formula).toBe(test.valid);
    }
  });

  it.each([
    ["", "Write a formula."],
    ["a ** 2", "Use numbers, names, record fields, + − × ÷, sum, mean, sd or round."],
    ["a // 2", "Use numbers, names, record fields, + − × ÷, sum, mean, sd or round."],
    ["max(a, b)", "There’s no function “max”."],
    ["sd(a)", "sd takes two or more values."],
    ["round(a, 1, 2)", "round takes a value and an optional number of places."],
    ["(a + b", "Close the bracket."],
    ["a + b)", "There’s a closing bracket without an opening one."],
    ["a b", "Join the values with + − * or /."],
    ["a × b", "Type * for ×."],
    ["a + # note", "Use one line of plain arithmetic."],
    ["lambda + 1", "“lambda” is a word formulas keep"],
    ["True + 1", "Use a decimal number."],
    ["a +", "The formula ends too soon."],
    ["sample.", "Name the record’s field after the dot."],
    ["a, b", "Commas separate a function’s values: sum(a, b)."],
    ["x".repeat(241), "Shorten the formula to 240 characters."],
  ])("refuses %j: %s", async (formula, message) => {
    const read = await readFormula(formula);
    expect("problem" in read ? read.problem.message : null).toContain(message);
  });

  it("says where in the formula it went wrong", async () => {
    expect(await readFormula("a + b)")).toMatchObject({ problem: { at: 5 } });
  });

  it("reads multiplication before addition, and a record's field as one name", async () => {
    expect(await parseFormula("a + b * c")).toEqual({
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
    expect(await parseFormula("sample.mw")).toEqual({ kind: "field", name: "sample", field: "mw" });
  });

  it("names what the table and entry don't have before Iki calculates", async () => {
    expect(
      unknownNames(await parseFormula("final * volume"), DILUTION, new Set(["volume"])),
    ).toBeNull();
    expect(unknownNames(await parseFormula("final * dilution"), DILUTION, new Set())).toBe(
      "Nothing in the table or the entry is named dilution.",
    );
    expect(unknownNames(await parseFormula("final.mw"), DILUTION, new Set())).toBe(
      "Final concentration holds numbers, not records.",
    );
    expect(unknownNames(await parseFormula("sample.mw"), DILUTION, new Set())).toBeNull();
  });

  it("follows a column's new name, but not a record's field of the same name", () => {
    expect(renameIn("final * 2 + sample.final + finals", "final", "target")).toBe(
      "target * 2 + sample.final + finals",
    );
  });
});

describe("names and cells", () => {
  it("takes names a formula can use, and makes one from a label", async () => {
    expect(await nameProblem("stock_volume")).toBeNull();
    expect(await nameProblem("2x")).toBe(
      "Use ASCII letters, digits and underscores, starting with a letter or underscore.",
    );
    expect(await nameProblem("for")).toBe("“for” is a word formulas keep: choose another name.");
    expect(await nameFrom("Final volume (µL)")).toBe("final_volume");
    expect(await nameFrom("2× buffer", new Set(["c_2_buffer"]))).toBe("c_2_buffer_2");
    expect(await nameFrom("In")).toBe("in_");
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
    // A point is always a decimal point: the table shows its numbers with one.
    ["0.811", 0.811],
    ["1.214", 1.214],
    ["12.345", 12.345],
    // A comma is a decimal comma where it can only be one, and between thousands where
    // it can only be that.
    ["0,811", 0.811],
    ["12,5", 12.5],
    ["1,234.5", 1234.5],
    ["1,000,000", 1000000],
    // And refused where it could be either: 1,234 is 1234 or 1.234.
    ["1,234", undefined],
    ["-12,500", undefined],
    ["1.234,5", undefined],
    ["abc", undefined],
  ])("reads %j as %s", (typed, value) => {
    expect(numberOf(typed)).toBe(value);
  });

  it("says why a number that reads two ways isn't taken", async () => {
    expect(readsTwoWays("1,234")).toBe(true);
    expect(readsTwoWays("0,811")).toBe(false);
    expect(numberProblem("1,234")).toBe(
      "“1,234” reads as 1234 or 1.234: type it without the comma, or with a decimal point.",
    );
    expect(await tableProblem(DILUTION, { [`${ROW_B}:final`]: "1,250" }, new Map(), UNITS)).toBe(
      "Final concentration, row 2: “1,250” reads as 1250 or 1.250: type it without the comma, or with a decimal point.",
    );
  });

  it("takes an amount typed with a unit that converts to its column's, in the column's unit", () => {
    const microlitres = { name: "volume", label: "Volume", unit: "uL" };
    const minutes = { name: "spin", label: "Spin", unit: "h" };
    const units = unitIndex([
      {
        label: "Volume",
        units: [
          { code: "L", symbol: "L", factor: "1/1000" },
          { code: "mL", symbol: "mL", factor: "1/1000000" },
          { code: "uL", symbol: "μL", factor: "1/1000000000" },
        ],
      },
      {
        label: "Time",
        units: [
          { code: "h", symbol: "h", factor: "3600" },
          { code: "min", symbol: "min", factor: "60" },
        ],
      },
      { label: "Mass", units: [{ code: "ug", symbol: "μg", factor: "1/1000000" }] },
    ]);
    // Its own unit, by its code or as people write it; a litre as l.
    expect(amountOf("25 uL", microlitres, units)).toBe(25);
    expect(amountOf("25μL", microlitres, units)).toBe(25);
    expect(amountOf("25 µL", microlitres, units)).toBe(25);
    expect(amountOf("25 ul", microlitres, units)).toBe(25);
    expect(amountOf("1,5 uL", microlitres, units)).toBe(1.5);
    // Another of its kind, worked out exactly: no 25.000000000000004.
    expect(amountOf("0.025 mL", microlitres, units)).toBe(25);
    expect(amountOf("2.5e-3 ml", microlitres, units)).toBe(2.5);
    expect(amountOf("1 L", microlitres, units)).toBe(1_000_000);
    expect(amountOf("90 min", minutes, units)).toBe(1.5);
    expect(amountOf("1 min", minutes, units)).toBe(1 / 60);
    expect(amountOf("12", microlitres, units)).toBe(12);
    expect(amountOf("", microlitres, units)).toBeNull();
    // Nothing that isn't an amount in its column.
    expect(amountOf("25 ug", microlitres, units)).toBeUndefined();
    expect(amountOf("25 drops", microlitres, units)).toBeUndefined();
    expect(amountOf("1,234 mL", microlitres, units)).toBeUndefined();
    expect(amountOf("25 uL", { name: "amount", label: "Amount", unit: null }, units)).toBe(
      undefined,
    );
    expect(unitFrom("mol", units)).toBeUndefined();

    expect(amountProblem("25 uL", { name: "amount", label: "Amount", unit: null }, units)).toBe(
      "Numbers only: set this column’s unit under Column actions → Edit column.",
    );
    expect(amountProblem("25 ug", microlitres, units)).toBe(
      "μg doesn’t convert to μL: enter the amount in μL, or change the column’s unit under Column actions → Edit column.",
    );
    expect(amountProblem("25 drops", microlitres, units)).toBe(
      "Enter the amount in μL: Iki doesn’t know the unit “drops”.",
    );
    expect(amountProblem("1,234 mL", microlitres, units)).toBe(
      "“1,234” reads as 1234 or 1.234: type it without the comma, or with a decimal point.",
    );
    expect(amountProblem("lots", microlitres, units)).toBe("Enter a number.");
    expect(amountProblem("lots", { name: "amount", label: "Amount", unit: null }, units)).toBe(
      "Enter a number, or type @ to choose a record.",
    );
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
  it("is nothing for a table Iki would take", async () => {
    expect(await tableProblem(DILUTION, {}, new Map(), UNITS)).toBeNull();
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
      { ...DILUTION, rows: [{ id: ROW_A, cells: { final: { entity_id: SAMPLE } } }] },
      "Final concentration, row 1: enter a number, not a record.",
    ],
  ])("is %s", async (_, table, message) => {
    expect(await tableProblem(table, {}, new Map(), UNITS)).toContain(message);
  });

  it("keeps a text column's labels out of formulas, and text out of number columns", async () => {
    const labelled: WorkingTable = {
      ...DILUTION,
      columns: [{ name: "fraction", label: "Fraction", type: "text" }, ...DILUTION.columns],
      rows: [{ id: ROW_A, cells: { fraction: "E2", final: 50 } }],
    };
    expect(await tableProblem(labelled, {}, new Map(), UNITS)).toBeNull();
    const named = (formula: string): WorkingTable => ({
      ...labelled,
      columns: labelled.columns.map((c) => (c.name === "stock_volume" ? { ...c, formula } : c)),
    });
    expect(await tableProblem(named("fraction * 2"), {}, new Map(), UNITS)).toBe(
      "Stock volume’s formula: Fraction holds text, which a formula can’t calculate with. Name a record’s field in it (fraction.field), or a number column.",
    );
    expect(await tableProblem(named("sum(final, fraction)"), {}, new Map(), UNITS)).toContain(
      "Fraction holds text",
    );
    // A record's field, in a text column, is a number a formula can use.
    expect(
      await tableProblem(named("fraction.concentration * 2"), {}, new Map(), UNITS),
    ).toBeNull();
    expect(unknownNames(await parseFormula("fraction / 2"), labelled, new Set())).toContain(
      "Fraction holds text",
    );
    expect(
      await tableProblem(
        { ...labelled, rows: [{ id: ROW_A, cells: { final: "fifty" } }] },
        {},
        new Map(),
        UNITS,
      ),
    ).toBe("Final concentration, row 1: enter a number, not text.");
    expect(
      await tableProblem(
        { ...labelled, rows: [{ id: ROW_A, cells: { fraction: 2 } }] },
        {},
        new Map(),
        UNITS,
      ),
    ).toBe("Fraction, row 1: it holds text, not a number.");
    const unit = {
      ...labelled,
      columns: labelled.columns.map((c) => (c.name === "fraction" ? { ...c, unit: "mL" } : c)),
    };
    expect(await tableProblem(unit, {}, new Map(), UNITS)).toBe(
      "Fraction holds text: give it no unit, formula or planned column.",
    );
    const planned = {
      ...labelled,
      columns: labelled.columns.map((c) =>
        c.name === "taken" ? { ...c, planned: "fraction", unit: null } : c,
      ),
    };
    expect(await tableProblem(planned, {}, new Map(), UNITS)).toBe(
      "Taken: choose a number column for the planned amount, not Fraction.",
    );
  });

  it("starts a table with a text label column, which takes records too", () => {
    const [item, amount] = newWorkingTable().columns;
    expect(item && columnKind(item)).toBe("text");
    expect(item && takesRecords(item)).toBe(true);
    expect(amount && columnKind(amount)).toBe("typed");
    expect(textOf("  E2\n(250 mM)\t ")).toBe("E2 (250 mM)");
    expect(textOf("x".repeat(250))).toHaveLength(200);
    expect(cellText("E2")).toBe("E2");
  });

  it("holds text that isn't a number yet, and a column a named value also names", async () => {
    expect(await tableProblem(DILUTION, { [`${ROW_B}:final`]: "25 ug" }, new Map(), UNITS)).toBe(
      "Final concentration, row 2: Enter the amount in μg/mL: Iki doesn’t know the unit “ug”.",
    );
    expect(await tableProblem(DILUTION, {}, new Map([["final", 1]]), UNITS)).toBe(
      "Final concentration: a named value is final too.",
    );
  });

  it("holds both named values of one name, wherever they are in the entry", async () => {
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
    const problems = workingProblems(blocks, await checkWorking(grammarInput(blocks)), UNITS);
    expect(problems.get("v1")).toBe("Another named value in the entry is “stock”.");
    expect(problems.get("v2")).toBe("Another named value in the entry is “stock”.");
    expect(problems.has("t")).toBe(false);
    // Held back, a saved block is sent as it was saved, and a new one not at all.
    const { body, held } = await savable(blocks, new Map());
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
            pins: { sample: { entity_id: SAMPLE, entity_revision: 3 } },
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

  it("sends the preview each block that can be, without what a formula calculated", async () => {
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
    const sent = previewOf(
      blocks,
      workingProblems(blocks, await checkWorking(grammarInput(blocks)), UNITS),
    );
    expect(sent.keys).toEqual(["v", "t"]);
    expect(sent.blocks[0]).toEqual({
      kind: "working_values",
      working_values: { volume: { value: 200, unit: "uL" } },
    });
    const table = sent.blocks[1];
    expect(table?.kind === "working_table" && table.working_table.rows[0]?.cells).toEqual({
      sample: { entity_id: SAMPLE },
      final: 50,
      taken: 10.5,
    });
  });

  it("finds each problem's block, row and column, from the preview or a checkpoint", () => {
    const found = errorsByBlock(
      [
        {
          pointer: `#/blocks/1/working_table/rows/${ROW_A}/stock_volume`,
          detail: "Enter a number.",
          kind: "needs_input",
        },
        {
          pointer: "#/blocks/1/working_table/columns",
          detail: "Each column needs a label.",
        },
        { pointer: "#/blocks/0/working_values/volume", detail: "Unknown unit." },
        {
          pointer: `#/values/body/1/working_table/rows/${ROW_B}/stock_volume`,
          detail: "The calculated value is 12. Refresh the table before signing.",
        },
      ],
      (i) => ["v", "t"][i],
    );
    expect(found.get("t")?.cells.get(`${ROW_A}:stock_volume`)).toMatchObject([
      { detail: "Enter a number.", kind: "needs_input" },
    ]);
    expect(found.get("t")?.cells.get(`${ROW_B}:stock_volume`)).toMatchObject([
      { detail: "The calculated value is 12. Refresh the table before signing." },
    ]);
    expect(found.get("t")?.columns).toEqual(["Each column needs a label."]);
    expect(found.get("v")?.values.get("volume")).toEqual(["Unknown unit."]);
  });

  it("puts in what Iki calculated, and clears a row it couldn't calculate", () => {
    const pinned = {
      ...DILUTION,
      rows: [
        { ...FIRST, pins: { sample: { entity_id: SAMPLE, entity_revision: 2 } } },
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
      pins: { sample: { entity_id: SAMPLE, entity_revision: 2 } },
    });
    expect(table.rows[1]).toEqual({ id: ROW_B, cells: { final: 25 } });
  });
});
