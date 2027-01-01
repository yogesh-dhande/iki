/**
 * Creating, editing, archiving and restoring entities, against a fake API:
 * what people see, and the calls each action makes.
 */

import type { Schemas } from "@ikisci/sdk";
import { focusManager } from "@tanstack/react-query";
import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  entity,
  field,
  KINASE,
  moreAction,
  moreActions,
  nth,
  PROTEIN,
  PROTEIN_ID,
  renderApp,
  STRUCTURE,
} from "./entity-fixtures";
import {
  answer,
  calls,
  CLEAN_SCAN,
  MAIN_REGISTRY,
  page,
  problem,
  respond,
  signedIn,
  stale,
  type Sent,
} from "./test-server";
import { timing } from "./uploads";

const SAMPLE_ID = "00000000-0000-7000-8000-00000000a001";

const SAMPLE: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "lab.Sample",
  plugin: "acme/lab",
  label: "Sample",
  label_plural: "Samples",
  description: null,
  hrid_prefix: "SMP",
  identity: [],
  values_schema: {
    properties: {
      name: { type: "string", minLength: 1, maxLength: 50, title: "Name" },
      code: { type: "string", minLength: 1, title: "Code", "x-iki-immutable": true },
      count: { anyOf: [{ type: "integer", minimum: 0 }, { type: "null" }], title: "Count" },
      volume: { anyOf: [{ type: "number" }, { type: "null" }], title: "Volume" },
      kind: {
        anyOf: [{ type: "string", enum: ["blood", "tissue"] }, { type: "null" }],
        default: "blood",
      },
      source: { anyOf: [{ type: "string", format: "uuid" }, { type: "null" }] },
      aliases: { type: "array", items: { type: "string" } },
    },
  },
  fields: [
    field({ name: "name", label: "Name", type: "string", required: true }),
    field({
      name: "code",
      label: "Code",
      type: "string",
      required: true,
      immutable: true,
      unique: true,
    }),
    field({ name: "count", label: "Count", type: "int" }),
    field({
      name: "volume",
      label: "Volume",
      type: "quantity",
      unit: "mL",
      unit_symbol: "mL",
      input_units: [
        { code: "mL", symbol: "mL" },
        { code: "L", symbol: "L" },
        { code: "uL", symbol: "μL" },
      ],
    }),
    field({ name: "kind", label: "Kind", type: "enum", values: ["blood", "tissue"] }),
    field({ name: "source", label: "Source", type: "ref", to: ["iki/protein.Protein"] }),
    field({ name: "aliases", label: "Aliases", type: "list", items: "string" }),
    field({ name: "score", label: "Score", type: "float", computed: true }),
  ],
};

function sample(overrides: Partial<Schemas["EntityOut"]> = {}): Schemas["EntityOut"] {
  return entity({
    id: SAMPLE_ID,
    hrid: "SMP-000001",
    type: "lab.Sample",
    values: { name: "Plasma A", code: "P-1", count: 3, volume: 2, kind: "blood", aliases: [] },
    ...overrides,
  });
}

/** Approved, with its review signature given on the record's revision: pending. */
function pendingApproval(signer: string): Schemas["SignCan"] {
  return {
    field: "status",
    field_label: "Status",
    to: "approved",
    to_label: "Approved",
    reason: null,
    allowed: true,
    why_not: null,
    reversal: false,
    evidence: [],
    signatures: [
      {
        index: 0,
        meaning: "review",
        meaning_label: "Review",
        label: "Review",
        statement: "I reviewed this sample.",
        roles: [],
        role_labels: ["Reviewer"],
        given: {
          id: "00000000-0000-7000-8000-00000000e001",
          signer: { id: "00000000-0000-7000-8000-00000000a201", name: signer },
          signed_at: "2026-12-18T15:20:00Z",
          manifestation: `${signer}, 2026-12-18 15:20 UTC, Review`,
        },
        allowed: false,
        why_not: null,
        lapsed: null,
      },
    ],
  };
}

function onLab(): void {
  signedIn();
  answer("GET /api/v1/entity-types", page([PROTEIN, SAMPLE]));
  answer("GET /api/v1/projects", page([KINASE]));
}

