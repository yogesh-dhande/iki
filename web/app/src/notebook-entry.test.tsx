/**
 * Writing a notebook entry on its page (ADR 0335), against a fake API: its document in its
 * dated margin, adding blocks from the Insert menu and the slash menu, autosave and the
 * checkpoint, someone else's save to the same block, its child entries, and what stops a
 * signature while writing waits for a checkpoint.
 */

import type { Schemas } from "@ikisci/sdk";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ReasonCause } from "./change-reasons";
import {
  ALICE,
  entity,
  field,
  nth,
  KINASE,
  PROTEIN,
  renderApp,
  revision,
  withTypes,
} from "./entity-fixtures";
import { draftTiming } from "./notebook-draft";
import { isJustMade, markJustMade, type ServerBlock } from "./notebook";
import { fillMention } from "./pages/notebook-prose";
import type { ReviewStage } from "./review-assignments";
import { answer, calls, made, ME, page, problem, type Sent } from "./test-server";

/** The last of them, which the test needs there. */
/** What a note whose texts take turns in one place (`.nb-turns`) says now: the one shown. */
function saying(note: HTMLElement): string {
  return [...note.querySelectorAll(".nb-turns > *")]
    .filter((each) => !each.classList.contains("nb-turn-off"))
    .map((each) => each.textContent)
    .join("");
}

function last<T>(items: readonly T[]): T {
  return nth(items, items.length - 1);
}

const ENTRY_ID = "00000000-0000-7000-8000-00000000eb01";
const TEMPLATE_ID = "00000000-0000-7000-8000-00000000eb03";
const CHILD_ID = "00000000-0000-7000-8000-00000000eb02";
const CHILD = `/api/v1/entities/${CHILD_ID}`;
const DRAFT = `/api/v1/notebook-entries/${ENTRY_ID}/draft`;
const CHECKPOINTS = `/api/v1/notebook-entries/${ENTRY_ID}/checkpoints`;
const B1 = "00000000-0000-4000-8000-0000000000b1";
const B2 = "00000000-0000-4000-8000-0000000000b2";
const B3 = "00000000-0000-4000-8000-0000000000b3";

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
    field({ name: "part_of", label: "Part of", type: "ref" }),
    field({ name: "body", label: "Body", type: "list" }),
    field({ name: "started_from", label: "Started from", type: "list" }),
    field({ name: "started_from_template", label: "Started from template", type: "list" }),
  ],
};

const BODY: ServerBlock[] = [
  { block_id: B1, kind: "section", date: "2026-11-30", heading: "Transfection" },
  {
    block_id: B2,
    kind: "prose",
    prose: [{ text: "Seeded 2e5 HEK293 cells per well." }],
    method: true,
  },
  { block_id: B3, kind: "checklist", steps: [{ text: "Thaw cells", checked: true }] },
];

function notebookEntry(overrides: Partial<Schemas["EntityOut"]> = {}): Schemas["EntityOut"] {
  return entity({
    id: ENTRY_ID,
    hrid: "NBK-000001",
    title: "HEK293 transfection, pIKI-12",
    type: "iki/core.NotebookEntry",
    revision: 3,
    values: { title: "HEK293 transfection, pIKI-12", body: BODY },
    ...overrides,
  });
}

