/**
 * Every kind of field round-trips through the forms: a record read into a form, and saved
 * with something else changed, sends each value nobody touched exactly as it was stored,
 * byte for byte. The kinds come from the field schema plugins declare fields with, so a new
 * kind fails here until it has cases.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, within } from "@testing-library/react";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { onlyAdds } from "./change-reasons";
import type { EntityType, FieldDef } from "./entities";
import { field, KINASE, renderApp } from "./entity-fixtures";
import { encode, same, toDraft, type Draft, type RowDraft } from "./entity-values";
import { answer, calls, page, signedIn } from "./test-server";

/** A file of the repository's, from web/app (as pnpm runs the tests) or from its root. */
function repositoryPath(path: string): string {
  const here = join(process.cwd(), "..", "..", path);
  return existsSync(here) ? here : path;
}

interface FieldSchema {
  $defs: {
    typed: { properties: { type: { enum: string[] } } };
    item: { else: { properties: { type: { not: { enum: string[] } } } } };
    cell: { properties: { type: { not: { enum: string[] } } } };
  };
}

const SCHEMA = JSON.parse(
  readFileSync(repositoryPath("spec/src/iki_spec/schemas/field/v1.json"), "utf8"),
) as FieldSchema;

/** Every kind a type's field can be. */
const KINDS = SCHEMA.$defs.typed.properties.type.enum;
/** Every kind a list's item can be: a row, or one of the kinds a field can be but these. */
const NOT_ITEMS = new Set(SCHEMA.$defs.item.else.properties.type.not.enum);
const ITEM_KINDS = [...KINDS.filter((k) => !NOT_ITEMS.has(k)), "row"];
/** Every kind a row's field can be. */
const NOT_CELLS = new Set(SCHEMA.$defs.cell.properties.type.not.enum);
const CELL_KINDS = KINDS.filter((k) => !NOT_CELLS.has(k));

const PROTEIN_ID = "00000000-0000-7000-8000-00000000e001";
const PLASMID_ID = "00000000-0000-7000-8000-00000000e002";
const TRACE_ID = "00000000-0000-7000-8000-00000000f001";
const GEL_ID = "00000000-0000-7000-8000-00000000f002";
const ANALYST_ID = "00000000-0000-7000-8000-00000000c001";
const REVIEWER_ID = "00000000-0000-7000-8000-00000000c002";

/** What a record names besides its values: the records, files and people it refers to. */
const NAMED: Pick<Schemas["EntityOut"], "refs" | "files" | "people"> = {
  refs: {
    [PROTEIN_ID]: {
      hrid: "PRT-000001",
      title: "ABL1 kinase",
      type: "lab.Protein",
      archived: false,
      purged: false,
    },
    [PLASMID_ID]: {
      hrid: "PLS-000004",
      title: "pET-28a ABL1",
      type: "lab.Plasmid",
      archived: true,
      purged: false,
    },
  },
  files: {
    [TRACE_ID]: { name: "trace 1.ab1", media_type: "application/octet-stream", size: 18_204 },
    [GEL_ID]: { name: "gel.tiff", media_type: "image/tiff", size: 4_300_112 },
  },
  people: {
    [ANALYST_ID]: { id: ANALYST_ID, name: "Ana Lyst", email: "ana@example.com", active: true },
    [REVIEWER_ID]: { id: REVIEWER_ID, name: "", email: "rev@example.com", active: false },
  },
};

/**
 * One kind's case: a field of that kind (without its name and label), its JSON Schema
 * property, and values as Iki stores them, chosen where a careless round trip would change
 * them: whitespace around a name, a float's last digit, a time's microseconds, both times
 * the clocks show 01:30 as they go back. A row's or a record's values beside it, such as
 * the unit a quantity was entered in, go in `beside`.
 */
interface Case {
  field: Omit<Partial<FieldDef>, "name" | "label" | "type">;
  schema?: Record<string, unknown>;
  values: unknown[];
  /** Fields of the record (or the row) each value goes with, by name, read with it. */
  beside?: { fields: FieldDef[]; values: Record<string, unknown> };
}

const VOLUME_UNITS = [
  { code: "uL", symbol: "μL", scale: 1000, offset: 0 },
  { code: "mL", symbol: "mL", scale: 1, offset: 0 },
];