describe("creating an entity", () => {
  it("fills in a form built from its type, and sends what was typed", async () => {
    onLab();
    answer("GET /api/v1/entities", (call: { query: URLSearchParams }) =>
      page(
        call.query.get("q") === "abl"
          ? [entity({ values: { name: "ABL1 kinase", sequence: "MKV" } })]
          : [],
      ),
    );
    answer(
      "POST /api/v1/entities",
      respond(201, { ...sample(), reused: false, registered: false }),
    );
    answer("GET /api/v1/entities/SMP-000001", sample());
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    const { user, router } = await renderApp(
      "/projects/kinase-atlas/entities/new/?type=lab.Sample",
    );
    expect(screen.getByRole("heading", { level: 2, name: "New sample" })).toBeInTheDocument();
    // Defaults come in; computed fields aren't typed in.
    expect(screen.getByRole("combobox", { name: /^Kind/ })).toHaveValue("blood");
    expect(screen.queryByRole("textbox", { name: /Score/ })).not.toBeInTheDocument();
    expect(screen.getByText("Actions set score: they aren’t typed in.")).toBeInTheDocument();

    await user.type(screen.getByRole("textbox", { name: "Name" }), " Plasma A ");
    await user.type(screen.getByRole("textbox", { name: "Code" }), "P-1");
    await user.type(screen.getByRole("textbox", { name: /^Volume/ }), "0.25");
    await user.selectOptions(screen.getByRole("combobox", { name: "Unit for Volume" }), "L");
    const source = screen.getByRole("combobox", { name: /^Source/ });
    await user.type(source, "abl");
    await user.click(await screen.findByRole("option", { name: /ABL1 kinase/ }));
    expect(source).toHaveValue("ABL1 kinase (PRT-000001)");
    await user.click(screen.getByRole("button", { name: "Add Aliases" }));
    await user.type(screen.getByRole("textbox", { name: "Aliases, item 1" }), "PA");
    await user.type(screen.getByRole("textbox", { name: /^Reason/ }), "Intake");
    await user.click(screen.getByRole("button", { name: "Create sample" }));

    await screen.findByRole("heading", { level: 1, name: /^Plasma A/ });
    expect(router.state.location.pathname).toBe("/entities/SMP-000001/");
    // Said once the record's page is up, which may be a moment after its heading.
    expect(await screen.findByText("Created SMP-000001.")).toBeInTheDocument();
    expect(calls("POST", "/api/v1/entities")[0]?.body).toEqual({
      type: "lab.Sample",
      project: KINASE.id,
      values: {
        name: "Plasma A",
        code: "P-1",
        volume: { value: 0.25, unit: "L" },
        kind: "blood",
        source: PROTEIN_ID,
        aliases: ["PA"],
      },
      reason: "Intake",
    });
    const searched = calls("GET", "/api/v1/entities").map((c) => c.query.get("type"));
    expect(new Set(searched)).toEqual(new Set(["iki/protein.Protein"]));
  });

  it("offers a list of choices' items the list's choices, and sends those chosen", async () => {
    signedIn();
    const assays = ["sec_purity", "intact_mass", "peptide_map", "endotoxin"];
    const typed: Schemas["EntityTypeOut"] = {
      ...SAMPLE,
      values_schema: {
        properties: {
          ...(SAMPLE.values_schema["properties"] as Record<string, unknown>),
          assays: { type: "array", items: { type: "string", enum: assays } },
        },
      },
      fields: [
        ...SAMPLE.fields,
        field({ name: "assays", label: "Assays", type: "list", items: "enum", values: assays }),
      ],
    };
    answer("GET /api/v1/entity-types", page([PROTEIN, typed]));
    answer("GET /api/v1/projects", page([KINASE]));
    answer(
      "POST /api/v1/entities",
      respond(201, { ...sample(), reused: false, registered: false }),
    );
    answer("GET /api/v1/entities/SMP-000001", sample());
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Plasma A");
    await user.type(screen.getByRole("textbox", { name: "Code" }), "P-1");
    await user.click(screen.getByRole("button", { name: "Add Assays" }));
    const item = screen.getByRole("combobox", { name: "Assays, item 1" });
    expect(
      within(item)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Not set", ...assays]);
    await user.selectOptions(item, "sec_purity");
    await user.type(screen.getByRole("textbox", { name: /^Reason/ }), "Release testing");
    await user.click(screen.getByRole("button", { name: "Create sample" }));
    await screen.findByRole("heading", { level: 1, name: /^Plasma A/ });
    expect(calls("POST", "/api/v1/entities")[0]?.body).toMatchObject({
      values: { assays: ["sec_purity"] },
    });
  });

  it("checks what it can before sending, and focuses the first problem", async () => {
    onLab();
    answer("GET /api/v1/entities", page([]));
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    await user.type(screen.getByRole("textbox", { name: /^Count/ }), "-2");
    await user.click(screen.getByRole("button", { name: "Create sample" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Check the highlighted fields.");
    const name = screen.getByRole("textbox", { name: "Name" });
    expect(name).toHaveAccessibleDescription("Enter name.");
    expect(screen.getByRole("textbox", { name: "Code" })).toHaveAccessibleDescription(
      /No two samples in a project have the same one\./,
    );
    expect(name).toHaveFocus();
    expect(screen.getByRole("textbox", { name: /^Count/ })).toHaveAccessibleDescription(
      "It must be at least 0.",
    );
    expect(calls("POST")).toEqual([]);
  });

  it("shows the API's answer next to the field it's about", async () => {
    onLab();
    answer("GET /api/v1/entities", page([]));
    answer(
      "POST /api/v1/entities",
      problem(422, "validation_failed", "Some values are invalid.", [
        { pointer: "#/values/code", detail: "is already used by SMP-000002." },
      ]),
    );
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    await user.type(screen.getByRole("textbox", { name: "Name" }), "B");
    await user.type(screen.getByRole("textbox", { name: "Code" }), "P-2");
    await user.click(screen.getByRole("button", { name: "Create sample" }));
    const code = screen.getByRole("textbox", { name: "Code" });
    await waitFor(() => {
      expect(code).toHaveAccessibleDescription(/is already used by SMP-000002\./);
    });
    expect(code).toHaveFocus();
  });

  describe("of a type with an identity (ADR 0115)", () => {
    const ENTRY = {
      id: "00000000-0000-7000-8000-00000000e0e1",
      hrid: "PRT-000001",
      registry: MAIN_REGISTRY,
      revision: 1,
      superseded: null,
    };
    const record = (overrides: Partial<Schemas["EntityOut"]> = {}) =>
      entity({ entry: ENTRY, ...overrides });

    function onProtein(made: Record<string, unknown>, status = 201): void {
      onLab();
      answer("POST /api/v1/entities", respond(status, made));
      answer("GET /api/v1/entities/PRT-000001", record());
      answer(`GET /api/v1/entities/${PROTEIN_ID}/provenance`, {});
      answer(`GET /api/v1/entities/${PROTEIN_ID}/projects`, page([]));
      answer(`GET /api/v1/entries/${ENTRY.id}/revisions`, page([]));
    }

    async function create() {
      const rendered = await renderApp(
        "/projects/kinase-atlas/entities/new/?type=iki/protein.Protein",
      );
      const sequence = screen.getByRole("textbox", { name: /^Sequence/ });
      expect(sequence).toHaveAccessibleDescription(
        "It can be set once, and can’t change after. If this protein is registered in Main " +
          "already, Kinase Atlas gets its own record of it, with the same ID.",
      );
      expect(
        screen.getByText(/Registered in the Main registry, with one ID wherever it’s used\./),
      ).toBeInTheDocument();
      await rendered.user.type(sequence, "MLEICLKLVG");
      await rendered.user.click(screen.getByRole("button", { name: "Create protein" }));
      await screen.findByRole("heading", { level: 1, name: /^ABL1 kinase/ });
      return rendered;
    }

    it("registers a new entry, and lands on the project's record of it", async () => {
      onProtein({ ...record(), reused: false, registered: true });
      const { router } = await create();
      expect(router.state.location.pathname).toBe("/entities/PRT-000001/");
      expect(router.state.location.search).toEqual({ project: "kinase-atlas" });
      expect(
        screen.getByText(
          "Registered PRT-000001, a new entry in the Main registry. This is Kinase Atlas’s record of it.",
        ),
      ).toBeInTheDocument();
      expect(calls("POST", "/api/v1/entities")[0]?.body).toEqual({
        type: "iki/protein.Protein",
        project: KINASE.id,
        values: { sequence: "MLEICLKLVG" },
        reason: "",
      });
      // The page read that project's record of it.
      expect(calls("GET", "/api/v1/entities/PRT-000001/page")[0]?.query.get("project")).toBe(
        KINASE.id,
      );
    });

    it("says when the identity was registered already, and the project has its own record now", async () => {
      onProtein({ ...record(), reused: false, registered: false });
      await create();
      const said = screen.getByText(
        "PRT-000001 was registered already, so Kinase Atlas now has its own record of it.",
      );
      // Nothing about who else has it.
      expect(said.textContent).not.toMatch(/project(s)? (that|which)|also in/i);
    });

    it("opens the record the project had, as it is, and says when it's archived", async () => {
      onProtein({ ...record({ archived: true }), reused: true, registered: false }, 200);
      await create();
      expect(
        screen.getByText(
          "Kinase Atlas has PRT-000001 already, so it’s opened as it is. It’s archived: restore it to change it.",
        ),
      ).toBeInTheDocument();
    });

    it("asks nothing more of a type without an identity", async () => {
      onLab();
      const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
      expect(screen.getByText(/In Kinase Atlas: its members can read it/)).toBeInTheDocument();
      expect(screen.getByRole("textbox", { name: "Name" })).not.toHaveAccessibleDescription(
        /registered/,
      );
      await user.click(screen.getByRole("button", { name: "Create sample" }));
      expect(calls("POST")).toEqual([]);
    });
  });

  it("asks for a type first when none is given, found by name and said in a line", async () => {
    signedIn();
    answer(
      "GET /api/v1/entity-types",
      page([
        PROTEIN,
        {
          ...SAMPLE,
          description:
            "A portion drawn from one tube for identified work. Each kind is a procedure.",
        },
      ]),
    );
    answer("GET /api/v1/projects", page([KINASE]));
    const { user, router } = await renderApp("/projects/kinase-atlas/entities/new/");
    // None is chosen for them: Continue asks for one.
    const type = screen.getByRole("combobox", { name: "Type" });
    expect(type).toHaveValue("");
    expect(type).toHaveAccessibleDescription(
      "Choose a type. Start typing its name, such as “sample”, to find it.",
    );
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("Choose a type.")).toBeInTheDocument();
    expect(router.state.location.search).toEqual({});

    await user.type(type, "samp");
    const listed = await screen.findAllByRole("option");
    expect(listed.map((o) => o.textContent)).toEqual(["Sample"]);
    await user.click(nth(listed, 0));
    // The chosen type's description, in a line.
    expect(type).toHaveAccessibleDescription("A portion drawn from one tube for identified work.");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByRole("heading", { level: 2, name: "New sample" });
    expect(router.state.location.search).toEqual({ type: "lab.Sample" });
    // Continue has gone: the form's first field has its focus.
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveFocus();
  });

  it("says before a save what a rule needs of fields left empty, and marks none optional", async () => {
    const rule = {
      plugin: "acme/lab",
      description: null,
      kind: "check" as const,
      when: null,
      review_required: null,
      unique: [],
      no_overlap: null,
      while: null,
    };
    const ALIQUOT: Schemas["EntityTypeOut"] = {
      ...SAMPLE,
      name: "lab.Aliquot",
      label: "Aliquot",
      label_plural: "Aliquots",
      values_schema: {},
      fields: [
        field({ name: "purpose", label: "Purpose", type: "ref", to: ["iki/core.Entity"] }),
        field({ name: "run", label: "Run", type: "string" }),
        field({ name: "notes", label: "Notes", type: "text" }),
      ],
      rule_variables: null,
      rules: [
        {
          ...rule,
          name: "identified_work",
          label: "Identified work",
          check: "(record.purpose != null) != (record.run != null)",
          message: "Identify the work with either a record or a run.",
          fields: ["purpose", "run"],
          reads: ["purpose", "run"],
          needs_a_value: true,
        },
        {
          ...rule,
          name: "short_notes",
          label: "Short notes",
          check: "size(record.notes) < 500",
          message: "Keep the notes short.",
          fields: ["notes"],
          reads: ["notes"],
          needs_a_value: false,
        },
      ],
    };
    signedIn();
    answer("GET /api/v1/entity-types", page([PROTEIN, ALIQUOT]));
    answer("GET /api/v1/projects", page([KINASE]));
    await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Aliquot");
    await screen.findByRole("heading", { level: 2, name: "New aliquot" });
    // Either may be left empty when the other is given, so neither is marked optional; the
    // rule is said once, under the first, before anything is typed.
    const purpose = screen.getByRole("combobox", { name: "Purpose" });
    expect(purpose).toHaveAccessibleDescription("Identify the work with either a record or a run.");
    expect(purpose).not.toHaveAttribute("aria-required", "true");
    const run = screen.getByRole("textbox", { name: "Run" });
    expect(run).not.toHaveAccessibleDescription(/Identify the work/);
    // A rule only on what's given leaves its field optional, and says nothing before.
    const notes = screen.getByRole("textbox", { name: /^Notes/ });
    expect(notes).toHaveAccessibleName("Notes(optional)");
    expect(notes).not.toHaveAccessibleDescription(/short/);
  });

  it("is offered from the project's grid to its Editors", async () => {
    onLab();
    answer("GET /api/v1/entities", page([]));
    await renderApp("/projects/kinase-atlas/entities/?type=lab.Sample");
    expect(await screen.findByRole("link", { name: "New sample" })).toHaveAttribute(
      "href",
      "/projects/kinase-atlas/entities/new/?type=lab.Sample",
    );
  });
});

describe("choosing a reference as it's typed", () => {
  const protein = (n: number, name: string) =>
    entity({
      id: `00000000-0000-7000-8000-0000000b000${String(n)}`,
      hrid: `PRT-00000${String(n)}`,
      values: { name },
    });
  const ABL1 = protein(1, "ABL1 kinase");
  const ABL2 = protein(2, "ABL2 kinase");
  const EGFR = protein(3, "EGFR kinase");
  const ALL = [ABL1, ABL2, EGFR];

  /** Each search, but the first, is answered only when let go: `release(q)` sends what
   * matches `q` (the project's records, and every project's), whenever the test says, in
   * whatever order. */
  function holdSearches(): (q: string) => Promise<void> {
    const waiting = new Map<string, (() => void)[]>();
    answer("GET /api/v1/entities", (call: Sent) => {
      const q = call.query.get("q") ?? "";
      if (!q) return page(ALL);
      return new Promise((resolve) => {
        const held = waiting.get(q) ?? [];
        held.push(() => {
          resolve(page(ALL.filter((e) => e.title.toLowerCase().includes(q.toLowerCase()))));
        });
        waiting.set(q, held);
      });
    });
    return async (q: string) => {
      await waitFor(() => {
        expect(waiting.get(q)).toHaveLength(2);
      });
      await act(async () => {
        for (const go of waiting.get(q) ?? []) go();
        await Promise.resolve();
      });
    };
  }

  async function openSource() {
    onLab();
    const release = holdSearches();
    const rendered = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    const source = screen.getByRole("combobox", { name: /^Source/ });
    await rendered.user.click(source);
    await screen.findByRole("option", { name: /EGFR kinase/ });
    return { ...rendered, source, release };
  }

  const shownText = () => screen.queryAllByRole("option").map((o) => o.textContent);

  it("says when more records match than it lists, till what's typed narrows them", async () => {
    onLab();
    const many = Array.from({ length: 45 }, (_, i) =>
      entity({
        id: `00000000-0000-7000-8000-0000000c${String(i + 1).padStart(4, "0")}`,
        hrid: `PRT-${String(i + 1).padStart(6, "0")}`,
        values: { name: `Kinase ${String(i + 1)}` },
      }),
    );
    answer("GET /api/v1/entities", (call: Sent) => {
      const q = (call.query.get("q") ?? "").toLowerCase();
      const limit = Number(call.query.get("limit"));
      const found = many.filter((e) => !q || e.title.toLowerCase().includes(q));
      const next = found.length > limit ? String(limit) : null;
      return { items: found.slice(0, limit), next_cursor: next };
    });
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    const source = screen.getByRole("combobox", { name: /^Source/ });
    await user.click(source);
    await screen.findByRole("option", { name: /PRT-000020/ });
    expect(screen.getAllByRole("option")).toHaveLength(20);
    expect(screen.getByText("Showing the first 20. Type to narrow them.")).toBeInTheDocument();
    await user.type(source, "kinase 4");
    await screen.findByRole("option", { name: /Kinase 45/ });
    expect(shownText()).toEqual([
      "Kinase 4 PRT-000004",
      ...Array.from({ length: 6 }, (_, i) => `Kinase ${String(40 + i)} PRT-0000${String(40 + i)}`),
    ]);
    expect(screen.queryByText(/Type to narrow them/)).not.toBeInTheDocument();
  });

  it("says whose each record is where two projects' records share an ID", async () => {
    onLab();
    // One registry entry's records in two projects, each named as its project names it.
    const theirs = entity({
      id: "00000000-0000-7000-8000-0000000b0009",
      hrid: "PRT-000009",
      values: { name: "pUC19" },
      owner_project: { id: "00000000-0000-7000-8000-0000000000p2", name: "Vectors", slug: "v" },
    });
    const mine = entity({
      id: "00000000-0000-7000-8000-0000000b0010",
      hrid: "PRT-000009",
      values: { name: "SYNPUC19CV" },
    });
    // The project's own records, then every project's the reader sees, oldest first.
    answer("GET /api/v1/entities", (call: Sent) =>
      page(call.query.get("project") ? [mine, EGFR] : [theirs, mine, EGFR]),
    );
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    const source = screen.getByRole("combobox", { name: /^Source/ });
    await user.click(source);
    // The project's first, then other projects', each part under its heading.
    const here = await screen.findByRole("group", { name: "In this project" });
    expect(
      within(here)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["SYNPUC19CV PRT-000009 · Kinase Atlas", "EGFR kinase PRT-000003"]);
    const elsewhere = screen.getByRole("group", { name: "In other projects" });
    expect(
      within(elsewhere)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["pUC19 PRT-000009 · Vectors"]);
    expect(calls("GET", "/api/v1/entities").some((c) => c.query.get("project") === KINASE.id)).toBe(
      true,
    );
    // Chosen, the box says whose it is beside its ID: what the form sends is plain.
    await user.click(within(elsewhere).getByRole("option"));
    expect(source).toHaveValue("pUC19 (PRT-000009 · Vectors)");
  });

  it("lists a project's records without headings when they're all it finds", async () => {
    onLab();
    answer("GET /api/v1/entities", page(ALL));
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    await user.click(screen.getByRole("combobox", { name: /^Source/ }));
    await screen.findByRole("option", { name: /EGFR kinase/ });
    expect(screen.queryByRole("group", { name: "In this project" })).not.toBeInTheDocument();
    expect(shownText()).toEqual([
      "ABL1 kinase PRT-000001",
      "ABL2 kinase PRT-000002",
      "EGFR kinase PRT-000003",
    ]);
  });

  /** The API's refusal of a text search too broad to run: how to narrow it, and no more. */
  const tooBroad = (narrow_by: "project" | "term") =>
    problem(422, "search_too_broad", "Unprocessable Content", undefined, { narrow_by });

  it("lists the project's records when a search is too broad across projects", async () => {
    onLab();
    // Every project's is refused; the project's own runs.
    answer("GET /api/v1/entities", (call: Sent) => {
      const q = (call.query.get("q") ?? "").toLowerCase();
      if (q && !call.query.get("project")) return tooBroad("project");
      return page(ALL.filter((e) => e.title.toLowerCase().includes(q)));
    });
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    const source = screen.getByRole("combobox", { name: /^Source/ });
    await user.click(source);
    await user.type(source, "kinase");
    const only =
      "Only this project’s records are listed. This search matches too much across projects.";
    expect(await screen.findByText(only)).toHaveAttribute("role", "status");
    expect(shownText()).toEqual([
      "ABL1 kinase PRT-000001",
      "ABL2 kinase PRT-000002",
      "EGFR kinase PRT-000003",
    ]);
    expect(source).toHaveValue("kinase");
    expect(source).toHaveFocus();
    await user.type(source, " zz");
    expect(
      await screen.findByText(
        "Nothing in this project matches. This search matches too much across projects.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
  });

  it("asks for a longer word when a search is too broad, keeping what was typed", async () => {
    onLab();
    answer("GET /api/v1/entities", (call: Sent) => {
      const q = (call.query.get("q") ?? "").toLowerCase();
      if (q && q.length < 3) return tooBroad("term");
      return page(ALL.filter((e) => e.title.toLowerCase().includes(q)));
    });
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    const source = screen.getByRole("combobox", { name: /^Source/ });
    await user.click(source);
    await screen.findByRole("option", { name: /EGFR kinase/ });
    await user.type(source, "ab");
    const refused = await screen.findByText(
      "This search is too broad. Enter a longer or more specific word.",
    );
    expect(refused).toHaveAttribute("role", "status");
    // None of the empty box's records stay listed, as if this search had found them.
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    expect(source).toHaveValue("ab");
    expect(source).toHaveFocus();
    await user.type(source, "l");
    await waitFor(() => {
      expect(shownText()).toEqual(["ABL1 kinase PRT-000001", "ABL2 kinase PRT-000002"]);
    });
    expect(screen.queryByText(/too broad/)).not.toBeInTheDocument();
  });

  it("says it couldn't search when a search fails otherwise", async () => {
    onLab();
    answer("GET /api/v1/entities", (call: Sent) =>
      call.query.get("q")
        ? problem(422, "search_too_slow", "This search took too long. Narrow it.")
        : page(ALL),
    );
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    const source = screen.getByRole("combobox", { name: /^Source/ });
    await user.click(source);
    await user.type(source, "abl");
    expect(await screen.findByText("Couldn’t search. Try again in a moment.")).toBeInTheDocument();
    expect(screen.queryByText(/too broad|too much/)).not.toBeInTheDocument();
  });

  it("says it's searching until what's typed is answered, never listing another search's", async () => {
    const { user, source, release } = await openSource();
    await user.type(source, "abl");
    // What the empty box found (EGFR among it) would move under the pointer when "abl"'s
    // answer came: none of it shows.
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    // Said politely, as a status: focus stays in the box.
    expect(screen.getByText("Searching…")).toHaveAttribute("role", "status");
    expect(source).toHaveFocus();
    await release("abl");
    await waitFor(() => {
      expect(shownText()).toEqual(["ABL1 kinase PRT-000001", "ABL2 kinase PRT-000002"]);
    });
    expect(screen.queryByText("Searching…")).not.toBeInTheDocument();
  });

  it("never lets an answer to earlier text replace the answer to what's typed", async () => {
    const { user, source, release } = await openSource();
    await user.type(source, "abl");
    // "ab" was asked for on the way; its answer comes while "abl"'s is still on its way.
    await release("ab");
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    expect(screen.getByText("Searching…")).toBeInTheDocument();
    await release("abl");
    await waitFor(() => {
      expect(shownText()).toEqual(["ABL1 kinase PRT-000001", "ABL2 kinase PRT-000002"]);
    });
    const shown = screen.getAllByRole("option");
    // "a"'s comes last of all, and lists EGFR too: it changes nothing, not even an element.
    await release("a");
    expect(screen.getAllByRole("option")).toEqual(shown);
  });

  it("chooses the record clicked once the answer is in, and that's the one sent", async () => {
    const { user, source, release } = await openSource();
    answer(
      "POST /api/v1/entities",
      respond(201, { ...sample(), reused: false, registered: false }),
    );
    answer("GET /api/v1/entities/SMP-000001", sample());
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    await user.type(source, "abl");
    await release("abl");
    await user.click(await screen.findByRole("option", { name: /ABL2 kinase/ }));
    expect(source).toHaveValue("ABL2 kinase (PRT-000002)");
    await user.type(screen.getByRole("textbox", { name: "Name" }), "Plasma A");
    await user.type(screen.getByRole("textbox", { name: "Code" }), "P-1");
    await user.click(screen.getByRole("button", { name: "Create sample" }));
    await screen.findByText("Created SMP-000001.");
    expect(
      (calls("POST", "/api/v1/entities")[0]?.body as { values: { source: string } }).values.source,
    ).toBe(ABL2.id);
  });

  it("closes the list on Escape, keeping what's typed, then clears it on Escape again", async () => {
    const { user, source, release } = await openSource();
    await user.type(source, "abl");
    await release("abl");
    expect(await screen.findByRole("option", { name: /ABL1 kinase/ })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    // Closed, and it stays closed: the text in the box doesn't open it again.
    expect(source).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(source).toHaveValue("abl");
    expect(source).toHaveFocus();
    // Nothing was chosen, so there's nothing to put back: the box is cleared.
    await user.keyboard("{Escape}");
    expect(source).toHaveValue("");
    expect(source).toHaveAttribute("aria-expanded", "false");
    // Typing opens it again.
    await user.type(source, "abl");
    expect(source).toHaveAttribute("aria-expanded", "true");
  });

  it("puts back the chosen record on Escape, or on leaving the box", async () => {
    const { user, source, release } = await openSource();
    await user.type(source, "abl2");
    await release("abl2");
    await user.click(await screen.findByRole("option", { name: /ABL2 kinase/ }));
    expect(source).toHaveValue("ABL2 kinase (PRT-000002)");
    await user.type(source, "egf", {
      initialSelectionStart: 0,
      initialSelectionEnd: "ABL2 kinase (PRT-000002)".length,
    });
    await user.keyboard("{Escape}");
    expect(source).toHaveAttribute("aria-expanded", "false");
    expect(source).toHaveValue("egf");
    await user.keyboard("{Escape}");
    expect(source).toHaveValue("ABL2 kinase (PRT-000002)");
    expect(source).toHaveAttribute("aria-expanded", "false");

    await user.type(source, "egf", {
      initialSelectionStart: 0,
      initialSelectionEnd: "ABL2 kinase (PRT-000002)".length,
    });
    await user.tab();
    expect(source).toHaveValue("ABL2 kinase (PRT-000002)");
    expect(source).toHaveAttribute("aria-expanded", "false");
  });

  it("clears typed text that chose nothing when the box is left", async () => {
    const { user, source, release } = await openSource();
    await user.type(source, "abl");
    await release("abl");
    await user.tab();
    expect(source).toHaveValue("");
    expect(source).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("keeps the chosen record first, where it is, as answers come", async () => {
    const { user, source, release } = await openSource();
    await user.type(source, "abl2");
    await release("abl2");
    await user.click(await screen.findByRole("option", { name: /ABL2 kinase/ }));
    // Typed over: the chosen one stays listed, alone, until "kinase" is answered.
    await user.type(source, "kinase", {
      initialSelectionStart: 0,
      initialSelectionEnd: "ABL2 kinase (PRT-000002)".length,
    });
    expect(shownText()).toEqual(["ABL2 kinase PRT-000002"]);
    expect(screen.getByText("Searching…")).toBeInTheDocument();
    const chosen = screen.getByRole("option");
    await release("kinase");
    await waitFor(() => {
      expect(shownText()).toEqual([
        "ABL2 kinase PRT-000002",
        "ABL1 kinase PRT-000001",
        "EGFR kinase PRT-000003",
      ]);
    });
    expect(screen.getAllByRole("option")[0]).toBe(chosen);
  });
});

describe("editing an entity", () => {
  function onSample(current = sample()): void {
    onLab();
    answer("GET /api/v1/entities/SMP-000001", current);
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    answer("GET /api/v1/entities", page([]));
  }

  it("sends only what changed, with the revision it started from", async () => {
    onSample();
    answer("PATCH /api/v1/entities/" + SAMPLE_ID, sample({ revision: 3 }));
    const { user, router } = await renderApp("/entities/SMP-000001/edit/");
    expect(screen.getByRole("heading", { level: 1, name: "Edit Plasma A" })).toBeInTheDocument();
    const code = screen.getByRole("textbox", { name: "Code" });
    expect(code).toBeDisabled();
    expect(code).toHaveAccessibleDescription(
      "Set once: it can’t change. No two samples in a project have the same one.",
    );
    const name = screen.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Plasma B");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved revision 3 of SMP-000001.");
    expect(router.state.location.pathname).toBe("/entities/SMP-000001/");
    const sent = calls("PATCH")[0];
    expect(sent?.body).toEqual({ values: { name: "Plasma B" }, reason: "" });
    expect(sent?.headers.get("If-Match")).toBe('"2"');
  });

  it("asks before leaving with changes unsaved, and keeps them to stay", async () => {
    onSample();
    const { user, router } = await renderApp("/entities/SMP-000001/edit/");
    const name = screen.getByRole("textbox", { name: "Name" });
    await user.type(name, " B");
    await user.click(screen.getByRole("link", { name: "Cancel" }));
    let dialog = await screen.findByRole("alertdialog", { name: "Discard your changes?" });
    expect(dialog).toHaveTextContent(
      "Name has changes that aren’t saved. Discarding them leaves SMP-000001 as it is.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Keep editing" }));
    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });
    expect(router.state.location.pathname).toBe("/entities/SMP-000001/edit/");
    expect(name).toHaveValue("Plasma A B");
    await user.click(screen.getByRole("link", { name: "Cancel" }));
    dialog = await screen.findByRole("alertdialog", { name: "Discard your changes?" });
    await user.click(within(dialog).getByRole("button", { name: "Discard changes" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/SMP-000001/");
    });
    expect(calls("PATCH")).toEqual([]);
  });

  it("leaves without asking when nothing changed", async () => {
    onSample();
    const { user, router } = await renderApp("/entities/SMP-000001/edit/");
    await user.click(screen.getByRole("link", { name: "Cancel" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/SMP-000001/");
    });
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("keeps the reason on a value edit after an unlock", async () => {
    onSample(sample({ can: { ...sample().can, edit_reason_required: true } }));
    answer("PATCH /api/v1/entities/" + SAMPLE_ID, sample({ revision: 3 }));
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    await user.type(screen.getByRole("textbox", { name: "Name" }), " corrected");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByText("Give a reason for this correction.")).toBeInTheDocument();
    expect(calls("PATCH")).toEqual([]);
    await user.type(screen.getByRole("textbox", { name: /^Reason/ }), "Correct the sample label");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved revision 3 of SMP-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({
      values: { name: "Plasma A corrected" },
      reason: "Correct the sample label",
    });
  });

  describe("of a regulated record (ADR 0392)", () => {
    const regulated = (values: Record<string, unknown> = sample().values) =>
      sample({ values, can: { ...sample().can, correction_reason_required: true } });

    it("asks why a saved value changes, on the Reason field, and sends it", async () => {
      onSample(regulated());
      answer("PATCH /api/v1/entities/" + SAMPLE_ID, sample({ revision: 3 }));
      const { user } = await renderApp("/entities/SMP-000001/edit/");
      const reason = screen.getByRole("textbox", { name: /^Reason/ });
      // Optional until a saved value changes.
      expect(reason).not.toBeRequired();
      const count = screen.getByRole("textbox", { name: /^Count/ });
      await user.clear(count);
      await user.type(count, "4");
      expect(reason).toBeRequired();
      expect(reason).toHaveAccessibleDescription(
        "Changing a saved value on a regulated record needs a reason. It’s kept in its history.",
      );
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => {
        expect(reason).toHaveFocus();
      });
      expect(reason).toHaveAttribute("aria-invalid", "true");
      expect(screen.getByText("Give a reason for changing a saved value.")).toBeInTheDocument();
      expect(calls("PATCH")).toEqual([]);
      await user.type(reason, "Recounted: one vial was empty");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await screen.findByText("Saved revision 3 of SMP-000001.");
      expect(calls("PATCH")[0]?.body).toEqual({
        values: { count: 4 },
        reason: "Recounted: one vial was empty",
      });
    });

    it("counts zero as a saved value, and asks why it's cleared", async () => {
      onSample(regulated({ ...sample().values, count: 0 }));
      const { user } = await renderApp("/entities/SMP-000001/edit/");
      await user.clear(screen.getByRole("textbox", { name: /^Count/ }));
      expect(screen.getByRole("textbox", { name: /^Reason/ })).toBeRequired();
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      expect(
        await screen.findByText("Give a reason for changing a saved value."),
      ).toBeInTheDocument();
      expect(calls("PATCH")).toEqual([]);
    });

    it("fills an empty field without asking why", async () => {
      onSample(regulated({ ...sample().values, volume: null }));
      answer("PATCH /api/v1/entities/" + SAMPLE_ID, sample({ revision: 3 }));
      const { user } = await renderApp("/entities/SMP-000001/edit/");
      await user.type(screen.getByRole("textbox", { name: /^Volume/ }), "1.5");
      expect(screen.getByRole("textbox", { name: /^Reason/ })).not.toBeRequired();
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await screen.findByText("Saved revision 3 of SMP-000001.");
      expect(calls("PATCH")[0]?.body).toMatchObject({ reason: "" });
    });
  });

  describe("a list on a regulated record (ADR 0392)", () => {
    const HELP =
      "Changing a saved value on a regulated record needs a reason. It’s kept in its history.";
    const listed = (values: Record<string, unknown>, can: Partial<Schemas["EntityCan"]> = {}) =>
      sample({
        values: { ...sample().values, ...values },
        can: { ...sample().can, correction_reason_required: true, ...can },
      });

    it("takes an added item without asking why", async () => {
      onSample(listed({ aliases: ["PA", "P-01"] }));
      answer("PATCH /api/v1/entities/" + SAMPLE_ID, sample({ revision: 3 }));
      const { user } = await renderApp("/entities/SMP-000001/edit/");
      await user.click(screen.getByRole("button", { name: "Add Aliases" }));
      await user.type(screen.getByRole("textbox", { name: "Aliases, item 3" }), "Pool A");
      expect(screen.getByRole("textbox", { name: /^Reason/ })).not.toBeRequired();
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await screen.findByText("Saved revision 3 of SMP-000001.");
      expect(calls("PATCH")[0]?.body).toEqual({
        values: { aliases: ["PA", "P-01", "Pool A"] },
        reason: "",
      });
    });

    it("asks why a saved item is removed or changed", async () => {
      onSample(listed({ aliases: ["PA", "P-01"] }));
      answer("PATCH /api/v1/entities/" + SAMPLE_ID, sample({ revision: 3 }));
      const { user } = await renderApp("/entities/SMP-000001/edit/");
      const reason = screen.getByRole("textbox", { name: /^Reason/ });
      await user.click(screen.getByRole("button", { name: "Remove Aliases, item 1" }));
      await waitFor(() => {
        expect(screen.getByRole("textbox", { name: "Aliases, item 1" })).toHaveFocus();
      });
      expect(reason).toBeRequired();
      expect(reason).toHaveAccessibleDescription(HELP);
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => {
        expect(reason).toHaveFocus();
      });
      expect(screen.getByText("Give a reason for changing a saved value.")).toBeInTheDocument();
      expect(calls("PATCH")).toEqual([]);
      await user.type(reason, "PA is another donor’s label");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await screen.findByText("Saved revision 3 of SMP-000001.");
      expect(calls("PATCH")[0]?.body).toEqual({
        values: { aliases: ["P-01"] },
        reason: "PA is another donor’s label",
      });
    });

    it("stops asking once only additions are left, keeping what was typed and the focus", async () => {
      onSample(listed({ aliases: ["PA"] }));
      const { user } = await renderApp("/entities/SMP-000001/edit/");
      const reason = screen.getByRole("textbox", { name: /^Reason/ });
      await user.click(screen.getByRole("button", { name: "Add Aliases" }));
      await user.type(screen.getByRole("textbox", { name: "Aliases, item 2" }), "Pool A");
      const saved = screen.getByRole("textbox", { name: "Aliases, item 1" });
      await user.type(saved, "1");
      expect(reason).toBeRequired();
      await user.type(reason, "Misread label");
      await user.click(saved);
      await user.keyboard("{End}{Backspace}");
      expect(reason).not.toBeRequired();
      expect(saved).toHaveFocus();
      // The same field, not another in its place.
      expect(screen.getByRole("textbox", { name: /^Reason/ })).toBe(reason);
      expect(reason).toHaveValue("Misread label");
      await user.keyboard("2");
      expect(reason).toBeRequired();
      expect(reason).toHaveValue("Misread label");
      expect(saved).toHaveFocus();
    });

    it("still asks why another field’s saved value changes beside an addition", async () => {
      onSample(listed({ aliases: ["PA"] }));
      const { user } = await renderApp("/entities/SMP-000001/edit/");
      await user.click(screen.getByRole("button", { name: "Add Aliases" }));
      await user.type(screen.getByRole("textbox", { name: "Aliases, item 2" }), "Pool A");
      await user.type(screen.getByRole("textbox", { name: /^Count/ }), "0");
      expect(screen.getByRole("textbox", { name: /^Reason/ })).toBeRequired();
    });

    it("asks why an item is added where a pending signature lapses or its lock was lifted", async () => {
      onSample(
        listed(
          { aliases: ["PA"] },
          { edit_reason_required: true, sign: [pendingApproval("Dana Okafor")] },
        ),
      );
      const { user } = await renderApp("/entities/SMP-000001/edit/");
      await user.click(screen.getByRole("button", { name: "Add Aliases" }));
      await user.type(screen.getByRole("textbox", { name: "Aliases, item 2" }), "Pool A");
      expect(await screen.findByRole("alert")).toHaveTextContent(
        /^Saving lapses Dana Okafor’s signature for Approved\./,
      );
      expect(screen.getByRole("textbox", { name: /^Reason/ })).toBeRequired();
    });

    describe("of rows", () => {
      const ATTEMPTS = field({ name: "attempts", label: "Attempts", type: "list", items: "row" });
      const TESTED: Schemas["EntityTypeOut"] = {
        ...SAMPLE,
        values_schema: {
          properties: {
            ...(SAMPLE.values_schema["properties"] as Record<string, unknown>),
            attempts: {
              type: "array",
              items: { type: "object", properties: { purpose: { default: "reportable" } } },
            },
          },
        },
        fields: [
          ...SAMPLE.fields,
          {
            ...ATTEMPTS,
            row: {
              fields: [
                field({ name: "test", label: "Test", type: "string", required: true }),
                field({ name: "purpose", label: "Purpose", type: "string" }),
                field({
                  name: "volume",
                  label: "Volume used",
                  type: "quantity",
                  unit: "mL",
                  unit_symbol: "mL",
                  entered_unit_field: "volume_unit",
                  input_units: [
                    { code: "mL", symbol: "mL", scale: 1, offset: 0 },
                    { code: "uL", symbol: "μL", scale: 1000, offset: 0 },
                  ],
                }),
                field({
                  name: "volume_unit",
                  label: "Volume unit",
                  type: "string",
                  made_by: "quantity.units",
                }),
              ],
              identity: [],
              by: null,
              closed: false,
              roles: [],
            },
          },
        ],
      };
      const ASSAY = { test: "Assay", purpose: "reportable", volume: 0.0025, volume_unit: "uL" };

      function onTested(attempts: Record<string, unknown>[]): void {
        onSample(listed({ attempts }));
        answer("GET /api/v1/entity-types", page([PROTEIN, TESTED]));
        answer("PATCH /api/v1/entities/" + SAMPLE_ID, sample({ revision: 3 }));
      }

      it("takes an added row without asking why, even before it's complete", async () => {
        onTested([ASSAY]);
        const { user } = await renderApp("/entities/SMP-000001/edit/");
        const reason = screen.getByRole("textbox", { name: /^Reason/ });
        await user.click(await screen.findByRole("button", { name: "Add a row to Attempts" }));
        const row = screen.getByRole("group", { name: "Attempts, row 2" });
        await user.type(within(row).getByRole("textbox", { name: /^Volume used/ }), "1");
        // Its test isn't named yet, so it can't be saved, but nothing saved has changed.
        expect(reason).not.toBeRequired();
        await user.type(within(row).getByRole("textbox", { name: /^Test/ }), "Endotoxin");
        expect(reason).not.toBeRequired();
        await user.click(screen.getByRole("button", { name: "Save changes" }));
        await screen.findByText("Saved revision 3 of SMP-000001.");
        expect(calls("PATCH")[0]?.body).toMatchObject({ reason: "" });
      });

      it("asks why a saved row's field changes, and its unit", async () => {
        onTested([ASSAY]);
        const { user } = await renderApp("/entities/SMP-000001/edit/");
        const reason = screen.getByRole("textbox", { name: /^Reason/ });
        const row = await screen.findByRole("group", { name: "Attempts, row 1" });
        await user.selectOptions(within(row).getByRole("combobox", { name: /^Unit/ }), "mL");
        expect(reason).toBeRequired();
        await user.selectOptions(within(row).getByRole("combobox", { name: /^Unit/ }), "uL");
        expect(reason).not.toBeRequired();
        await user.type(within(row).getByRole("textbox", { name: /^Test/ }), " 2");
        expect(reason).toBeRequired();
      });

      it("asks why where saving would fill in a saved row's empty field with its default", async () => {
        onTested([{ ...ASSAY, purpose: null }]);
        const { user } = await renderApp("/entities/SMP-000001/edit/");
        await user.click(await screen.findByRole("button", { name: "Add a row to Attempts" }));
        const row = screen.getByRole("group", { name: "Attempts, row 2" });
        await user.type(within(row).getByRole("textbox", { name: /^Test/ }), "Endotoxin");
        expect(screen.getByRole("textbox", { name: /^Reason/ })).toBeRequired();
      });

      it("asks why where a saved quantity would be sent back rounded", async () => {
        onTested([{ ...ASSAY, volume: 0.00123456789012345 }]);
        const { user } = await renderApp("/entities/SMP-000001/edit/");
        await user.click(await screen.findByRole("button", { name: "Add a row to Attempts" }));
        const row = screen.getByRole("group", { name: "Attempts, row 2" });
        await user.type(within(row).getByRole("textbox", { name: /^Test/ }), "Endotoxin");
        expect(screen.getByRole("textbox", { name: /^Reason/ })).toBeRequired();
      });
    });
  });

  it("says a change lapses the signature given on its revision, and asks why", async () => {
    onSample(
      sample({
        can: {
          ...sample().can,
          edit_reason_required: true,
          sign: [pendingApproval("Dana Okafor")],
        },
      }),
    );
    answer("PATCH /api/v1/entities/" + SAMPLE_ID, sample({ revision: 3 }));
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    // Said once something changes, not before.
    expect(screen.queryByText(/lapses/)).not.toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Name" }), " (thawed)");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Saving lapses Dana Okafor’s signature for Approved. It was given on this revision, so it must be given again. Say why you’re making this change.",
    );
    const reason = screen.getByRole("textbox", { name: /^Reason/ });
    expect(reason).toBeRequired();
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAccessibleDescription(
      "Give a reason for this change. A pending signature will lapse. Why, for the record. It’s kept in the entity’s history.",
    );
    expect(calls("PATCH")).toEqual([]);
    await user.type(reason, "Thawed for the plate run");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved revision 3 of SMP-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({
      values: { name: "Plasma A (thawed)" },
      reason: "Thawed for the plate run",
    });
  });

  it("says Iki's refusal for want of a reason on the Reason field", async () => {
    // Someone signed after the form opened: Iki asks for the reason as it saves.
    onSample();
    answer(
      "PATCH /api/v1/entities/" + SAMPLE_ID,
      problem(422, "validation_failed", "Check the highlighted fields.", [
        {
          pointer: "#/reason",
          detail: "Give a reason for this change. A pending signature will lapse.",
        },
      ]),
    );
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    await user.type(screen.getByRole("textbox", { name: "Name" }), " B");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    const reason = await screen.findByRole("textbox", { name: "Reason" });
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAttribute("aria-invalid", "true");
    expect(reason).toBeRequired();
  });

  it("says so when nothing changed, without saving", async () => {
    onSample();
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Nothing to save: you haven’t changed anything.",
    );
    expect(calls("PATCH")).toEqual([]);
  });

  it("keeps both people's changes when someone else saved first", async () => {
    onSample();
    const theirs = sample({
      revision: 3,
      values: { ...sample().values, count: 9, name: "Plasma (theirs)" },
    });
    // Someone else saved first: Iki refuses the old revision, and the page reads theirs.
    answer("PATCH /api/v1/entities/" + SAMPLE_ID, (call: { headers: Headers }) => {
      if (call.headers.get("If-Match") !== '"2"') return sample({ revision: 4 });
      answer("GET /api/v1/entities/SMP-000001", theirs);
      return problem(412, "stale", "Someone changed it since you read it.");
    });
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    const name = screen.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Plasma B");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Someone else saved SMP-000001 while you were editing (it’s at revision 3 now)",
    );
    expect(alert).toHaveTextContent("Count now has its new value.");
    expect(alert).toHaveTextContent("You both changed Name: yours is kept.");
    expect(screen.getByRole("textbox", { name: /^Count/ })).toHaveValue("9");
    expect(name).toHaveValue("Plasma B");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved revision 4 of SMP-000001.");
    const last = calls("PATCH").at(-1);
    expect(last?.headers.get("If-Match")).toBe('"3"');
    expect(last?.body).toEqual({ values: { name: "Plasma B" }, reason: "" });
  });

  it("isn't offered to people who can't edit, who can't archive it either", async () => {
    onSample(
      sample({
        can: {
          edit: false,
          correct: false,
          edit_amount: false,
          draw: false,
          states: {},
          sign: [],
        },
      }),
    );
    const { user } = await renderApp("/entities/SMP-000001/");
    expect(screen.queryByRole("link", { name: "Edit" })).not.toBeInTheDocument();
    expect(await moreActions(user, "SMP-000001")).toEqual([
      "Export for inspection…",
      "Download audit trail (CSV)",
    ]);
  });

  it("isn't offered for an archived entity, which can only be restored", async () => {
    onSample(sample({ archived: true, archived_at: "2026-03-16T09:00:00Z" }));
    const { user } = await renderApp("/entities/SMP-000001/");
    expect(screen.queryByRole("link", { name: "Edit" })).not.toBeInTheDocument();
    expect(await moreActions(user, "SMP-000001")).toEqual([
      "Export for inspection…",
      "Download audit trail (CSV)",
      "Restore…",
    ]);
  });

  it("keeps a draft visible if someone releases the record before the save", async () => {
    onSample();
    const released = sample({
      revision: 4,
      locked: true,
      locked_by: ["review"],
      can: { ...sample().can, edit: false, correct: false },
    });
    answer("PATCH /api/v1/entities/" + SAMPLE_ID, () => {
      answer("GET /api/v1/entities/SMP-000001", released);
      return problem(412, "stale", "Someone changed it.");
    });
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    await user.type(screen.getByRole("textbox", { name: "Name" }), "B");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "SMP-000001 was locked while you were editing, so nothing can be saved.",
    );
    expect(screen.getByRole("alert")).toHaveTextContent("What you typed is still below, to copy.");
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue("Plasma AB");
    expect(screen.getByRole("button", { name: "Save changes" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(calls("PATCH")).toHaveLength(1);
  });

  it("says at once that it was locked, by whom, keeps what was typed, and sends nothing", async () => {
    onSample();
    const { user } = await renderApp("/entities/SMP-000001/edit/");
    const name = screen.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Plasma B");
    // A reviewer locks it; the tab coming back reads it again.
    answer(
      "GET /api/v1/entities/SMP-000001",
      sample({
        revision: 3,
        locked: true,
        locked_by: ["status"],
        can: { ...sample().can, edit: false, correct: false },
      }),
    );
    answer(`GET /api/v1/entities/SMP-000001/revisions/3`, {
      number: 3,
      kind: "state_changed",
      user: { id: "u2", name: "Ravi Iyer", email: "ravi@example.com" },
      created_at: new Date(Date.now() - 120_000).toISOString(),
      state: {
        field: { name: "status", label: "Status" },
        from: { name: "in_review", label: "In review" },
        to: { name: "reviewed", label: "Reviewed" },
        signatures: [],
      },
    });
    await act(async () => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
      await Promise.resolve();
    });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "SMP-000001 was locked while you were editing, so nothing can be saved.",
    );
    expect(await within(alert).findByText(/Ravi Iyer set its Status to Reviewed/)).toBeVisible();
    expect(name).toHaveValue("Plasma B");
    const save = screen.getByRole("button", { name: "Save changes" });
    expect(save).toHaveAttribute("aria-disabled", "true");
    await user.click(save);
    expect(calls("PATCH")).toEqual([]);
  });
});

describe("archiving and restoring", () => {
  it("asks why, then archives it with the revision on the page", async () => {
    onLab();
    answer("GET /api/v1/entities/SMP-000001", sample());
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    answer("PATCH /api/v1/entities/" + SAMPLE_ID, () => {
      const archived = sample({ revision: 3, archived: true, archived_at: "2026-03-16T09:00:00Z" });
      answer("GET /api/v1/entities/SMP-000001", archived);
      return archived;
    });
    const { user } = await renderApp("/entities/SMP-000001/");
    // Archiving is in its ⋯ menu (ADR 0176).
    await moreAction(user, "SMP-000001", "Archive…");
    const dialog = await screen.findByRole("alertdialog", { name: "Archive SMP-000001?" });
    await user.type(within(dialog).getByRole("textbox", { name: /Reason/ }), "Used up");
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    await screen.findByText("Archived SMP-000001.");
    const sent = calls("PATCH")[0];
    expect(sent?.body).toEqual({ archived: true, reason: "Used up" });
    expect(sent?.headers.get("If-Match")).toBe('"2"');
    expect(screen.queryByRole("link", { name: "Edit" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "More actions for SMP-000001" }));
    expect(await screen.findByRole("menuitem", { name: "Restore…" })).toBeInTheDocument();
  });

  it("asks why a regulated record is archived, then restored", async () => {
    const can = { ...sample().can, archive_reason_required: true };
    onLab();
    answer("GET /api/v1/entities/SMP-000001", sample({ can }));
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    const archived = sample({
      revision: 3,
      archived: true,
      archived_at: "2026-03-16T09:00:00Z",
      can,
    });
    answer("PATCH /api/v1/entities/" + SAMPLE_ID, () => {
      answer("GET /api/v1/entities/SMP-000001", archived);
      return archived;
    });
    const { user } = await renderApp("/entities/SMP-000001/");
    await moreAction(user, "SMP-000001", "Archive…");
    let dialog = await screen.findByRole("alertdialog", { name: "Archive SMP-000001?" });
    let reason = within(dialog).getByRole("textbox", { name: "Reason" });
    expect(reason).toBeRequired();
    expect(reason).toHaveAccessibleDescription(
      "Archiving a regulated record needs a reason. It’s kept in its history.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAttribute("aria-invalid", "true");
    expect(within(dialog).getByText("Give a reason for archiving it.")).toBeInTheDocument();
    expect(calls("PATCH")).toEqual([]);
    await user.type(reason, "Lot recalled: RC-2026-014");
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    await screen.findByText("Archived SMP-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({
      archived: true,
      reason: "Lot recalled: RC-2026-014",
    });

    answer("PATCH /api/v1/entities/" + SAMPLE_ID, sample({ revision: 4, can }));
    await moreAction(user, "SMP-000001", "Restore…");
    dialog = await screen.findByRole("dialog", { name: "Restore SMP-000001?" });
    reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await user.click(within(dialog).getByRole("button", { name: "Restore" }));
    expect(await within(dialog).findByText("Give a reason for restoring it.")).toBeInTheDocument();
    expect(calls("PATCH")).toHaveLength(1);
    await user.type(reason, "Recall closed: lot cleared");
    await user.click(within(dialog).getByRole("button", { name: "Restore" }));
    await screen.findByText("Restored SMP-000001.");
    expect(calls("PATCH")[1]?.body).toEqual({
      archived: false,
      reason: "Recall closed: lot cleared",
    });
  });

  it("says archiving lapses the signature given on its revision", async () => {
    onLab();
    answer(
      "GET /api/v1/entities/SMP-000001",
      sample({
        can: {
          ...sample().can,
          edit_reason_required: true,
          archive_reason_required: true,
          sign: [pendingApproval("Dana Okafor")],
        },
      }),
    );
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    const { user } = await renderApp("/entities/SMP-000001/");
    await moreAction(user, "SMP-000001", "Archive…");
    const dialog = await screen.findByRole("alertdialog", { name: "Archive SMP-000001?" });
    expect(dialog).toHaveTextContent(
      "Archiving it lapses Dana Okafor’s signature for Approved. It was given on this revision, so it must be given again.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    expect(
      await within(dialog).findByText(
        "Give a reason for archiving it. A pending signature will lapse.",
      ),
    ).toBeInTheDocument();
    expect(calls("PATCH")).toEqual([]);
  });

  it("says Iki's refusal for want of a reason on the Reason field", async () => {
    onLab();
    answer("GET /api/v1/entities/SMP-000001", sample());
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    answer(
      "PATCH /api/v1/entities/" + SAMPLE_ID,
      problem(422, "validation_failed", "Check the highlighted fields.", [
        { pointer: "#/reason", detail: "Give a reason for archiving or restoring this record." },
      ]),
    );
    const { user } = await renderApp("/entities/SMP-000001/");
    await moreAction(user, "SMP-000001", "Archive…");
    const dialog = await screen.findByRole("alertdialog", { name: "Archive SMP-000001?" });
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    const reason = await within(dialog).findByRole("textbox", { name: "Reason" });
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAttribute("aria-invalid", "true");
    expect(
      within(dialog).getByText("Give a reason for archiving or restoring this record."),
    ).toBeInTheDocument();
  });

  it("says when someone else changed it first, reads it again, and tries with its new revision", async () => {
    onLab();
    answer("GET /api/v1/entities/SMP-000001", sample());
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    // Someone else renamed it while this dialog was open: Iki refuses the old revision.
    const theirs = sample({
      revision: 3,
      values: { ...sample().values, name: "Plasma A (spun down)" },
    });
    answer("PATCH /api/v1/entities/" + SAMPLE_ID, () => {
      answer("GET /api/v1/entities/SMP-000001", theirs);
      return stale(3);
    });
    const { user } = await renderApp("/entities/SMP-000001/");
    await moreAction(user, "SMP-000001", "Archive…");
    const dialog = await screen.findByRole("alertdialog", { name: "Archive SMP-000001?" });
    await user.type(within(dialog).getByRole("textbox", { name: /Reason/ }), "Used up");
    const reads = calls("GET", "/api/v1/entities/SMP-000001/page").length;
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Someone changed it while this was open. The page now shows their change: check it, then try again.",
    );
    // It's read again, so the page behind the dialog shows their change.
    expect(
      await screen.findByRole("heading", { level: 1, name: "Plasma A (spun down)", hidden: true }),
    ).toBeInTheDocument();
    expect(calls("GET", "/api/v1/entities/SMP-000001/page").length).toBeGreaterThan(reads);

    answer(
      "PATCH /api/v1/entities/" + SAMPLE_ID,
      sample({
        revision: 4,
        values: theirs.values,
        archived: true,
        archived_at: "2026-03-16T09:00:00Z",
      }),
    );
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    await screen.findByText("Archived SMP-000001.");
    const sent = calls("PATCH");
    expect(sent.map((call) => call.headers.get("If-Match"))).toEqual(['"2"', '"3"']);
    expect(sent.at(-1)?.body).toEqual({ archived: true, reason: "Used up" });
  });
});