function draft(overrides: Partial<Schemas["NotebookDraftOut"]> = {}): Schemas["NotebookDraftOut"] {
  return {
    id: ENTRY_ID,
    revision: 3,
    edit: 4,
    pending: false,
    needs_signing_checkpoint: false,
    body: BODY,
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

function onEntry(overrides: Partial<Schemas["EntityOut"]> = {}): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
  answer("GET /api/v1/entities/NBK-000001", notebookEntry(overrides));
  answer("GET /api/v1/entities/NBK-000001/provenance", {});
  answer("GET /api/v1/entities/NBK-000001/projects", page([]));
  answer("GET /api/v1/entities/NBK-000001/signatures", { signatures: [], missing: [] });
  answer(`GET ${DRAFT}`, draft());
  answer(`PUT ${DRAFT}`, saving());
  answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/children`, page([]));
}

/** An entry whose approval has Dana Okafor's signature, given on its revision. */
const SIGNED_ONCE: Schemas["EntityOut"]["can"] = {
  edit: true,
  correct: false,
  edit_amount: false,
  draw: false,
  states: {},
  edit_reason_required: true,
  sign: [
    {
      field: "review",
      field_label: "Review",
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
          statement: "I reviewed this entry.",
          roles: [],
          role_labels: ["Reviewer"],
          given: {
            id: "00000000-0000-7000-8000-00000000e301",
            signer: { id: "00000000-0000-7000-8000-00000000a201", name: "Dana Okafor" },
            signed_at: "2026-12-18T15:20:00Z",
            manifestation: "Dana Okafor, 2026-12-18 15:20 UTC, Review",
          },
          allowed: false,
          why_not: null,
          lapsed: null,
        },
      ],
    },
  ],
};

/** A regulated entry, whose saves Iki refuses without a reason for these causes, if any. */
function regulated(...causes: ReasonCause[]): void {
  const can = { archive_reason_required: true };
  onEntry();
  answer(`GET ${DRAFT}`, draft({ can }));
  const save = saving();
  answer(`PUT ${DRAFT}`, (call: Sent) =>
    causes.length && !(call.body as { reason: string }).reason
      ? problem(
          422,
          "notebook_reason_required",
          "Give a reason for these changes.",
          [{ pointer: "#/reason", detail: "Give a reason for these changes." }],
          { causes },
        )
      : { ...(save(call) as object), can },
  );
}

const timing = { ...draftTiming };
beforeEach(() => {
  Object.assign(draftTiming, { quiet: 5, most: 50, backup: 1 });
  window.localStorage.clear();
});
afterEach(() => {
  Object.assign(draftTiming, timing);
});

async function editor() {
  return screen.findByRole("region", { name: "HEK293 transfection, pIKI-12: Entry" });
}

describe("a notebook entry's page", () => {
  it("shows its document with each section's date in the margin", async () => {
    onEntry();
    await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    expect(within(doc).getByRole("textbox", { name: "Section heading" })).toHaveValue(
      "Transfection",
    );
    expect(within(doc).getByLabelText(/^Date of section Transfection/)).toHaveValue("2026-11-30");
    expect(within(doc).getAllByRole("group", { name: "Text" })[0]).toHaveTextContent(
      "MethodSeeded 2e5 HEK293 cells per well.",
    );
    expect(within(doc).getByRole("checkbox", { name: "Done: Thaw cells" })).toBeChecked();
    await waitFor(() => {
      expect(within(doc).getByRole("status")).toHaveTextContent("All saved.");
    });
    // The document and its place in the notebook have their own sections; Values has the rest.
    expect(screen.getByRole("region", { name: "Values" })).not.toHaveTextContent("Body");
    expect(screen.getByRole("region", { name: "In the notebook" })).toBeInTheDocument();
  });

  it("opens an entry just made with its document focused, in view; later, at its title", async () => {
    onEntry();
    answer(`GET ${DRAFT}`, draft({ body: [] }));
    const scrolled = vi.spyOn(Element.prototype, "scrollIntoView");
    markJustMade(ENTRY_ID);
    const { router } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await waitFor(() => {
      expect(within(doc).getByRole("textbox", { name: "Text" })).toHaveFocus();
    });
    expect(nth(scrolled.mock.contexts, 0)).toBe(doc);
    expect(isJustMade(ENTRY_ID)).toBe(false);
    scrolled.mockClear();
    // Opened again, it opens as any page does.
    await router.navigate({ to: "/projects/$slug/notebook/", params: { slug: KINASE.slug } });
    await router.navigate({ to: "/entities/$ref/", params: { ref: "NBK-000001" } });
    await editor();
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
    expect(within(await editor()).getByRole("textbox", { name: "Text" })).not.toHaveFocus();
    expect(scrolled).not.toHaveBeenCalled();
    scrolled.mockRestore();
  });

  it("shows where it is in the notebook once its document has, so nothing moves under a press", async () => {
    onEntry();
    let loaded: (value: unknown) => void = () => undefined;
    answer(
      `GET ${DRAFT}`,
      () =>
        new Promise((resolve) => {
          loaded = resolve;
        }),
    );
    await renderApp("/entities/NBK-000001/");
    await screen.findByText("Loading the entry…");
    // Its child entries and their New child entry button wait for the document above them.
    expect(screen.queryByRole("region", { name: "In the notebook" })).not.toBeInTheDocument();
    loaded(draft());
    await editor();
    expect(await screen.findByRole("region", { name: "In the notebook" })).toBeInTheDocument();
  });

  it("opens with nothing to save: the empty paragraph it ends with isn't writing", async () => {
    // Long enough that writing marked unsaved would still be, when it's checked.
    Object.assign(draftTiming, { quiet: 60_000, most: 60_000 });
    onEntry();
    await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const paragraphs = within(doc).getAllByRole("group", { name: "Text" });
    expect(paragraphs).toHaveLength(2);
    expect(last(paragraphs)).toHaveTextContent("");
    expect(within(doc).getByRole("status")).toHaveTextContent("All saved.");
    expect(
      within(doc).getByRole("button", { name: "Checkpoint now: nothing new to checkpoint" }),
    ).toBeInTheDocument();
    expect(calls("PUT", DRAFT)).toEqual([]);
  });

  it("shows its child entry buttons once the list above them has, so they don't move under a press", async () => {
    onEntry();
    answer(`GET ${DRAFT}`, draft());
    let listed: (value: unknown) => void = () => undefined;
    answer(
      `GET /api/v1/notebook-entries/${ENTRY_ID}/children`,
      () =>
        new Promise((resolve) => {
          listed = resolve;
        }),
    );
    await renderApp("/entities/NBK-000001/");
    const children = await screen.findByRole("group", { name: "Child entries" });
    await within(children).findByText("Loading child entries…");
    expect(within(children).queryByRole("button", { name: "New child entry" })).toBeNull();
    listed(page([]));
    await within(children).findByText(/^None\./);
    expect(within(children).getByRole("button", { name: "New child entry" })).toBeVisible();
  });

  it("shows a working table's formula and the difference in its actual column", async () => {
    onEntry({ locked: true });
    answer(
      `GET ${DRAFT}`,
      draft({
        body: [
          { kind: "working_values", working_values: { reactions: { value: 12 } } },
          {
            block_id: B1,
            kind: "working_table",
            working_table: {
              columns: [
                { name: "plan", label: "Planned", unit: "uL", formula: "reactions * 2.5" },
                { name: "actual", label: "Actual", unit: "uL", planned: "plan" },
              ],
              rows: [{ id: B2, cells: { plan: 30, actual: 31 }, differences: { actual: 1 } }],
            },
          },
        ],
      }),
    );
    answer("GET /api/v1/notebook-working-units", {
      kinds: [{ label: "Volume", units: [{ code: "uL", symbol: "μL", factor: "1/1000000000" }] }],
    });
    await renderApp("/entities/NBK-000001/");
    const table = await screen.findByRole("table", { name: "Working table" });
    const planned = within(table).getByRole("columnheader", { name: /^Planned/ });
    expect(planned).toHaveTextContent("reactions * 2.5");
    // Units as people write them, kept as their codes.
    await waitFor(() => {
      expect(planned).toHaveTextContent("Planned (μL)");
    });
    expect(within(table).getByRole("columnheader", { name: /^Actual/ })).toHaveTextContent(
      "Actual, against Planned",
    );
    expect(within(table).getByRole("cell", { name: /31/ })).toHaveTextContent(
      /^31Difference from planned: Δ \+1 μL$/,
    );
    expect(screen.getByText("reactions", { exact: true })).toBeVisible();
  });

  it.each([false, true])(
    "shows imported records and the run action when locked is %s",
    async (locked) => {
      onEntry({ locked });
      const file = "00000000-0000-7000-8000-00000000f001";
      answer(
        `GET ${DRAFT}`,
        draft({ body: [{ block_id: B1, kind: "file", file, caption: "Instrument trace" }] }),
      );
      answer(`GET /api/v1/files/${file}`, {
        id: file,
        name: "trace.csv",
        size: 240,
        media_type: "text/csv",
        sha256: "3f2a9c1d7e5b4a6f8091a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5e6f7",
        scan: { usable: true },
      });
      answer(`GET /api/v1/files/${file}/runs`, page([]));
      answer(
        `GET /api/v1/notebook-entries/${ENTRY_ID}/file-blocks/${B1}/entities`,
        page([
          { entity_id: B2, hrid: "PRT-000001", type: "acme/protein.Protein", entity_revision: 2 },
        ]),
      );
      answer(
        `GET /api/v1/files/${file}/actions`,
        page([{ name: "acme/protein.read_trace", label: "Read trace", params: ["trace"] }]),
      );
      await renderApp("/entities/NBK-000001/");
      await screen.findByRole("link", { name: "trace.csv" });
      // Its name, size and checksum; what came of it in a line that's there from the start.
      expect(screen.getByText("240 bytes")).toBeVisible();
      expect(screen.getByText("3f2a9c1d7e5b…")).toBeVisible();
      await screen.findByText("1 record imported, no runs.");
      await userEvent.click(screen.getByRole("button", { name: "Show" }));
      expect(screen.getByRole("link", { name: "PRT-000001 · revision 2" })).toHaveAttribute(
        "href",
        `/entities/${B2}/revisions/2/`,
      );
      await userEvent.click(await screen.findByRole("button", { name: "Run…" }));
      const action = await screen.findByRole("menuitem", { name: "Read trace" });
      expect(
        new URL(action.getAttribute("href") ?? "", window.location.origin).searchParams.get("file"),
      ).toBe(file);
    },
  );

  it("shows the exact template edition used even when it is no longer in the library", async () => {
    const pin = { entity_id: TEMPLATE_ID, entity_revision: 4 };
    onEntry({
      values: { title: "HEK293 transfection, pIKI-12", body: BODY, started_from_template: [pin] },
    });
    const path = `/api/v1/notebook-templates/${TEMPLATE_ID}/revisions/4`;
    answer(`GET ${path}`, {
      id: TEMPLATE_ID,
      hrid: "NBT-000007",
      edition: 2,
      // Retired since, or no longer shared: no edition of it is in use.
      current: null,
      retired_edition: null,
      title: "Controlled assay form",
      revision: 4,
      entry_kind: "experiment",
      body: [],
      protocol: null,
      sharing: null,
    } satisfies Schemas["NotebookTemplateEdition"]);

    await renderApp("/entities/NBK-000001/");
    const notebook = await screen.findByRole("region", { name: "In the notebook" });
    expect(
      await within(notebook).findByText("Controlled assay form, edition 2, revision 4"),
    ).toBeVisible();
    expect(notebook).toHaveTextContent("No edition of it is in use now.");
    expect(calls("GET", path)[0]?.query.get("project")).toBe(KINASE.id);

    expect(screen.getByRole("region", { name: "Values" })).not.toHaveTextContent(
      "Started from template",
    );
  });

  it("says when, by whom and why its template's latest edition was retired", async () => {
    const pin = { entity_id: TEMPLATE_ID, entity_revision: 2 };
    onEntry({
      values: {
        title: "PKA-P3-B Kemptide kinetics, ADP-Glo plate 1",
        body: BODY,
        started_from_template: [pin],
      },
    });
    const path = `/api/v1/notebook-templates/${TEMPLATE_ID}/revisions/2`;
    answer(`GET ${path}`, {
      id: TEMPLATE_ID,
      hrid: "NBT-000002",
      edition: 1,
      current: null,
      retired_edition: {
        id: "00000000-0000-7000-8000-00000000eb08",
        hrid: "NBT-000003",
        edition: 2,
        at: "2026-12-06T18:46:00Z",
        reason: "ADP-Glo kit discontinued at our supplier; assay moves to Kinase-Glo Max.",
        by: { id: "00000000-0000-7000-8000-00000000a11c", name: "Alice Scientist" },
        agent: null,
      },
      title: "Kinase activity assay (ADP-Glo)",
      revision: 2,
      entry_kind: "experiment",
      body: [],
      protocol: null,
      sharing: null,
    } satisfies Schemas["NotebookTemplateEdition"]);

    await renderApp("/entities/NBK-000001/");
    const notebook = await screen.findByRole("region", { name: "In the notebook" });
    expect(
      await within(notebook).findByText(/No edition of it is in use now: edition 2 was retired\./),
    ).toBeVisible();
    expect(notebook).toHaveTextContent("by Alice Scientist.");
    expect(notebook).toHaveTextContent(
      "Reason: ADP-Glo kit discontinued at our supplier; assay moves to Kinase-Glo Max.",
    );
  });

  it("says which template edition it started from beside its place, not among its values", async () => {
    const TEMPLATE = "00000000-0000-7000-8000-00000000eb07";
    onEntry({
      values: {
        title: "HEK293 transfection, pIKI-12",
        body: BODY,
        started_from_template: [{ entity_id: TEMPLATE, entity_revision: 2 }],
      },
      refs: {
        [TEMPLATE]: {
          hrid: "NBT-000004",
          title: "Experiment",
          type: "iki/core.NotebookTemplate",
          archived: false,
          purged: false,
        },
      },
    });
    answer(`GET /api/v1/notebook-templates/${TEMPLATE}/revisions/2`, {
      id: TEMPLATE,
      hrid: "NBT-000004",
      edition: 1,
      // Edition 2 has been published since: new entries start from it, this one keeps its own.
      current: { id: "00000000-0000-7000-8000-00000000eb08", hrid: "NBT-000009", edition: 2 },
      retired_edition: null,
      title: "Experiment",
      revision: 2,
      entry_kind: "experiment",
      body: [],
      protocol: null,
      sharing: null,
    } satisfies Schemas["NotebookTemplateEdition"]);
    await renderApp("/entities/NBK-000001/");
    const place = await screen.findByRole("region", { name: "In the notebook" });
    expect(
      await within(place).findByRole("link", {
        name: "NBT-000004 · Experiment, edition 1, revision 2",
      }),
    ).toHaveAttribute("href", "/entities/NBT-000004/revisions/2/");
    expect(place).toHaveTextContent(
      "Edition 2 is in use now: new entries start from NBT-000009. This entry keeps the edition it started from.",
    );
    expect(within(place).getByRole("link", { name: "NBT-000009" })).toHaveAttribute(
      "href",
      `/projects/${KINASE.slug}/notebook/templates/NBT-000009/`,
    );
    expect(screen.getByRole("region", { name: "Values" })).not.toHaveTextContent(
      "Started from template",
    );
  });

  it("adds a checklist from the Insert menu and autosaves it from the revision read", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await user.click(within(doc).getByRole("button", { name: "Insert" }));
    await user.click(await screen.findByRole("menuitem", { name: /^Checklist/ }));
    const steps = await within(doc).findAllByRole("textbox", { name: "Step 1" });
    const step = last(steps);
    await user.type(step, "Add 2 µg pIKI-12 per well");
    await waitFor(() => {
      expect(within(doc).getByRole("status")).toHaveTextContent(/^Saved at/);
    });
    const put = calls("PUT", DRAFT).at(-1);
    expect(put?.headers.get("If-Match")).toBe('"3"');
    expect((put?.body as { body: ServerBlock[] }).body.at(-1)).toMatchObject({
      kind: "checklist",
      steps: [{ text: "Add 2 µg pIKI-12 per well", checked: false }],
    });
    expect(within(doc).getByText(/Checkpoint to make it revision 4/)).toBeInTheDocument();
  });

  it("adds a block from the slash menu, typed in an empty line", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const lines = within(doc).getAllByRole("textbox", { name: "Text" });
    const empty = last(lines);
    await user.click(empty);
    await user.keyboard("/check");
    const menu = await within(doc).findByRole("listbox", { name: "Add a block" });
    expect(
      within(menu)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["ChecklistSteps to tick off"]);
    expect(empty).toHaveAttribute("aria-activedescendant", within(menu).getByRole("option").id);
    await user.keyboard("{Enter}");
    expect(within(doc).queryByRole("listbox")).not.toBeInTheDocument();
    const steps = await within(doc).findAllByRole("textbox", { name: "Step 1" });
    expect(steps).toHaveLength(2);
    expect(steps.at(-1)).toHaveFocus();
  });

  it("writes text with marks from the keyboard, and Enter starts the next block", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const empty = last(within(doc).getAllByRole("textbox", { name: "Text" }));
    await user.click(empty);
    await user.keyboard("Lysed in ");
    await user.keyboard("{Control>}b{/Control}");
    await user.keyboard("RIPA");
    await user.keyboard("{Control>}b{/Control}");
    await user.keyboard(" on ice{Enter}");
    await waitFor(() => {
      expect(within(doc).getAllByRole("textbox", { name: /^Text/ })).toHaveLength(3);
    });
    // The document keeps an empty line at its end: Enter there goes to it.
    expect(within(doc).getAllByRole("textbox", { name: /^Text/ }).at(-1)).toHaveFocus();
    await waitFor(() => {
      const body = (calls("PUT", DRAFT).at(-1)?.body as { body: ServerBlock[] } | undefined)?.body;
      expect(body?.at(-1)).toMatchObject({
        kind: "prose",
        prose: [{ text: "Lysed in " }, { text: "RIPA", marks: ["bold"] }, { text: " on ice" }],
      });
    });
  });

  it("measures nothing as the pointer crosses writing with no mention in it", async () => {
    onEntry();
    await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const text = last(await within(doc).findAllByRole("textbox", { name: "Text" }));
    // Where a block is would be read only to place a mention's card. Reading it lays out
    // the whole entry first, so a long entry's every block would cost that to cross.
    const measure = vi.spyOn(Element.prototype, "getBoundingClientRect");
    try {
      fireEvent.pointerOver(text);
      expect(measure).not.toHaveBeenCalled();
    } finally {
      measure.mockRestore();
    }
  });

  it("makes the saved writing a revision on Checkpoint now", async () => {
    onEntry();
    answer(`GET ${DRAFT}`, draft({ pending: true, edit: 5 }));
    answer(`POST ${CHECKPOINTS}`, draft({ revision: 4, edit: 5 }));
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await user.click(within(doc).getByRole("button", { name: "Checkpoint now" }));
    await waitFor(() => {
      expect(calls("POST", CHECKPOINTS)).toHaveLength(1);
    });
    expect(calls("POST", CHECKPOINTS)[0]?.body).toEqual({
      edit: 5,
      kind: "checkpoint",
      reason: "",
    });
    expect(await screen.findByText("Saved revision 4.")).toBeInTheDocument();
  });

  it("reads its signatures again once after a checkpoint, not once per thing that changed", async () => {
    const SIGNATURES = "/api/v1/entities/NBK-000001/signatures";
    const PAGE = "/api/v1/entities/NBK-000001/page";
    onEntry();
    answer(`GET ${DRAFT}`, draft({ pending: true, edit: 5 }));
    answer(`POST ${CHECKPOINTS}`, draft({ revision: 4, edit: 5 }));
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await waitFor(() => {
      expect(calls("GET", SIGNATURES)).toHaveLength(1);
    });
    await user.click(within(doc).getByRole("button", { name: "Checkpoint now" }));
    expect(await screen.findByText("Saved revision 4.")).toBeInTheDocument();
    // The checkpoint's refresh reads the record's page and its signatures again. The new
    // revision it answered with doesn't read them a second time, which would cancel the
    // refresh's read if it were still going.
    await waitFor(() => {
      expect(calls("GET", PAGE)).toHaveLength(2);
    });
    expect(calls("GET", SIGNATURES)).toHaveLength(2);
  });

  it("merges in someone else's save to another block, and says who", async () => {
    onEntry();
    let reads = 0;
    answer(`GET ${DRAFT}`, () => {
      reads += 1;
      return reads === 1
        ? draft()
        : draft({
            edit: 5,
            pending: true,
            body: [
              nth(BODY, 0),
              { block_id: B2, kind: "prose", prose: [{ text: "Seeded 3e5 cells." }], method: true },
              nth(BODY, 2),
            ],
          });
    });
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/edits`, {
      items: [{ sequence: 5, user: { id: "u-ana", name: "Ana Ruiz" }, agent: null }],
      next_cursor: null,
    });
    let puts = 0;
    const save = saving();
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      puts += 1;
      return puts === 1 ? problem(409, "stale_notebook_draft", "Someone saved it.") : save(call);
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await user.click(within(doc).getByRole("button", { name: "Insert" }));
    await user.click(await screen.findByRole("menuitem", { name: /^Checklist/ }));
    const steps = await within(doc).findAllByRole("textbox", { name: "Step 1" });
    await user.type(last(steps), "Imaged at 48 h");
    await waitFor(() => {
      expect(within(doc).getAllByRole("group", { name: "Text" })[0]).toHaveTextContent(
        "Seeded 3e5 cells.",
      );
    });
    expect(
      await within(doc).findByText(/Ana Ruiz changed 1 block while you were writing/),
    ).toBeInTheDocument();
  });

  it("asks which order to keep when both moved the same block to different places", async () => {
    const B4 = "00000000-0000-4000-8000-0000000000b4";
    const imaged: ServerBlock = {
      block_id: B4,
      kind: "prose",
      prose: [{ text: "Imaged at 48 h\nGFP in most cells" }],
      method: false,
    };
    const [day, seeded, thaw] = [nth(BODY, 0), nth(BODY, 1), nth(BODY, 2)];
    onEntry();
    let reads = 0;
    answer(`GET ${DRAFT}`, () => {
      reads += 1;
      // Ana moved the imaging note up under the section; here it moves up one.
      return reads === 1
        ? draft({ body: [day, seeded, thaw, imaged] })
        : draft({ edit: 5, pending: true, body: [day, imaged, seeded, thaw] });
    });
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/edits`, {
      items: [{ sequence: 5, user: { id: "u-ana", name: "Ana Ruiz" }, agent: null }],
      next_cursor: null,
    });
    let puts = 0;
    const save = saving();
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      puts += 1;
      return puts === 1 ? problem(409, "stale_notebook_draft", "Someone saved it.") : save(call);
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const imaging = await waitFor(() => {
      const line = within(doc)
        .getAllByRole("textbox", { name: /^Text/ })
        .find((box) => box.textContent.startsWith("Imaged at 48 h"));
      if (!line) throw new Error("Expected the imaging note");
      return line;
    });
    await user.click(imaging);
    await user.keyboard("{Alt>}{Shift>}{ArrowUp}{/Shift}{/Alt}");

    const panel = await screen.findByRole("region", {
      name: "You and Ana Ruiz both moved blocks into different orders",
    });
    expect(panel).toHaveTextContent("Choose which order to keep.");
    // Not the panel for changed text: there is no block to compare.
    expect(within(panel).queryByRole("radio", { name: /^Keep yours/ })).not.toBeInTheDocument();
    const group = within(panel).getByRole("group", { name: "1. Order of the blocks" });
    expect(group).toHaveAccessibleDescription(
      "Highlighted blocks are in a different place in each order.",
    );
    const mine = within(group).getByRole("radio", { name: "Keep your order" });
    const theirs = within(group).getByRole("radio", { name: "Keep Ana Ruiz’s order" });
    const items = (radio: HTMLElement) =>
      within(nth(within(group).getAllByRole("list"), radio === mine ? 0 : 1))
        .getAllByRole("listitem")
        .map((item) => item.textContent);
    expect(items(mine)).toEqual([
      expect.stringMatching(/^Transfection /),
      "Seeded 2e5 HEK293 cells per well., in a different place",
      "Imaged at 48 h, in a different place",
      "Checklist “Thaw cells”",
    ]);
    expect(items(theirs)).toEqual([
      expect.stringMatching(/^Transfection /),
      "Imaged at 48 h, in a different place",
      "Seeded 2e5 HEK293 cells per well., in a different place",
      "Checklist “Thaw cells”",
    ]);
    expect(within(doc).getByRole("status")).toHaveTextContent(
      "Not saved: choose which changes to keep",
    );

    const keep = within(panel).getByRole("button", { name: "Keep this order" });
    expect(keep).toHaveAttribute("aria-disabled", "true");
    await user.click(theirs);
    expect(theirs).toBeChecked();
    await user.click(keep);
    await waitFor(() => {
      expect(screen.queryByRole("region", { name: /moved blocks/ })).not.toBeInTheDocument();
    });
    // Ana's order is what Iki has, so the document matches it with nothing more to save.
    await waitFor(() => {
      expect(within(doc).getByRole("status")).toHaveTextContent(/^Saved\./);
    });
    expect(
      within(doc)
        .getAllByRole("textbox", { name: /^Text/ })
        .map((box) => box.textContent),
    ).toEqual(["Imaged at 48 h\nGFP in most cells", "Seeded 2e5 HEK293 cells per well.", ""]);
    expect(calls("PUT", DRAFT)).toHaveLength(1);
  });

  it("lets readers read the document without an editor", async () => {
    onEntry({ can: { ...notebookEntry().can, edit: false } });
    await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    expect(
      within(doc).getByText("You can read it. Editors of its project write in it."),
    ).toBeInTheDocument();
    expect(within(doc).getByRole("heading", { name: /Transfection/ })).toBeInTheDocument();
    expect(within(doc).queryByRole("textbox")).not.toBeInTheDocument();
    expect(within(doc).getByText("Done:")).toBeInTheDocument();
  });

  it("lists its child entries, how many are signed, and the revision a signature covered", async () => {
    onEntry();
    answer(
      `GET /api/v1/notebook-entries/${ENTRY_ID}/children`,
      page([
        {
          id: CHILD_ID,
          hrid: "NBK-000002",
          title: "Western blot of lysates",
          type: "iki/core.NotebookEntry",
          revision: 5,
          review: "signed",
          review_label: "Signed",
          signed: true,
          archived: false,
        },
      ]),
    );
    answer("GET /api/v1/entities/NBK-000001/signatures", {
      missing: [],
      signatures: [
        {
          id: "00000000-0000-7000-8000-00000000eba1",
          manifestation:
            "Signed by Rosalind Franklin on 2026-11-30 at 12:00:00 UTC. Meaning: Authorship.",
          entity: ENTRY_ID,
          hrid: "NBK-000001",
          revision: 3,
          entry_revision: null,
          change: {
            field: "review",
            field_label: "Review",
            from: "recorded",
            from_label: "Draft",
            to: "signed",
            to_label: "Signed",
          },
          index: 0,
          of: 1,
          meaning: "authorship",
          meaning_label: "Authorship",
          label: "Author",
          statement: "I wrote this entry.",
          roles: [],
          signer: { id: ME.id, name: ME.name },
          signer_name: ME.name,
          signer_email: ME.email,
          signed_at: "2026-11-30T12:00:00Z",
          reason: "",
          authentication: {
            protocol: "oidc",
            issuer: "https://idp.example.com",
            subject: "uid-1",
            authenticated_at: "2026-11-30T11:59:58Z",
            methods: ["pwd"],
            assurance: "oidc_amr",
            context: "",
          },
          deployment: "iki.example.com",
          key: "ed25519:abc",
          status: "carried",
          status_detail: "",
          carried_by: 3,
          document: "{}",
          signature: "x",
          evidence: [
            {
              name: "notebook_children",
              label: "Child entries",
              entities: [{ hrid: "NBK-000002", revision: 4, type: "iki/core.NotebookEntry" }],
              unseen: 0,
            },
          ],
        },
      ],
    });
    await renderApp("/entities/NBK-000001/");
    const children = await screen.findByRole("group", { name: "Child entries" });
    expect(await within(children).findByText(/1 of 1 signed/)).toBeInTheDocument();
    const row = within(children).getByRole("listitem");
    expect(row).toHaveTextContent("Western blot of lysates");
    expect(row).toHaveTextContent("Signed with the parent at revision 4; it’s at revision 5 now.");
    expect(within(row).getByRole("link", { name: "What changed" })).toHaveAttribute(
      "href",
      "/entities/NBK-000002/history/?from=4&to=5",
    );
  });

  it("offers Checkpoint now where a signature waits for writing to be in a revision", async () => {
    onEntry({
      can: {
        ...notebookEntry().can,
        sign: [
          {
            field: "review",
            field_label: "Review",
            to: "signed",
            to_label: "Signed",
            reason: "optional",
            allowed: true,
            why_not: null,
            reversal: false,
            evidence: [],
            signatures: [
              {
                index: 0,
                label: "Author",
                meaning: "authorship",
                meaning_label: "Authorship",
                statement: "I wrote this entry.",
                roles: [],
                role_labels: ["Author"],
                allowed: false,
                why_not:
                  "Save a notebook checkpoint and review its revision before signing or locking.",
                given: null,
                lapsed: null,
              },
            ],
          },
        ],
      },
    });
    answer(`GET ${DRAFT}`, draft({ pending: true, edit: 5 }));
    answer(`POST ${CHECKPOINTS}`, draft({ revision: 4, edit: 5 }));
    const { user } = await renderApp("/entities/NBK-000001/");
    const signatures = await screen.findByRole("region", { name: "Signatures" });
    const note = await within(signatures).findByRole("note");
    await waitFor(() => {
      expect(saying(note)).toBe(
        "Your latest writing is autosaved but isn’t in a revision yet. A signature is given on a revision, so checkpoint it first, then read the revision you sign.",
      );
    });
    await user.click(within(note).getByRole("button", { name: "Checkpoint now" }));
    await waitFor(() => {
      expect(calls("POST", CHECKPOINTS)[0]?.body).toEqual({ edit: 5, kind: "sign", reason: "" });
    });
    expect(
      await screen.findByText("Checkpointed NBK-000001. Read the new revision, then sign."),
    ).toBeInTheDocument();
  });

  it("offers Checkpoint now when Iki says records still need pinning, with nothing new written", async () => {
    onEntry({
      can: {
        ...notebookEntry().can,
        sign: [
          {
            field: "review",
            field_label: "Review",
            to: "signed",
            to_label: "Signed",
            reason: "optional",
            allowed: true,
            why_not: null,
            reversal: false,
            evidence: [],
            signatures: [
              {
                index: 0,
                label: "Author",
                meaning: "authorship",
                meaning_label: "Authorship",
                statement: "I wrote this entry.",
                roles: [],
                role_labels: ["Author"],
                allowed: false,
                why_not:
                  "Save a notebook checkpoint and review its revision before signing or locking.",
                given: null,
                lapsed: null,
              },
            ],
          },
        ],
      },
    });
    // As after the editor's own checkpoint, which made a revision without pinning.
    answer(`GET ${DRAFT}`, draft({ pending: false, needs_signing_checkpoint: true, edit: 5 }));
    answer(`POST ${CHECKPOINTS}`, draft({ revision: 4, edit: 5 }));
    const { user } = await renderApp("/entities/NBK-000001/");
    const signatures = await screen.findByRole("region", { name: "Signatures" });
    const note = await within(signatures).findByRole("note");
    await waitFor(() => {
      expect(saying(note)).toBe(
        "A signature covers the exact revisions of the records, tables and files this entry shows. Checkpoint now to pin them, then read the revision you sign.",
      );
    });
    await user.click(within(note).getByRole("button", { name: "Checkpoint now" }));
    await waitFor(() => {
      expect(calls("POST", CHECKPOINTS)[0]?.body).toEqual({ edit: 5, kind: "sign", reason: "" });
    });
    expect(
      await screen.findByText("Checkpointed NBK-000001. Read the new revision, then sign."),
    ).toBeInTheDocument();
    // It stays, saying so, with nothing to checkpoint: the card doesn't change size.
    await waitFor(() => {
      expect(saying(note)).toBe("You sign revision 4, which has everything written here.");
    });
    expect(
      within(note).getByRole("button", { name: "Checkpoint now: nothing new to checkpoint" }),
    ).toHaveAttribute("aria-disabled", "true");
  });

  it("shows an entry run from a protocol once its run is read, with the run's card", async () => {
    const body: ServerBlock[] = [
      { block_id: "e1", kind: "step", instruction: "Count with trypan blue", required: true },
    ];
    const version = { entity_id: "00000000-0000-7000-8000-0000000000c1", entity_revision: 4 };
    onEntry({
      values: { title: "HEK293 transfection, pIKI-12", body, protocol_version: [version] },
    });
    answer(`GET ${DRAFT}`, draft({ body }));
    answer(`GET /api/v1/entities/${ENTRY_ID}/revisions`, page([]));
    answer(`GET /api/v1/projects/${KINASE.id}/members`, page([]));
    const run = {
      id: ENTRY_ID,
      revision: 3,
      protocol: {
        id: version.entity_id,
        hrid: "NBP-000001",
        version: "2",
        revision: 4,
        effective_from: "2026-11-01",
        newer_version_note: null,
        body: [
          { block_id: "p1", kind: "step", instruction: "Count with trypan blue", required: true },
        ],
      },
      steps: [
        {
          block_id: "p1",
          entry_block_id: "e1",
          required: true,
          status: "pending",
          by: null,
          at: null,
          reason: null,
        },
      ],
      differences: { deviations: [], skipped: [], additions: [] },
    };
    let read: () => void = () => undefined;
    answer(
      `GET /api/v1/notebook-entries/${ENTRY_ID}/protocol-run`,
      () =>
        new Promise((resolve) => {
          read = () => {
            resolve(run);
          };
        }),
    );
    await renderApp("/entities/NBK-000001/");
    await waitFor(() => {
      expect(calls("GET", DRAFT)).toHaveLength(1);
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    // Its draft is in and its run isn't: drawn now, its steps would move down under the
    // pointer once the run's card came, and a step's menu open then would jump away.
    expect(screen.getByText("Loading the entry…")).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "HEK293 transfection, pIKI-12: Entry" }),
    ).not.toBeInTheDocument();
    read();
    const doc = await editor();
    const card = screen.getByRole("heading", { name: "Protocol run" });
    expect(card.compareDocumentPosition(doc) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("shows a protocol's steps as the approved version gives them, with each outcome", async () => {
    const step = (id: string, instruction: string, required: boolean): ServerBlock => ({
      block_id: id,
      kind: "step",
      instruction,
      required,
    });
    const body = [
      step("e1", "Thaw one vial of HEK293 on ice", true),
      step("e2", "Count with trypan blue", true),
      step("e3", "Image at 48 h", false),
    ];
    onEntry();
    answer(`GET ${DRAFT}`, draft({ body }));
    const ana = { ...ALICE, id: "00000000-0000-7000-8000-0000000000a2", name: "Ana Ruiz" };
    answer(
      `GET /api/v1/entities/${ENTRY_ID}/revisions`,
      page([revision({ number: 3, user: ana })]),
    );
    answer(`GET /api/v1/projects/${KINASE.id}/members`, page([]));
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/protocol-run`, {
      id: ENTRY_ID,
      revision: 3,
      protocol: {
        id: "00000000-0000-7000-8000-0000000000c1",
        hrid: "NBP-000001",
        version: "2",
        revision: 4,
        effective_from: "2026-11-01",
        newer_version_note: null,
        body: [
          step("p1", "Thaw one vial of HEK293 on ice", true),
          step("p2", "Count with trypan blue", true),
          step("p3", "Image at 48 h", false),
        ],
      },
      steps: [
        {
          block_id: "p1",
          entry_block_id: "e1",
          required: true,
          status: "done",
          by: ME.id,
          at: "2026-12-01T09:10:00Z",
          reason: null,
        },
        {
          block_id: "p2",
          entry_block_id: "e2",
          required: true,
          status: "skipped",
          by: ana.id,
          at: "2026-12-01T09:30:00Z",
          reason: "Counter out of service; seeded by volume",
        },
        {
          block_id: "p3",
          entry_block_id: "e3",
          required: false,
          status: "pending",
          by: null,
          at: null,
          reason: null,
        },
      ],
      differences: {
        deviations: [],
        skipped: [
          {
            block_id: "p2",
            entry_block_id: "e2",
            required: true,
            status: "skipped",
            by: ana.id,
            at: "2026-12-01T09:30:00Z",
            reason: "Counter out of service; seeded by volume",
          },
        ],
        additions: [],
      },
    });
    await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const steps = await within(doc).findAllByRole("group", { name: "Protocol step" });
    expect(steps).toHaveLength(2);
    await waitFor(() => {
      expect(nth(steps, 1)).toHaveTextContent(/Skipped by Ana Ruiz, .*: Counter out of service/);
    });
    expect(nth(steps, 0)).toHaveTextContent(
      /^Protocol stepRequiredThaw one vial of HEK293 on iceDone by you, /,
    );
    // Not written, moved or removed in the entry: no field, no block menu; a recorded
    // outcome can be changed.
    expect(within(nth(steps, 0)).queryByRole("textbox")).not.toBeInTheDocument();
    expect(
      within(nth(steps, 0))
        .getAllByRole("button")
        .map((b) => b.getAttribute("aria-label")),
    ).toEqual([
      "Change the outcome: Thaw one vial of HEK293 on ice",
      "Bench work: Thaw one vial of HEK293 on ice",
    ]);
    // An optional step reads as part of the method, with no outcome to record: only the
    // bench work done from it, as from any step (ADR 0335).
    const optional = within(doc).getByRole("group", { name: "Protocol step, optional" });
    expect(optional).toHaveTextContent(/^Protocol stepOptionalImage at 48 hBench work$/);
    expect(
      within(optional)
        .getAllByRole("button")
        .map((b) => b.getAttribute("aria-label")),
    ).toEqual(["Bench work: Image at 48 h"]);
    // The run as a whole: every required step has an outcome, and the skip is a difference.
    const run = screen.getByRole("region", { name: "Protocol run" });
    expect(run).toHaveTextContent("2 of 2 required steps have an outcome.");
    expect(within(run).queryByRole("button", { name: "Mark the rest done" })).toBeNull();
    const differences = within(run).getByRole("region", { name: "Differences from the protocol" });
    expect(differences).toHaveTextContent(
      /SkippedCount with trypan blue Ana Ruiz, .*Why: Counter out of service; seeded by volume/,
    );
  });

  it("asks once why an entry returned by review is being corrected, and saves each change with it", async () => {
    const correction: Schemas["NotebookCorrectionOut"] = {
      lifted: {
        revision: 4,
        user: { ...ALICE, id: "00000000-0000-7000-8000-0000000000d1", name: "Dana Okafor" },
        at: "2026-12-01T12:05:00Z",
        reason: "No positive control in lane 3",
        state_from: { name: "submitted", label: "Submitted" },
        state_to: { name: "recorded", label: "Draft" },
      },
      reason: "",
    };
    onEntry({ revision: 4 });
    answer(`GET ${DRAFT}`, draft({ revision: 4, correction }));
    const save = saving();
    answer(`PUT ${DRAFT}`, (call: Sent) => ({
      ...(save(call) as object),
      revision: 4,
      correction,
    }));
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    // Up front, before any change: who returned it, and why.
    const panel = within(doc).getByRole("region", { name: "Returned to Draft" });
    expect(panel).toHaveAccessibleDescription(
      /^Dana Okafor returned it from Submitted to Draft on 1 Dec 2026, \d\d:\d\d: “No positive control in lane 3”\./,
    );

    await user.type(last(within(doc).getAllByRole("textbox", { name: "Text" })), "Lane 3: 1.92");
    await waitFor(() => {
      expect(within(doc).getByRole("status")).toHaveTextContent(
        "Not saved: give a reason for your changes",
      );
    });
    expect(calls("PUT", DRAFT)).toHaveLength(0);
    expect(panel).toHaveTextContent("Your recent changes aren’t saved until you give a reason.");

    await user.click(within(panel).getByRole("button", { name: "Save with this reason" }));
    expect(
      within(panel).getByRole("textbox", { name: "Your reason for these changes" }),
    ).toHaveAccessibleDescription(/^Give a reason for these changes\./);
    await user.type(
      within(panel).getByRole("textbox", { name: "Your reason for these changes" }),
      "Added the positive control review asked for",
    );
    await user.click(within(panel).getByRole("button", { name: "Save with this reason" }));
    await waitFor(() => {
      expect(within(doc).getByRole("status")).toHaveTextContent(/^Saved at/);
    });
    expect((calls("PUT", DRAFT)[0]?.body as { reason: string }).reason).toBe(
      "Added the positive control review asked for",
    );
    expect(
      within(doc).queryByRole("region", { name: "Returned to Draft" }),
    ).not.toBeInTheDocument();
    const given = within(doc).getByRole("group", { name: "Correction" });
    expect(given).toHaveTextContent(
      "Your changes are saved with your reason: “Added the positive control review asked for”.",
    );

    // Changing it: the next save carries the new reason.
    await user.click(
      within(given).getByRole("button", { name: "Change reason for these changes" }),
    );
    const field = within(doc).getByRole("textbox", { name: "Your reason for these changes" });
    expect(field).toHaveValue("Added the positive control review asked for");
    await user.clear(field);
    await user.type(field, "Added the positive control and its blank");
    await user.click(within(doc).getByRole("button", { name: "Use this reason" }));
    await user.type(last(within(doc).getAllByRole("textbox", { name: "Text" })), "Blank: 0.05");
    await waitFor(() => {
      expect((calls("PUT", DRAFT).at(-1)?.body as { reason: string }).reason).toBe(
        "Added the positive control and its blank",
      );
    });
  });

  it("saves what's added to a regulated entry without asking why", async () => {
    regulated();
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await user.type(last(within(doc).getAllByRole("textbox", { name: "Text" })), "Viability 94%.");
    await waitFor(() => {
      expect(within(doc).getByRole("status")).toHaveTextContent(/^Saved at/);
    });
    expect(calls("PUT", DRAFT).every((c) => !(c.body as { reason: string }).reason)).toBe(true);
    expect(within(doc).queryByRole("region", { name: /reason/ })).not.toBeInTheDocument();
    expect(within(doc).queryByRole("textbox", { name: /reason/ })).not.toBeInTheDocument();
  });

  it("asks why once Iki does, without taking the cursor, and leads to the block and back", async () => {
    regulated({ cause: "recorded_content", block_ids: [B2] });
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const text = nth(within(doc).getAllByRole("textbox", { name: /^Text/ }), 0);
    await user.type(text, " Passage 12.");
    const panel = await within(doc).findByRole("region", { name: "Changes need a reason" });
    expect(panel).toHaveAccessibleDescription(
      "You changed content that’s already in a checkpoint. Say why.",
    );
    const field = within(panel).getByRole("textbox", { name: "Your reason for these changes" });
    expect(field).toHaveAccessibleDescription(
      "Your recent changes aren’t saved until you give a reason.",
    );
    expect(field).not.toHaveAttribute("aria-invalid", "true");
    // They were writing: it's read out, and the cursor stays.
    expect(text).toHaveFocus();
    expect(within(doc).getByRole("status")).toHaveTextContent(
      "Not saved: give a reason for your changes",
    );
    expect(doc.querySelector("[aria-live=polite]")).toHaveTextContent(
      "You changed content that’s already in a checkpoint. Say why. Your recent changes aren’t saved until you give a reason.",
    );
    const sent = calls("PUT", DRAFT).length;
    await user.keyboard(" Still writing.");
    expect(text).toHaveTextContent(/Passage 12\. Still writing\./);

    // The block says so too, and leads to the reason; the reason leads to the block.
    const block = nth(within(doc).getAllByRole("group", { name: "Text" }), 0);
    expect(block).toHaveTextContent("This change needs a reason.");
    expect(text).toHaveAccessibleDescription("This change needs a reason.");
    await user.click(within(block).getByRole("button", { name: "Give a reason" }));
    expect(field).toHaveFocus();
    await user.click(
      within(within(panel).getByRole("list", { name: "Blocks that need a reason" })).getByRole(
        "button",
        { name: /^Go to Text “/ },
      ),
    );
    expect(text).toHaveFocus();
    expect(calls("PUT", DRAFT)).toHaveLength(sent);

    await user.click(within(panel).getByRole("button", { name: "Save with this reason" }));
    expect(field).toHaveFocus();
    expect(field).toHaveAccessibleDescription(/^Give a reason for these changes\./);
    await user.type(field, "Passage was left out");
    await user.click(within(panel).getByRole("button", { name: "Save with this reason" }));
    await waitFor(() => {
      expect(within(doc).getByRole("status")).toHaveTextContent(/^Saved at/);
    });
    expect(text).toHaveFocus();
    expect(block).not.toHaveTextContent("This change needs a reason.");
    const kept = last(calls("PUT", DRAFT)).body as { reason: string; body: ServerBlock[] };
    expect(kept.reason).toBe("Passage was left out");
    expect(JSON.stringify(kept.body)).toContain("Still writing.");
    expect(within(doc).getByRole("group", { name: "Correction" })).toHaveTextContent(
      "Your changes are saved with your reason until the next checkpoint: “Passage was left out”.",
    );

    // The next change after a checkpoint is asked about afresh.
    answer(`POST ${CHECKPOINTS}`, draft({ revision: 4, edit: 6, body: kept.body }));
    await user.click(within(doc).getByRole("button", { name: "Checkpoint now" }));
    await waitFor(() => {
      expect(within(doc).queryByRole("group", { name: "Correction" })).not.toBeInTheDocument();
    });
    await user.type(text, " Passage 13.");
    const again = await within(doc).findByRole("textbox", {
      name: "Your reason for these changes",
    });
    expect(again).toHaveValue("");
  });

  it.each([
    ["other_author", "You changed something another person wrote. Say why."],
    ["draft_age", "You changed something written more than a day ago. Say why."],
  ] as const)(
    "says why a change needs a reason: %s, for the entry as a whole",
    async (cause, said) => {
      regulated({ cause, block_ids: [] });
      const { user } = await renderApp("/entities/NBK-000001/");
      const doc = await editor();
      await user.type(
        nth(within(doc).getAllByRole("textbox", { name: /^Text/ }), 0),
        " Passage 12.",
      );
      const panel = await within(doc).findByRole("region", { name: "Changes need a reason" });
      expect(panel).toHaveAccessibleDescription(said);
      expect(within(panel).queryByRole("list")).not.toBeInTheDocument();
      expect(within(doc).queryByText("This change needs a reason.")).not.toBeInTheDocument();
    },
  );

  it("lists each cause and block once, and what was removed", async () => {
    regulated(
      { cause: "recorded_content", block_ids: [B2, "00000000-0000-4000-8000-0000000000b9"] },
      { cause: "other_author", block_ids: [B2] },
      { cause: "other_author", block_ids: [B3] },
    );
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await user.type(nth(within(doc).getAllByRole("textbox", { name: /^Text/ }), 0), " Passage 12.");
    const panel = await within(doc).findByRole("region", { name: "Changes need a reason" });
    expect(panel).toHaveAccessibleDescription(
      "You changed content that’s already in a checkpoint. You changed something another person wrote. Say why.",
    );
    expect(
      within(within(panel).getByRole("list", { name: "Blocks that need a reason" })).getAllByRole(
        "button",
      ),
    ).toHaveLength(2);
    expect(panel).toHaveTextContent("One block you removed needs a reason too.");
  });

  it.each([
    [
      "pending_signature",
      "Changes lapse a pending signature",
      /^Changing this entry lapses a pending signature/,
    ],
    ["reopened", "Changes need a reason", /^Its lock was lifted\. It was locked before/],
  ] as const)(
    "asks as it does up front when Iki finds a %s cause at a save",
    async (cause, name, said) => {
      regulated({ cause, block_ids: [] });
      const { user } = await renderApp("/entities/NBK-000001/");
      const doc = await editor();
      await user.type(
        nth(within(doc).getAllByRole("textbox", { name: /^Text/ }), 0),
        " Passage 12.",
      );
      const panel = await within(doc).findByRole("region", { name });
      expect(panel).toHaveAccessibleDescription(said);
    },
  );

  it("names whose pending signature a change lapses, apart from a returned entry", async () => {
    const can = { edit_reason_required: true, archive_reason_required: true };
    onEntry({ can: SIGNED_ONCE });
    answer(`GET ${DRAFT}`, draft({ can }));
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const panel = within(doc).getByRole("region", { name: "Changes lapse a pending signature" });
    expect(panel).toHaveAccessibleDescription(
      "Changing this entry lapses Dana Okafor’s signature for Approved. It was given on this revision, so it must be given again. Say why you’re making this change. Your reason goes with every save you make here.",
    );
    expect(within(doc).queryByRole("region", { name: /^Returned/ })).not.toBeInTheDocument();
    await user.click(within(panel).getByRole("button", { name: "Use this reason" }));
    expect(
      within(panel).getByRole("textbox", { name: "Your reason for these changes" }),
    ).toHaveAccessibleDescription(
      /^Give a reason for this change\. A pending signature will lapse\./,
    );
  });

  it("keeps what's typed when Iki refuses it for want of a reason, and says why on the field", async () => {
    const message = "Give a reason for changing a saved value on this record.";
    onEntry();
    const save = saving();
    answer(`PUT ${DRAFT}`, (call: Sent) =>
      (call.body as { reason: string }).reason
        ? save(call)
        : problem(422, "validation_failed", "Some values are invalid.", [
            { pointer: "#/reason", detail: message },
          ]),
    );
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const text = last(within(doc).getAllByRole("textbox", { name: "Text" }));
    await user.type(text, "Lysed in RIPA.");
    const panel = await within(doc).findByRole("region", { name: "Changes need a reason" });
    const field = within(panel).getByRole("textbox", { name: "Your reason for these changes" });
    await waitFor(() => {
      expect(field).toHaveAccessibleDescription(new RegExp(`^${message}`));
    });
    expect(field).toHaveAttribute("aria-invalid", "true");
    // What the page read doesn't say why, so it claims no cause.
    expect(panel).toHaveAccessibleDescription(
      "Iki now needs a reason for changes to this entry. Say why you’re changing it once: your reason goes with every save until the next checkpoint.",
    );
    // Saying so takes no one's cursor: they were writing.
    expect(field).not.toHaveFocus();
    expect(within(doc).getByRole("status")).toHaveTextContent("Not saved: check your reason");
    expect(doc).toHaveTextContent("Lysed in RIPA.");

    await user.type(field, "Lysis buffer was left out");
    await user.click(within(panel).getByRole("button", { name: "Save with this reason" }));
    await waitFor(() => {
      expect(within(doc).getByRole("status")).toHaveTextContent(/^Saved at/);
    });
    const sent = last(calls("PUT", DRAFT)).body as { reason: string; body: ServerBlock[] };
    expect(sent.reason).toBe("Lysis buffer was left out");
    expect(JSON.stringify(sent.body)).toContain("Lysed in RIPA.");
  });

  it("lists its keyboard shortcuts", async () => {
    onEntry();
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await user.click(within(doc).getByRole("button", { name: "Keyboard shortcuts" }));
    const dialog = await screen.findByRole("dialog");
    const table = within(dialog).getByRole("table", { name: "Keys in a notebook entry" });
    expect(table).toHaveTextContent(/Checkpoint now/);
    expect(table).toHaveTextContent(/Bold/);
  });
});