/** Cases for each kind, in more than one shape where a kind has several. */
const CASES: Record<string, Case[]> = {
  string: [
    {
      field: {},
      values: ["ABL1 kinase", "  padded on both sides ", "tab\tinside", "日本語の試料"],
    },
    {
      field: { format: "dna_sequence" },
      values: ["ACGTNNNNacgt", "GATTACA"],
    },
  ],
  text: [{ field: {}, values: ["Line one\nLine two\n", "  indented\n\n\ttabbed", ""] }],
  int: [{ field: {}, values: [0, -7, 42, Number.MAX_SAFE_INTEGER] }],
  float: [
    {
      field: {},
      values: [0.1, 0.30000000000000004, -2.5e-7, 6.02214076e23, 1e-300, 123456789.12345679, 7],
    },
  ],
  bool: [{ field: {}, values: [true, false] }],
  enum: [{ field: { values: ["blood", "tissue", "Cell line"] }, values: ["tissue", "Cell line"] }],
  date: [{ field: {}, values: ["2026-03-01", "1999-12-31", "0099-01-01"] }],
  datetime: [
    {
      field: {},
      values: [
        // An instrument's microseconds, milliseconds with a trailing zero, and both instants
        // Los Angeles' clocks showed 01:30 as they went back; the hour Kolkata never skips.
        "2026-10-15T12:34:56.789123Z",
        "2026-10-15T12:34:56.780Z",
        "2026-11-01T08:30:00Z",
        "2026-11-01T09:30:00Z",
        "2026-03-08T10:30:00Z",
        "2026-04-05T15:45:00Z",
        "2026-03-01T09:30:00+00:00",
      ],
    },
  ],
  quantity: [
    // Kept in its own unit.
    {
      field: {
        unit: "mg/mL",
        unit_symbol: "mg/mL",
        input_units: [{ code: "mg/mL", symbol: "mg/mL" }],
      },
      values: [0.0025, 1.23456789012345, 0.1],
    },
    // Read in a display unit it isn't stored in.
    {
      field: {
        unit: "mL",
        unit_symbol: "mL",
        display_unit: "uL",
        display_unit_symbol: "μL",
        display_scale: 1000,
        display_offset: 0,
        input_units: [
          { code: "uL", symbol: "μL" },
          { code: "mL", symbol: "mL" },
        ],
      },
      values: [0.0007, 0.123456789012345, 2],
    },
  ],
  file: [{ field: {}, values: [TRACE_ID, GEL_ID] }],
  ref: [{ field: { to: ["lab.Protein", "lab.Plasmid"] }, values: [PROTEIN_ID, PLASMID_ID] }],
  person: [{ field: {}, values: [ANALYST_ID, REVIEWER_ID] }],
  json: [
    {
      field: {},
      values: [{ b: 1, a: [0.1, null, "x"], nested: { deep: true } }, [], "just a string", 12.5],
    },
  ],
  // A state isn't typed in a form (ADR 0125): its case is the record it's on, saved with
  // something else changed, never sending it.
  state: [{ field: {}, values: ["in_review"] }],
  // A list's cases are its items'; a row's are its fields'.
  list: [],
  row: [],
};

/** A quantity entered in its own units (ADR 0316): sent in the unit it was entered in, as
 * the API takes it, since that unit is set with it. */
const ENTERED: Case = {
  field: {
    unit: "mL",
    unit_symbol: "mL",
    entered_unit_field: "volume_unit",
    input_units: VOLUME_UNITS,
  },
  values: [0.0025, 0.0000125],
  beside: {
    fields: [field({ name: "volume_unit", label: "Volume unit", type: "string" })],
    values: { volume_unit: "uL" },
  },
};

const TYPE: EntityType = {
  schema_version: 1,
  name: "lab.Thing",
  plugin: "acme/lab",
  label: "Thing",
  label_plural: "Things",
  description: null,
  extends: null,
  abstract: false,
  sample: false,
  lab_list: false,
  detached: false,
  ancestors: [],
  subtypes: [],
  hrid_prefix: "THG",
  identity: [],
  viewers: [],
  notifications: [],
  values_schema: { type: "object", properties: {} },
  fields: [],
};

function fieldOf(kind: string, given: Case, name = kind): FieldDef {
  return field({ name, label: name.replaceAll("_", " "), type: kind, ...given.field });
}