describe("file fields", () => {
  const UPLOAD = "00000000-0000-7000-8000-0000000b0002";
  const MADE = "00000000-0000-7000-8000-0000000f0002";

  /** Storage accepts every part. */
  class Storage {
    static sent = 0;
    upload = { onprogress: null as ((event: { loaded: number }) => void) | null };
    onload: (() => void) | null = null;
    onloadend: (() => void) | null = null;
    onerror: (() => void) | null = null;
    status = 200;
    open(): void {
      /* the signed URL */
    }
    abort(): void {
      /* nothing in flight */
    }
    send(body: Blob): void {
      Storage.sent += body.size;
      setTimeout(() => {
        this.upload.onprogress?.({ loaded: body.size });
        this.onload?.();
        this.onloadend?.();
      }, 0);
    }
  }

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  /** A structure's form whose upload storage takes, and whose check `completed` answers:
   * at once, or once a test lets it go. */
  function onStructures(completed?: () => Promise<Response>) {
    vi.stubGlobal("XMLHttpRequest", Storage);
    Object.assign(timing, { retry: 1, poll: 1, maxPoll: 1 });
    signedIn();
    answer("GET /api/v1/entity-types", page([PROTEIN, STRUCTURE]));
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/entities", page([]));
    answer("GET /api/v1/files", page([]));
    const upload = {
      id: UPLOAD,
      project: KINASE.id,
      name: "1abc.pdb",
      media_type: "chemical/x-pdb",
      size: 12,
      sha256: "x".repeat(64),
      part_size: 64,
      part_count: 1,
      error: "",
      created_at: "2026-03-14T09:00:00Z",
      expires_at: "2026-03-15T09:00:00Z",
    };
    const made = {
      id: MADE,
      scan: CLEAN_SCAN,
      name: "1abc.pdb",
      media_type: "chemical/x-pdb",
      size: 12,
      sha256: "x".repeat(64),
      project: null,
      created_by: null,
      created_at: "2026-03-14T09:00:00Z",
      external: false,
    };
    answer(
      "POST /api/v1/uploads",
      respond(201, {
        ...upload,
        state: "pending",
        file: null,
        parts: [{ number: 1, size: 12, url: "https://storage.example/1" }],
      }),
    );
    const checking = respond(202, { ...upload, state: "checking", file: null });
    answer("POST /api/v1/uploads/" + UPLOAD + "/complete", completed ?? checking);
    answer("GET /api/v1/uploads/" + UPLOAD, { ...upload, state: "ready", file: made });
    answer(
      "POST /api/v1/entities",
      respond(201, {
        ...entity({ hrid: "PST-000001", type: "iki/protein.ProteinStructure", values: {} }),
        reused: false,
        registered: false,
      }),
    );
    answer(
      "GET /api/v1/entities/PST-000001",
      entity({ hrid: "PST-000001", type: "iki/protein.ProteinStructure", values: {} }),
    );
    answer("GET /api/v1/entities/PST-000001/provenance", {});
    answer("GET /api/v1/entities/PST-000001/projects", page([]));
  }

  it("uploads a file from this computer, and creates the entity with it", async () => {
    onStructures();
    const { user } = await renderApp(
      "/projects/kinase-atlas/entities/new/?type=iki/protein.ProteinStructure",
    );
    const structure = screen.getByRole("group", { name: "Structure" });
    await user.upload(
      within(structure).getByLabelText("Upload a file"),
      // As browsers give it: they don't know the type.
      new File(["ATOM 1 N ALA"], "1abc.pdb"),
    );
    // Once it's checked, it's the field's file.
    expect(await within(structure).findByRole("status")).toHaveTextContent("Chosen: 1abc.pdb");
    // The chooser gave way to the upload, then to the file: its Remove has the focus.
    await waitFor(() => {
      expect(within(structure).getByRole("button", { name: "Remove 1abc.pdb" })).toHaveFocus();
    });
    expect(Storage.sent).toBe(12);
    expect(calls("POST", "/api/v1/uploads")[0]?.body).toMatchObject({
      name: "1abc.pdb",
      media_type: "chemical/x-pdb",
    });
    await user.click(screen.getByRole("button", { name: "Create protein structure" }));
    await screen.findByText("Created PST-000001.");
    expect(calls("POST", "/api/v1/entities")[0]?.body).toMatchObject({
      values: { structure: MADE },
    });
  });

  it("waits for a file to finish uploading before it can be created, and says so", async () => {
    const release: (() => void)[] = [];
    const held = new Promise<void>((resolve) => release.push(resolve));
    onStructures(async () => {
      await held;
      return respond(202, {
        id: UPLOAD,
        project: KINASE.id,
        name: "1abc.pdb",
        media_type: "chemical/x-pdb",
        size: 12,
        sha256: "x".repeat(64),
        part_size: 64,
        part_count: 1,
        error: "",
        created_at: "2026-03-14T09:00:00Z",
        expires_at: "2026-03-15T09:00:00Z",
        state: "checking",
        file: null,
      });
    });
    const { user } = await renderApp(
      "/projects/kinase-atlas/entities/new/?type=iki/protein.ProteinStructure",
    );
    const structure = screen.getByRole("group", { name: "Structure" });
    await user.upload(
      within(structure).getByLabelText("Upload a file"),
      new File(["ATOM 1 N ALA"], "1abc.pdb"),
    );
    const create = screen.getByRole("button", { name: "Create protein structure" });
    await waitFor(() => {
      expect(create).toHaveAttribute("aria-disabled", "true");
    });
    expect(create).toHaveAccessibleDescription("Waiting for 1abc.pdb to finish uploading.");
    await user.click(create);
    expect(calls("POST", "/api/v1/entities")).toHaveLength(0);
    expect(screen.queryByText("Check the highlighted fields.")).not.toBeInTheDocument();

    release.forEach((go) => {
      go();
    });
    expect(
      await screen.findByText("1abc.pdb has uploaded: you can create the protein structure now."),
    ).toHaveAttribute("role", "status");
    expect(create).not.toHaveAttribute("aria-disabled");
    expect(create).not.toHaveAccessibleDescription();
    await user.click(create);
    await screen.findByText("Created PST-000001.");
  });

  it("uploads several files at once into a list of files, each checked", async () => {
    vi.stubGlobal("XMLHttpRequest", Storage);
    signedIn();
    const traces: typeof STRUCTURE = {
      ...STRUCTURE,
      fields: [field({ name: "traces", label: "Traces", type: "list", items: "file" })],
      values_schema: {
        properties: {
          traces: {
            type: "array",
            maxItems: 3,
            items: { type: "string", "x-iki-media-types": ["chemical/x-pdb"] },
          },
        },
      },
    };
    answer("GET /api/v1/entity-types", page([PROTEIN, traces]));
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/entities", page([]));
    answer("GET /api/v1/files", page([]));
    const upload = {
      id: UPLOAD,
      project: KINASE.id,
      name: "a.pdb",
      media_type: "chemical/x-pdb",
      size: 1,
      sha256: "x".repeat(64),
      part_size: 64,
      part_count: 1,
      error: "",
      created_at: "2026-03-14T09:00:00Z",
      expires_at: "2026-03-15T09:00:00Z",
    };
    const made = {
      ...upload,
      id: MADE,
      scan: CLEAN_SCAN,
      project: null,
      created_by: null,
      external: false,
    };
    // A new answer for each call: the files upload side by side.
    answer("POST /api/v1/uploads", () =>
      respond(201, {
        ...upload,
        state: "pending",
        file: null,
        parts: [{ number: 1, size: 1, url: "https://storage.example/1" }],
      }),
    );
    answer("POST /api/v1/uploads/" + UPLOAD + "/complete", () =>
      respond(202, { ...upload, state: "checking", file: null }),
    );
    answer("GET /api/v1/uploads/" + UPLOAD, { ...upload, state: "ready", file: made });
    await renderApp("/projects/kinase-atlas/entities/new/?type=iki/protein.ProteinStructure");
    const user = userEvent.setup({ applyAccept: false });
    const group = screen.getByRole("group", { name: /^Traces/ });
    const several = within(group).getByLabelText("Or upload several at once");
    expect(several).toHaveAttribute("multiple");
    await waitFor(() => {
      expect(several).toHaveAttribute("accept", "chemical/x-pdb,.pdb,.ent");
    });

    // More than the list takes: none are added.
    await user.upload(
      several,
      ["a", "b", "c", "d"].map((n) => new File(["x"], `${n}.pdb`)),
    );
    expect(
      within(group).getByText("Traces takes at most 3 files: choose up to 3 more."),
    ).toBeInTheDocument();
    expect(calls("POST", "/api/v1/uploads")).toEqual([]);

    // Three, one of a type the list doesn't take: two upload, one is refused.
    await user.upload(several, [
      new File(["x"], "a.pdb"),
      new File(["x"], "notes.txt", { type: "text/plain" }),
      new File(["x"], "c.pdb"),
    ]);
    expect(
      await within(group).findByText(
        "notes.txt is in plain-text format. Choose a file matching PDB (.pdb or .ent).",
      ),
    ).toBeInTheDocument();
    // Each file sent is one line, with Remove; the refused one's place is left to choose
    // again. What the list takes is said once, for the list.
    await waitFor(() => {
      expect(
        within(group)
          .getAllByRole("button", { name: /^Remove / })
          .map((b) => b.getAttribute("aria-label") ?? b.textContent),
        // The stand-in storage names every file it makes a.pdb.
      ).toEqual(["Remove a.pdb", "Remove Traces, item 2", "Remove a.pdb"]);
    });
    expect(
      within(group).getAllByRole("button", { name: "Or choose one already here" }),
    ).toHaveLength(1);
    expect(group).toHaveAccessibleDescription(
      "It takes PDB (.pdb or .ent) files. You can upload files up to 100 MiB.",
    );
    expect(within(group).getAllByText("It takes", { exact: false })).toHaveLength(1);
    expect(calls("POST", "/api/v1/uploads")).toHaveLength(2);
    expect(within(group).queryByText("Traces takes at most 3 files", { exact: false })).toBeNull();
  });

  it("uploads a protein .fasta as the protein FASTA its field takes", async () => {
    vi.stubGlobal("XMLHttpRequest", Storage);
    signedIn();
    const chains: typeof STRUCTURE = {
      ...STRUCTURE,
      values_schema: {
        properties: {
          structure: {
            type: "string",
            "x-iki-media-types": ["chemical/seq-aa-fasta", "text/plain"],
          },
        },
      },
    };
    answer("GET /api/v1/entity-types", page([PROTEIN, chains]));
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/entities", page([]));
    answer("GET /api/v1/files", page([]));
    answer("POST /api/v1/uploads", problem(503, "unavailable", "Storage is resting."));
    await renderApp("/projects/kinase-atlas/entities/new/?type=iki/protein.ProteinStructure");
    const structure = screen.getByRole("group", { name: "Structure" });
    await waitFor(() => {
      expect(structure).toHaveAccessibleDescription(
        "It takes protein FASTA (.fasta, .fa or .faa) or plain-text (.txt, .log, .aln, .a3m, .sto, .fasta or .fa) files. You can upload files up to 100 MiB.",
      );
    });
    const input = within(structure).getByLabelText("Upload a file");
    // The system's file chooser offers .fasta and .fa files too.
    expect(input).toHaveAttribute(
      "accept",
      "chemical/seq-aa-fasta,text/plain,.fasta,.fa,.faa,.txt,.log,.aln,.a3m,.sto",
    );
    // UniProt's human insulin, as UniProt names its download; browsers give no type.
    const insulin =
      ">sp|P01308|INS_HUMAN Insulin OS=Homo sapiens OX=9606 GN=INS PE=1 SV=1\n" +
      "MALWMRLLPLLALLALWGPDPAAAFVNQHLCGSHLVEALYLVCGERGFFYTPKTRREAEDLQVGQVELGGGPGAGSLQPLALEGSLQKRGIVEQCCTSICSLYQLENYCN\n";
    const user = userEvent.setup();
    await user.upload(input, new File([insulin], "P01308.fasta"));
    await waitFor(() => {
      expect(calls("POST", "/api/v1/uploads")[0]?.body).toMatchObject({
        name: "P01308.fasta",
        media_type: "chemical/seq-aa-fasta",
      });
    });
  });

  it("refuses a file its field doesn't take, before uploading it", async () => {
    signedIn();
    const strict: typeof STRUCTURE = {
      ...STRUCTURE,
      values_schema: {
        properties: {
          structure: {
            type: "string",
            "x-iki-media-types": ["chemical/x-pdb"],
            "x-iki-max-size": 1024,
          },
        },
      },
    };
    answer("GET /api/v1/entity-types", page([PROTEIN, strict]));
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/entities", page([]));
    answer("GET /api/v1/files", page([]));
    await renderApp("/projects/kinase-atlas/entities/new/?type=iki/protein.ProteinStructure");
    // As if the browser's file chooser let it through: some do, for "All files".
    const user = userEvent.setup({ applyAccept: false });
    const structure = screen.getByRole("group", { name: "Structure" });
    await waitFor(() => {
      expect(structure).toHaveAccessibleDescription(
        "It takes PDB (.pdb or .ent) files, up to 1.0 KiB.",
      );
    });
    const input = within(structure).getByLabelText("Upload a file");
    expect(input).toHaveAttribute("accept", "chemical/x-pdb,.pdb,.ent");
    await user.upload(input, new File(["x"], "notes.txt", { type: "text/plain" }));
    expect(
      await within(structure).findByText(
        "notes.txt is in plain-text format. Choose a file matching PDB (.pdb or .ent).",
      ),
    ).toBeInTheDocument();
    expect(calls("POST", "/api/v1/uploads")).toEqual([]);
  });
});

