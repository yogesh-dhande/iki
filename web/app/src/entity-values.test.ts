import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { EntityType } from "./entities";
import {
  encode,
  isBlank,
  OTHER_UNIT,
  readDateTime,
  toDraft,
  typedDateTime,
  type DateTimeDraft,
  type RowDraft,
} from "./entity-values";
import { field, PROTEIN } from "./entity-fixtures";

const TYPE: EntityType = {
  ...PROTEIN,
  values_schema: {
    properties: {
      count: { anyOf: [{ type: "integer", minimum: 0, maximum: 10 }, { type: "null" }] },
      name: { type: "string", minLength: 1, maxLength: 5, pattern: "^[^\\r\\n]*$" },
      bases: {
        type: "string",
        allOf: [{ pattern: "^[ACGT]*$" }, { pattern: "^[^\\r\\n]*$" }],
        "x-iki-format": "dna_sequence",
      },
      volume: { anyOf: [{ type: "number", minimum: 0 }, { type: "null" }] },
      tags: { type: "array", items: { type: "string", maxLength: 3 }, maxItems: 2 },
      role: {
        type: "string",
        allOf: [{ pattern: "^[a-z][a-z0-9]*(_[a-z0-9]+)*$" }, { pattern: "^[^\\r\\n]*$" }],
        "x-iki-pattern-help": "lower-case letters, digits and underscores, such as chain_a",
      },
      code: { type: "string", pattern: "^[A-Z][0-9]{1,2}$" },
    },
  },
};

const count = field({ name: "count", label: "Count", type: "int" });
const volume = field({
  name: "volume",
  label: "Volume",
  type: "quantity",
  unit: "mL",
  unit_symbol: "mL",
  display_unit: "uL",
  display_unit_symbol: "μL",
  display_scale: 1000,
  display_offset: 0,
  input_units: [
    { code: "uL", symbol: "μL" },
    { code: "mL", symbol: "mL" },
    { code: "L", symbol: "L" },
  ],
});

const concentration = field({
  name: "concentration",
  label: "Concentration",
  type: "quantity",
  unit: "mg/mL",
  unit_symbol: "mg/mL",
  entered_unit_field: "concentration_unit",
  input_units: [
    { code: "ug/mL", symbol: "μg/mL", scale: 1000, offset: 0 },
    { code: "mg/mL", symbol: "mg/mL", scale: 1, offset: 0 },
  ],
});

describe("a quantity entered in its own units", () => {
  it("is edited in the unit it was entered in (ADR 0316)", () => {
    const entity = { refs: {}, files: {} };
    expect(toDraft(concentration, 0.0025, entity, { concentration_unit: "ug/mL" })).toEqual({
      number: "2.5",
      unit: "ug/mL",
      other: "",
    });
    expect(encode(concentration, { number: "2.5", unit: "ug/mL", other: "" }, TYPE)).toEqual({
      ok: true,
      value: { value: 2.5, unit: "ug/mL" },
    });
  });
});

