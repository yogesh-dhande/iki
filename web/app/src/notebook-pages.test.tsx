/**
 * A project's notebook and an entry's history (ADR 0335), against a fake API: the entries
 * most recently written, the way to them by folder, starting entries, starting from another
 * entry's revision, and what changed between two revisions.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  ALICE,
  nth,
  entity,
  field,
  KINASE,
  PROTEIN,
  renderApp,
  revision,
  withTypes,
} from "./entity-fixtures";
import { HELP } from "./help";
import type { ServerBlock } from "./notebook";
import { answer, calls, page } from "./test-server";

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
    field({ name: "part_of", label: "Part of", type: "ref" }),
    field({ name: "body", label: "Body", type: "list" }),
  ],
};
const ASSAY_NOTEBOOK: Schemas["EntityTypeOut"] = {
  ...NOTEBOOK_TYPE,
  name: "lab/notebooks.AssayNotebook",
  plugin: "lab/notebooks",
  label: "Assay notebook",
  label_plural: "Assay notebooks",
  ancestors: ["iki/core.NotebookEntry", "iki/core.Entity"],
  hrid_prefix: "ABK",
};

const ENTRY_ID = "00000000-0000-7000-8000-00000000eb01";

function row(overrides: Partial<Schemas["NotebookEntrySummaryOut"]> = {}) {
  return {
    id: ENTRY_ID,
    hrid: "NBK-000001",
    title: "IL-6 ELISA, plate 3",
    entry_kind: "note",
    type: "iki/core.NotebookEntry",
    revision: 3,
    review: "recorded",
    review_label: "Draft",
    signed: false,
    archived: false,
    part_of: null,
    locked: false,
    created_by: ALICE,
    created_at: "2026-11-28T09:00:00Z",
    checkpointed_at: "2026-11-29T09:00:00Z",
    edited_at: "2026-11-30T09:00:00Z",
    edited_by: ALICE,
    pending: true,
    ...overrides,
  } satisfies Schemas["NotebookEntrySummaryOut"];
}

function onNotebook(): void {
  withTypes();
  answer("GET /api/v1/projects", page([KINASE]));
  answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE, ASSAY_NOTEBOOK]));
  answer(`GET /api/v1/projects/${KINASE.id}/notebook/entries`, page([row()]));
}

describe("a project's notebook", () => {
  it("lists its entries with their review and last save, and leads to them by folder", async () => {
    onNotebook();
    await renderApp(`/projects/${KINASE.slug}/notebook/`);
    const table = await screen.findByRole("table", { name: "Entries" });
    const [, first] = within(table).getAllByRole("row");
    expect(first).toHaveTextContent("IL-6 ELISA, plate 3");
    expect(first).toHaveTextContent("NBK-000001");
    expect(first).toHaveTextContent("Draft");
    expect(first).toHaveTextContent("After 3Autosaved, not checkpointed");
    // Its folders are the project's, browsed on the Folders tab with only entries shown.
    expect(screen.queryByRole("navigation", { name: "Notebook folders" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Browse by folder" })).toHaveAttribute(
      "href",
      `/projects/${KINASE.slug}/folders/?type=iki%2Fcore.NotebookEntry`,
    );
  });

  it("shows the archived entries on asking", async () => {
    onNotebook();
    const { user } = await renderApp(`/projects/${KINASE.slug}/notebook/`);
    await screen.findByRole("table", { name: "Entries" });
    await user.click(screen.getByRole("link", { name: "Show archived entries" }));
    expect(await screen.findByRole("table", { name: "Archived entries" })).toBeInTheDocument();
    await waitFor(() => {
      expect(
        calls("GET", `/api/v1/projects/${KINASE.id}/notebook/entries`)
          .at(-1)
          ?.query.get("archived"),
      ).toBe("true");
    });
    expect(screen.getByRole("link", { name: "Show the active entries" })).toBeInTheDocument();
  });

  it("starts an entry of the kind chosen, and opens it", async () => {
    onNotebook();
    answer(
      "POST /api/v1/entities",
      entity({ id: ENTRY_ID, hrid: "NBK-000009", type: "iki/core.NotebookEntry" }),
    );
    const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/`);
    await screen.findByRole("table", { name: "Entries" });
    await user.click(screen.getByRole("button", { name: "New entry" }));
    expect(screen.getAllByRole("menuitem").map((m) => m.textContent)).toEqual([
      "Blank note",
      "Blank experiment",
      "Assay notebook",
      "From a template…",
      "Run a protocol…",
      "Copy another entry…",
    ]);
    await user.click(screen.getByRole("menuitem", { name: "Assay notebook" }));
    const dialog = await screen.findByRole("dialog", { name: "New assay notebook" });
    await user.type(within(dialog).getByRole("textbox", { name: /Title/ }), "IL-6 ELISA, plate 4");
    await user.click(within(dialog).getByRole("button", { name: "Create and start writing" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/NBK-000009/");
    });
    expect(calls("POST", "/api/v1/entities")[0]?.body).toEqual({
      project: KINASE.id,
      type: "lab/notebooks.AssayNotebook",
      values: { title: "IL-6 ELISA, plate 4" },
      reason: "",
    });
  });

  it("asks which kind of entry the first is, a note or an experiment", async () => {
    onNotebook();
    answer(`GET /api/v1/projects/${KINASE.id}/notebook/entries`, page([]));
    answer(
      "POST /api/v1/entities",
      entity({ id: ENTRY_ID, hrid: "NBK-000009", type: "iki/core.NotebookEntry" }),
    );
    const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/`);
    await user.click(await screen.findByRole("button", { name: "Write the first entry" }));
    const note = await screen.findByRole("dialog", { name: "New note" });
    const kinds = within(note).getByRole("group", { name: "Kind of entry" });
    expect(within(kinds).getByRole("radio", { name: /^Note/ })).toBeChecked();
    await user.click(within(kinds).getByRole("radio", { name: /^Experiment/ }));
    const dialog = screen.getByRole("dialog", { name: "New experiment" });
    await user.type(within(dialog).getByRole("textbox", { name: /Title/ }), "IL-6 ELISA, plate 4");
    await user.click(within(dialog).getByRole("button", { name: "Create and start writing" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/NBK-000009/");
    });
    expect(calls("POST", "/api/v1/entities")[0]?.body).toEqual({
      project: KINASE.id,
      type: "iki/core.NotebookEntry",
      values: { title: "IL-6 ELISA, plate 4", entry_kind: "experiment" },
      reason: "",
    });
  });

  it("links an empty notebook to the guide to recording an experiment, in a new tab", async () => {
    onNotebook();
    answer(`GET /api/v1/projects/${KINASE.id}/notebook/entries`, page([]));
    await renderApp(`/projects/${KINASE.slug}/notebook/`);
    await screen.findByRole("button", { name: "Write the first entry" });
    const guide = screen.getByRole("link", { name: "Record an experiment (opens in a new tab)" });
    expect(guide).toHaveAttribute("href", HELP.href);
    expect(guide).toHaveAttribute("target", "_blank");
    expect(HELP.href).toMatch(/\/docs\/guides\/record-an-experiment\.md$/);
  });

  it("marks only what starting an entry can go without as optional", async () => {
    onNotebook();
    answer(
      "GET /api/v1/notebook-protocols",
      page([
        {
          id: "00000000-0000-7000-8000-0000000000c1",
          hrid: "NPT-000001",
          title: "HEK293 transient transfection",
          revision: 1,
          archived_at: null,
          owner_project: KINASE.id,
          sharing: { scope: "project", projects: [] },
        },
      ]),
    );
    const { user } = await renderApp(`/projects/${KINASE.slug}/notebook/`);
    await screen.findByRole("table", { name: "Entries" });
    const labels = (dialog: HTMLElement) =>
      [...dialog.querySelectorAll("label")].map((l) => l.textContent);
    await user.click(screen.getByRole("button", { name: "New entry" }));
    await user.click(screen.getByRole("menuitem", { name: "Run a protocol…" }));
    const run = await screen.findByRole("dialog", { name: "Run a protocol" });
    // A protocol is what's run: never optional.
    expect(await within(run).findByRole("combobox", { name: "Protocol" })).toBeRequired();
    expect(labels(run)).toContain("Protocol");
    await user.click(within(run).getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "New entry" }));
    await user.click(screen.getByRole("menuitem", { name: "Copy another entry…" }));
    const copy = await screen.findByRole("dialog", { name: /Copy/ });
    expect(within(copy).getByRole("combobox", { name: "Copy" })).toBeRequired();
    expect(labels(copy)).toContain("Copy");
  });

  it("doesn't offer writing to those who only read the project", async () => {
    onNotebook();
    answer("GET /api/v1/projects", page([{ ...KINASE, can: { ...KINASE.can, edit: false } }]));
    await renderApp(`/projects/${KINASE.slug}/notebook/`);
    await screen.findByRole("table", { name: "Entries" });
    expect(screen.queryByRole("button", { name: "New entry" })).not.toBeInTheDocument();
  });
});

const B1 = "00000000-0000-4000-8000-0000000000b1";
const B2 = "00000000-0000-4000-8000-0000000000b2";
const B3 = "00000000-0000-4000-8000-0000000000b3";
const REVISION_2: ServerBlock[] = [
  { block_id: B1, kind: "section", date: "2026-11-28", heading: "Coating" },
  { block_id: B2, kind: "prose", prose: [{ text: "Coated at 2 µg/mL overnight." }], method: true },
];
const REVISION_3: ServerBlock[] = [
  { block_id: B1, kind: "section", date: "2026-11-28", heading: "Coating" },
  { block_id: B2, kind: "prose", prose: [{ text: "Coated at 4 µg/mL overnight." }], method: true },
  { block_id: B3, kind: "prose", prose: [{ text: "Read at 450 nm." }] },
];

describe("an entry's history", () => {
  function onHistory(reason = ""): void {
    withTypes();
    answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
    const current = entity({
      id: ENTRY_ID,
      hrid: "NBK-000001",
      title: "IL-6 ELISA, plate 3",
      type: "iki/core.NotebookEntry",
      revision: 3,
      values: { title: "IL-6 ELISA, plate 3", body: REVISION_3 },
    });
    answer("GET /api/v1/entities/NBK-000001", current);
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/draft`, {
      id: ENTRY_ID,
      revision: 3,
      edit: 3,
      pending: false,
      body: REVISION_3,
    });
    answer(
      `GET /api/v1/entities/${ENTRY_ID}/revisions`,
      page([revision({ number: 3 }), revision({ number: 2 })]),
    );
    answer(`GET /api/v1/entities/${ENTRY_ID}/revisions/2`, {
      ...current,
      number: 2,
      values: { body: REVISION_2 },
    });
    answer(`GET /api/v1/entities/${ENTRY_ID}/revisions/3`, {
      ...current,
      number: 3,
      values: { body: REVISION_3 },
    });
    answer(
      `GET /api/v1/notebook-entries/${ENTRY_ID}/edits`,
      page([
        {
          sequence: 3,
          base_revision: 2,
          revision: 3,
          kind: "checkpoint",
          user_id: ALICE.id,
          user: ALICE,
          via: "web",
          agent: null,
          created_at: "2026-11-30T09:00:00Z",
          changes: [],
          reason,
        },
        {
          sequence: 2,
          base_revision: 2,
          revision: null,
          kind: "autosave",
          user_id: ALICE.id,
          user: ALICE,
          via: "web",
          agent: null,
          created_at: "2026-11-30T08:59:00Z",
          changes: [
            { block_id: B2, kind: "edited" },
            { block_id: B3, kind: "inserted" },
          ],
          reason,
        },
      ]),
    );
  }

  it("shows what changed from the revision before, word by word", async () => {
    onHistory();
    await renderApp("/entities/NBK-000001/history/");
    const diff = await screen.findByRole("list", { name: "Differences, block by block" });
    const rows = within(diff).getAllByRole("listitem");
    expect(rows.map((r) => r.textContent)).toEqual([
      "EditedCoated at 24 µg/mL overnight.",
      "AddedRead at 450 nm.",
    ]);
    expect(within(nth(rows, 0)).getByText("2", { selector: "del" })).toBeInTheDocument();
    expect(within(nth(rows, 0)).getByText("4", { selector: "ins" })).toBeInTheDocument();
  });

  it("lists each checkpoint with who saved which blocks before it", async () => {
    onHistory();
    const { user } = await renderApp("/entities/NBK-000001/history/");
    const timeline = await screen.findByRole("region", { name: "Saves and checkpoints" });
    const item = await within(timeline).findByText(
      /1 autosave by Rosalind Franklin, changing 2 blocks/,
    );
    expect(item).toBeInTheDocument();
    await user.click(within(timeline).getByRole("button", { name: "Show each autosave" }));
    const saves = within(timeline).getByRole("list", { name: "Autosaves" });
    expect(saves).toHaveTextContent("Text “Coated at 4 µg/mL overnight.” edited");
    expect(saves).toHaveTextContent("Text “Read at 450 nm.” added");
    expect(timeline).not.toHaveTextContent("Reason");
  });

  it("shows the reason each save gave after the entry's lock was lifted", async () => {
    onHistory("Recoated at 4 µg/mL, as review asked");
    const { user } = await renderApp("/entities/NBK-000001/history/");
    const timeline = await screen.findByRole("region", { name: "Saves and checkpoints" });
    expect(
      await within(timeline).findByText(
        /changing 2 blocks, .*\. Reason: “Recoated at 4 µg\/mL, as review asked”$/,
      ),
    ).toBeInTheDocument();
    expect(
      within(timeline).getByText("Reason: “Recoated at 4 µg/mL, as review asked”"),
    ).toBeInTheDocument();
    await user.click(within(timeline).getByRole("button", { name: "Show each autosave" }));
    expect(within(timeline).getByRole("list", { name: "Autosaves" })).toHaveTextContent(
      "Rosalind Franklin · Reason: “Recoated at 4 µg/mL, as review asked”",
    );
  });
});