/** A JSON value as it's sent, its objects' members in order of name: the same text is
 * the same values, byte for byte, whatever order a row's fields are sent in. */
const text = (value: unknown): string => JSON.stringify(sorted(value));

function sorted(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sorted);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
        .map(([k, v]) => [k, sorted(v)]),
    );
  }
  return value;
}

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

/** What a value reads as in a form, encoded again with nothing typed, as an edit does. */
function again(f: FieldDef, value: unknown, values?: Record<string, unknown>): unknown {
  const draft = toDraft(f, value, NAMED, values);
  const sent = encode(f, draft, TYPE, { draft, value });
  if (!sent.ok) throw new Error(`${f.type} ${text(value)}: ${sent.error}`);
  return sent.value;
}

describe("the kinds of field the forms round-trip", () => {
  it("cover every kind a field, a list's item and a row's field can be", () => {
    for (const kind of [...KINDS, ...ITEM_KINDS, ...CELL_KINDS]) {
      expect(CASES, `round-trip cases for ${kind}`).toHaveProperty(kind);
    }
    expect(Object.keys(CASES).sort()).toEqual([...new Set([...KINDS, "row"])].sort());
  });
});

/** Zones whose clocks differ: none, back an hour in autumn, half an hour off, half an hour
 * of daylight saving (Lord Howe), and the far side of the date line. */
const ZONES = [
  "UTC",
  "America/Los_Angeles",
  "Asia/Kolkata",
  "Australia/Lord_Howe",
  "Pacific/Auckland",
];

for (const zone of ZONES) {
  describe(`a value read and sent again, untouched, in ${zone}`, () => {
    inZone(zone);

    it("is the value as it was stored, for every kind of field", () => {
      for (const kind of KINDS) {
        if (kind === "list" || kind === "state") continue;
        for (const given of CASES[kind] ?? []) {
          const f = fieldOf(kind, given);
          for (const value of given.values) {
            expect(text(again(f, value)), `${kind} ${text(value)}`).toBe(text(value));
          }
        }
      }
    });

    it("is a quantity in the unit it was entered in, at the number it showed", () => {
      const f = fieldOf("quantity", ENTERED, "volume");
      expect(again(f, 0.0025, { volume_unit: "uL" })).toEqual({ value: 2.5, unit: "uL" });
      expect(again(f, 0.0000125, { volume_unit: "uL" })).toEqual({ value: 0.0125, unit: "uL" });
      // Entered in the unit it's stored in, it's that number.
      expect(text(again(f, 0.0025, { volume_unit: "mL" }))).toBe(text(0.0025));
    });

    it("is every item of a list as it was stored", () => {
      for (const kind of ITEM_KINDS) {
        if (kind === "row") continue;
        for (const given of CASES[kind] ?? []) {
          const f = { ...fieldOf("list", given, `${kind}_list`), items: kind };
          expect(text(again(f, given.values)), `a list of ${kind}`).toBe(text(given.values));
        }
      }
    });

    it("is each saved item still, when another is added to a list", () => {
      for (const kind of ITEM_KINDS) {
        if (kind === "row") continue;
        for (const given of CASES[kind] ?? []) {
          const f = { ...fieldOf("list", given, `${kind}_list`), items: kind };
          const draft = toDraft(f, given.values, NAMED) as Draft[];
          const read = { draft, value: given.values };
          const last = draft.at(-1) ?? null;
          expect(onlyAdds(f, [...draft, last], TYPE, read), `a list of ${kind}`).toBe(true);
          expect(onlyAdds(f, draft.slice(1), TYPE, read), `a list of ${kind}`).toBe(false);
        }
      }
    });

    it("is each saved row still, when another is added", () => {
      const rows = rowsField();
      const value = storedRows();
      const draft = toDraft(rows, value, NAMED) as RowDraft[];
      const read = { draft, value };
      const added: RowDraft = { cells: { note: "added" } };
      expect(onlyAdds(rows, [...draft, added], TYPE, read)).toBe(true);
      expect(onlyAdds(rows, [added, ...draft], TYPE, read)).toBe(true);
      expect(onlyAdds(rows, [...draft.slice(1), added], TYPE, read)).toBe(false);
      // Each field of a saved row is part of it.
      const [first, ...others] = draft;
      if (!first) throw new Error("There are no rows.");
      for (const [name, was] of Object.entries(first.cells)) {
        const other = others.map((r) => r.cells[name]).find((d) => !same(d, was));
        if (other === undefined) throw new Error(`Every row has the same ${name}.`);
        const edited = { ...first, cells: { ...first.cells, [name]: other } };
        expect(onlyAdds(rows, [edited, ...others], TYPE, read), name).toBe(false);
      }
    });

    it("is every field of every row as it was stored", () => {
      const rows = rowsField();
      const value = storedRows();
      expect(text(again(rows, value))).toBe(text(sendable(value)));
    });
  });
}