describe("encoding drafts", () => {
  it("says what a pattern asks for in words, where its type says them", () => {
    const role = field({ name: "role", label: "Role", type: "string" });
    expect(encode(role, "chain_a", TYPE)).toEqual({ ok: true, value: "chain_a" });
    expect(encode(role, "chain A", TYPE)).toEqual({
      ok: false,
      error: "Use lower-case letters, digits and underscores, such as chain_a.",
    });
    expect(encode(role, "chain\nA", TYPE)).toEqual({ ok: false, error: "Keep it to one line." });
    // Without them, the pattern is all there is to say.
    const code = field({ name: "code", label: "Code", type: "string" });
    expect(encode(code, "a1", TYPE)).toEqual({
      ok: false,
      error: "It must match the pattern ^[A-Z][0-9]{1,2}$.",
    });
  });

  it("checks whole numbers and their range", () => {
    expect(encode(count, "4", TYPE)).toEqual({ ok: true, value: 4 });
    expect(encode(count, "4.5", TYPE)).toEqual({
      ok: false,
      error: "Enter a whole number, such as 42.",
    });
    expect(encode(count, "11", TYPE)).toEqual({ ok: false, error: "It must be at most 10." });
    expect(encode(count, " ", TYPE)).toEqual({ ok: true, value: null });
  });

  it("refuses numbers written with separators, which read differently by locale", () => {
    const f = field({ name: "x", label: "X", type: "float" });
    expect(encode(f, "1,5", TYPE).ok).toBe(false);
    expect(encode(f, "2e-3", TYPE)).toEqual({ ok: true, value: 0.002 });
  });

  it("sends quantities in other units with their unit, and checks ranges in its own", () => {
    expect(encode(volume, { number: "2.5", unit: "L", other: "" }, TYPE)).toEqual({
      ok: true,
      value: { value: 2.5, unit: "L" },
    });
    expect(encode(volume, { number: "2.5", unit: "mL", other: "" }, TYPE)).toEqual({
      ok: true,
      value: 2.5,
    });
    expect(encode(volume, { number: "-1", unit: "mL", other: "" }, TYPE)).toEqual({
      ok: false,
      error: "It must be at least 0 mL.",
    });
    expect(encode(volume, { number: "3", unit: OTHER_UNIT, other: " dL " }, TYPE)).toEqual({
      ok: true,
      value: { value: 3, unit: "dL" },
    });
    expect(encode(volume, { number: "3", unit: OTHER_UNIT, other: "" }, TYPE)).toEqual({
      ok: false,
      error: "Enter the unit, as a UCUM code such as mg/mL.",
    });
  });

  it("explains a format's pattern in words", () => {
    const bases = field({ name: "bases", label: "Bases", type: "string" });
    expect(encode(bases, "ACGX", TYPE)).toEqual({
      ok: false,
      error: "Use DNA bases only: A, C, G, T, or IUPAC codes such as N.",
    });
    const name = field({ name: "name", label: "Name", type: "string" });
    expect(encode(name, "  abcdef ", TYPE)).toEqual({
      ok: false,
      error: "Use at most 5 characters: this is 6.",
    });
  });

  it("leaves blank list items out, and says which item is wrong", () => {
    const tags = field({ name: "tags", label: "Tags", type: "list", items: "string" });
    expect(encode(tags, ["a", " ", "b"], TYPE)).toEqual({ ok: true, value: ["a", "b"] });
    expect(encode(tags, ["a", "long"], TYPE)).toEqual({
      ok: false,
      error: "Item 2: Use at most 3 characters: this is 4.",
    });
    expect(encode(tags, ["a", "b", "c"], TYPE)).toEqual({
      ok: false,
      error: "Add at most 2: there are 3.",
    });
    expect(isBlank(tags, ["", " "])).toBe(true);
  });
});

/** Runs a describe's tests with the browser's clocks in `zone`. */
function inZone(zone: string) {
  let was: string | undefined;
  beforeEach(() => {
    was = process.env["TZ"];
    process.env["TZ"] = zone;
  });
  afterEach(() => {
    if (was === undefined) delete process.env["TZ"];
    else process.env["TZ"] = was;
  });
}

const at = field({ name: "at", label: "At", type: "datetime" });
const day = field({ name: "day", label: "Day", type: "date" });
const NONE = { refs: {}, files: {}, people: {} };

const observedAt = field({ name: "observed_at", label: "Observed at", type: "datetime" });
const note = field({ name: "note", label: "Note", type: "text" });
const observationId = field({ name: "observation_id", label: "Observation ID", type: "string" });
const OBSERVATIONS = {
  ...field({ name: "observations", label: "Observations", type: "list", items: "row" }),
  row: {
    fields: [observedAt, note, observationId],
    identity: [],
    by: null,
    closed: false,
    roles: [],
  },
};

