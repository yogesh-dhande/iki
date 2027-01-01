/**
 * Recording in a notebook entry (ADR 0335, 62u and 62v), against a fake API: a result
 * table's cells checked as they're typed, each problem on its cell, submitted with a record
 * for each row that passes and the rest kept to correct and send again; a protocol step's
 * outcome recorded in one press, or with why; and the method an experiment followed.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { entity, field, KINASE, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import type { ServerBlock } from "./notebook";
import { draftTiming } from "./notebook-draft";
import { tableTiming } from "./pages/notebook-table";
import { answer, calls, ME, page, problem, type Sent } from "./test-server";

const ENTRY_ID = "00000000-0000-7000-8000-00000000eb01";
const DRAFT = `/api/v1/notebook-entries/${ENTRY_ID}/draft`;
const TABLE = "00000000-0000-4000-8000-0000000000a1";
const R1 = "00000000-0000-4000-8000-0000000000b1";
const RUN = `/api/v1/notebook-entries/${ENTRY_ID}/protocol-run`;

const NOTEBOOK_TYPE: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "iki/core.NotebookEntry",
  plugin: "iki/core",
  label: "Notebook entry",
  label_plural: "Notebook entries",
  ancestors: ["iki/core.Entity"],
  hrid_prefix: "NBK",
  identity: [],
  fields: [
    field({ name: "title", label: "Title", type: "string", required: true }),
    field({ name: "entry_kind", label: "Entry kind", type: "enum" }),
    field({ name: "body", label: "Body", type: "list" }),
    field({ name: "protocol_id", label: "Outside protocol ID or URL", type: "string" }),
    field({ name: "no_established_method_reason", label: "No established method", type: "string" }),
  ],
};

function target(
  overrides: Partial<Schemas["FieldTargetOut"]> & { name: string; label: string },
): Schemas["FieldTargetOut"] {
  return {
    type: "string",
    item_type: null,
    unit: null,
    units: [],
    choices: [],
    choice_labels: {},
    to: [],
    required: false,
    identity: false,
    unique: false,
    why_not: null,
    ...overrides,
  };
}

const FIELDS = [
  target({ name: "name", label: "Name", required: true }),
  target({
    name: "molecular_weight",
    label: "Molecular weight",
    type: "quantity",
    unit: "u",
    units: ["u", "ku"],
  }),
  target({ name: "sequence", label: "Sequence", why_not: "Sequences are imported from files." }),
];

function onEntry(
  body: ServerBlock[],
  values: Record<string, unknown> = {},
  correction: Schemas["NotebookCorrectionOut"] | null = null,
  can: Schemas["ChangeReasons"] = {},
  /** What the entry itself says of its fields, as a regulated one does. */
  entityCan: Partial<Schemas["EntityOut"]["can"]> = {},
): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
  answer(
    "GET /api/v1/entities/NBK-000001",
    entity({
      id: ENTRY_ID,
      hrid: "NBK-000001",
      title: "Kinase panel expression",
      type: "iki/core.NotebookEntry",
      revision: 3,
      values: { title: "Kinase panel expression", body, ...values },
      can: { ...entity().can, ...entityCan },
    }),
  );
  answer("GET /api/v1/entities/NBK-000001/provenance", {});
  answer("GET /api/v1/entities/NBK-000001/projects", page([]));
  answer("GET /api/v1/entities/NBK-000001/signatures", { signatures: [], missing: [] });
  let edit = 4;
  let saved = body;
  answer(`GET ${DRAFT}`, () => ({
    id: ENTRY_ID,
    revision: 3,
    edit,
    pending: false,
    body: saved,
    correction,
    can,
  }));
  answer(`PUT ${DRAFT}`, (call: Sent) => {
    edit += 1;
    saved = (call.body as { body: ServerBlock[] }).body;
    return { id: ENTRY_ID, revision: 3, edit, pending: true, body: saved, correction, can };
  });
  answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/children`, page([]));
  answer(`GET /api/v1/entities/${ENTRY_ID}/revisions`, page([]));
  answer(`GET /api/v1/projects/${KINASE.id}/members`, page([]));
}

const timing = { draft: { ...draftTiming }, table: { ...tableTiming } };
beforeEach(() => {
  Object.assign(draftTiming, { quiet: 5, most: 50, backup: 1 });
  tableTiming.quiet = 5;
  window.localStorage.clear();
});
afterEach(() => {
  Object.assign(draftTiming, timing.draft);
  Object.assign(tableTiming, timing.table);
});

function tableBlock(rows: { id: string; cells: (string | null)[] }[]): ServerBlock {
  return {
    block_id: TABLE,
    kind: "table",
    table: {
      type: "iki/protein.Protein",
      columns: [{ field: "name" }, { field: "molecular_weight", unit: "ku" }],
      rows,
    },
  };
}

interface Row {
  id: string;
  cells: unknown[];
}

/** Iki's check: a weight that isn't a number is wrong on its cell. */
function checking(call: Sent) {
  const rows = (call.body as { table: { rows: Row[] } }).table.rows;
  return {
    submission_id: null,
    complete: false,
    edit: 5,
    rows: rows.map((row) => {
      const weight = row.cells[1];
      const bad = typeof weight === "string" && Number.isNaN(Number(weight));
      return {
        id: row.id,
        status: bad ? "invalid" : "ready",
        entity: null,
        problems: bad
          ? [{ column: 1, field: "molecular_weight", detail: "Enter a number, such as 42." }]
          : [],
      };
    }),
  };
}

describe("a result table in an entry", () => {
  it("checks each cell as it's typed, submits the rows that pass and keeps the rest to correct", async () => {
    onEntry([tableBlock([{ id: R1, cells: [null, null] }])]);
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/result-tables/columns`, {
      type: "iki/protein.Protein",
      fields: FIELDS,
    });
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/result-tables/${TABLE}`, {
      submission_id: null,
      complete: false,
      edit: 4,
      rows: [{ id: R1, status: "pending", entity: null, problems: [] }],
    });
    answer(`POST /api/v1/notebook-entries/${ENTRY_ID}/result-tables/check`, checking);
    let second = "";
    answer(
      `POST /api/v1/notebook-entries/${ENTRY_ID}/result-tables/${TABLE}/submit`,
      (call: Sent) => {
        const result = checking({ ...call, body: { table: { rows: lastTable() } } });
        return {
          ...result,
          submission_id: "00000000-0000-4000-8000-0000000000c1",
          complete: result.rows.every((r) => r.status === "ready"),
          rows: result.rows.map((r, i) =>
            r.status === "ready"
              ? {
                  ...r,
                  status: "submitted",
                  entity: {
                    id: `00000000-0000-7000-8000-00000000e10${String(i)}`,
                    hrid: i === 0 ? "PRT-000010" : (second = "PRT-000011"),
                    revision: 1,
                    entry_revision: 1,
                    source_edit: 6,
                  },
                }
              : r,
          ),
        };
      },
    );
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await screen.findByRole("group", { name: "Result table · Protein" });
    // The draft renders before the result-table column metadata arrives.
    await within(table).findByRole("columnheader", { name: "Name" });
    // Its columns as chosen, the weight read in kilodaltons.
    expect(
      within(table)
        .getAllByRole("columnheader")
        .map((h) => h.textContent),
    ).toEqual(["Row", "Name *", "Molecular weight (ku)", "Record", "Actions"]);

    await user.type(
      within(table).getByRole("textbox", { name: "Name, row 1" }),
      "ABL1 kinase domain",
    );
    const weight = within(table).getByRole("textbox", { name: "Molecular weight, row 1" });
    await user.type(weight, "about 33");
    await waitFor(() => {
      expect(weight).toHaveAttribute("aria-invalid", "true");
    });
    expect(weight).toHaveAccessibleDescription("Enter a number, such as 42.");
    expect(table).toHaveTextContent("1 of 1 row needs correcting.");
    await user.clear(weight);
    await user.type(weight, "33.4");
    await waitFor(() => {
      expect(weight).not.toHaveAttribute("aria-invalid");
    });

    // Enter goes down a row, adding one at the end.
    await user.keyboard("{Enter}");
    const name2 = within(table).getByRole("textbox", { name: "Molecular weight, row 2" });
    expect(name2).toHaveFocus();
    await user.type(within(table).getByRole("textbox", { name: "Name, row 2" }), "SRC SH2");
    await user.type(name2, "n/a");
    await user.click(within(table).getByRole("button", { name: "Submit results" }));

    await waitFor(() => {
      expect(table).toHaveTextContent(
        "1 row submitted. 1 row needs correcting: fix the highlighted cells and submit again.",
      );
    });
    const first = calls(
      "POST",
      `/api/v1/notebook-entries/${ENTRY_ID}/result-tables/${TABLE}/submit`,
    )[0];
    const key = first?.headers.get("Idempotency-Key");
    expect(key).toBeTruthy();
    expect(first?.body).toEqual({
      edit: expect.any(Number) as number,
      reason: "",
    });
    expect(first?.headers.get("If-Match")).toBe('"3"');
    // The row that made a record links to it and can't be changed here; the other stays.
    expect(within(table).getByRole("link", { name: "PRT-000010" })).toHaveAttribute(
      "href",
      "/entities/PRT-000010/",
    );
    expect(within(table).queryByRole("textbox", { name: "Name, row 1" })).not.toBeInTheDocument();
    const failed = within(table).getByRole("textbox", { name: "Molecular weight, row 2" });
    expect(failed).toHaveAttribute("aria-invalid", "true");
    expect(within(table).queryByRole("button", { name: /^Remove table/ })).toBeNull();

    // Corrected and sent again, under the same submission.
    await user.clear(failed);
    await user.type(failed, "11.2");
    await user.click(within(table).getByRole("button", { name: "Submit the corrected rows" }));
    await waitFor(() => {
      expect(table).toHaveTextContent("All 2 rows submitted.");
    });
    const retry = calls(
      "POST",
      `/api/v1/notebook-entries/${ENTRY_ID}/result-tables/${TABLE}/submit`,
    )[1];
    expect(retry?.headers.get("Idempotency-Key")).not.toBe(key);
    expect(within(table).getByRole("link", { name: second })).toBeInTheDocument();
    expect(within(table).queryByRole("button", { name: "Add row" })).toBeNull();
  });

  it("asks which decimal mark the table's numbers use, where a number reads two ways", async () => {
    onEntry([tableBlock([{ id: R1, cells: ["ABL1 kinase domain", null] }])]);
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/result-tables/columns`, {
      type: "iki/protein.Protein",
      fields: FIELDS,
    });
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/result-tables/${TABLE}`, {
      submission_id: null,
      complete: false,
      edit: 4,
      rows: [{ id: R1, status: "pending", entity: null, problems: [] }],
    });
    // As Iki reads 1,234 until the table says: both ways, so it asks.
    answer(`POST /api/v1/notebook-entries/${ENTRY_ID}/result-tables/check`, (call: Sent) => {
      const table = (call.body as { table: { rows: Row[]; decimal?: string | null } }).table;
      return {
        submission_id: null,
        complete: false,
        edit: 5,
        rows: table.rows.map((row) => {
          const twoWays = row.cells[1] === "1,234" && !table.decimal;
          return {
            id: row.id,
            status: twoWays ? "invalid" : "ready",
            entity: null,
            problems: twoWays
              ? [
                  {
                    column: 1,
                    field: "molecular_weight",
                    kind: "ambiguous",
                    detail:
                      "Molecular weight “1,234” reads as 1 234 with a decimal point, and 1.234 with a decimal comma: say which decimal mark the numbers have.",
                  },
                ]
              : [],
          };
        }),
      };
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await screen.findByRole("group", { name: "Result table · Protein" });
    const weight = await within(table).findByRole("textbox", { name: "Molecular weight, row 1" });
    await user.type(weight, "1,234");
    const ask = await within(table).findByRole("group", {
      name: "Some numbers read two ways. Which decimal mark do this table’s numbers use?",
    });
    expect(weight).toHaveAttribute("aria-invalid", "true");
    await user.click(within(ask).getByRole("button", { name: "A decimal comma: 1.234,5" }));
    await waitFor(() => {
      expect(weight).not.toHaveAttribute("aria-invalid");
    });
    expect(within(table).queryByRole("group", { name: /read two ways/ })).toBeNull();
    expect(table).toHaveTextContent("Numbers are read with a decimal comma: 1.234,5.");
    // Kept with the table, so the entry's readers and reviewers read the numbers as it did.
    await waitFor(() => {
      expect(savedDecimal()).toBe("comma");
    });
    await user.click(within(table).getByRole("button", { name: "Use a decimal point" }));
    await waitFor(() => {
      expect(savedDecimal()).toBe("point");
    });
  });

  it("adds a table of a type, with its required fields first and units for its quantities", async () => {
    onEntry([{ block_id: R1, kind: "prose", prose: [{ text: "Expressed in BL21." }] }]);
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/result-tables/columns`, {
      type: "iki/protein.Protein",
      fields: FIELDS,
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    await screen.findByRole("region", { name: "Kinase panel expression: Entry" });
    await user.click(screen.getByRole("button", { name: "Insert" }));
    await user.click(screen.getByRole("menuitem", { name: /Result table/ }));
    const dialog = await screen.findByRole("alertdialog", { name: "Add a result table" });
    await user.type(within(dialog).getByRole("combobox", { name: /Record type/ }), "Prot");
    await user.click(await screen.findByRole("option", { name: /Protein/ }));
    await user.tab();
    const chosen = await within(dialog).findByRole("list", { name: "Columns, in order" });
    expect(
      within(chosen)
        .getAllByRole("listitem")
        .map((i) => i.textContent),
    ).toEqual([expect.stringMatching(/^Name \(required\)/) as string]);
    // A field a cell can't set says why, and can't be added.
    expect(within(dialog).getByRole("button", { name: "Add Sequence" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(
      within(dialog).getByRole("button", { name: "Add Sequence" }),
    ).toHaveAccessibleDescription("Sequences are imported from files.");
    await user.click(within(dialog).getByRole("button", { name: "Add Molecular weight" }));
    // Its button goes with it: focus moves to the one that takes its place.
    expect(within(dialog).getByRole("button", { name: "Add Sequence" })).toHaveFocus();
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "Unit" }), "ku");
    await user.click(within(dialog).getByRole("button", { name: "Move Molecular weight left" }));
    await user.click(within(dialog).getByRole("button", { name: "Add table" }));
    await waitFor(() => {
      const put = calls("PUT", DRAFT).at(-1)?.body as { body: ServerBlock[] } | undefined;
      expect(put?.body.find((b) => b.kind === "table")).toMatchObject({
        kind: "table",
        table: {
          type: "iki/protein.Protein",
          columns: [{ field: "molecular_weight", unit: "ku" }, { field: "name" }],
        },
      });
    });
  });
  it("shows each unit by the symbol people write, and keeps its code", async () => {
    onEntry([tableBlock([{ id: R1, cells: [null, null] }])]);
    // Unified atomic mass units, as people write them: Da and kDa.
    const units = [
      { code: "u", symbol: "Da", scale: 1, offset: 0 },
      { code: "ku", symbol: "kDa", scale: 0.001, offset: 0 },
    ];
    const weighed = {
      ...PROTEIN,
      fields: PROTEIN.fields.map((f) =>
        f.name === "molecular_weight" ? { ...f, input_units: units } : f,
      ),
    };
    answer("GET /api/v1/entity-types", page([weighed, NOTEBOOK_TYPE]));
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/result-tables/columns`, {
      type: "iki/protein.Protein",
      fields: FIELDS,
    });
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/result-tables/${TABLE}`, {
      submission_id: null,
      complete: false,
      edit: 4,
      rows: [{ id: R1, status: "pending", entity: null, problems: [] }],
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const table = await screen.findByRole("group", { name: "Result table · Protein" });
    await waitFor(() => {
      expect(
        within(table).getByRole("columnheader", { name: "Molecular weight (kDa)" }),
      ).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: "Insert" }));
    await user.click(screen.getByRole("menuitem", { name: /Result table/ }));
    const dialog = await screen.findByRole("alertdialog", { name: "Add a result table" });
    await user.type(within(dialog).getByRole("combobox", { name: /Record type/ }), "Prot");
    await user.click(await screen.findByRole("option", { name: /Protein/ }));
    await user.tab();
    await user.click(await within(dialog).findByRole("button", { name: "Add Molecular weight" }));
    const unit = within(dialog).getByRole("combobox", { name: "Unit" });
    expect(
      within(unit)
        .getAllByRole("option")
        .map((o) => [o.textContent, (o as HTMLOptionElement).value]),
    ).toEqual([
      ["Da", ""],
      ["kDa", "ku"],
    ]);
    await user.selectOptions(unit, "kDa");
    await user.click(within(dialog).getByRole("button", { name: "Add table" }));
    await waitFor(() => {
      const put = calls("PUT", DRAFT).at(-1)?.body as { body: ServerBlock[] } | undefined;
      expect(put?.body.filter((b) => b.kind === "table").at(-1)).toMatchObject({
        table: { columns: [{ field: "name" }, { field: "molecular_weight", unit: "ku" }] },
      });
    });
  });
});

