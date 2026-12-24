/**
 * A template's editions (ADR 0335, 62u), against a fake API: its page lists them with the
 * one in use, drafts the next from the latest published edition (or opens the one already
 * being drafted), retires the edition in use with a reason, says what publishing a draft
 * takes and where it's signed, asks why each change to a returned draft was made, and
 * compares any two editions block by block, though each edition's blocks have IDs of
 * their own.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { field, KINASE, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import { alignEditions } from "./notebook";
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
const FIRST = "00000000-0000-7000-8000-0000000000f1";
const SECOND = "00000000-0000-7000-8000-0000000000f2";
const THIRD = "00000000-0000-7000-8000-0000000000f3";

type Template = Schemas["NotebookTemplateOut"];
type Edition = Schemas["NotebookTemplateEditionRow"];

const TRANSFER: Template["body"] = [
  {
    block_id: "00000000-0000-4000-8000-0000000000a1",
    kind: "section",
    date: "2026-11-30",
    heading: "Transfer",
  },
  {
    block_id: "00000000-0000-4000-8000-0000000000a2",
    kind: "prose",
    prose: [{ text: "Transfer to nitrocellulose at 100 V for 60 min." }],
  },
  {
    block_id: "00000000-0000-4000-8000-0000000000a3",
    kind: "prompt",
    prompt_label: "Blocking buffer",
  },
];

/** Edition 2, drafted from edition 1 with fresh block IDs: PVDF, and a new prompt. */
const PVDF: Template["body"] = [
  {
    block_id: "00000000-0000-4000-8000-0000000000b1",
    kind: "section",
    date: "2026-11-30",
    heading: "Transfer",
  },
  {
    block_id: "00000000-0000-4000-8000-0000000000b2",
    kind: "prose",
    prose: [{ text: "Transfer to PVDF at 100 V for 60 min." }],
  },
  {
    block_id: "00000000-0000-4000-8000-0000000000b3",
    kind: "prompt",
    prompt_label: "Blocking buffer",
  },
  {
    block_id: "00000000-0000-4000-8000-0000000000b4",
    kind: "prompt",
    prompt_label: "Primary antibody and dilution",
  },
];

function template(overrides: Partial<Template> = {}): Template {
  return {
    id: SECOND,
    hrid: "NBT-000002",
    title: "Western blot",
    entry_kind: "experiment",
    owner_project: KINASE.id,
    family_id: FIRST,
    edition: 2,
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
    body: PVDF,
    ...overrides,
  };
}

function edition(of: Template, overrides: Partial<Edition> = {}): Edition {
  const summary: Partial<Template> = { ...of };
  delete summary.body;
  delete summary.sharing;
  return {
    ...(summary as Omit<Template, "body" | "sharing">),
    current: of.can_start,
    approved_at: of.approved_revision === null ? null : "2026-12-01T16:00:00Z",
    ...overrides,
  };
}

const EDITION_1 = template({
  id: FIRST,
  hrid: "NBT-000001",
  edition: 1,
  can_start: false,
  body: TRANSFER,
});
const EDITION_2 = template();
const DRAFT_3 = template({
  id: THIRD,
  hrid: "NBT-000003",
  edition: 3,
  approved_revision: null,
  review: "recorded",
  can_start: false,
  revision: 1,
});

function onTemplates(project: Schemas["ProjectOut"], editions: Template[]): void {
  withTypes();
  answer("GET /api/v1/projects", page([project]));
  answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
  answer("GET /api/v1/notebook-protocols", page([]));
  answer("GET /api/v1/notebook-templates", page([]));
  const rows = [...editions].reverse().map((t) => edition(t, { current: t.can_start }));
  for (const t of editions) {
    answer(`GET /api/v1/notebook-templates/${t.hrid}`, t);
    answer(`GET /api/v1/notebook-templates/${t.id}/editions`, page(rows));
    answer(`GET /api/v1/notebook-templates/${t.hrid}/editions`, page(rows));
  }
}

const path = (hrid: string) => `/projects/${KINASE.slug}/notebook/templates/${hrid}/`;

