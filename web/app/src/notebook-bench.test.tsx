/**
 * Bench work from a notebook entry's step (ADR 0335, 62w), against a fake API: what each
 * step did listed under it; stock drawn for a step, sent again with the same key after a
 * timeout; the analysis launched from it through the run form; and its samples sent to a
 * service through the request's form, made and sent at once.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { entity, field, KINASE, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import type { ServerBlock } from "./notebook";
import { draftTiming } from "./notebook-draft";
import { answer, calls, ME, page, problem, project, respond } from "./test-server";

const ENTRY_ID = "00000000-0000-7000-8000-00000000eb01";
const LYSATE_ID = "00000000-0000-7000-8000-00000000a501";
const THAW = "00000000-0000-4000-8000-0000000000e1";
const ASSAY = "00000000-0000-4000-8000-0000000000e2";
const WORK = `/api/v1/notebook-entries/${ENTRY_ID}/step-work`;
const DRAW = `/api/v1/entities/${LYSATE_ID}/amount/draw`;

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
    field({ name: "body", label: "Body", type: "list" }),
  ],
};

const SAMPLE: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "acme/lims.Sample",
  plugin: "acme/lims",
  label: "Sample",
  label_plural: "Samples",
  description: null,
  hrid_prefix: "SMP",
  identity: [],
  fields: [field({ name: "label", label: "Label", type: "string", required: true })],
  amount: {
    unit: "uL",
    label: "Volume",
    description: null,
    display_unit: null,
    concentration: null,
    aliquots: null,
    aliquots_of: null,
    material: null,
  },
};

const TUBE: Schemas["EntityTypeOut"] = {
  ...SAMPLE,
  name: "iki/inventory.Tube",
  plugin: "iki/inventory",
  label: "Tube",
  label_plural: "Tubes",
  hrid_prefix: "TUBE",
  amount: null,
};

const REQUEST: Schemas["EntityTypeOut"] = {
  ...TUBE,
  name: "iki/requests.Request",
  plugin: "iki/requests",
  label: "Request",
  label_plural: "Requests",
  hrid_prefix: "REQ",
  request: { service_fields: [], sends: ["tubes"], receives: "tubes", materials: ["tubes"] },
  fields: [
    field({ name: "title", label: "Title", type: "string", required: true }),
    field({ name: "tubes", label: "Tubes and boxes", type: "list", items: "ref", to: [TUBE.name] }),
  ],
};

const CORE = project({
  id: "00000000-0000-7000-8000-00000000c0e1",
  name: "Protein Core",
  slug: "protein-core",
  description: "Assays",
});
const REQ_ID = "00000000-0000-7000-8000-00000000c001";

function step(id: string, instruction: string): ServerBlock {
  return { block_id: id, kind: "step", instruction, required: false };
}

const BODY = [step(THAW, "Thaw the lysate on ice"), step(ASSAY, "Run the purity assay")];

function amount(value: string): Schemas["AmountOut"] {
  return {
    value,
    unit: "uL",
    unit_symbol: "μL",
    label: "Volume",
    display: null,
    held_by: null,
    revision: 2,
    updated_at: "2026-12-10T10:00:00Z",
  };
}

const LYSATE = entity({
  id: LYSATE_ID,
  hrid: "SMP-000003",
  type: "acme/lims.Sample",
  title: "ABL1 lysate",
  values: { label: "ABL1 lysate" },
  amount: amount("100"),
  can: {
    edit: true,
    correct: false,
    edit_amount: true,
    draw: true,
    draw_purposes: ["routine"],
    states: {},
    sign: [],
  },
  draw_refusals: {},
});

const PERSON = { id: ME.id, name: "Rosalind Franklin" };

function work(
  kind: Schemas["StepWorkOut"]["kind"],
  more: Partial<Schemas["StepWorkOut"]>,
): Schemas["StepWorkOut"] {
  return {
    id: `00000000-0000-7000-8000-0000000f${kind.length.toString().padStart(4, "0")}`,
    step: THAW,
    kind,
    user: PERSON,
    agent: null,
    via: "web",
    created_at: "2026-12-10T10:05:00Z",
    draw: null,
    run: null,
    batch: null,
    request: null,
    ...more,
  };
}

function onEntry(
  done: Schemas["StepWorkOut"][] = [],
  types = [PROTEIN, NOTEBOOK_TYPE, SAMPLE],
): void {
  withTypes();
  answer("GET /api/v1/entity-types", page(types));
  answer(
    "GET /api/v1/entities/NBK-000001",
    entity({
      id: ENTRY_ID,
      hrid: "NBK-000001",
      title: "ABL1 purification, batch 7",
      type: "iki/core.NotebookEntry",
      revision: 3,
      values: { title: "ABL1 purification, batch 7", body: BODY },
    }),
  );
  answer("GET /api/v1/entities/NBK-000001/provenance", {});
  answer("GET /api/v1/entities/NBK-000001/projects", page([]));
  answer("GET /api/v1/entities/NBK-000001/signatures", { signatures: [], missing: [] });
  answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/draft`, {
    id: ENTRY_ID,
    revision: 3,
    edit: 4,
    pending: false,
    body: BODY,
    correction: null,
  });
  answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/children`, page([]));
  answer(`GET /api/v1/entities/${ENTRY_ID}/revisions`, page([]));
  answer(`GET /api/v1/projects/${KINASE.id}/members`, page([]));
  answer(`GET ${WORK}`, () => ({
    ...page(done),
    refs: { [LYSATE_ID]: { hrid: "SMP-000003", title: "ABL1 lysate", type: SAMPLE.name } },
  }));
}

const timing = { ...draftTiming };
beforeEach(() => {
  Object.assign(draftTiming, { quiet: 5, most: 50, backup: 1 });
});
afterEach(() => {
  Object.assign(draftTiming, timing);
});

describe("bench work from an entry's step", () => {
  it("lists what each step did, under the step", async () => {
    onEntry([
      work("draw", {
        draw: {
          movement: "00000000-0000-7000-8000-00000000d001",
          entity: LYSATE_ID,
          amount: "10",
          unit: "uL",
          unit_symbol: "μL",
          purpose: "routine",
        },
      }),
      work("run", {
        step: ASSAY,
        run: {
          id: "00000000-0000-7000-8000-00000000d002",
          hrid: "RUN-000012",
          action: "acme/protein.compute_properties",
          status: "succeeded",
        },
      }),
      work("request", {
        step: ASSAY,
        request: {
          id: REQ_ID,
          hrid: "REQ-000001",
          title: "Purity of the ABL1 lysates",
          service: { id: CORE.id, name: CORE.name, slug: CORE.slug },
          counts: { received: 1, expected: 2 },
        },
      }),
    ]);
    await renderApp("/entities/NBK-000001/");
    const lists = await screen.findAllByRole("list", { name: "Done for this step" });
    expect(lists).toHaveLength(2);
    const [thaw, assay] = lists as [HTMLElement, HTMLElement];
    expect(thaw).toHaveTextContent("Drew 10 μL from SMP-000003 · Rosalind Franklin");
    expect(within(thaw).getByRole("link", { name: "SMP-000003" })).toHaveAttribute(
      "href",
      "/entities/SMP-000003/",
    );
    expect(assay).toHaveTextContent("Started RUN-000012: Succeeded");
    expect(assay).toHaveTextContent("Sent REQ-000001 to Protein Core: 1 received, 2 expected");
    expect(within(assay).getByRole("link", { name: "REQ-000001" })).toHaveAttribute(
      "href",
      "/entities/REQ-000001/",
    );
    expect(within(assay).getByRole("link", { name: "RUN-000012" })).toHaveAttribute(
      "href",
      "/runs/RUN-000012/",
    );
  });

  it("shows a run and batch imported work launched where it was done, without a page here", async () => {
    onEntry([
      work("run", {
        step: ASSAY,
        run: {
          id: "00000000-0000-7000-8000-00000000d002",
          hrid: "RUN-000412",
          action: "acme/protein.compute_properties",
          status: "running",
          at: "Lab A",
        },
      }),
      work("batch", {
        step: ASSAY,
        batch: {
          id: "00000000-0000-7000-8000-00000000d003",
          hrid: "BAT-000031",
          action: "acme/protein.compute_properties",
          size: 8,
          at: "Lab A",
        },
      }),
    ]);
    await renderApp("/entities/NBK-000001/");
    const assay = await screen.findByRole("list", { name: "Done for this step" });
    expect(assay).toHaveTextContent("Started RUN-000412 at Lab A: Running");
    expect(assay).toHaveTextContent("Started BAT-000031 at Lab A, 8 runs");
    expect(within(assay).queryByRole("link")).toBeNull();
  });

  it("draws stock for a step, sending the same key again after a timeout", async () => {
    onEntry();
    answer("GET /api/v1/entities", page([LYSATE]));
    answer(`GET /api/v1/entities/${LYSATE_ID}`, LYSATE);
    let sent = 0;
    answer(`POST ${DRAW}`, () => {
      sent += 1;
      // The first answer is lost on the way back: the person presses Draw again.
      return sent === 1
        ? problem(503, "unavailable", "Iki didn’t answer in time. Try again.")
        : respond(200, {
            amount: amount("90"),
            movement: {
              id: "00000000-0000-7000-8000-00000000d001",
              kind: "drawn",
              change: "-10",
              balance: "90",
              unit: "uL",
              unit_symbol: "μL",
              given: null,
              counterpart: null,
              used_in: ENTRY_ID,
              source: null,
              confirmed: "",
              operation: "00000000-0000-7000-8000-000000000001",
              user: null,
              via: "web",
              client: "",
              agent: null,
              reason: "",
              purpose: "routine",
              created_at: "2026-12-10T10:05:00Z",
            },
          });
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    await user.click(
      await screen.findByRole("button", { name: "Bench work: Thaw the lysate on ice" }),
    );
    await user.click(await screen.findByRole("menuitem", { name: "Draw stock…" }));
    const choose = await screen.findByRole("alertdialog", { name: "Draw stock for this step" });
    expect(within(choose).getByRole("button", { name: "Continue" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await user.click(within(choose).getByRole("combobox", { name: /^Draw from/ }));
    await user.click(await screen.findByRole("option", { name: /SMP-000003/ }));
    await user.click(within(choose).getByRole("button", { name: "Continue" }));

    const dialog = await screen.findByRole("alertdialog", {
      name: "Draw from SMP-000003 for this step",
    });
    expect(dialog).toHaveTextContent("For the step “Thaw the lysate on ice” in NBK-000001");
    expect(within(dialog).queryByRole("combobox", { name: /^Used in/ })).toBeNull();
    await user.type(within(dialog).getByRole("textbox", { name: "How much" }), "10");
    await user.click(within(dialog).getByRole("button", { name: "Draw" }));
    expect(await within(dialog).findByText(/didn’t answer in time/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Draw" }));
    expect(
      await screen.findByText(
        "Recorded the draw against the step in NBK-000001. SMP-000003 has 90 μL now.",
      ),
    ).toBeInTheDocument();
    const [first, second] = calls("POST", DRAW).map((c) => c.body as Record<string, unknown>);
    const key = calls("POST", DRAW)[0]?.headers.get("Idempotency-Key");
    expect(calls("POST", DRAW)[1]?.headers.get("Idempotency-Key")).toBe(key);
    expect(key).toMatch(/^[0-9a-f-]{36}$/);
    expect(first).toEqual({
      amount: { value: "10", unit: "uL" },
      purpose: "routine",
      reason: "",
      confirm: "",
      step: { entry: ENTRY_ID, block_id: THAW },
    });
    // The same key both times: Iki records the draw once.
    expect(second).toEqual(first);
    // And the entry is read again, as the draw made a revision of it.
    await waitFor(() => {
      expect(calls("GET", `/api/v1/notebook-entries/${ENTRY_ID}/draft`).length).toBeGreaterThan(1);
    });
  });

  it("opens the run form for the step, which sends it with its key", async () => {
    onEntry();
    const { user, router } = await renderApp("/entities/NBK-000001/");
    await user.click(
      await screen.findByRole("button", { name: "Bench work: Run the purity assay" }),
    );
    await user.click(await screen.findByRole("menuitem", { name: "Run an analysis…" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/projects/${KINASE.slug}/runs/new/`);
    });
    const search = router.state.location.search as Record<string, string>;
    expect(search["entry"]).toBe("NBK-000001");
    expect(search["step"]).toBe(ASSAY);
    expect(search["stepKey"]).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("offers sending samples only where a request sends them", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    await user.click(
      await screen.findByRole("button", { name: "Bench work: Run the purity assay" }),
    );
    expect(await screen.findByRole("menuitem", { name: "Run an analysis…" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Send samples to a service…" })).toBeNull();
  });

  it("sends a step's samples to a service, sending the same key again after a timeout", async () => {
    onEntry([], [PROTEIN, NOTEBOOK_TYPE, SAMPLE, TUBE, REQUEST]);
    answer("GET /api/v1/projects", page([KINASE]));
    answer(`GET /api/v1/projects/${KINASE.id}/services`, {
      ...page([
        {
          project: { id: CORE.id, name: CORE.name, slug: CORE.slug },
          description: "Assays",
          types: [REQUEST.name],
          available: true,
          unavailable_reason: null,
        },
      ]),
    });
    const made = entity({
      id: REQ_ID,
      hrid: "REQ-000001",
      title: "Purity of the ABL1 lysates",
      type: REQUEST.name,
      values: { title: "Purity of the ABL1 lysates", tubes: [] },
    });
    let sent = 0;
    answer("POST /api/v1/entities", () => {
      sent += 1;
      return sent === 1
        ? problem(503, "unavailable", "Iki didn’t answer in time. Try again.")
        : respond(201, { ...made, reused: true, registered: false });
    });
    answer("GET /api/v1/entities/REQ-000001", made);
    answer("GET /api/v1/entities/REQ-000001/provenance", {});
    answer("GET /api/v1/entities/REQ-000001/projects", page([]));
    const { user, router } = await renderApp("/entities/NBK-000001/");
    await user.click(
      await screen.findByRole("button", { name: "Bench work: Run the purity assay" }),
    );
    await user.click(await screen.findByRole("menuitem", { name: "Send samples to a service…" }));
    expect(
      await screen.findByRole("heading", {
        level: 2,
        name: "Send samples to a service: new request",
      }),
    ).toBeInTheDocument();
    expect(await screen.findByRole("note")).toHaveTextContent(
      "For the step “Run the purity assay” in NBK-000001.",
    );
    // The one service ready to take it is chosen.
    expect(await screen.findByRole("radio", { name: /^Protein Core/ })).toBeChecked();
    await user.type(screen.getByRole("textbox", { name: /^Title/ }), "Purity of the ABL1 lysates");
    await user.click(screen.getByRole("button", { name: "Send to Protein Core" }));
    expect(await screen.findByText(/didn’t answer in time/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Send to Protein Core" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/REQ-000001/");
    });
    expect(await screen.findByText("Sent REQ-000001 to Protein Core.")).toBeInTheDocument();
    const [first, second] = calls("POST", "/api/v1/entities").map(
      (c) => c.body as Record<string, unknown>,
    );
    const key = calls("POST", "/api/v1/entities")[0]?.headers.get("Idempotency-Key");
    expect(calls("POST", "/api/v1/entities")[1]?.headers.get("Idempotency-Key")).toBe(key);
    expect(key).toMatch(/^[0-9a-f-]{36}$/);
    expect(first).toMatchObject({
      type: REQUEST.name,
      project: KINASE.id,
      values: { title: "Purity of the ABL1 lysates" },
      step: { entry: "NBK-000001", block_id: ASSAY },
      send_to: CORE.id,
    });
    // The same key both times: Iki makes and sends the request once.
    expect(second).toEqual(first);
  });
});