const P1 = "00000000-0000-4000-8000-0000000000d1";
const P2 = "00000000-0000-4000-8000-0000000000d2";
const E1 = "00000000-0000-4000-8000-0000000000e1";
const E2 = "00000000-0000-4000-8000-0000000000e2";

function step(id: string, instruction: string): Extract<ServerBlock, { kind: "step" }> {
  return { block_id: id, kind: "step", instruction, required: true };
}

/** What a regulated entry says of its own fields. Its draft leaves what's written to Iki. */
const REGULATED = { correction_reason_required: true, archive_reason_required: true };

/** The run as Iki answers it: each step's outcome, and what differs from the protocol. */
function run(
  statuses: [Schemas["ProtocolStepOut"]["status"], Schemas["ProtocolStepOut"]["status"]],
  deviation: { performed: string; reason: string } | null = null,
): Schemas["ProtocolRunOut"] {
  const rows: Schemas["ProtocolStepOut"][] = [
    { block_id: P1, entry_block_id: E1, status: statuses[0] },
    { block_id: P2, entry_block_id: E2, status: statuses[1] },
  ].map((r) => ({
    ...r,
    required: true,
    by: r.status === "pending" ? null : ME.id,
    at: r.status === "pending" ? null : "2026-12-02T09:00:00Z",
    reason:
      r.status === "skipped"
        ? "Counter out of service"
        : r.status === "done_with_deviation"
          ? (deviation?.reason ?? null)
          : null,
    performed: r.status === "done_with_deviation" ? (deviation?.performed ?? null) : null,
  }));
  return {
    id: ENTRY_ID,
    revision: 3,
    template_start: null,
    no_established_method_reason: null,
    protocol: {
      id: "00000000-0000-7000-8000-0000000000c1",
      hrid: "NPV-000002",
      version: "2",
      revision: 4,
      effective_from: "2026-11-01",
      newer_version_note: null,
      body: [step(P1, "Thaw one vial of HEK293 on ice"), step(P2, "Count with trypan blue")],
    },
    steps: rows,
    differences: {
      deviations: rows.filter((r) => r.status === "done_with_deviation"),
      skipped: rows.filter((r) => r.status === "skipped"),
      additions: [],
    },
  };
}