// --- Records in what's written ---------------------------------------------------------

const LYSATE_ID = "00000000-0000-7000-8000-00000000a001";
const BUFFER_ID = "00000000-0000-7000-8000-00000000a002";
const HIDDEN_ID = "00000000-0000-7000-8000-00000000a003";
const REFERENCES = `/api/v1/notebook-entries/${ENTRY_ID}/references`;

function found(id: string, title: string, hrid: string, detail: string) {
  return {
    kind: "entity",
    id,
    hrid,
    title,
    detail,
    type: "acme/lims.Sample",
    projects: [{ id: KINASE.id, name: KINASE.name, slug: KINASE.slug }],
    href: `/entities/${hrid}/`,
    query: null,
  };
}

const LYSATE = found(LYSATE_ID, "HEK293 lysate", "SMP-000001", "Sample");
const BUFFER = found(BUFFER_ID, "RIPA lysis buffer", "BUF-000002", "Buffer");

/** Iki's search: what was used lately with nothing typed, the matches with something. */
function searching(call: Sent) {
  const q = call.query.get("q") ?? "";
  const matches = [LYSATE, BUFFER].filter((r) =>
    `${r.title} ${r.hrid}`.toLowerCase().includes(q.toLowerCase()),
  );
  return {
    q,
    groups: q
      ? [
          {
            kind: "entities",
            label: "Entities",
            total: matches.length,
            more_than_total: false,
            href: null,
            results: matches,
          },
        ]
      : [],
    searched_entities: Boolean(q),
    recent: [BUFFER],
    projects_readable: 1,
  };
}