/** A list of rows with a field of every kind a row's field can be, a quantity entered in
 * its own units among them, and its note. */
function rowsField(): FieldDef {
  const cells = CELL_KINDS.flatMap((kind) =>
    (CASES[kind] ?? []).map((given, index) => fieldOf(kind, given, `${kind}_${String(index)}`)),
  );
  const entered = fieldOf("quantity", ENTERED, "volume");
  const unit = field({
    name: "volume_unit",
    label: "Volume unit",
    type: "string",
    made_by: "quantity.units",
  });
  const note = field({ name: "note", label: "Note", type: "text" });
  return {
    ...field({ name: "readings", label: "Readings", type: "list", items: "row" }),
    row: {
      fields: [...cells, entered, unit, note],
      identity: [],
      by: null,
      closed: false,
      roles: [],
    },
  };
}

/** Rows as Iki stores them: the n-th of each case's values in the n-th row, as many rows as
 * the longest case has. */
function storedRows(): Record<string, unknown>[] {
  const longest = Math.max(
    ...CELL_KINDS.flatMap((k) => (CASES[k] ?? []).map((c) => c.values.length)),
  );
  return Array.from({ length: longest }, (_, n) => {
    const row: Record<string, unknown> = {};
    for (const kind of CELL_KINDS) {
      (CASES[kind] ?? []).forEach((given, index) => {
        row[`${kind}_${String(index)}`] = given.values[n % given.values.length];
      });
    }
    row["volume"] = [0.0025, 0.0000125][n % 2];
    row["volume_unit"] = "uL";
    row["note"] = `reading ${String(n + 1)}`;
    return row;
  });
}

/** Stored rows as the API takes them back: a quantity entered in its own units is given in
 * that unit, which sets its unit field, so that field isn't sent (ADR 0316). */
function sendable(rows: Record<string, unknown>[]): Record<string, unknown>[] {
  return rows.map((row) => {
    const { volume, ...rest } = row;
    delete rest["volume_unit"];
    const shown = Number(((volume as number) * 1000).toPrecision(12));
    return { ...rest, volume: { value: shown, unit: "uL" } };
  });
}

// --- In the edit form -----------------------------------------------------------------

const THING_ID = "00000000-0000-7000-8000-00000000a0a1";

/** A type with a field of every kind (two of a quantity: entered in its own units, and
 * read in a display unit), a list of every kind of item, and a list of rows with a field
 * of every kind a row can have. */
function everyKind(): { type: EntityType; values: Record<string, unknown> } {
  const fields: FieldDef[] = [
    field({ name: "name", label: "Name", type: "string", required: true }),
  ];
  const values: Record<string, unknown> = { name: "Thing one" };
  const properties: Record<string, unknown> = {};
  for (const kind of KINDS) {
    if (kind === "list") continue;
    (CASES[kind] ?? []).forEach((given, index) => {
      const name = `${kind}_${String(index)}`;
      if (kind === "state") {
        fields.push(
          field({
            name,
            label: "Status",
            type: "state",
            states: [
              state("draft", "Draft"),
              state("in_review", "In review"),
              state("approved", "Approved"),
            ],
          }),
        );
      } else {
        fields.push(fieldOf(kind, given, name));
      }
      values[name] = given.values[given.values.length - 1];
    });
  }
  fields.push(fieldOf("quantity", ENTERED, "volume"));
  fields.push(
    field({ name: "volume_unit", label: "Volume unit", type: "string", made_by: "quantity.units" }),
  );
  values["volume"] = 0.0000125;
  values["volume_unit"] = "uL";
  for (const kind of ITEM_KINDS) {
    if (kind === "row") continue;
    (CASES[kind] ?? []).forEach((given, index) => {
      const name = `${kind}_list_${String(index)}`;
      fields.push({ ...fieldOf("list", given, name), items: kind });
      values[name] = given.values;
      properties[name] = { type: "array", items: {} };
    });
  }
  fields.push(rowsField());
  values["readings"] = storedRows();
  properties["readings"] = { type: "array", items: { type: "object", properties: {} } };
  return {
    type: { ...TYPE, fields, values_schema: { type: "object", properties } },
    values,
  };
}