/** The run as Iki keeps it: each change answered with, and then read as, the run it makes. */
function runs(changes: [string, ReturnType<typeof run>][]): void {
  let current = run(["pending", "pending"]);
  answer(`GET ${RUN}`, () => current);
  for (const [route, next] of changes) {
    answer(route, () => (current = next));
  }
}

describe("a protocol run in an entry", () => {
  it("records a step done in one press, a skip with why, and the rest done together", async () => {
    onEntry([step(E1, "Thaw one vial of HEK293 on ice"), step(E2, "Count with trypan blue")], {
      protocol_version: [{ entity_id: "00000000-0000-7000-8000-0000000000c1", entity_revision: 4 }],
    });
    runs([
      [`PUT ${RUN}/steps/${P1}`, run(["done", "pending"])],
      [`PUT ${RUN}/steps/${P2}`, run(["done", "skipped"])],
    ]);
    const { user } = await renderApp("/entities/NBK-000001/");
    const panel = await screen.findByRole("region", { name: "Protocol run" });
    expect(panel).toHaveTextContent("0 of 2 required steps have an outcome.");
    await user.click(
      await screen.findByRole("button", { name: "Done: Thaw one vial of HEK293 on ice" }),
    );
    await waitFor(() => {
      expect(panel).toHaveTextContent("1 of 2 required steps have an outcome.");
    });
    const done = calls("PUT", `${RUN}/steps/${P1}`)[0];
    expect(done?.body).toEqual({ status: "done", reason: "", performed: "" });
    expect(done?.headers.get("If-Match")).toBe('"3"');

    await user.click(screen.getByRole("button", { name: "Skip: Count with trypan blue" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Skip this step" });
    expect(within(dialog).getByRole("button", { name: "Skip step" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await user.type(
      within(dialog).getByRole("textbox", { name: "Why you skipped it" }),
      "Counter out of service",
    );
    await user.click(within(dialog).getByRole("button", { name: "Skip step" }));
    await waitFor(() => {
      expect(
        within(panel).getByRole("region", { name: "Differences from the protocol" }),
      ).toHaveTextContent(/SkippedCount with trypan blue.*Why: Counter out of service/);
    });
    expect(calls("PUT", `${RUN}/steps/${P2}`)[0]?.body).toEqual({
      status: "skipped",
      reason: "Counter out of service",
      performed: "",
    });
  });

  it("sends the next outcome over the revision the last one made, once the entry is read again", async () => {
    onEntry([step(E1, "Thaw one vial of HEK293 on ice"), step(E2, "Count with trypan blue")], {
      protocol_version: [{ entity_id: "00000000-0000-7000-8000-0000000000c1", entity_revision: 4 }],
    });
    runs([
      [`PUT ${RUN}/steps/${P1}`, { ...run(["done", "pending"]), revision: 4 }],
      [`PUT ${RUN}/steps/${P2}`, { ...run(["done", "done"]), revision: 5 }],
    ]);
    const { user } = await renderApp("/entities/NBK-000001/");
    const panel = await screen.findByRole("region", { name: "Protocol run" });
    // Reading the entry again after the first outcome is slow.
    let reread: () => void = () => undefined;
    answer(
      `GET ${DRAFT}`,
      () =>
        new Promise((resolve) => {
          reread = () => {
            resolve({ id: ENTRY_ID, revision: 4, edit: 5, pending: false, body: [] });
          };
        }),
    );
    await user.click(screen.getByRole("button", { name: "Done: Thaw one vial of HEK293 on ice" }));
    await waitFor(() => {
      expect(panel).toHaveTextContent("1 of 2 required steps have an outcome.");
    });
    await user.click(screen.getByRole("button", { name: "Done: Count with trypan blue" }));
    // Not sent over revision 3, which Iki would refuse as stale.
    expect(calls("PUT", `${RUN}/steps/${P2}`)).toEqual([]);
    reread();
    await waitFor(() => {
      expect(panel).toHaveTextContent("2 of 2 required steps have an outcome.");
    });
    expect(calls("PUT", `${RUN}/steps/${P2}`).map((c) => c.headers.get("If-Match"))).toEqual([
      '"4"',
    ]);
  });

  it("records a deviation with what was done instead, and marks the rest done", async () => {
    onEntry([step(E1, "Thaw one vial of HEK293 on ice"), step(E2, "Count with trypan blue")], {
      protocol_version: [{ entity_id: "00000000-0000-7000-8000-0000000000c1", entity_revision: 4 }],
    });
    const why = { performed: "Thawed at 37 °C", reason: "Ice bath unavailable" };
    const deviated = run(["done_with_deviation", "pending"], why);
    runs([
      [`PUT ${RUN}/steps/${P1}`, deviated],
      [`POST ${RUN}/finish-steps`, run(["done_with_deviation", "done"], why)],
    ]);
    const { user } = await renderApp("/entities/NBK-000001/");
    await user.click(
      await screen.findByRole("button", {
        name: "Done with a deviation: Thaw one vial of HEK293 on ice",
      }),
    );
    const dialog = await screen.findByRole("alertdialog", { name: "Done with a deviation" });
    await user.type(
      within(dialog).getByRole("textbox", { name: "What you did instead" }),
      "Thawed at 37 °C",
    );
    await user.type(
      within(dialog).getByRole("textbox", { name: "Why you deviated" }),
      "Ice bath unavailable",
    );
    await user.click(within(dialog).getByRole("button", { name: "Record outcome" }));
    const panel = screen.getByRole("region", { name: "Protocol run" });
    await waitFor(() => {
      expect(panel).toHaveTextContent(
        /DeviationThaw one vial of HEK293 on ice.*Instead: Thawed at 37 °CWhy: Ice bath unavailable/,
      );
    });
    expect(calls("PUT", `${RUN}/steps/${P1}`)[0]?.body).toEqual({
      status: "done_with_deviation",
      reason: "Ice bath unavailable",
      performed: "Thawed at 37 °C",
    });

    await user.click(within(panel).getByRole("button", { name: "Mark the rest done" }));
    const finish = await screen.findByRole("alertdialog", {
      name: "Mark the remaining step done?",
    });
    await user.click(within(finish).getByRole("button", { name: "Mark done" }));
    await waitFor(() => {
      expect(panel).toHaveTextContent("2 of 2 required steps have an outcome.");
    });
    expect(calls("POST", `${RUN}/finish-steps`)[0]?.body).toEqual({ reason: "" });
  });
  it("asks why, once, when a returned entry's step is recorded", async () => {
    onEntry(
      [step(E1, "Thaw one vial of HEK293 on ice"), step(E2, "Count with trypan blue")],
      {
        protocol_version: [
          { entity_id: "00000000-0000-7000-8000-0000000000c1", entity_revision: 4 },
        ],
      },
      {
        lifted: {
          revision: 3,
          user: null,
          at: "2026-12-02T08:00:00Z",
          reason: "Record the thaw",
          state_from: { name: "submitted", label: "Submitted" },
          state_to: { name: "recorded", label: "Draft" },
        },
        reason: "",
      },
    );
    runs([[`PUT ${RUN}/steps/${P1}`, run(["done", "pending"])]]);
    const { user } = await renderApp("/entities/NBK-000001/");
    await user.click(
      await screen.findByRole("button", { name: "Done: Thaw one vial of HEK293 on ice" }),
    );
    const dialog = await screen.findByRole("alertdialog", { name: "Mark this step done" });
    await user.type(
      within(dialog).getByRole("textbox", { name: "Your reason for these changes" }),
      "Thaw was done; recording it as review asked",
    );
    await user.click(within(dialog).getByRole("button", { name: "Record outcome" }));
    await waitFor(() => {
      expect(calls("PUT", `${RUN}/steps/${P1}`)[0]?.body).toEqual({
        status: "done",
        reason: "Thaw was done; recording it as review asked",
        performed: "",
      });
    });
  });
});

describe("a protocol run's reasons (ADR 0392)", () => {
  const PINNED = {
    protocol_version: [{ entity_id: "00000000-0000-7000-8000-0000000000c1", entity_revision: 4 }],
  };
  const STEPS = [step(E1, "Thaw one vial of HEK293 on ice"), step(E2, "Count with trypan blue")];

  /** Iki's refusal to change an outcome without a reason, for this cause. */
  const needsReason = (cause: Schemas["NotebookReasonCause"]["cause"], message: string) =>
    problem(
      422,
      "notebook_reason_required",
      "Some values are invalid.",
      [{ pointer: "#/reason", detail: message }],
      { causes: [{ cause, block_ids: [E1] }] },
    );

  it("asks why a regulated entry's recorded outcome changes, not for a step's first", async () => {
    onEntry(STEPS, PINNED, null, { archive_reason_required: true }, REGULATED);
    let current = run(["pending", "pending"]);
    answer(`GET ${RUN}`, () => current);
    // Iki asks for a reason only where an outcome is recorded.
    answer(`PUT ${RUN}/steps/${P1}`, (call: Sent) => {
      const sent = call.body as { status: "done" | "skipped"; reason: string };
      if (current.steps[0]?.status !== "pending" && !sent.reason) {
        return needsReason("recorded_content", "This changes content in the saved revision.");
      }
      return (current = run([sent.status, "pending"]));
    });
    answer(`PUT ${RUN}/steps/${P2}`, () => (current = run(["done", "done"])));
    const { user } = await renderApp("/entities/NBK-000001/");
    const thaw = "Thaw one vial of HEK293 on ice";
    await user.click(await screen.findByRole("button", { name: `Skip: ${thaw}` }));
    const skip = await screen.findByRole("alertdialog", { name: "Skip this step" });
    await user.type(
      within(skip).getByRole("textbox", { name: "Why you skipped it" }),
      "Cells were already thawed",
    );
    await user.click(within(skip).getByRole("button", { name: "Skip step" }));

    await user.click(await screen.findByRole("button", { name: `Change the outcome: ${thaw}` }));
    await user.click(await screen.findByRole("menuitem", { name: "Done as written" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Mark this step done" });
    const field = within(dialog).getByRole("textbox", { name: "Your reason for these changes" });
    expect(field).toHaveAccessibleDescription(
      "Give a reason for changing a saved value. Changing what’s saved in a regulated entry needs a reason. It’s kept in its history.",
    );
    expect(field).toHaveAttribute("aria-invalid", "true");
    await waitFor(() => {
      expect(field).toHaveFocus();
    });
    await user.type(field, "Thawed this vial after all");
    await user.click(within(dialog).getByRole("button", { name: "Record outcome" }));
    await waitFor(() => {
      expect(calls("PUT", `${RUN}/steps/${P1}`).map((c) => c.body)).toEqual([
        { status: "skipped", reason: "Cells were already thawed", performed: "" },
        { status: "done", reason: "", performed: "" },
        { status: "done", reason: "Thawed this vial after all", performed: "" },
      ]);
    });

    // That reason was for that change: the next step's first outcome is one press, with none.
    await user.click(await screen.findByRole("button", { name: "Done: Count with trypan blue" }));
    await waitFor(() => {
      expect(calls("PUT", `${RUN}/steps/${P2}`).map((c) => c.body)).toEqual([
        { status: "done", reason: "", performed: "" },
      ]);
    });
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Correction" })).not.toBeInTheDocument();
  });

  it("asks why a recorded outcome changes, whatever reason was given for the writing", async () => {
    onEntry(STEPS, PINNED, null, { archive_reason_required: true }, REGULATED);
    // Given for a correction to the text since the last checkpoint.
    answer(`GET ${DRAFT}`, {
      id: ENTRY_ID,
      revision: 3,
      edit: 4,
      pending: true,
      pending_reason: "Corrected the buffer's pH",
      body: STEPS,
      correction: null,
      can: { archive_reason_required: true },
    });
    answer(`GET ${RUN}`, run(["skipped", "pending"]));
    answer(`PUT ${RUN}/steps/${P1}`, () =>
      needsReason("recorded_content", "This changes content in the saved revision."),
    );
    const { user } = await renderApp("/entities/NBK-000001/");
    const thaw = "Thaw one vial of HEK293 on ice";
    await user.click(await screen.findByRole("button", { name: `Change the outcome: ${thaw}` }));
    await user.click(await screen.findByRole("menuitem", { name: "Done as written" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Mark this step done" });
    expect(
      within(dialog).getByRole("textbox", { name: "Your reason for these changes" }),
    ).toHaveValue("");
    expect(calls("PUT", `${RUN}/steps/${P1}`).map((c) => c.body)).toEqual([
      { status: "done", reason: "", performed: "" },
    ]);
  });

  it("marks the rest done with the reason a pending signature's lapse needs", async () => {
    onEntry(STEPS, PINNED, null, { edit_reason_required: true, archive_reason_required: true });
    runs([[`POST ${RUN}/finish-steps`, run(["done", "done"])]]);
    const { user } = await renderApp("/entities/NBK-000001/");
    const panel = await screen.findByRole("region", { name: "Protocol run" });
    await user.click(within(panel).getByRole("button", { name: "Mark the rest done" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Mark the remaining 2 steps done?",
    });
    expect(dialog).toHaveTextContent(
      "Marking them done lapses a pending signature, so it must be given again. Say why you’re making this change.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Mark done" }));
    const field = within(dialog).getByRole("textbox", { name: "Your reason for these changes" });
    expect(field).toHaveAccessibleDescription(
      "Give a reason for this change. A pending signature will lapse. Your reason is saved with these changes in the entry’s history.",
    );
    await waitFor(() => {
      expect(field).toHaveFocus();
    });
    await user.type(field, "Both steps were done; the signer asked for them recorded");
    await user.click(within(dialog).getByRole("button", { name: "Mark done" }));
    await waitFor(() => {
      expect(panel).toHaveTextContent("2 of 2 required steps have an outcome.");
    });
    expect(calls("POST", `${RUN}/finish-steps`)[0]?.body).toEqual({
      reason: "Both steps were done; the signer asked for them recorded",
    });
  });

  it("asks why when Iki refuses a step done for want of a reason", async () => {
    const message = "Give a reason for this change. A pending signature will lapse.";
    onEntry(STEPS, PINNED);
    let current = run(["pending", "pending"]);
    answer(`GET ${RUN}`, () => current);
    answer(`PUT ${RUN}/steps/${P1}`, (call: Sent) => {
      if (!(call.body as { reason: string }).reason) {
        return needsReason("pending_signature", "A pending signature will lapse.");
      }
      return (current = run(["done", "pending"]));
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    await user.click(
      await screen.findByRole("button", { name: "Done: Thaw one vial of HEK293 on ice" }),
    );
    const dialog = await screen.findByRole("alertdialog", { name: "Mark this step done" });
    expect(dialog).toHaveTextContent("Recording this outcome lapses a pending signature");
    const field = within(dialog).getByRole("textbox", { name: "Your reason for these changes" });
    expect(field).toHaveAccessibleDescription(new RegExp(`^${message}`));
    expect(field).toHaveAttribute("aria-invalid", "true");
    await waitFor(() => {
      expect(field).toHaveFocus();
    });
    await user.type(field, "Signed before the thaw was recorded");
    await user.click(within(dialog).getByRole("button", { name: "Record outcome" }));
    await waitFor(() => {
      expect(calls("PUT", `${RUN}/steps/${P1}`).map((c) => c.body)).toEqual([
        { status: "done", reason: "", performed: "" },
        { status: "done", reason: "Signed before the thaw was recorded", performed: "" },
      ]);
    });
  });
});

describe("an experiment's method", () => {
  it("says why there's no established method, when it wasn't run from a protocol", async () => {
    onEntry([], { entry_kind: "experiment" });
    answer(
      "PATCH /api/v1/entities/" + ENTRY_ID,
      entity({ id: ENTRY_ID, hrid: "NBK-000001", type: "iki/core.NotebookEntry" }),
    );
    const { user } = await renderApp("/entities/NBK-000001/");
    const card = await screen.findByRole("region", { name: "Method" });
    expect(card).toHaveTextContent(/Not recorded\./);
    await user.click(within(card).getByRole("button", { name: "Change the method" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "The method this entry followed",
    });
    await user.click(within(dialog).getByRole("radio", { name: /No established method/ }));
    await user.type(
      within(dialog).getByRole("textbox", { name: "Why there’s no established method" }),
      "First run of the new SPR assay",
    );
    await user.click(within(dialog).getByRole("button", { name: "Save method" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/entities/${ENTRY_ID}`)).toHaveLength(1);
    });
    expect(calls("PATCH", `/api/v1/entities/${ENTRY_ID}`)[0]?.body).toEqual({
      values: {
        no_established_method_reason: "First run of the new SPR assay",
        protocol_id: null,
        protocol_revision: null,
      },
      reason: "",
    });
  });

  it("asks why a regulated entry's recorded method changes, not when it's first given", async () => {
    onEntry(
      [],
      { entry_kind: "experiment", protocol_id: "SOP-0042", protocol_revision: "3" },
      null,
      { archive_reason_required: true },
      REGULATED,
    );
    answer(
      "PATCH /api/v1/entities/" + ENTRY_ID,
      entity({ id: ENTRY_ID, hrid: "NBK-000001", type: "iki/core.NotebookEntry" }),
    );
    const { user } = await renderApp("/entities/NBK-000001/");
    const card = await screen.findByRole("region", { name: "Method" });
    await user.click(within(card).getByRole("button", { name: "Change the method" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "The method this entry followed",
    });
    // Nothing changed yet: nothing to explain.
    expect(
      within(dialog).queryByRole("textbox", { name: "Your reason for these changes" }),
    ).toBeNull();
    const revision = within(dialog).getByRole("textbox", { name: /Revision/ });
    await user.clear(revision);
    await user.type(revision, "4");
    await user.click(within(dialog).getByRole("button", { name: "Save method" }));
    const field = within(dialog).getByRole("textbox", { name: "Your reason for these changes" });
    expect(field).toHaveAccessibleDescription(/^Give a reason for changing a saved value\./);
    await waitFor(() => {
      expect(field).toHaveFocus();
    });
    expect(calls("PATCH", `/api/v1/entities/${ENTRY_ID}`)).toEqual([]);
    await user.type(field, "Revision 3 was superseded before the run");
    await user.click(within(dialog).getByRole("button", { name: "Save method" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/entities/${ENTRY_ID}`)[0]?.body).toEqual({
        values: {
          protocol_id: "SOP-0042",
          protocol_revision: "4",
          no_established_method_reason: null,
        },
        reason: "Revision 3 was superseded before the run",
      });
    });
  });

  it("records a regulated entry's first method without asking why", async () => {
    onEntry([], { entry_kind: "experiment" }, null, { archive_reason_required: true }, REGULATED);
    answer("PATCH /api/v1/entities/" + ENTRY_ID, (call: Sent) => {
      const { values } = call.body as { values: { protocol_revision: string | null } };
      return values.protocol_revision
        ? entity({ id: ENTRY_ID, hrid: "NBK-000001", type: "iki/core.NotebookEntry" })
        : problem(422, "validation_failed", "Some values are invalid.", [
            {
              pointer: "#/values/protocol_revision",
              detail: "Give the revision of the outside protocol you cite.",
            },
          ]);
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const card = await screen.findByRole("region", { name: "Method" });
    await user.click(within(card).getByRole("button", { name: "Change the method" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "The method this entry followed",
    });
    await user.type(
      within(dialog).getByRole("textbox", { name: "Protocol ID or link" }),
      "SOP-0042",
    );
    expect(
      within(dialog).queryByRole("textbox", { name: "Your reason for these changes" }),
    ).toBeNull();
    await user.click(within(dialog).getByRole("button", { name: "Save method" }));
    const revision = within(dialog).getByRole("textbox", { name: "Revision" });
    await waitFor(() => {
      expect(revision).toHaveAccessibleDescription(
        /Give the revision of the outside protocol you cite/,
      );
    });
    await user.type(revision, "3");
    await user.click(within(dialog).getByRole("button", { name: "Save method" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/entities/${ENTRY_ID}`)[1]?.body).toEqual({
        values: {
          protocol_id: "SOP-0042",
          protocol_revision: "3",
          no_established_method_reason: null,
        },
        reason: "",
      });
    });
  });
});

/** The table the entry's draft last saved: what a submission reads. */
function savedDecimal(): string | null | undefined {
  const put = calls("PUT", DRAFT).at(-1)?.body as { body: ServerBlock[] } | undefined;
  const block = put?.body.find((b) => b.kind === "table");
  return block?.kind === "table" ? block.table.decimal : undefined;
}

function lastTable(): Row[] {
  const put = calls("PUT", DRAFT).at(-1)?.body as { body: ServerBlock[] } | undefined;
  const block = put?.body.find((b) => b.kind === "table");
  return block?.kind === "table" ? block.table.rows : [];
}
