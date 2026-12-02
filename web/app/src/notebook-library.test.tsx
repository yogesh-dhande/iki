/**
 * A project's notebook library (ADR 0335), against a fake API: its templates, kept by its
 * Template managers and started from by anyone who writes there; its protocols, each
 * version written before it's signed and published; starting an entry from a template or
 * by copying another, filed in a folder; and finding the experiments among its entries.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ALICE, entity, field, KINASE, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import { nextLabel } from "./pages/notebook-protocols";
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
  fields: [field({ name: "title", label: "Title", type: "string", required: true })],
};

const MANAGER = { ...KINASE, my_lab_roles: ["iki/core.template_manager"] };
const TEMPLATE_ID = "00000000-0000-7000-8000-0000000000f1";
const FOLDER_ID = "00000000-0000-7000-8000-0000000000f9";
const ENTRY_ID = "00000000-0000-7000-8000-00000000eb01";

function onNotebook(project: Schemas["ProjectOut"] = KINASE): void {
  withTypes();
  answer("GET /api/v1/projects", page([project]));
  answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
  answer(`GET /api/v1/projects/${KINASE.id}/notebook/entries`, page([]));
  answer("GET /api/v1/notebook-protocols", page([]));
}

function template(overrides: Partial<Schemas["NotebookTemplateOut"]> = {}) {
  return {
    id: TEMPLATE_ID,
    hrid: "NBT-000001",
    title: "Experiment",
    entry_kind: "experiment",
    owner_project: KINASE.id,
    revision: 1,
    protocol: null,
    archived_at: null,
    can_manage: true,
    sharing: { scope: "project", projects: [] },
    body: [
      {
        block_id: "00000000-0000-4000-8000-0000000000a1",
        kind: "prompt",
        prompt_label: "Purpose",
        prompt_hint: "What are you testing?",
      },
      {
        block_id: "00000000-0000-4000-8000-0000000000a2",
        kind: "prompt",
        prompt_label: "Observations",
      },
    ],
    ...overrides,
  } satisfies Schemas["NotebookTemplateOut"];
}

describe("a project's templates", () => {
  it("lets a Template manager add the Experiment template, and opens it", async () => {
    onNotebook(MANAGER);
    answer("GET /api/v1/notebook-templates", page([]));
    answer("POST /api/v1/notebook-templates", template());
    answer(`GET /api/v1/notebook-templates/NBT-000001`, template());
    const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/templates/`);
    const nav = screen.getByRole("navigation", { name: "Notebook" });
    expect(within(nav).getByRole("link", { name: "Templates" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(await screen.findByText("No templates yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add the Experiment template" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Add the Experiment template" });
    await user.click(within(dialog).getByRole("button", { name: "Add template" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(
        `/projects/${KINASE.slug}/notebook/templates/NBT-000001/`,
      );
    });
    // Iki gives the Experiment template its prompts: none are sent.
    expect(calls("POST", "/api/v1/notebook-templates")[0]?.body).toEqual({
      project: KINASE.id,
      title: "Experiment",
      entry_kind: "experiment",
      sharing: { scope: "project", projects: [] },
    });
    const card = await screen.findByRole("region", { name: /^Experiment/ });
    expect(card).toHaveTextContent("Purpose");
    expect(card).toHaveTextContent("What are you testing?");
  });

  it("keeps writing templates to its Template managers", async () => {
    onNotebook();
    answer("GET /api/v1/notebook-templates", page([template({ can_manage: false })]));
    await renderApp(`/projects/${KINASE.slug}/notebook/templates/`);
    await screen.findByRole("link", { name: "Experiment" });
    expect(screen.queryByRole("button", { name: "New template" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Use Experiment" })).toBeInTheDocument();
    expect(screen.getByText(/Template managers in Kinase Atlas write its templates/)).toBeVisible();
  });

  it("starts an entry from a template, filed in the folder chosen", async () => {
    onNotebook();
    answer("GET /api/v1/notebook-templates", page([template({ can_manage: false })]));
    answer(`GET /api/v1/notebook-templates/${TEMPLATE_ID}`, template());
    answer(
      `GET /api/v1/projects/${KINASE.id}/folders`,
      page([
        {
          id: FOLDER_ID,
          name: "Round 2",
          parent_id: null,
          position: 0,
          path: [{ id: FOLDER_ID, name: "Round 2" }],
        },
      ]),
    );
    answer(
      `POST /api/v1/notebook-templates/${TEMPLATE_ID}/start-from`,
      entity({ id: ENTRY_ID, hrid: "NBK-000012", type: "iki/core.NotebookEntry" }),
    );
    const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/templates/`);
    await user.click(await screen.findByRole("button", { name: "Use Experiment" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Start an entry from “Experiment”",
    });
    // What it starts with, before it's made.
    expect(await within(dialog).findByText("Purpose")).toBeInTheDocument();
    await user.type(
      within(dialog).getByRole("textbox", { name: /Title of the new entry/ }),
      "SPR binding, ABL1",
    );
    await user.type(within(dialog).getByRole("combobox", { name: /Folder/ }), "Round");
    await user.click(await screen.findByRole("option", { name: "Round 2" }));
    await user.tab();
    await user.click(within(dialog).getByRole("button", { name: "Create entry" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/NBK-000012/");
    });
    expect(calls("POST", `/api/v1/notebook-templates/${TEMPLATE_ID}/start-from`)[0]?.body).toEqual({
      project: KINASE.id,
      title: "SPR binding, ABL1",
      section_date: expect.stringMatching(/^\d{4}-\d\d-\d\d$/) as string,
      type: "iki/core.NotebookEntry",
      entry_kind: "experiment",
      folder: FOLDER_ID,
    });
  });
});

describe("a project's protocols", () => {
  it("creates a protocol with its first version, to write the method next", async () => {
    onNotebook();
    const protocol = {
      id: "00000000-0000-7000-8000-0000000000c1",
      hrid: "NPT-000001",
      title: "HEK293 transient transfection",
      revision: 1,
      archived_at: null,
      owner_project: KINASE.id,
      sharing: { scope: "project" as const, projects: [] },
    };
    answer("POST /api/v1/notebook-protocols", protocol);
    answer(
      `POST /api/v1/notebook-protocols/${protocol.id}/versions`,
      entity({ hrid: "NPV-000001", type: "iki/core.NotebookProtocolVersion" }),
    );
    const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/protocols/`);
    expect(await screen.findByText("No protocols yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "New protocol" }));
    const dialog = await screen.findByRole("alertdialog", { name: "New protocol" });
    await user.type(within(dialog).getByRole("textbox", { name: /Title/ }), protocol.title);
    expect(within(dialog).getByRole("textbox", { name: /Version/ })).toHaveValue("1");
    await user.click(within(dialog).getByRole("button", { name: "Create and write the method" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/NPV-000001/");
    });
    expect(calls("POST", "/api/v1/notebook-protocols")[0]?.body).toEqual({
      project: KINASE.id,
      title: protocol.title,
      sharing: { scope: "project", projects: [] },
    });
    expect(calls("POST", `/api/v1/notebook-protocols/${protocol.id}/versions`)[0]?.body).toEqual({
      version: "1",
      effective_from: expect.stringMatching(/^\d{4}-\d\d-\d\d$/) as string,
      body: [],
    });
  });

  it("guesses each new version's label from the last", () => {
    expect(nextLabel(undefined)).toBe("1");
    expect(nextLabel("1")).toBe("2");
    expect(nextLabel("1.9")).toBe("1.10");
    expect(nextLabel("A")).toBe("");
  });
});

describe("a project's notebook", () => {
  it("finds its experiments", async () => {
    onNotebook();
    answer(
      `GET /api/v1/projects/${KINASE.id}/notebook/entries`,
      page([
        {
          id: ENTRY_ID,
          hrid: "NBK-000001",
          title: "SPR binding, ABL1",
          entry_kind: "experiment",
          type: "iki/core.NotebookEntry",
          revision: 1,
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
          pending: false,
        },
      ]),
    );
    const { user } = await renderApp(`/projects/${KINASE.slug}/notebook/`);
    const table = await screen.findByRole("table", { name: "Entries" });
    expect(table).toHaveTextContent("NBK-000001 · Experiment");
    await user.selectOptions(screen.getByRole("combobox", { name: "Show" }), "Experiments");
    expect(await screen.findByRole("table", { name: "Experiments" })).toBeInTheDocument();
    await waitFor(() => {
      expect(
        calls("GET", `/api/v1/projects/${KINASE.id}/notebook/entries`)
          .at(-1)
          ?.query.get("entry_kind"),
      ).toBe("experiment");
    });
  });

  it("previews what copying an entry carries over and leaves behind, as Iki works it out", async () => {
    onNotebook();
    answer(`GET /api/v1/entities/${ENTRY_ID}/revisions`, page([]));
    answer(`GET /api/v1/projects/${KINASE.id}/notebook/entries`, page([]));
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/revisions/3/copy-preview`, {
      source: ENTRY_ID,
      source_revision: 3,
      body: [{ kind: "section", date: "2026-12-02", heading: "Coating" }],
      protocol: null,
      included: ["section"],
      omitted: ["results", "signatures"],
    });
    answer(
      "GET /api/v1/entities/NBK-000001",
      entity({
        id: ENTRY_ID,
        hrid: "NBK-000001",
        title: "IL-6 ELISA, plate 3",
        type: "iki/core.NotebookEntry",
        revision: 3,
        values: { title: "IL-6 ELISA, plate 3", body: [] },
      }),
    );
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/draft`, {
      id: ENTRY_ID,
      revision: 3,
      edit: 3,
      pending: false,
      body: [],
      correction: null,
    });
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/children`, page([]));
    answer("GET /api/v1/entities/NBK-000001/signatures", { signatures: [], missing: [] });
    const { user } = await renderApp("/entities/NBK-000001/");
    await user.click(await screen.findByRole("button", { name: "More for NBK-000001’s entry" }));
    await user.click(screen.getByRole("menuitem", { name: "Copy into a new entry…" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Copy NBK-000001 into a new entry",
    });
    expect(await within(dialog).findByText("Coating")).toBeInTheDocument();
    expect(within(dialog).getByRole("list", { name: "Carried over" })).toHaveTextContent(
      "Dated sections, with the date you choose",
    );
    expect(within(dialog).getByRole("list", { name: "Left behind" })).toHaveTextContent(
      "ResultsSignatures and review state",
    );
  });
});