const LYSATE_NOW = {
  id: LYSATE_ID,
  title: "HEK293 lysate",
  hrid: "SMP-000001",
  type: "acme/lims.Sample",
  revision: 3,
  entry_revision: null,
  pinned: false,
  newer_version_available: false,
  run_snapshot: null,
  values: [{ field: "volume", label: "Volume", value: 1.5, unit: "mL" }],
  files: [],
};

/** Linking NBK-000002 as part of NBK-000001, from its page: the entry the picker finds, and
 * the dialog with it chosen. */
async function linking(child: Partial<Schemas["EntityOut"]>) {
  onEntry();
  const values = { title: "Cell bank thaw, HEK293", ...child.values };
  const partOf = (values as { part_of?: string }).part_of ?? null;
  answer(
    `GET /api/v1/projects/${KINASE.id}/notebook/entries`,
    page([
      {
        id: CHILD_ID,
        hrid: "NBK-000002",
        title: values.title,
        entry_kind: "note",
        type: "iki/core.NotebookEntry",
        revision: 2,
        review: "recorded",
        review_label: "Draft",
        signed: false,
        archived: false,
        part_of: partOf,
        locked: false,
        created_by: ALICE,
        created_at: "2026-11-28T09:00:00Z",
        checkpointed_at: "2026-11-29T09:00:00Z",
        edited_at: "2026-11-30T09:00:00Z",
        edited_by: ALICE,
        pending: false,
      } satisfies Schemas["NotebookEntrySummaryOut"],
    ]),
  );
  const found = notebookEntry({
    id: CHILD_ID,
    hrid: "NBK-000002",
    title: values.title,
    revision: 2,
    ...child,
    values,
  });
  answer(`GET ${CHILD}`, found);
  answer(`PATCH ${CHILD}`, { ...found, revision: 3 });
  const { user } = await renderApp("/entities/NBK-000001/");
  await user.click(await screen.findByRole("button", { name: "Link an existing entry" }));
  const dialog = await screen.findByRole("dialog", {
    name: "Link an entry as part of NBK-000001",
  });
  await user.click(await within(dialog).findByRole("combobox", { name: "Entry" }));
  await user.keyboard("thaw");
  await user.click(await screen.findByRole("option", { name: /NBK-000002/ }));
  const link = within(dialog).getByRole("button", { name: "Link as child entry" });
  await waitFor(() => {
    expect(link).toBeEnabled();
  });
  return { user, dialog, link, found };
}

