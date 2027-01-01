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
import { answer, calls, page, problem } from "./test-server";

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
const DRAFT_ID = "00000000-0000-7000-8000-0000000000f2";
const REPLACEMENT_ID = "00000000-0000-7000-8000-0000000000f3";
const FOLDER_ID = "00000000-0000-7000-8000-0000000000f9";
const ENTRY_ID = "00000000-0000-7000-8000-00000000eb01";

function onNotebook(project: Schemas["ProjectOut"] = KINASE): void {
  withTypes();
  answer("GET /api/v1/projects", page([project]));
  answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
  answer(`GET /api/v1/projects/${KINASE.id}/notebook/entries`, page([]));
  answer("GET /api/v1/notebook-protocols", page([]));
  answer(`GET /api/v1/review-choices/${PROTOCOL_VERSION}`, choices(APPROVAL));
}

const PROTOCOL_VERSION = "iki/core.NotebookProtocolVersion";

/** The project's Research protocol approval, from its starter. */
const APPROVAL: Schemas["ReviewChoiceOut"] = {
  entity_type: PROTOCOL_VERSION,
  project: KINASE.id,
  procedure: "iki/core.notebook_protocol_review@2",
  flow: "research",
  binding: { author: "iki/core.notebook_author", approver: "iki/core.protocol_approver" },
  starter: "iki/core.notebook_protocol_review@1.0.0",
  reason: null,
  chosen_by: ALICE.id,
  chosen_at: "2026-12-01T17:00:00Z",
};

function choices(effective: Schemas["ReviewChoiceOut"] | null): Schemas["ReviewChoicesOut"] {
  return {
    entity_type: PROTOCOL_VERSION,
    default: null,
    project: effective,
    effective,
    fitting: {},
  };
}