describe("a detached plugin's data", () => {
  const DETACHED: Schemas["EntityTypeOut"] = { ...SAMPLE, detached: true };
  const EXTENDED: Schemas["EntityTypeOut"] = {
    ...SAMPLE,
    fields: [
      ...SAMPLE.fields,
      field({
        name: "lims_id",
        label: "LIMS ID",
        type: "string",
        plugin: "acme/lims",
        detached: true,
      }),
    ],
  };

  it("says so on its entities, which can't be edited", async () => {
    signedIn();
    answer("GET /api/v1/entity-types", page([PROTEIN, DETACHED]));
    answer("GET /api/v1/projects", page([KINASE]));
    answer(
      "GET /api/v1/entities/SMP-000001",
      sample({
        can: {
          edit: false,
          correct: false,
          edit_amount: false,
          draw: false,
          states: {},
          sign: [],
        },
      }),
    );
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    answer("GET /api/v1/entities", page([]));
    const { user } = await renderApp("/entities/SMP-000001/");
    expect(await screen.findByRole("note")).toHaveTextContent(
      "This entity is from the acme/lab plugin, which is detached. Its values and history are kept " +
        "and can be read, but can’t change.",
    );
    expect(screen.getByText("Detached plugin")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Edit" })).not.toBeInTheDocument();
    expect(await moreActions(user, "SMP-000001")).not.toContain("Archive…");
  });

  it("isn't offered as a type to create", async () => {
    signedIn();
    answer("GET /api/v1/entity-types", page([PROTEIN, DETACHED]));
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/entities", page([]));
    const { user } = await renderApp("/projects/kinase-atlas/entities/new/");
    await user.click(screen.getByRole("combobox", { name: "Type" }));
    const options = await screen.findAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["Protein"]);
    // Nor does its table offer one: the page's New makes a record of a type that can be.
    cleanup();
    await renderApp("/projects/kinase-atlas/entities/?type=lab.Sample");
    await screen.findByRole("link", { name: "Download CSV" });
    expect(screen.queryByRole("link", { name: "New entity" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "New sample" })).not.toBeInTheDocument();
  });

  it("keeps an extension's values, out of the form", async () => {
    signedIn();
    answer("GET /api/v1/entity-types", page([PROTEIN, EXTENDED]));
    answer("GET /api/v1/projects", page([KINASE]));
    await renderApp("/projects/kinase-atlas/entities/new/?type=lab.Sample");
    expect(screen.queryByRole("textbox", { name: "LIMS ID" })).not.toBeInTheDocument();
    expect(
      screen.getByText(
        "LIMS ID is from the acme/lims plugin, which is detached: it keeps its value.",
      ),
    ).toBeInTheDocument();
  });
});