describe("a block the editor can't save yet", () => {
  const WITNESSED: ReviewStage = {
    id: "witnessed",
    label: "Witnessed",
    ready: false,
    can_assign: true,
    roles: [],
    role_labels: ["Witness"],
    rule: "It must be signed by someone other than whoever wrote the entry.",
    assignment: null,
    history: [],
  };

  /** An entry whose author can sign it now, with a witness still to name. */
  function onSignable(): void {
    onEntry({
      can: {
        ...notebookEntry().can,
        sign: [
          {
            field: "review",
            field_label: "Review",
            to: "signed",
            to_label: "Signed",
            reason: "optional",
            allowed: true,
            why_not: null,
            reversal: false,
            evidence: [],
            signatures: [
              {
                index: 0,
                label: "Author",
                meaning: "authorship",
                meaning_label: "Authorship",
                statement: "I wrote this entry.",
                roles: [],
                role_labels: ["Author"],
                allowed: true,
                why_not: null,
                given: null,
                lapsed: null,
              },
            ],
          },
        ],
      },
    });
    answer(`GET /api/v1/entities/${ENTRY_ID}/review-assignments`, {
      entity: ENTRY_ID,
      revision: 3,
      field: "review",
      stages: [WITNESSED],
    });
  }

  /** The Signatures card's note, the Sign button and Name reviewer, once the page is read. */
  async function handoff() {
    const signatures = await screen.findByRole("region", { name: "Signatures" });
    const note = await within(signatures).findByRole("note");
    await waitFor(() => {
      expect(saying(note)).toBe("You sign revision 3, which has everything written here.");
    });
    const reviewers = await screen.findByRole("region", { name: "Reviewers" });
    return {
      note,
      sign: within(signatures).getByRole("button", { name: "Sign: Author" }),
      name: within(reviewers).getByRole("button", { name: "Name reviewer: Witnessed" }),
      reviewers,
    };
  }

  /** What each place says and offers while `label` is held. */
  async function waitsFor(label: string, parts: Awaited<ReturnType<typeof handoff>>) {
    const doc = await editor();
    await waitFor(() => {
      expect(saying(parts.note)).toBe(
        `${label} isn’t saved yet. Revision 3 has only what’s saved. Put it right, then checkpoint and read the revision you sign.`,
      );
    });
    expect(
      within(parts.note).getByRole("button", {
        name: "Checkpoint now: put right what isn’t saved first",
      }),
    ).toHaveAttribute("aria-disabled", "true");
    expect(parts.sign).toHaveAttribute("aria-disabled", "true");
    expect(parts.name).toHaveAttribute("aria-disabled", "true");
    expect(within(parts.reviewers).getByRole("note")).toHaveTextContent(
      `${label} isn’t saved yet. Put it right before you name a reviewer.`,
    );
    const pending = doc.querySelector<HTMLElement>(".nb-pending");
    if (!pending) throw new Error("The editor's checkpoint note isn't shown.");
    expect(saying(pending)).toBe(
      `${label} isn’t saved yet. Only what’s saved goes in a revision, so signing and naming a reviewer wait till it’s put right.`,
    );
  }

  it("names an edited block, says only what's saved is in the revision, and waits till it's put right", async () => {
    onSignable();
    const { user } = await renderApp("/entities/NBK-000001/");
    const parts = await handoff();
    const doc = await editor();
    const heading = within(doc).getByRole("textbox", { name: "Section heading" });
    await user.clear(heading);
    await waitsFor("Section", parts);
    // Nothing was sent without the section: the entry keeps it as it was last saved.
    for (const put of calls("PUT", DRAFT)) {
      expect((put.body as { body: ServerBlock[] }).body[0]).toEqual(BODY[0]);
    }

    await user.type(heading, "Transfection, day 1");
    await waitFor(() => {
      expect(saying(parts.note)).toBe(
        "Your latest writing is autosaved but isn’t in a revision yet. A signature is given on a revision, so checkpoint it first, then read the revision you sign.",
      );
    });
    expect(within(parts.note).getByRole("button", { name: "Checkpoint now" })).not.toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(parts.name).not.toHaveAttribute("aria-disabled", "true");
    expect(within(parts.reviewers).queryByRole("note")).toBeNull();
  });

  it("names a new block, and saves the rest of what's written meanwhile", async () => {
    onSignable();
    const { user } = await renderApp("/entities/NBK-000001/");
    const parts = await handoff();
    const doc = await editor();
    await user.click(within(doc).getByRole("button", { name: "Insert" }));
    await user.click(await screen.findByRole("menuitem", { name: /^Checklist/ }));
    await waitsFor("Checklist", parts);

    await user.type(within(doc).getByRole("textbox", { name: "Section heading" }), ", day 1");
    await waitFor(() => {
      const put = calls("PUT", DRAFT).at(-1);
      expect((put?.body as { body: ServerBlock[] } | undefined)?.body).toEqual([
        { ...nth(BODY, 0), heading: "Transfection, day 1" },
        nth(BODY, 1),
        nth(BODY, 2),
      ]);
    });
    await waitsFor("Checklist", parts);
  });
});