describe("a template's editions", () => {
  it("lists them newest first, the one in use marked, each comparable with the one before", async () => {
    onTemplates(MANAGER, [EDITION_1, EDITION_2]);
    await renderApp(path("NBT-000002"));
    const table = await screen.findByRole("table", { name: "Editions" });
    const rows = within(table).getAllByRole("row").slice(1);
    // Published at a time, read in the reader's own time zone.
    expect(rows[0]).toHaveTextContent(
      /^Edition 2 \(this one\)NBT-0000021 Dec 2026, \d\d:\d\d .+CurrentCompare with edition 1$/,
    );
    expect(rows[1]).toHaveTextContent(/^Edition 1NBT-0000011 Dec 2026, \d\d:\d\d .+Superseded$/);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveAttribute("aria-current", "page");
    expect(within(table).getByRole("link", { name: "Edition 1" })).toHaveAttribute(
      "href",
      path("NBT-000001"),
    );
    expect(within(table).getByRole("link", { name: "Compare with edition 1" })).toHaveAttribute(
      "href",
      `${path("NBT-000002")}compare/?from=NBT-000001`,
    );
    const card = screen.getByRole("region", { name: /^Western blot/ });
    expect(card).toHaveTextContent("NBT-000002 · Edition 2 · Starts experiments");
    expect(card).toHaveTextContent("Published by its author: entries start from this edition.");
  });

  it("drafts the next edition from the one in use, and opens it to be written", async () => {
    onTemplates(MANAGER, [EDITION_1, EDITION_2]);
    answer(`POST /api/v1/notebook-templates/${SECOND}/editions`, DRAFT_3);
    answer("GET /api/v1/notebook-templates/NBT-000003", DRAFT_3);
    const { user, router } = await renderApp(path("NBT-000002"));
    await user.click(await screen.findByRole("button", { name: "Draft the next edition" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Draft edition 3 of “Western blot”?",
    });
    expect(dialog).toHaveTextContent("Until it’s published, entries keep starting from edition 2.");
    await user.click(within(dialog).getByRole("button", { name: "Draft it" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(path("NBT-000003"));
    });
    expect(router.state.location.search).toEqual({ edit: true });
    // Opened to be written.
    expect(await screen.findByRole("region", { name: "Editing Western blot" })).toBeVisible();
    const [made] = calls("POST", `/api/v1/notebook-templates/${SECOND}/editions`);
    expect(made?.headers.get("If-Match")).toBe('"3"');
  });

  it("opens the edition already being drafted rather than drafting another", async () => {
    onTemplates(MANAGER, [EDITION_1, EDITION_2, DRAFT_3]);
    await renderApp(path("NBT-000002"));
    const card = await screen.findByRole("region", { name: /^Western blot/ });
    await within(card).findByText(/Edition 3 is being drafted from it/);
    expect(within(card).getByRole("link", { name: "Open edition 3" })).toHaveAttribute(
      "href",
      path("NBT-000003"),
    );
    expect(within(card).queryByRole("button", { name: "Draft the next edition" })).toBeNull();
    // Only the latest published edition seeds one.
    expect(screen.queryByRole("button", { name: "Retire" })).toBeInTheDocument();
  });

  it("offers neither to readers who don't keep the project's templates", async () => {
    onTemplates(KINASE, [EDITION_1, { ...EDITION_2, can_manage: false }]);
    await renderApp(path("NBT-000002"));
    await screen.findByRole("table", { name: "Editions" });
    expect(screen.queryByRole("button", { name: "Draft the next edition" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Retire" })).toBeNull();
  });

  it("retires the edition in use only with a reason", async () => {
    onTemplates(MANAGER, [EDITION_1, EDITION_2]);
    answer(`POST /api/v1/entities/${SECOND}/states/availability`, {});
    const { user } = await renderApp(path("NBT-000002"));
    await user.click(await screen.findByRole("button", { name: "Retire" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Retire edition 2 of “Western blot”?",
    });
    await user.click(within(dialog).getByRole("button", { name: "Retire it" }));
    expect(
      within(dialog).getByText("Say why it’s retired: it’s kept in its history."),
    ).toBeInTheDocument();
    expect(calls("POST", `/api/v1/entities/${SECOND}/states/availability`)).toEqual([]);
    await user.type(
      within(dialog).getByRole("textbox", { name: "Reason" }),
      "Transfer moved to the iBlot 3 SOP.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Retire it" }));
    await waitFor(() => {
      expect(calls("POST", `/api/v1/entities/${SECOND}/states/availability`)).toHaveLength(1);
    });
    const [sent] = calls("POST", `/api/v1/entities/${SECOND}/states/availability`);
    expect(sent?.body).toEqual({ state: "retired", reason: "Transfer moved to the iBlot 3 SOP." });
    expect(sent?.headers.get("If-Match")).toBe('"3"');
  });
});

describe("publishing a draft edition", () => {
  it("says its author signs it, on its record's page, in a research project", async () => {
    onTemplates(MANAGER, [EDITION_1, EDITION_2, DRAFT_3]);
    await renderApp(path("NBT-000003"));
    const card = await screen.findByRole("region", { name: /^Western blot/ });
    expect(card).toHaveTextContent(
      "Draft. When it’s ready, its author signs it, which publishes it.",
    );
    expect(within(card).getByRole("link", { name: "Sign it to publish it" })).toHaveAttribute(
      "href",
      "/entities/NBT-000003/",
    );
    expect(
      await within(card).findByRole("link", { name: "What changed since edition 2" }),
    ).toHaveAttribute("href", `${path("NBT-000003")}compare/?from=NBT-000002`);
  });

  it("sends its approver to sign what's submitted under Regulated QC", async () => {
    const submitted = {
      ...DRAFT_3,
      review: "submitted",
      review_flow: "regulated_qc",
      can_manage: false,
    };
    onTemplates(KINASE, [EDITION_1, EDITION_2, submitted]);
    await renderApp(path("NBT-000003"));
    const card = await screen.findByRole("region", { name: /^Western blot/ });
    expect(card).toHaveTextContent("Submitted. An approver who didn’t write it signs its approval");
    expect(
      within(card).getByRole("link", { name: "Review it and sign its approval" }),
    ).toHaveAttribute("href", "/entities/NBT-000003/");
    expect(within(card).queryByRole("button", { name: "Edit" })).toBeNull();
  });

  it("asks why each change to a returned draft was made", async () => {
    const returned = {
      ...DRAFT_3,
      review_flow: "regulated_qc",
      edit_reason_required: true,
      revision: 4,
    };
    onTemplates(MANAGER, [EDITION_1, EDITION_2, returned]);
    answer(`PATCH /api/v1/notebook-templates/${THIRD}`, { ...returned, revision: 5 });
    const { user } = await renderApp(path("NBT-000003"));
    const card = await screen.findByRole("region", { name: /^Western blot/ });
    expect(card).toHaveTextContent("Returned for correction. Each change needs a reason");
    expect(within(card).getByRole("heading", { level: 2 })).toHaveTextContent("Returned");
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("region", { name: "Editing Western blot" });
    await user.click(within(editor).getByRole("button", { name: "Save template" }));
    expect(
      within(editor).getByText("It was returned for correction: say what you changed and why."),
    ).toBeInTheDocument();
    expect(calls("PATCH", `/api/v1/notebook-templates/${THIRD}`)).toEqual([]);
    await user.type(
      within(editor).getByRole("textbox", { name: "Reason for these changes" }),
      "Named the antibody's dilution, as the approver asked.",
    );
    await user.click(within(editor).getByRole("button", { name: "Save template" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/notebook-templates/${THIRD}`)).toHaveLength(1);
    });
    const [sent] = calls("PATCH", `/api/v1/notebook-templates/${THIRD}`);
    expect((sent?.body as { reason: string }).reason).toBe(
      "Named the antibody's dilution, as the approver asked.",
    );
  });
});

describe("a regulated project's templates", () => {
  const REGULATED = { ...MANAGER, regulated: true };

  it("asks why a draft's saved contents change, before saving", async () => {
    const draft = { ...DRAFT_3, correction_reason_required: true };
    onTemplates(REGULATED, [EDITION_1, EDITION_2, draft]);
    answer(`PATCH /api/v1/notebook-templates/${THIRD}`, { ...draft, revision: 2 });
    const { user } = await renderApp(path("NBT-000003"));
    const card = await screen.findByRole("region", { name: /^Western blot/ });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("region", { name: "Editing Western blot" });
    const reason = within(editor).getByRole("textbox", { name: "Reason for these changes" });
    expect(reason).toHaveAccessibleDescription(
      "Kinase Atlas is regulated: changing what’s saved in the draft needs a reason. The reason is kept with the change.",
    );
    await user.click(within(editor).getByRole("button", { name: "Save template" }));
    expect(reason).toHaveAccessibleDescription(/^Give a reason for changing what’s saved in it\./);
    expect(calls("PATCH")).toEqual([]);
    await user.type(reason, "Blocking time is 1 h, not 30 min, per SOP-WB-002.");
    await user.click(within(editor).getByRole("button", { name: "Save template" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/notebook-templates/${THIRD}`)).toHaveLength(1);
    });
    expect(
      (calls("PATCH", `/api/v1/notebook-templates/${THIRD}`)[0]?.body as { reason: string }).reason,
    ).toBe("Blocking time is 1 h, not 30 min, per SOP-WB-002.");
  });

  it("says Iki's refusal at the reason, where the draft didn't say it needs one", async () => {
    onTemplates(REGULATED, [EDITION_1, EDITION_2, DRAFT_3]);
    const refused = "Give a reason for changing a saved value on this record.";
    answer(
      `PATCH /api/v1/notebook-templates/${THIRD}`,
      problem(422, "validation_failed", refused, [{ pointer: "#/reason", detail: refused }]),
    );
    const { user } = await renderApp(path("NBT-000003"));
    const card = await screen.findByRole("region", { name: /^Western blot/ });
    await user.click(within(card).getByRole("button", { name: "Edit" }));
    const editor = await screen.findByRole("region", { name: "Editing Western blot" });
    expect(
      within(editor).queryByRole("textbox", { name: /^Reason for these changes/ }),
    ).not.toBeInTheDocument();
    await user.click(within(editor).getByRole("button", { name: "Save template" }));
    const reason = await within(editor).findByRole("textbox", {
      name: "Reason for these changes",
    });
    expect(reason).toHaveAccessibleDescription(new RegExp(`^${refused}`));
    answer(`PATCH /api/v1/notebook-templates/${THIRD}`, { ...DRAFT_3, revision: 2 });
    await user.type(reason, "Blocking time is 1 h, not 30 min, per SOP-WB-002.");
    await user.click(within(editor).getByRole("button", { name: "Save template" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/notebook-templates/${THIRD}`)).toHaveLength(2);
    });
    expect(
      calls("PATCH", `/api/v1/notebook-templates/${THIRD}`).map(
        (c) => (c.body as { reason: string }).reason,
      ),
    ).toEqual(["", "Blocking time is 1 h, not 30 min, per SOP-WB-002."]);
  });

  it("archives a draft only with a reason", async () => {
    onTemplates(REGULATED, [EDITION_1, EDITION_2, DRAFT_3]);
    answer(`PATCH /api/v1/notebook-templates/${THIRD}`, {
      ...DRAFT_3,
      archived_at: "2026-12-20T10:00:00Z",
    });
    const { user } = await renderApp(path("NBT-000003"));
    const card = await screen.findByRole("region", { name: /^Western blot/ });
    await user.click(within(card).getByRole("button", { name: "Archive" }));
    const dialog = await screen.findByRole("alertdialog", { name: /^Archive/ });
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAccessibleDescription(
      "Give a reason for this change. Why, for the record. It’s kept in its history.",
    );
    expect(calls("PATCH")).toHaveLength(0);
    await user.type(reason, "Drafted in error: edition 2 stays in use.");
    await user.click(within(dialog).getByRole("button", { name: "Archive" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/notebook-templates/${THIRD}`)).toHaveLength(1);
    });
    expect(calls("PATCH")[0]?.body).toMatchObject({
      archived: true,
      reason: "Drafted in error: edition 2 stays in use.",
    });
  });
});

describe("comparing editions", () => {
  it("matches blocks by what they say, and shows what the later edition changed", async () => {
    onTemplates(MANAGER, [EDITION_1, { ...EDITION_2, title: "Western blot, PVDF" }]);
    await renderApp(`${path("NBT-000002")}compare/`);
    const facts = await screen.findByRole("heading", { name: "Edition 1 to edition 2" });
    const card = facts.closest("section");
    if (!card) throw new Error("Expected the comparison's card.");
    expect(card).toHaveTextContent("TitleWestern blot → Western blot, PVDF");
    const diff = await within(card).findByRole("list", { name: "Differences, block by block" });
    expect(
      within(diff)
        .getAllByRole("listitem")
        .map((row) => row.textContent),
    ).toEqual([
      "EditedTransfer to nitrocellulosePVDF at 100 V for 60 min.",
      "AddedPrimary antibody and dilution",
    ]);
    expect(within(card).getByRole("combobox", { name: "Earlier edition" })).toHaveValue(
      "NBT-000001",
    );
    expect(within(card).getByRole("combobox", { name: "Later edition" })).toHaveValue("NBT-000002");
  });

  it("aligns a fresh draft's blocks with the edition it was drafted from", () => {
    const { before, after } = alignEditions(TRANSFER, PVDF);
    expect(before.map((b) => b.block_id)).toEqual(["e0", "e1", "e2"]);
    // The section and prompt alike, the text edited in place, the new prompt added.
    expect(after.map((b) => b.block_id)).toEqual(["e0", "e1", "e2", "n3"]);
  });
});