describe("a purged plugin's data", () => {
  it("names a purged entity it refers to", async () => {
    onLab();
    const purged = "00000000-0000-7000-8000-00000000d001";
    answer(
      "GET /api/v1/entities/SMP-000001",
      sample({
        values: { ...sample().values, source: purged },
        refs: {
          [purged]: {
            hrid: "DNA-000007",
            title: "DNA-000007",
            type: "iki/dna.DNASequence",
            archived: false,
            purged: true,
          },
        },
      }),
    );
    answer("GET /api/v1/entities/SMP-000001/provenance", {});
    answer("GET /api/v1/entities/SMP-000001/projects", page([]));
    answer("GET /api/v1/entities", page([]));
    await renderApp("/entities/SMP-000001/");
    const link = await screen.findByRole("link", { name: "DNA-000007" });
    expect(link.parentElement).toHaveTextContent("DNA-000007 (purged)");
  });

  it("shows what's left of one", async () => {
    onLab();
    answer("GET /api/v1/entities/DNA-000007", () =>
      problem(
        410,
        "purged",
        "DNA-000007 was purged on 2026-12-15, with the rest of the dna plugin’s data.",
        undefined,
        {
          entity: {
            hrid: "DNA-000007",
            type: "iki/dna.DNASequence",
            content_sha256: "ab".repeat(32),
          },
        },
      ),
    );
    await renderApp("/entities/DNA-000007/");
    expect(
      await screen.findByRole("heading", { level: 1, name: "DNA-000007 was purged" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "DNA-000007 was purged on 2026-12-15, with the rest of the dna plugin’s data.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("ab".repeat(32))).toBeInTheDocument();
  });
});

describe("times in an edit", () => {
  const EXPERIMENT_ID = "00000000-0000-7000-8000-00000000e001";
  const observedAt = field({
    name: "observed_at",
    label: "Observed at",
    type: "datetime",
    required: true,
  });
  const note = field({ name: "note", label: "Note", type: "text", required: true });
  const EXPERIMENT: Schemas["EntityTypeOut"] = {
    ...SAMPLE,
    name: "lab.Experiment",
    label: "Experiment",
    label_plural: "Experiments",
    hrid_prefix: "EXP",
    values_schema: {
      properties: {
        name: { type: "string", minLength: 1, title: "Name" },
        started_at: { anyOf: [{ type: "string", format: "date-time" }, { type: "null" }] },
        observations: {
          type: "array",
          items: {
            type: "object",
            properties: {
              observed_at: { type: "string", format: "date-time" },
              note: { type: "string", minLength: 1 },
            },
          },
        },
      },
    },
    fields: [
      field({ name: "name", label: "Name", type: "string", required: true }),
      field({ name: "started_at", label: "Started at", type: "datetime" }),
      {
        ...field({ name: "observations", label: "Observations", type: "list", items: "row" }),
        row: { fields: [observedAt, note], identity: [], by: null, closed: false, roles: [] },
      },
    ],
  };
  // Stored by an instrument to the microsecond, and at the second of two 01:30s as Los
  // Angeles' clocks went back.
  const STARTED = "2026-10-15T12:34:56.789123Z";
  const OBSERVATIONS = [
    { observed_at: "2026-11-01T09:30:00Z", note: "clear" },
    { observed_at: "2026-10-15T12:34:56.789000Z", note: "turbid" },
  ];

  let was: string | undefined;
  beforeEach(() => {
    was = process.env["TZ"];
    process.env["TZ"] = "America/Los_Angeles";
  });
  afterEach(() => {
    if (was === undefined) delete process.env["TZ"];
    else process.env["TZ"] = was;
  });

  function onExperiment(): void {
    signedIn();
    answer("GET /api/v1/entity-types", page([PROTEIN, EXPERIMENT]));
    answer("GET /api/v1/projects", page([KINASE]));
    const current = entity({
      id: EXPERIMENT_ID,
      hrid: "EXP-000001",
      type: "lab.Experiment",
      values: { name: "Buffer screen", started_at: STARTED, observations: OBSERVATIONS },
    });
    answer("GET /api/v1/entities/EXP-000001", current);
    answer("GET /api/v1/entities/EXP-000001/provenance", {});
    answer("GET /api/v1/entities/EXP-000001/projects", page([]));
    answer("GET /api/v1/entities", page([]));
    answer("PATCH /api/v1/entities/" + EXPERIMENT_ID, { ...current, revision: 3 });
  }

  it("sends every row's time as it was stored when only a note changes", async () => {
    onExperiment();
    const { user } = await renderApp("/entities/EXP-000001/edit/");
    const first = screen.getByRole("group", { name: "Observations, row 1" });
    // The second of the two 01:30s is shown as the one it is.
    expect(within(first).getByLabelText("Observed at")).toHaveValue("2026-11-01T01:30");
    expect(
      within(first).getByRole("radio", {
        name: "01:30 at UTC-08:00 (09:30 UTC), after the clocks go back",
      }),
    ).toBeChecked();
    const notes = within(first).getByRole("textbox", { name: "Note" });
    await user.clear(notes);
    await user.type(notes, "amber precipitate");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved revision 3 of EXP-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({
      values: {
        observations: [
          { observed_at: "2026-11-01T09:30:00Z", note: "amber precipitate" },
          { observed_at: "2026-10-15T12:34:56.789000Z", note: "turbid" },
        ],
      },
      reason: "",
    });
  });

  it("leaves a time out of what it sends when only another field changes", async () => {
    onExperiment();
    const { user } = await renderApp("/entities/EXP-000001/edit/");
    expect(screen.getByLabelText(/^Started at/)).toHaveValue("2026-10-15T05:34:56.789");
    const name = screen.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Buffer screen 2");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved revision 3 of EXP-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({ values: { name: "Buffer screen 2" }, reason: "" });
  });

  it("asks which a time is where the clocks show it twice, and sends the one chosen", async () => {
    onExperiment();
    const { user } = await renderApp("/entities/EXP-000001/edit/");
    const started = screen.getByLabelText(/^Started at/);
    await user.clear(started);
    await user.type(started, "2026-11-01T01:30");
    const which = screen.getByRole("group", {
      name:
        "01:30 happens twice on 1 Nov 2026 in America/Los_Angeles: the clocks go back from " +
        "02:00 to 01:00. Which 01:30 is started at?",
    });
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(
      await screen.findByText(/01:30 happens twice on 1 Nov 2026 .* Choose which\./),
    ).toBeInTheDocument();
    expect(calls("PATCH")).toEqual([]);
    await user.click(
      within(which).getByRole("radio", {
        name: "01:30 at UTC-07:00 (08:30 UTC), before the clocks go back",
      }),
    );
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved revision 3 of EXP-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({
      values: { started_at: "2026-11-01T08:30:00Z" },
      reason: "",
    });
  });

  it("says at once that a time the clocks never showed doesn't happen", async () => {
    onExperiment();
    const { user } = await renderApp("/entities/EXP-000001/edit/");
    const started = screen.getByLabelText(/^Started at/);
    await user.clear(started);
    await user.type(started, "2026-03-08T02:30");
    expect(started).toHaveAccessibleDescription(
      /02:30 doesn’t happen on 8 Mar 2026 in America\/Los_Angeles: the clocks go forward from 02:00 to 03:00\./,
    );
    expect(started).toHaveAttribute("aria-invalid", "true");
  });
});