describe("linking an entry as part of another (ADR 0392)", () => {
  const REGULATED = { ...entity().can, edit: true, correction_reason_required: true };

  it("links a regulated entry that isn't part of one yet without asking why", async () => {
    const { user, dialog, link } = await linking({ can: REGULATED });
    expect(within(dialog).queryByRole("textbox", { name: "Reason" })).not.toBeInTheDocument();
    await user.click(link);
    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
    });
    expect(calls("PATCH", CHILD)).toHaveLength(1);
    expect(made(nth(calls("PATCH", CHILD), 0))).toEqual({
      "If-Match": '"2"',
      values: { part_of: ENTRY_ID },
      reason: "",
    });
  });

  it("asks why a regulated entry moves from the entry it's part of", async () => {
    const { user, dialog, link } = await linking({
      can: REGULATED,
      values: { part_of: TEMPLATE_ID },
    });
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    expect(reason).toHaveAccessibleDescription(
      "Changing a saved value on a regulated record needs a reason. It’s kept in its history.",
    );
    await user.click(link);
    expect(reason).toHaveAccessibleDescription(/^Give a reason for changing a saved value\./);
    expect(reason).toHaveAttribute("aria-invalid", "true");
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(calls("PATCH", CHILD)).toEqual([]);
    await user.type(reason, "The thaw belongs with this transfection");
    await user.click(link);
    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
    });
    expect(nth(calls("PATCH", CHILD), 0).body).toEqual({
      values: { part_of: ENTRY_ID },
      reason: "The thaw belongs with this transfection",
    });
  });

  it("names whose pending signature linking an entry lapses, and asks why", async () => {
    const { user, dialog, link } = await linking({ can: SIGNED_ONCE });
    expect(dialog).toHaveTextContent(
      "Linking NBK-000002 lapses Dana Okafor’s signature for Approved.",
    );
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await user.click(link);
    expect(reason).toHaveAccessibleDescription(
      /^Give a reason for this change\. A pending signature will lapse\./,
    );
    expect(calls("PATCH", CHILD)).toEqual([]);
    await user.type(reason, "Recorded apart from its transfection");
    await user.click(link);
    await waitFor(() => {
      expect(nth(calls("PATCH", CHILD), 0).body).toMatchObject({
        reason: "Recorded apart from its transfection",
      });
    });
  });

  it("keeps the entry chosen when Iki refuses for want of a reason, and says what it needs now", async () => {
    const message = "Give a reason for this change. A pending signature will lapse.";
    const { user, dialog, link, found } = await linking({});
    expect(within(dialog).queryByRole("textbox", { name: "Reason" })).not.toBeInTheDocument();
    // Dana signs while the dialog is open; reading the entry again waits, to see it before.
    let reread: (value: unknown) => void = () => undefined;
    answer(
      `GET ${CHILD}`,
      () =>
        new Promise((resolve) => {
          reread = resolve;
        }),
    );
    answer(`PATCH ${CHILD}`, (call: Sent) =>
      (call.body as { reason: string }).reason
        ? { ...found, revision: 3 }
        : problem(422, "validation_failed", "Some values are invalid.", [
            { pointer: "#/reason", detail: message },
          ]),
    );
    await user.click(link);
    const reason = await within(dialog).findByRole("textbox", { name: "Reason" });
    expect(reason).toHaveAccessibleDescription(
      `${message} Iki now needs a reason for changes to this entry.`,
    );
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(within(dialog).getByRole("combobox", { name: "Entry" })).toHaveValue(
      "NBK-000002 · Cell bank thaw, HEK293",
    );
    await user.type(reason, "Recorded apart");
    answer(`GET ${CHILD}`, { ...found, can: SIGNED_ONCE });
    reread({ ...found, can: SIGNED_ONCE });
    await within(dialog).findByText(/^Linking NBK-000002 lapses Dana Okafor’s signature/);
    expect(reason).toHaveValue("Recorded apart");
    await user.click(link);
    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
    });
    expect(last(calls("PATCH", CHILD)).body).toEqual({
      values: { part_of: ENTRY_ID },
      reason: "Recorded apart",
    });
  });
});