/** An experiment's observations, with only the first one's note changed, as sent. */
function editNoteOnly(observed: string[]): unknown {
  const value = observed.map((when, index) => ({
    observed_at: when,
    note: `clear ${String(index)}`,
    observation_id: `11111111-1111-4111-8111-11111111111${String(index)}`,
  }));
  const [first, ...rest] = toDraft(OBSERVATIONS, value, NONE) as RowDraft[];
  const edited = { cells: { ...first?.cells, note: "amber precipitate" } };
  const sent = encode(OBSERVATIONS, [edited, ...rest], TYPE);
  expect(sent.ok).toBe(true);
  return (sent as { value: { observed_at: string }[] }).value.map((row) => row.observed_at);
}

/** A time, read from a value, then typed as `wall`. */
function retyped(stored: string, wall: string): DateTimeDraft {
  return typedDateTime(toDraft(at, stored, NONE) as DateTimeDraft, wall);
}

for (const zone of ["UTC", "America/Los_Angeles", "Asia/Kolkata"]) {
  describe(`a time in ${zone}`, () => {
    inZone(zone);

    it("is sent back as it was stored when it isn't changed, to the microsecond", () => {
      for (const stored of [
        "2026-10-15T12:34:56.789000Z",
        "2026-10-15T12:34:56.789Z",
        "2026-10-15T12:34:56.789123Z",
        "2026-11-01T09:30:00Z",
        "2026-11-01T08:30:00Z",
        "2026-03-08T10:30:00Z",
      ]) {
        expect(encode(at, toDraft(at, stored, NONE), TYPE)).toEqual({ ok: true, value: stored });
      }
    });

    it("keeps every row's time when another field of a row changes", () => {
      // Milliseconds, microseconds, and both times Los Angeles' clocks showed 01:30 as
      // they went back.
      const observed = [
        "2026-10-15T12:34:56.789000Z",
        "2026-10-15T12:34:56.789123Z",
        "2026-11-01T09:30:00Z",
        "2026-11-01T08:30:00Z",
      ];
      expect(editNoteOnly(observed)).toEqual(observed);
    });

    it("keeps a date as it was", () => {
      expect(encode(day, toDraft(day, "2026-11-01", NONE), TYPE)).toEqual({
        ok: true,
        value: "2026-11-01",
      });
    });

    it("keeps the fraction of a second it had when only its minutes change", () => {
      const draft = toDraft(at, "2026-10-15T12:34:56.789123Z", NONE) as DateTimeDraft;
      expect(draft.wall.endsWith(":56.789")).toBe(true);
      const later = `${draft.wall.slice(0, 14)}${String(Number(draft.wall.slice(14, 16)) + 1).padStart(2, "0")}${draft.wall.slice(16)}`;
      expect(encode(at, typedDateTime(draft, later), TYPE)).toEqual({
        ok: true,
        value: "2026-10-15T12:35:56.789123Z",
      });
      // Changing the seconds sends what's typed, to the millisecond typed.
      const seconds = `${draft.wall.slice(0, 17)}12.5`;
      expect(encode(at, typedDateTime(draft, seconds), TYPE)).toEqual({
        ok: true,
        value: "2026-10-15T12:34:12.5Z",
      });
    });

    it("is the value again when it's typed back as it was", () => {
      const draft = toDraft(at, "2026-11-01T09:30:00.250000Z", NONE) as DateTimeDraft;
      const changed = typedDateTime(draft, "2026-01-01T00:00");
      expect(encode(at, typedDateTime(changed, draft.wall), TYPE)).toEqual({
        ok: true,
        value: "2026-11-01T09:30:00.250000Z",
      });
    });
  });
}