function template(overrides: Partial<Schemas["NotebookTemplateOut"]> = {}) {
  return {
    id: TEMPLATE_ID,
    hrid: "NBT-000001",
    title: "Experiment",
    entry_kind: "experiment",
    owner_project: KINASE.id,
    family_id: TEMPLATE_ID,
    edition: 1,
    edit_reason_required: false,
    correction_reason_required: false,
    approved_revision: 3,
    review: "signed",
    review_flow: "research",
    availability: "active",
    retired: null,
    can_start: true,
    revision: 3,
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

function draftTemplate() {
  return template({
    id: DRAFT_ID,
    hrid: "NBT-000002",
    title: "Working outline",
    approved_revision: null,
    review: "recorded",
    can_start: false,
    revision: 1,
  });
}

function editionPath(id: string, revision: number) {
  return `/api/v1/notebook-templates/${id}/revisions/${String(revision)}`;
}

describe("a project's templates", () => {
  it("lets a Template manager add the Experiment template, and opens it", async () => {
    onNotebook(MANAGER);
    answer("GET /api/v1/notebook-templates", page([]));
    const added = { ...draftTemplate(), hrid: "NBT-000001", title: "Experiment" };
    answer("POST /api/v1/notebook-templates", added);
    answer("GET /api/v1/notebook-templates/NBT-000001", added);
    const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/templates/`);
    const nav = screen.getByRole("navigation", { name: "Notebook" });
    expect(within(nav).getByRole("link", { name: "Templates" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(await screen.findByText("No templates yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add the Experiment template" }));
    const dialog = await screen.findByRole("dialog", { name: "Add the Experiment template" });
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
    expect(card).toHaveTextContent("Draft");
    expect(within(card).queryByRole("button", { name: "Use template" })).not.toBeInTheDocument();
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
    answer(`GET ${editionPath(TEMPLATE_ID, 3)}`, template());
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
    const dialog = await screen.findByRole("dialog", {
      name: "Start an entry from “Experiment”",
    });
    // What it starts with, before it's made: the edition, by its number among the
    // template's editions.
    expect(await within(dialog).findByText("Purpose")).toBeInTheDocument();
    expect(within(dialog).getByRole("heading", { level: 3 })).toHaveTextContent(
      `Experiment · edition ${String(template().edition)}`,
    );
    expect(calls("GET", editionPath(TEMPLATE_ID, 3))[0]?.query.get("project")).toBe(KINASE.id);
    // The folder is optional, said once.
    const labels = [...dialog.querySelectorAll("label")].map((l) => l.textContent);
    expect(labels.filter((l) => l.startsWith("Folder"))).toEqual(["Folder (optional)"]);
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

  it("shows a working draft on the Templates tab without offering to use it", async () => {
    onNotebook(MANAGER);
    answer("GET /api/v1/notebook-templates", page([template(), draftTemplate()]));
    await renderApp(`/projects/${KINASE.slug}/notebook/templates/`);
    const draftLink = await screen.findByRole("link", { name: "Working outline" });
    expect(draftLink.closest("tr")).toHaveTextContent("Draft");
    expect(screen.queryByRole("button", { name: "Use Working outline" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Use Experiment" })).toBeVisible();
  });

  it.each([404, 409])(
    "requires a fresh confirmation when starting the selected edition is refused (%i)",
    async (status) => {
      onNotebook(MANAGER);
      const original = template();
      const next = template({
        id: REPLACEMENT_ID,
        hrid: "NBT-000003",
        approved_revision: 5,
        revision: 5,
        body: [{ kind: "prompt", prompt_label: "Revised purpose" }],
      });
      let superseded = false;
      answer("GET /api/v1/notebook-templates", () =>
        page([superseded ? next : original, draftTemplate()]),
      );
      answer(`GET ${editionPath(TEMPLATE_ID, 3)}`, original);
      answer(`GET ${editionPath(REPLACEMENT_ID, 5)}`, next);
      const originalStart = `/api/v1/notebook-templates/${TEMPLATE_ID}/start-from`;
      const replacementStart = `/api/v1/notebook-templates/${REPLACEMENT_ID}/start-from`;
      answer(`POST ${originalStart}`, () => {
        superseded = true;
        return problem(status, "refused", "Choose a current, approved notebook template edition.");
      });
      answer(
        `POST ${replacementStart}`,
        entity({ id: ENTRY_ID, hrid: "NBK-000012", type: "iki/core.NotebookEntry" }),
      );

      const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/`);
      await user.click(await screen.findByRole("button", { name: "New entry" }));
      await user.click(await screen.findByRole("menuitem", { name: "From a template…" }));
      const dialog = within(
        await screen.findByRole("dialog", { name: "Start an entry from a template" }),
      );
      const picker = await dialog.findByRole("combobox", { name: "Template" });
      await user.type(picker, "Working outline");
      expect(screen.queryByRole("option", { name: /Working outline/ })).not.toBeInTheDocument();
      await user.clear(picker);
      await user.type(picker, "Experiment");
      await user.click(await screen.findByRole("option", { name: /Experiment/ }));
      expect(await dialog.findByText("Purpose")).toBeInTheDocument();
      await user.type(dialog.getByRole("textbox", { name: /Title of the new entry/ }), "Assay run");
      await user.click(dialog.getByRole("button", { name: "Create entry" }));

      expect(await dialog.findByText(/A newer edition is available/)).toBeVisible();
      expect(await dialog.findByText("Revised purpose")).toBeVisible();
      expect(dialog.getByRole("textbox", { name: /Title of the new entry/ })).toHaveValue(
        "Assay run",
      );
      expect(calls("POST", originalStart)).toHaveLength(1);
      expect(calls("POST", replacementStart)).toHaveLength(0);
      await user.click(dialog.getByRole("button", { name: "Create entry" }));
      await waitFor(() => {
        expect(router.state.location.pathname).toBe("/entities/NBK-000012/");
      });
      expect(calls("POST", replacementStart)).toHaveLength(1);
    },
  );
});

const RETIRED_WHY =
  "ADP-Glo kit discontinued at our supplier; assay moves to Kinase-Glo Max (SOP change CC-2291).";

/** Edition 2 of the kinase assay's form, retired by Alice with the lab's reason. */
function retiredAssay(overrides: Partial<Schemas["NotebookTemplateOut"]> = {}) {
  return template({
    id: REPLACEMENT_ID,
    hrid: "NBT-000003",
    title: "Kinase activity assay (ADP-Glo)",
    family_id: TEMPLATE_ID,
    edition: 2,
    approved_revision: 2,
    revision: 3,
    availability: "retired",
    can_start: false,
    retired: {
      at: "2026-12-06T18:46:00Z",
      reason: RETIRED_WHY,
      by: { id: ALICE.id, name: ALICE.name },
      agent: null,
    },
    ...overrides,
  });
}

/** A template as its editions list gives it: without its body and sharing. */
function editionRow(of: Schemas["NotebookTemplateOut"]): Schemas["NotebookTemplateSummary"] {
  const summary: Partial<Schemas["NotebookTemplateOut"]> = { ...of };
  delete summary.body;
  delete summary.sharing;
  return summary as Schemas["NotebookTemplateSummary"];
}

describe("a project's retired templates", () => {
  it("lists them under Retired, each with when, by whom and why, and offers none to use", async () => {
    onNotebook(MANAGER);
    answer("GET /api/v1/notebook-templates", (request: { query: URLSearchParams }) =>
      page(
        request.query.get("show") === "retired" || request.query.get("q") === "kinase"
          ? [retiredAssay()]
          : [],
      ),
    );
    const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/templates/`);
    expect(await screen.findByText("No templates yet.")).toBeVisible();
    await user.selectOptions(screen.getByRole("combobox", { name: "Show" }), "retired");
    expect(await screen.findByRole("heading", { name: "Retired templates" })).toBeVisible();
    const row = (
      await screen.findByRole("link", { name: "Kinase activity assay (ADP-Glo)" })
    ).closest("tr");
    expect(row).toHaveTextContent("Retired");
    expect(row).toHaveTextContent(`by ${ALICE.name}`);
    expect(row).toHaveTextContent(`Reason: ${RETIRED_WHY}`);
    expect(screen.queryByRole("button", { name: /^Use / })).not.toBeInTheDocument();
    expect(router.state.location.search).toEqual({ show: "retired" });
    expect(calls("GET", "/api/v1/notebook-templates").at(-1)?.query.get("show")).toBe("retired");

    // Searching those in use finds it too, marked Retired.
    await user.selectOptions(screen.getByRole("combobox", { name: "Show" }), "in_use");
    expect(await screen.findByText("No templates yet.")).toBeVisible();
    await user.type(
      screen.getByRole("searchbox", { name: "Find templates by ID or title" }),
      "kinase",
    );
    await user.click(screen.getByRole("button", { name: "Find" }));
    const found = (
      await screen.findByRole("link", { name: "Kinase activity assay (ADP-Glo)" })
    ).closest("tr");
    expect(found).toHaveTextContent("Retired");
    expect(router.state.location.search).toEqual({ q: "kinase" });
    expect(calls("GET", "/api/v1/notebook-templates").at(-1)?.query.has("show")).toBe(false);
  });

  it("says on its page when, by whom and why it was retired, and drafts a new edition", async () => {
    onNotebook(MANAGER);
    const retired = retiredAssay();
    answer("GET /api/v1/notebook-templates/NBT-000003", retired);
    const summary = editionRow(retired);
    answer(
      "GET /api/v1/notebook-templates/" + REPLACEMENT_ID + "/editions",
      page([
        { ...summary, current: false, approved_at: "2026-12-06T18:30:00Z" },
        {
          ...summary,
          id: TEMPLATE_ID,
          hrid: "NBT-000002",
          edition: 1,
          availability: "active",
          retired: null,
          current: false,
          approved_at: "2026-12-01T17:00:00Z",
        },
      ]),
    );
    const { user } = await renderApp(`/projects/${KINASE.slug}/notebook/templates/NBT-000003/`);
    const card = await screen.findByRole("region", { name: /^Kinase activity assay/ });
    expect(within(card).getByRole("heading", { level: 2 })).toHaveTextContent("Retired");
    expect(card).toHaveTextContent(`by ${ALICE.name}.`);
    expect(card).toHaveTextContent(`Reason: ${RETIRED_WHY}`);
    expect(card).toHaveTextContent(
      "No new entries start from it until a new edition is published.",
    );
    expect(within(card).queryByRole("button", { name: "Use template" })).not.toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Retire" })).not.toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Draft a new edition" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Draft edition 3 of “Kinase activity assay (ADP-Glo)”?",
    });
    expect(dialog).toHaveTextContent(
      "Edition 2 stays retired: no entries start from this template until the new edition is published.",
    );
  });

  it("says why an earlier edition is superseded once a later one is retired", async () => {
    onNotebook(MANAGER);
    const retired = retiredAssay();
    const first = template({
      hrid: "NBT-000002",
      title: "Kinase activity assay (ADP-Glo)",
      can_start: false,
    });
    answer("GET /api/v1/notebook-templates/NBT-000002", first);
    const summary = editionRow(retired);
    const earlier = editionRow(first);
    answer(
      "GET /api/v1/notebook-templates/" + TEMPLATE_ID + "/editions",
      page([
        { ...summary, current: false, approved_at: "2026-12-06T18:30:00Z" },
        { ...earlier, current: false, approved_at: "2026-12-01T17:00:00Z" },
      ]),
    );
    await renderApp(`/projects/${KINASE.slug}/notebook/templates/NBT-000002/`);
    const card = await screen.findByRole("region", { name: /^Kinase activity assay/ });
    expect(card).toHaveTextContent(
      "Superseded: edition 2 was retired, so no edition is in use until a new one is published.",
    );
    expect(within(card).getByRole("heading", { level: 2 })).toHaveTextContent("Superseded");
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
    answer("POST /api/v1/notebook-protocols", {
      protocol,
      first_version: {
        id: "00000000-0000-7000-8000-0000000000c2",
        hrid: "NPV-000001",
        revision: 1,
        protocol: protocol.id,
        version: "1",
        effective_from: "2026-12-06",
        archived_at: null,
        review: "recorded",
        publication: "unpublished",
        startable: false,
      },
    });
    const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/protocols/`);
    expect(await screen.findByText("No protocols yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "New protocol" }));
    const dialog = await screen.findByRole("dialog", { name: "New protocol" });
    await user.type(within(dialog).getByRole("textbox", { name: /Title/ }), protocol.title);
    expect(within(dialog).getByRole("textbox", { name: /Version/ })).toHaveValue("1");
    await user.click(within(dialog).getByRole("button", { name: "Create and write the method" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/NPV-000001/");
    });
    // One request: the protocol and its first version are made together, or neither is.
    expect(calls("POST", "/api/v1/notebook-protocols")[0]?.body).toEqual({
      project: KINASE.id,
      title: protocol.title,
      sharing: { scope: "project", projects: [] },
      first_version: {
        version: "1",
        effective_from: expect.stringMatching(/^\d{4}-\d\d-\d\d$/) as string,
        body: [],
      },
    });
    expect(calls("POST").filter((c) => c.path.endsWith("/versions"))).toEqual([]);
  });

  it("says where an Admin chooses how protocols are approved, before anyone writes one", async () => {
    onNotebook({ ...KINASE, can: { ...KINASE.can, manage: true } });
    answer(`GET /api/v1/review-choices/${PROTOCOL_VERSION}`, choices(null));
    const { user, router } = await renderApp(`/projects/${KINASE.slug}/notebook/protocols/`);
    const note = await screen.findByRole("note");
    expect(note).toHaveTextContent(
      `No one has chosen how ${KINASE.name}’s protocols are approved, so a protocol can’t be written here yet.`,
    );
    expect(screen.getByRole("button", { name: "New protocol" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await user.click(within(note).getByRole("link", { name: "Choose how protocols are approved" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/projects/${KINASE.slug}/settings/starters/`);
    });
  });

  it("tells a scientist who chooses how protocols are approved", async () => {
    onNotebook({ ...KINASE, can: { ...KINASE.can, manage: false } });
    answer(`GET /api/v1/review-choices/${PROTOCOL_VERSION}`, choices(null));
    await renderApp(`/projects/${KINASE.slug}/notebook/protocols/`);
    const note = await screen.findByRole("note");
    expect(note).toHaveTextContent(
      "A project Admin chooses it in Project settings → Starters, under Notebook protocol approval.",
    );
    expect(within(note).queryByRole("link")).toBeNull();
  });

  /** A protocol version with a step written, whose saves Iki refuses with `message` for a
   * reason that `refuses` picks out. */
  function onVersion(
    can: Partial<Schemas["EntityOut"]["can"]>,
    message: string,
    refuses: (reason: string) => boolean,
    more: Partial<Schemas["ProtocolVersionOut"]> = {},
  ): void {
    const VERSION_ID = "00000000-0000-7000-8000-0000000000c2";
    const VERSION_TYPE: Schemas["EntityTypeOut"] = {
      ...NOTEBOOK_TYPE,
      name: PROTOCOL_VERSION,
      label: "Protocol version",
      label_plural: "Protocol versions",
      hrid_prefix: "NPV",
      fields: [
        field({ name: "title", label: "Title", type: "string", required: true }),
        field({ name: "body", label: "Body", type: "list" }),
      ],
    };
    const body: Schemas["ProtocolVersionOut"]["body"] = [
      {
        block_id: "00000000-0000-4000-8000-0000000000a1",
        kind: "step",
        instruction: "Thaw one vial of HEK293 on ice",
        required: true,
      },
    ];
    withTypes();
    answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE, VERSION_TYPE]));
    answer(
      "GET /api/v1/entities/NPV-000001",
      entity({
        id: VERSION_ID,
        hrid: "NPV-000001",
        type: PROTOCOL_VERSION,
        revision: 2,
        values: { title: "HEK293 transient transfection, version 1", body },
        can: {
          edit: true,
          correct: false,
          edit_amount: false,
          draw: false,
          states: {},
          sign: [],
          ...can,
        },
      }),
    );
    answer("GET /api/v1/entities/NPV-000001/provenance", {});
    answer("GET /api/v1/entities/NPV-000001/projects", page([]));
    answer("GET /api/v1/entities/NPV-000001/signatures", { signatures: [], missing: [] });
    const version: Schemas["ProtocolVersionOut"] = {
      id: VERSION_ID,
      hrid: "NPV-000001",
      revision: 2,
      protocol: "",
      version: "1",
      effective_from: "2026-12-06",
      archived_at: null,
      review: "recorded",
      review_flow: "regulated_qc",
      review_procedure: "iki/core.notebook_protocol_review@2",
      publication: "unpublished",
      startable: false,
      approval_revision: null,
      correction_reason_required: false,
      edit_reason_required: false,
      body,
      ...more,
    };
    answer(`GET /api/v1/notebook-protocol-versions/${VERSION_ID}`, version);
    answer(`PATCH /api/v1/notebook-protocol-versions/${VERSION_ID}`, (call: { body: unknown }) =>
      refuses((call.body as { reason: string }).reason)
        ? problem(422, "validation_failed", "Some values are invalid.", [
            { pointer: "#/reason", detail: message },
          ])
        : { ...version, revision: 3 },
    );
  }

  it("asks why a returned version's written method changes, and keeps the edit when Iki refuses", async () => {
    const message = "Give a reason for editing this record after its lock was lifted.";
    onVersion(
      { edit_reason_required: true, archive_reason_required: true },
      message,
      (reason) => reason === "Cut the thaw short",
    );
    const { user } = await renderApp("/entities/NPV-000001/");
    const instruction = await screen.findByRole("textbox", { name: "Instruction" });
    // Unchanged: no reason asked.
    expect(screen.queryByRole("textbox", { name: "Your reason for this change" })).toBeNull();
    await user.type(instruction, " for 2 min");
    const save = screen.getByRole("button", { name: "Save method" });
    await user.click(save);
    const reasonBox = screen.getByRole("textbox", { name: "Your reason for this change" });
    expect(reasonBox).toHaveAccessibleDescription(
      "Give a reason for this correction. It was returned for changes, so each change needs a reason.",
    );
    expect(reasonBox).toHaveAttribute("aria-invalid", "true");
    await waitFor(() => {
      expect(reasonBox).toHaveFocus();
    });
    expect(calls("PATCH")).toEqual([]);

    // Iki's refusal is said on the field too, and the edit stays.
    await user.type(reasonBox, "Cut the thaw short");
    await user.click(save);
    await waitFor(() => {
      expect(reasonBox).toHaveAccessibleDescription(new RegExp(`^${message}`));
    });
    expect(instruction).toHaveValue("Thaw one vial of HEK293 on ice for 2 min");
    await user.clear(reasonBox);
    await user.type(reasonBox, "The SOP limits the thaw to 2 min");
    await user.click(save);
    await waitFor(() => {
      expect(calls("PATCH").at(-1)?.body).toMatchObject({
        reason: "The SOP limits the thaw to 2 min",
        body: [{ kind: "step", instruction: "Thaw one vial of HEK293 on ice for 2 min" }],
      });
    });
  });

  it("saves a regulated draft's changed method without asking why", async () => {
    onVersion({ archive_reason_required: true }, "", () => false);
    const { user } = await renderApp("/entities/NPV-000001/");
    await user.type(await screen.findByRole("textbox", { name: "Instruction" }), " for 2 min");
    expect(screen.queryByRole("textbox", { name: "Your reason for this change" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Save method" }));
    await waitFor(() => {
      expect(calls("PATCH").at(-1)?.body).toMatchObject({ reason: "" });
    });
  });

  it("asks why a regulated project's saved method changes, before saving it", async () => {
    onVersion({}, "", () => false, { correction_reason_required: true });
    const { user } = await renderApp("/entities/NPV-000001/");
    await user.type(await screen.findByRole("textbox", { name: "Instruction" }), " for 2 min");
    const reasonBox = screen.getByRole("textbox", { name: "Your reason for this change" });
    expect(reasonBox).toHaveAccessibleDescription(
      "Changing a saved value on a regulated record needs a reason. It’s kept in its history.",
    );
    await user.click(screen.getByRole("button", { name: "Save method" }));
    expect(reasonBox).toHaveAccessibleDescription(/^Give a reason for changing a saved value\./);
    expect(calls("PATCH")).toEqual([]);
    await user.type(reasonBox, "The SOP limits the thaw to 2 min");
    await user.click(screen.getByRole("button", { name: "Save method" }));
    await waitFor(() => {
      expect(calls("PATCH").at(-1)?.body).toMatchObject({
        reason: "The SOP limits the thaw to 2 min",
      });
    });
  });

  it("says only that a reason is needed when Iki refuses a method for one the page didn't expect", async () => {
    const message = "Give a reason for this change. A pending signature will lapse.";
    onVersion({}, message, (reason) => !reason);
    const { user } = await renderApp("/entities/NPV-000001/");
    const instruction = await screen.findByRole("textbox", { name: "Instruction" });
    await user.type(instruction, " for 2 min");
    expect(screen.queryByRole("textbox", { name: "Your reason for this change" })).toBeNull();
    const save = screen.getByRole("button", { name: "Save method" });
    await user.click(save);
    const reasonBox = await screen.findByRole("textbox", { name: "Your reason for this change" });
    expect(reasonBox).toHaveAccessibleDescription(
      `${message} Iki now needs a reason for changes to this protocol version.`,
    );
    expect(instruction).toHaveValue("Thaw one vial of HEK293 on ice for 2 min");
    await user.type(reasonBox, "The SOP limits the thaw to 2 min");
    await user.click(save);
    await waitFor(() => {
      expect(calls("PATCH").at(-1)?.body).toMatchObject({
        reason: "The SOP limits the thaw to 2 min",
      });
    });
  });

  /** The protocol's page, as its project reads it. */
  function onProtocol(more: Partial<Schemas["NotebookProtocolOut"]> = {}) {
    onNotebook();
    const protocol: Schemas["NotebookProtocolOut"] = {
      id: "00000000-0000-7000-8000-0000000000c1",
      hrid: "NPT-000001",
      title: "HEK293 transient transfection",
      revision: 4,
      archived_at: null,
      owner_project: KINASE.id,
      sharing: { scope: "project", projects: [] },
      correction_reason_required: false,
      edit_reason_required: false,
      ...more,
    };
    answer("GET /api/v1/notebook-protocols/NPT-000001", protocol);
    answer(`GET /api/v1/notebook-protocols/${protocol.id}/versions`, page([]));
    answer(`PATCH /api/v1/notebook-protocols/${protocol.id}`, { ...protocol, revision: 5 });
    return protocol;
  }

  it("asks why a regulated project's protocol is renamed, before renaming it", async () => {
    const protocol = onProtocol({ correction_reason_required: true });
    const { user } = await renderApp(`/projects/${KINASE.slug}/notebook/protocols/NPT-000001/`);
    await user.click(await screen.findByRole("button", { name: "Rename" }));
    const dialog = await screen.findByRole("dialog", { name: "Rename the protocol" });
    const title = within(dialog).getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "HEK293 transient transfection, PEI");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAccessibleDescription(/^Give a reason for this change\./);
    expect(calls("PATCH")).toEqual([]);
    await user.type(reason, "Names the transfection reagent, as SOP-CC-031 does.");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Renamed the protocol.")).toBeInTheDocument();
    expect(calls("PATCH", `/api/v1/notebook-protocols/${protocol.id}`)[0]?.body).toEqual({
      title: "HEK293 transient transfection, PEI",
      reason: "Names the transfection reagent, as SOP-CC-031 does.",
    });
  });

  it("asks for the reason Iki refuses a protocol's sharing without", async () => {
    const protocol = onProtocol();
    const refused = "Give a reason for changing a saved value on this record.";
    answer(
      `PATCH /api/v1/notebook-protocols/${protocol.id}`,
      problem(422, "validation_failed", refused, [{ pointer: "#/reason", detail: refused }]),
    );
    const { user } = await renderApp(`/projects/${KINASE.slug}/notebook/protocols/NPT-000001/`);
    await user.click(await screen.findByRole("button", { name: "Sharing" }));
    const dialog = await screen.findByRole("dialog", { name: /^Share/ });
    expect(within(dialog).queryByRole("textbox", { name: "Reason" })).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Save sharing" }));
    const reason = await within(dialog).findByRole("textbox", { name: "Reason" });
    expect(reason).toHaveAccessibleDescription(new RegExp(`^${refused}`));
    // Said at the top as any refused field is, and focus goes to the reason Iki asks for.
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Check the highlighted fields.",
    );
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    answer(`PATCH /api/v1/notebook-protocols/${protocol.id}`, { ...protocol, revision: 5 });
    await user.type(reason, "Kept to this project until the method is validated.");
    await user.click(within(dialog).getByRole("button", { name: "Save sharing" }));
    expect(await screen.findByText("Saved who can use the protocol.")).toBeInTheDocument();
    expect(
      calls("PATCH", `/api/v1/notebook-protocols/${protocol.id}`).map(
        (c) => (c.body as { reason?: string }).reason,
      ),
    ).toEqual([undefined, "Kept to this project until the method is validated."]);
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
      needs_signing_checkpoint: false,
      body: [],
      correction: null,
    });
    answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/children`, page([]));
    answer("GET /api/v1/entities/NBK-000001/signatures", { signatures: [], missing: [] });
    const { user } = await renderApp("/entities/NBK-000001/");
    await user.click(await screen.findByRole("button", { name: "More for NBK-000001’s entry" }));
    await user.click(screen.getByRole("menuitem", { name: "Copy into a new entry…" }));
    const dialog = await screen.findByRole("dialog", {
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