describe("records in an entry", () => {
  it("keeps a mention's press targets when its saved reference arrives", () => {
    const chip = document.createElement("span");
    fillMention(chip, { name: "HEK293 lysate", hrid: "SMP-000001", open: true });
    const name = chip.firstElementChild;
    const id = chip.lastElementChild;
    fillMention(chip, { name: "HEK293 lysate, batch 2", hrid: "SMP-000001", open: true });
    expect(chip.firstElementChild).toBe(name);
    expect(chip.lastElementChild).toBe(id);
    expect(chip.textContent).toBe("HEK293 lysate, batch 2 SMP-000001");
    fillMention(chip, { name: "A record you can’t open", hrid: null, open: false });
    expect(chip.firstElementChild).toBe(name);
    expect(chip.textContent).toBe("A record you can’t open");
    expect(chip.dataset["open"]).toBe("false");
  });

  it("mentions a record by typing @, choosing with the arrow keys and Enter", async () => {
    onEntry();
    answer("GET /api/v1/search", searching);
    answer(`GET ${REFERENCES}`, (call: Sent) => {
      const body = (calls("PUT", DRAFT).at(-1)?.body as { body: ServerBlock[] } | undefined)?.body;
      const said = body?.some((b) => b.kind === "prose" && b.prose.some((s) => s.mention));
      expect(call.query.get("draft")).toBe("true");
      return page(
        said ? [{ block_id: B2, kind: "mention", entity_id: LYSATE_ID, target: LYSATE_NOW }] : [],
      );
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const empty = last(within(doc).getAllByRole("textbox", { name: "Text" }));
    await user.click(empty);
    await user.keyboard("Lysed in @");
    // Before anything's typed, what was used lately.
    const list = await within(doc).findByRole("listbox", { name: "Mention a record, run or file" });
    expect(
      await within(list).findByRole("option", { name: /RIPA lysis buffer/ }),
    ).toHaveTextContent("Used lately");
    await user.keyboard("lys");
    await waitFor(() => {
      expect(within(list).getAllByRole("option")).toHaveLength(2);
    });
    // Each option is announced from the text box, as it's chosen.
    expect(within(doc).getByText(/^2 matches\. Up and down to choose/)).toHaveAttribute(
      "role",
      "status",
    );
    const options = within(list).getAllByRole("option");
    expect(empty).toHaveAttribute("aria-controls", list.id);
    expect(empty).toHaveAttribute("aria-autocomplete", "list");
    expect(empty).toHaveAttribute("aria-activedescendant", options[0]?.id);
    await user.keyboard("{ArrowDown}");
    expect(empty).toHaveAttribute("aria-activedescendant", options[1]?.id);
    expect(options[1]).toHaveAttribute("aria-selected", "true");
    expect(options[1]).toHaveTextContent("HEK293 lysate");
    await user.keyboard("{Enter}");
    expect(within(doc).queryByRole("listbox")).not.toBeInTheDocument();
    // It reads as its name and ID at once, and typing goes on after it.
    expect(empty).toHaveTextContent("Lysed in HEK293 lysate SMP-000001");
    await user.keyboard("for the blot");
    await waitFor(() => {
      const body = (calls("PUT", DRAFT).at(-1)?.body as { body: ServerBlock[] } | undefined)?.body;
      expect(body?.at(-1)).toMatchObject({
        kind: "prose",
        prose: [
          { text: "Lysed in " },
          { text: "@", mention: LYSATE_ID },
          { text: " for the blot" },
        ],
      });
    });
  });

  it("waits for the search of what's typed before Enter chooses, never an older list", async () => {
    onEntry();
    // The search for the whole ID is slow; what was found for less is already listed.
    let release: () => void = () => undefined;
    answer("GET /api/v1/search", (call: Sent) =>
      call.query.get("q") === "SMP-000001"
        ? new Promise((resolve) => {
            release = () => {
              resolve(searching(call));
            };
          })
        : searching(call),
    );
    answer(`GET ${REFERENCES}`, page([]));
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const empty = last(within(doc).getAllByRole("textbox", { name: "Text" }));
    await user.click(empty);
    await user.keyboard("Lysed in @");
    const list = await within(doc).findByRole("listbox", { name: "Mention a record, run or file" });
    await within(list).findByRole("option", { name: /RIPA lysis buffer/ });
    await user.keyboard("SMP-000001{Enter}");
    // Nothing's chosen from what was listed before, and the list says it's searching.
    expect(empty).toHaveTextContent("Lysed in @SMP-000001");
    const busy = within(doc).getByRole("listbox", { name: "Mention a record, run or file" });
    expect(busy).toHaveAttribute("aria-busy", "true");
    expect(empty).not.toHaveAttribute("aria-activedescendant");
    expect(within(busy).queryByRole("option", { selected: true })).toBeNull();
    expect(
      within(doc).getByText(/^Searching/, { selector: '[role="status"]' }),
    ).toBeInTheDocument();
    await waitFor(() => {
      const queries = calls("GET", "/api/v1/search").map((call) => call.query.get("q"));
      expect(queries.filter(Boolean)).toEqual(["SMP-000001"]);
    });
    // Its answer arrives: Enter chose the record whose ID was typed.
    await act(async () => {
      release();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(empty).toHaveTextContent("Lysed in HEK293 lysate SMP-000001");
    });
    expect(within(doc).queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("waits for the newer search when more is typed, and chooses from that", async () => {
    onEntry();
    let release: () => void = () => undefined;
    answer("GET /api/v1/search", (call: Sent) =>
      call.query.get("q") === "RIPA"
        ? new Promise((resolve) => {
            release = () => {
              resolve(searching(call));
            };
          })
        : searching(call),
    );
    answer(`GET ${REFERENCES}`, page([]));
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const empty = last(within(doc).getAllByRole("textbox", { name: "Text" }));
    await user.click(empty);
    // "lys" lists the lysate first; "RIPA" only the buffer, once it's found.
    await user.keyboard("Lysed in @lys");
    const list = await within(doc).findByRole("listbox", { name: "Mention a record, run or file" });
    await waitFor(() => {
      expect(within(list).getAllByRole("option")).toHaveLength(2);
    });
    await user.keyboard("{Backspace}{Backspace}{Backspace}RIPA{Enter}");
    expect(empty).toHaveTextContent("Lysed in @RIPA");
    await waitFor(() => {
      expect(calls("GET", "/api/v1/search").at(-1)?.query.get("q")).toBe("RIPA");
    });
    await act(async () => {
      release();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(empty).toHaveTextContent("Lysed in RIPA lysis buffer BUF-000002");
    });
    expect(empty).not.toHaveTextContent("HEK293 lysate");
  });

  it("says a mention's search took too long, never that nothing matches, and searches again", async () => {
    onEntry();
    // Each text's first search runs out of time (ADR 0176): no count, nothing found.
    const asked = new Map<string, number>();
    answer("GET /api/v1/search", (call: Sent) => {
      const q = call.query.get("q") ?? "";
      const times = (asked.get(q) ?? 0) + 1;
      asked.set(q, times);
      const answered = searching(call);
      return q && times === 1
        ? { ...answered, groups: answered.groups.map((g) => ({ ...g, total: null, results: [] })) }
        : answered;
    });
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const empty = last(within(doc).getAllByRole("textbox", { name: "Text" }));
    await user.click(empty);
    await user.keyboard("Lysed in @SMP-");
    expect(await within(doc).findByText("The search took too long.")).toBeInTheDocument();
    expect(within(doc).queryByText(/No record, run or file you can open matches/)).toBeNull();
    expect(
      within(doc).getByText(/^The search took too long\. Enter to search again/),
    ).toHaveAttribute("role", "status");
    // Its button searches again, and leaves the caret in the text.
    await user.click(within(doc).getByRole("button", { name: "Try again" }));
    const list = await within(doc).findByRole("listbox", { name: "Mention a record, run or file" });
    expect(await within(list).findByRole("option", { name: /HEK293 lysate/ })).toBeInTheDocument();
    expect(empty).toHaveFocus();
    // So does Enter, when nothing's listed.
    await user.keyboard("0");
    expect(await within(doc).findByText("The search took too long.")).toBeInTheDocument();
    await user.keyboard("{Enter}");
    expect(await within(doc).findByRole("option", { name: /HEK293 lysate/ })).toBeInTheDocument();
    expect(empty).toHaveTextContent("Lysed in @SMP-0");
  });

  it("says a record block's search took too long, and searches again", async () => {
    onEntry();
    let asked = 0;
    answer("GET /api/v1/search", (call: Sent) => {
      const answered = searching(call);
      if (!call.query.get("q")) return answered;
      asked += 1;
      return asked === 1
        ? { ...answered, groups: answered.groups.map((g) => ({ ...g, total: null, results: [] })) }
        : answered;
    });
    answer(`GET ${REFERENCES}`, page([]));
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await user.click(within(doc).getByRole("button", { name: "Insert" }));
    await user.click(await screen.findByRole("menuitem", { name: /^Record, run or file/ }));
    const dialog = await screen.findByRole("dialog", { name: "Show a record, run or file" });
    const box = within(dialog).getByRole("combobox", { name: /Record, run or file/ });
    await user.click(box);
    await user.paste("SMP-");
    expect(await screen.findByText("The search took too long.")).toBeInTheDocument();
    expect(screen.queryByText(/No record, run or file you can open matches/)).toBeNull();
    // Enter searches again, rather than choosing nothing.
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("option", { name: /HEK293 lysate/ })).toBeInTheDocument();
    expect(screen.queryByText("The search took too long.")).toBeNull();
    expect(box).toHaveFocus();
  });

  it("closes the list with Escape, and leaves what was typed", async () => {
    onEntry();
    answer("GET /api/v1/search", searching);
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    const empty = last(within(doc).getAllByRole("textbox", { name: "Text" }));
    await user.click(empty);
    await user.keyboard("Email lab@");
    // An @ inside a word, as in an address, isn't a mention.
    expect(within(doc).queryByRole("listbox")).not.toBeInTheDocument();
    await user.keyboard(" @RI");
    await within(doc).findByRole("listbox", { name: "Mention a record, run or file" });
    await user.keyboard("{Escape}");
    expect(within(doc).queryByRole("listbox")).not.toBeInTheDocument();
    expect(empty).toHaveTextContent("Email lab@ @RI");
  });

  it("shows a record as a block, chosen from the Insert menu", async () => {
    onEntry();
    answer("GET /api/v1/search", searching);
    answer(`GET ${REFERENCES}`, page([]));
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    await user.click(within(doc).getByRole("button", { name: "Insert" }));
    await user.click(await screen.findByRole("menuitem", { name: /^Record, run or file/ }));
    const dialog = await screen.findByRole("dialog", { name: "Show a record, run or file" });
    await user.type(within(dialog).getByRole("combobox", { name: /Record, run or file/ }), "SMP-");
    await user.click(await screen.findByRole("option", { name: /HEK293 lysate/ }));
    await user.click(within(dialog).getByRole("button", { name: "Add it" }));
    const block = await within(doc).findByRole("group", { name: "Record, run or file" });
    expect(block).toHaveTextContent("HEK293 lysate");
    await waitFor(() => {
      const body = (calls("PUT", DRAFT).at(-1)?.body as { body: ServerBlock[] } | undefined)?.body;
      expect(body?.filter((b) => b.kind === "entity")).toEqual([
        { kind: "entity", entity_id: LYSATE_ID },
      ]);
    });
  });

  it("reads mentions by name, says nothing of one the reader can't open, and shows a pin", async () => {
    const TEXT = "00000000-0000-4000-8000-0000000000b4";
    const BLOCK = "00000000-0000-4000-8000-0000000000b5";
    onEntry({ can: { ...notebookEntry().can, edit: false } });
    answer(
      `GET ${DRAFT}`,
      draft({
        body: [
          {
            block_id: TEXT,
            kind: "prose",
            prose: [
              { text: "Lysed " },
              { text: "@", mention: LYSATE_ID },
              { text: " with " },
              { text: "@", mention: HIDDEN_ID },
            ],
          },
          { block_id: BLOCK, kind: "entity", entity_id: LYSATE_ID, entity_revision: 2 },
        ],
      }),
    );
    answer(
      `GET ${REFERENCES}`,
      page([
        { block_id: TEXT, kind: "mention", entity_id: LYSATE_ID, target: LYSATE_NOW },
        { block_id: TEXT, kind: "mention", entity_id: HIDDEN_ID, target: null },
        {
          block_id: BLOCK,
          kind: "entity",
          entity_id: LYSATE_ID,
          target: { ...LYSATE_NOW, revision: 2, pinned: true, newer_version_available: true },
        },
      ]),
    );
    const { user } = await renderApp("/entities/NBK-000001/");
    const doc = await editor();
    // The mention in the text, then the record block's title.
    const [mention, title] = await within(doc).findAllByRole("link", {
      name: "HEK293 lysate SMP-000001",
    });
    if (!mention) throw new Error("No mention");
    expect(mention).toHaveAttribute("href", "/entities/SMP-000001/");
    expect(title).toHaveAttribute("href", "/entities/SMP-000001/");
    expect(within(doc).getByText("A record you can’t open").closest("a")).toBeNull();
    // Its card shows on focus, and Escape puts it away.
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
    act(() => {
      mention.focus();
    });
    expect(await screen.findByRole("tooltip")).toHaveTextContent("HEK293 lysate");
    expect(mention).toHaveAccessibleDescription(/HEK293 lysate/);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
    // Shown by the pointer alone, with focus elsewhere, Escape puts it away too.
    act(() => {
      mention.blur();
    });
    await user.hover(mention);
    expect(await screen.findByRole("tooltip")).toHaveTextContent("HEK293 lysate");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
    await user.unhover(mention);

    expect(within(doc).getByText("Pinned at revision 2 for signing.")).toBeInTheDocument();
    expect(within(doc).getByText("A newer version exists.")).toBeInTheDocument();
    expect(within(doc).getByRole("link", { name: "See revision 2, as pinned" })).toHaveAttribute(
      "href",
      "/entities/SMP-000001/revisions/2/",
    );
    expect(within(doc).getByRole("link", { name: "see HEK293 lysate now" })).toHaveAttribute(
      "href",
      "/entities/SMP-000001/",
    );
    expect(within(doc).getByText("Volume").nextSibling).toHaveTextContent("1.5 mL");
  });

  it("lists the entries that mention a record on its page", async () => {
    onEntry();
    answer(`GET /api/v1/notebook-references/${ENTRY_ID}/mentioned-in`, {
      items: [
        { id: CHILD_ID, hrid: "NBK-000002", title: "Western blot of the lysate", revision: 1 },
      ],
      next_cursor: null,
    });
    await renderApp("/entities/NBK-000001/");
    const rail = await screen.findByRole("complementary", { name: "About this record" });
    const card = await within(rail).findByRole("region", { name: "Mentioned in" });
    expect(
      within(card).getByRole("link", { name: "NBK-000002 · Western blot of the lysate" }),
    ).toHaveAttribute("href", "/entities/NBK-000002/");
  });
});