describe("a time in Los Angeles as the clocks change", () => {
  inZone("America/Los_Angeles");

  it("shows a stored time the clocks showed twice with the one it is chosen", () => {
    const first = toDraft(at, "2026-11-01T08:30:00Z", NONE) as DateTimeDraft;
    const second = toDraft(at, "2026-11-01T09:30:00Z", NONE) as DateTimeDraft;
    expect([first.wall, second.wall]).toEqual(["2026-11-01T01:30", "2026-11-01T01:30"]);
    expect([first.offset, second.offset]).toEqual([-420, -480]);
    const reading = readDateTime(second);
    expect(reading).toMatchObject({
      kind: "two",
      clock: "01:30",
      message:
        "01:30 happens twice on 1 Nov 2026 in America/Los_Angeles: the clocks go back from " +
        "02:00 to 01:00. Choose which.",
    });
  });

  it("asks which a typed time is where it happens twice, and sends the one chosen", () => {
    const typed = retyped("2026-10-31T09:30:00Z", "2026-11-01T01:30");
    expect(encode(at, typed, TYPE)).toEqual({
      ok: false,
      error:
        "01:30 happens twice on 1 Nov 2026 in America/Los_Angeles: the clocks go back from " +
        "02:00 to 01:00. Choose which.",
    });
    expect(encode(at, { ...typed, offset: -420 }, TYPE)).toEqual({
      ok: true,
      value: "2026-11-01T08:30:00Z",
    });
    expect(encode(at, { ...typed, offset: -480 }, TYPE)).toEqual({
      ok: true,
      value: "2026-11-01T09:30:00Z",
    });
  });

  it("asks again when a stored time it happened twice is typed differently", () => {
    const draft = toDraft(at, "2026-11-01T09:30:00Z", NONE) as DateTimeDraft;
    const typed = typedDateTime(draft, "2026-11-01T01:45");
    expect(typed.offset).toBeUndefined();
    expect(encode(at, typed, TYPE).ok).toBe(false);
    // Choosing the other of the two moves it an hour, as chosen.
    expect(encode(at, { ...draft, offset: -420 }, TYPE)).toEqual({
      ok: true,
      value: "2026-11-01T08:30:00Z",
    });
  });

  it("refuses a time the clocks never showed", () => {
    expect(encode(at, { wall: "2026-03-08T02:30" }, TYPE)).toEqual({
      ok: false,
      error:
        "02:30 doesn’t happen on 8 Mar 2026 in America/Los_Angeles: the clocks go forward " +
        "from 02:00 to 03:00. Enter the time the clocks showed.",
    });
    expect(encode(at, { wall: "2026-03-08T03:30" }, TYPE)).toEqual({
      ok: true,
      value: "2026-03-08T10:30:00Z",
    });
  });

  it("sends an ordinary time in UTC, to the second typed", () => {
    expect(encode(at, { wall: "2026-03-01T01:30:15" }, TYPE)).toEqual({
      ok: true,
      value: "2026-03-01T09:30:15Z",
    });
    expect(encode(at, { wall: "2026-02-30T01:30" }, TYPE)).toEqual({
      ok: false,
      error: "Enter a date and time.",
    });
    expect(isBlank(at, { wall: " " })).toBe(true);
  });
});

describe("drafts from values", () => {
  it("shows quantities in the unit people read them in", () => {
    expect(toDraft(volume, 0.25, { refs: {}, files: {} })).toEqual({
      number: "250",
      unit: "uL",
      other: "",
    });
  });

  it("names references by their title", () => {
    const source = field({
      name: "source",
      label: "Source",
      type: "ref",
      to: ["iki/protein.Protein"],
    });
    const refs = {
      e1: {
        hrid: "PRT-000001",
        title: "ABL1 kinase",
        type: "iki/protein.Protein",
        archived: false,
        purged: false,
      },
    };
    expect(toDraft(source, "e1", { refs, files: {} })).toEqual({
      id: "e1",
      hrid: "PRT-000001",
      title: "ABL1 kinase",
    });
  });
});