function state(name: string, label: string): FieldDef["states"][number] {
  return {
    name,
    label,
    description: null,
    guards: [],
    blocks_amount: false,
    locks: false,
    on_edit: null,
    reason: null,
    set_by: [],
    signatures: [],
  };
}

function onThing(type: EntityType, values: Record<string, unknown>): void {
  signedIn();
  answer("GET /api/v1/entity-types", page([type]));
  answer("GET /api/v1/projects", page([KINASE]));
  const thing: Schemas["EntityOut"] = {
    id: THING_ID,
    hrid: "THG-000001",
    title: "Thing one",
    type: type.name,
    revision: 2,
    owner_project: { id: KINASE.id, name: KINASE.name, slug: KINASE.slug },
    created_by: {
      id: ANALYST_ID,
      email: "ana@example.com",
      name: "Ana Lyst",
      active: true,
      kind: "person",
      imported_from: "",
    },
    created_at: "2026-03-14T09:00:00Z",
    updated_at: "2026-03-15T09:00:00Z",
    archived: false,
    archived_at: null,
    locked: false,
    locked_by: [],
    values,
    ...NAMED,
    can: { edit: true, correct: false, edit_amount: false, draw: false, states: {}, sign: [] },
  };
  answer("GET /api/v1/entities/THG-000001", thing);
  answer("GET /api/v1/entities/THG-000001/provenance", {});
  answer("GET /api/v1/entities/THG-000001/projects", page([]));
  answer("GET /api/v1/entities", page([]));
  answer("GET /api/v1/files", page([]));
  answer(`PATCH /api/v1/entities/${THING_ID}`, { ...thing, revision: 3 });
}

for (const zone of ["America/Los_Angeles", "Asia/Kolkata"]) {
  describe(`saving a record of every kind of field in ${zone}`, () => {
    inZone(zone);

    it("sends only the field changed", async () => {
      const { type, values } = everyKind();
      onThing(type, values);
      const { user } = await renderApp("/entities/THG-000001/edit/");
      const name = await screen.findByRole("textbox", { name: "Name" });
      await user.clear(name);
      await user.type(name, "Thing two");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await screen.findByText("Saved revision 3 of THG-000001.");
      expect(calls("PATCH")[0]?.body).toEqual({ values: { name: "Thing two" }, reason: "" });
    });

    it("sends every other row's fields, and the row's others, as they were stored", async () => {
      const { type, values } = everyKind();
      onThing(type, values);
      const { user } = await renderApp("/entities/THG-000001/edit/");
      const first = await screen.findByRole("group", { name: "Readings, row 1" });
      const note = within(first).getByRole("textbox", { name: /^Note/ });
      await user.clear(note);
      await user.type(note, "re-read after calibration");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await screen.findByText("Saved revision 3 of THG-000001.");
      const stored = sendable(values["readings"] as Record<string, unknown>[]);
      const expected = stored.map((row, n) =>
        n === 0 ? { ...row, note: "re-read after calibration" } : row,
      );
      const sent = calls("PATCH")[0]?.body as { values: Record<string, unknown> };
      expect(Object.keys(sent.values)).toEqual(["readings"]);
      expect(text(sent.values["readings"])).toBe(text(expected));
    });

    it("sends a list's items as they were stored when one is added", async () => {
      const { type, values } = everyKind();
      onThing(type, values);
      const { user } = await renderApp("/entities/THG-000001/edit/");
      await user.click(await screen.findByRole("button", { name: "Add string list 0" }));
      const added = screen.getAllByRole("textbox", { name: /^string list 0, item/ }).at(-1);
      if (!added) throw new Error("No item was added.");
      await user.type(added, "PA");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await screen.findByText("Saved revision 3 of THG-000001.");
      const sent = calls("PATCH")[0]?.body as { values: Record<string, unknown> };
      expect(text(sent.values)).toBe(
        text({ string_list_0: [...(values["string_list_0"] as string[]), "PA"] }),
      );
    });
  });
}
