/**
 * Notebook search's passages (ADR 0363), against a fake API: a notebook entry found by what
 * it says shows where, in a project's notebook and in the ⌘K palette: the passage around
 * the words, marked, as text and never markup; the block and section it's in; and a link
 * that opens the entry at the revision it was found in, on that block, or on a captured
 * value's cell, with the value's pinned result a link of its own.
 */

import type { Schemas } from "@ikisci/sdk";
import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it, vi } from "vitest";

import { queryClient } from "./api";
import { entity, field, KINASE, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import type { ServerBlock } from "./notebook";
import {
  AMENDMENT_ANCHOR,
  blockAnchor,
  leadIn,
  matchHref,
  matchPlace,
  REASON_ANCHOR,
  type NotebookMatch,
} from "./notebook-matches";
import { openSearch, type SearchResult } from "./search";
import { SearchPalette } from "./search-palette";
import { answer, page } from "./test-server";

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

const SAMPLE_TYPE: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "acme/lab.Sample",
  plugin: "acme/lab",
  label: "Sample",
  label_plural: "Samples",
  hrid_prefix: "SMP",
  fields: [
    field({ name: "label", label: "Label", type: "string" }),
    field({ name: "purity", label: "Purity", type: "number" }),
  ],
};

const ENTRY = "00000000-0000-7000-8000-00000000ea21";
const PROSE = "00000000-0000-4000-8000-0000000000b1";
const DAY_1 = "00000000-0000-4000-8000-0000000000b2";
const TABLE = "00000000-0000-4000-8000-0000000000b3";
const ROW = "00000000-0000-4000-8000-0000000000c1";

const BODY: ServerBlock[] = [
  { block_id: DAY_1, kind: "section", date: "2026-11-30", heading: "Day 1: transfection" },
  {
    block_id: PROSE,
    kind: "prose",
    prose: [{ text: "Seeded 2e5 HEK293 cells per well in DMEM <b>with</b> 10% FBS." }],
  },
  {
    block_id: TABLE,
    kind: "table",
    table: {
      type: "acme/lab.Sample",
      columns: [{ field: "label" }, { field: "purity" }],
      rows: [{ id: ROW, cells: ["Calibrant A7", 98.5] }],
    },
  },
] as ServerBlock[];

/** The prose match: its passage carries text that looks like markup, to show as text. */
const IN_PROSE: NotebookMatch = {
  revision: 3,
  block_id: PROSE,
  block_kind: "prose",
  section: "Day 1: transfection",
  excerpt: { before: "Seeded 2e5 ", match: "HEK293 cells", after: " per well in DMEM <b>with</b>" },
  row_id: null,
  field: null,
  unit: null,
  result: null,
};

const IN_TABLE: NotebookMatch = {
  revision: 3,
  block_id: TABLE,
  block_kind: "table",
  section: "Day 1: transfection",
  excerpt: { before: "", match: "98.5", after: "" },
  row_id: ROW,
  field: "purity",
  unit: null,
  result: {
    id: "00000000-0000-7000-8000-00000000f001",
    hrid: "SMP-000012",
    type: "acme/lab.Sample",
    revision: 1,
    entry_revision: null,
  },
};

function row(matches: NotebookMatch[]): Schemas["NotebookEntrySummaryOut"] {
  return {
    id: ENTRY,
    hrid: "NBK-000021",
    title: "HEK293 transfection, pIKI-12",
    entry_kind: "experiment",
    type: "iki/core.NotebookEntry",
    revision: 4,
    review: "draft",
    review_label: null,
    signed: false,
    archived: false,
    part_of: null,
    locked: false,
    created_by: null,
    created_at: "2026-11-30T09:00:00Z",
    checkpointed_at: "2026-11-30T17:00:00Z",
    edited_at: "2026-11-30T17:00:00Z",
    edited_by: null,
    pending: false,
    notebook_matches: matches,
  };
}

beforeAll(async () => {
  // jsdom lays nothing out, so it has nothing to scroll into view.
  Element.prototype.scrollIntoView = () => undefined;
  await import("./search-palette-body");
});

describe("where a match is", () => {
  it("says the block and section, or the field and result of a captured value", () => {
    const types = [SAMPLE_TYPE];
    expect(matchPlace(IN_PROSE)).toBe("Text in “Day 1: transfection”");
    expect(matchPlace({ ...IN_PROSE, section: null })).toBe("Text");
    expect(matchPlace({ ...IN_PROSE, block_kind: "section" })).toBe(
      "Section “Day 1: transfection”",
    );
    expect(matchPlace({ ...IN_PROSE, block_kind: "step", section: null })).toBe("Protocol step");
    expect(matchPlace(IN_TABLE, types)).toBe(
      "Purity of SMP-000012, in a result table in “Day 1: transfection”",
    );
    // Without its type, the field as the server names it.
    expect(matchPlace({ ...IN_TABLE, section: null })).toBe(
      "purity of SMP-000012, in a result table",
    );
  });

  it("says what an entry says beside its document, and opens where it shows", () => {
    const step = { ...IN_PROSE, block_kind: "step", section: "Lysis" };
    expect(matchPlace({ ...step, note: "deviation" })).toBe(
      "Deviation from a protocol step in “Lysis”",
    );
    expect(matchPlace({ ...step, note: "skip", section: null })).toBe("Skipped protocol step");
    expect(blockAnchor({ ...step, note: "skip" })).toBe(`block-${String(IN_PROSE.block_id)}`);
    const beside = { ...IN_PROSE, block_id: null, block_kind: null, section: null };
    expect(matchPlace({ ...beside, note: "amendment" })).toBe("Reason for the amendment");
    expect(blockAnchor({ ...beside, note: "amendment" })).toBe(AMENDMENT_ANCHOR);
    expect(matchPlace({ ...beside, note: "return" })).toBe(
      "Reason for returning it for correction",
    );
    expect(matchHref("NBK-000004", { ...beside, revision: 6, note: "return" })).toBe(
      `/entities/NBK-000004/revisions/6/#${REASON_ANCHOR}`,
    );
  });
});

describe("a passage in a grid's one-line cell", () => {
  it("starts at a word shortly before the match", () => {
    expect(leadIn("Seeded 2e5 ", 24)).toBe("Seeded 2e5 ");
    expect(leadIn("then transfected 2 µg pIKI-12 with PEI at ", 24)).toBe(
      "…µg pIKI-12 with PEI at ",
    );
    expect(leadIn("x".repeat(40), 24)).toBe(`…${"x".repeat(24)}`);
  });
});

describe("a passage that mentions records", () => {
  it("says each mention is a record mention, without naming the record", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE, SAMPLE_TYPE]));
    const mentions: NotebookMatch = {
      ...IN_PROSE,
      excerpt: {
        before: "Template: \uFFFC and ",
        match: "aliquot",
        after: " \uFFFC, thawed on ice",
      },
    };
    answer(`GET /api/v1/projects/${KINASE.id}/notebook/entries`, page([row([mentions])]));
    await renderApp("/projects/kinase-atlas/notebook/?q=aliquot");
    const found = await screen.findByRole("list", { name: "Found in NBK-000021" });
    const passage = within(found).getByRole("link", { name: /aliquot/ });
    expect(passage).toHaveTextContent(
      "Template: record mention and aliquot record mention, thawed on ice",
    );
    expect(passage).not.toHaveTextContent("@");
  });
});

describe("a project's notebook, searched", () => {
  it("shows each match's passage as text, marked, and links where it is", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE, SAMPLE_TYPE]));
    answer(`GET /api/v1/projects/${KINASE.id}/notebook/entries`, page([row([IN_PROSE, IN_TABLE])]));
    await renderApp("/projects/kinase-atlas/notebook/?q=hek293");
    const found = await screen.findByRole("list", { name: "Found in NBK-000021" });
    const [prose, table] = within(found).getAllByRole("listitem");
    if (!prose || !table) throw new Error("Expected a match in the text and one in the table.");
    const passage = within(prose).getByRole("link", { name: /HEK293 cells/ });
    expect(passage).toHaveTextContent(
      "Text in “Day 1: transfection”, revision 3 Seeded 2e5 HEK293 cells per well in DMEM <b>with</b>",
    );
    expect(passage).toHaveAttribute("href", `/entities/NBK-000021/revisions/3/#block-${PROSE}`);
    // Only what matched is marked, and what looks like markup is only text.
    expect([...passage.querySelectorAll("mark")].map((m) => m.textContent)).toEqual([
      "HEK293 cells",
    ]);
    expect(passage.querySelector("b")).toBeNull();

    const value = within(table).getByRole("link", { name: /Purity of SMP-000012/ });
    expect(value).toHaveAttribute("href", `/entities/NBK-000021/revisions/3/#cell-${ROW}-purity`);
    expect(within(table).getByRole("link", { name: "SMP-000012, revision 1" })).toHaveAttribute(
      "href",
      "/entities/SMP-000012/revisions/1/",
    );
  });
});

describe("an entry's revision, opened from a match", () => {
  function onRevision(): void {
    withTypes();
    answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE, SAMPLE_TYPE]));
    answer("GET /api/v1/projects", page([KINASE]));
    const shown = entity({
      id: ENTRY,
      hrid: "NBK-000021",
      title: "HEK293 transfection, pIKI-12",
      type: "iki/core.NotebookEntry",
      revision: 4,
      values: { title: "HEK293 transfection, pIKI-12", body: BODY },
    });
    answer("GET /api/v1/entities/NBK-000021", shown);
    answer("GET /api/v1/entities/NBK-000021/revisions/3", {
      number: 3,
      kind: "edited",
      entry: false,
      changed_fields: ["body"],
      reason: "",
      via: "web",
      client: "",
      agent: null,
      run_withheld: false,
      user: null,
      state: null,
      created_at: "2026-11-30T17:00:00Z",
      title: "HEK293 transfection, pIKI-12",
      values: { title: "HEK293 transfection, pIKI-12", body: BODY },
      changes: [],
    });
  }

  it("focuses the block it names, and marks it as the one found", async () => {
    onRevision();
    await renderApp(`/entities/NBK-000021/revisions/3/#block-${PROSE}`);
    const block = await waitFor(() => {
      const found = document.getElementById(`block-${PROSE}`);
      expect(found).toHaveFocus();
      return found;
    });
    expect(block).toHaveClass("nb-block-found");
    expect(block).toHaveTextContent("HEK293 cells");
    expect(document.querySelectorAll(".nb-block-found")).toHaveLength(1);
  });

  it("focuses a captured value's cell, and marks its row and block", async () => {
    onRevision();
    await renderApp(`/entities/NBK-000021/revisions/3/#cell-${ROW}-purity`);
    const cell = await waitFor(() => {
      const found = document.getElementById(`cell-${ROW}-purity`);
      expect(found).toHaveFocus();
      return found;
    });
    expect(cell).toHaveTextContent("98.5");
    expect(cell).toHaveClass("nb-cell-found");
    expect(cell?.closest("tr")).toHaveClass("nb-cell-found");
    expect(document.getElementById(`block-${TABLE}`)).toHaveClass("nb-block-found");
  });
});

describe("the palette", () => {
  it("shows an entry's first passage, how many more, and opens at the match", async () => {
    answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE, SAMPLE_TYPE]));
    const hit: SearchResult = {
      kind: "entity",
      id: ENTRY,
      hrid: "NBK-000021",
      title: "HEK293 transfection, pIKI-12",
      detail: "Notebook entry",
      type: "iki/core.NotebookEntry",
      projects: [{ id: KINASE.id, name: KINASE.name, slug: KINASE.slug }],
      href: "/entities/NBK-000021/?project=kinase-atlas",
      query: null,
      notebook_matches: [IN_PROSE, IN_TABLE],
    };
    answer("GET /api/v1/search", (sent: { query: URLSearchParams }) => ({
      q: sent.query.get("q") ?? "",
      groups: [
        {
          kind: "entities",
          label: "Entities",
          total: 1,
          more_than_total: false,
          href: null,
          results: sent.query.get("q") ? [hit] : [],
        },
      ],
      searched_entities: true,
      recent: [],
      projects_readable: 1,
    }));
    const navigate = vi.fn<(href: string) => void>();
    render(
      <QueryClientProvider client={queryClient}>
        <SearchPalette navigate={navigate} />
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    act(openSearch);
    await user.type(
      await screen.findByRole("combobox", { name: "Search everything you can read" }),
      "hek293",
    );
    const option = await screen.findByRole("option", { name: /HEK293 transfection/ });
    expect(option).toHaveTextContent(
      "Text in “Day 1: transfection”, revision 3: Seeded 2e5 HEK293 cells per well in DMEM <b>with</b> (1 more match)",
    );
    expect([...option.querySelectorAll("mark")].map((m) => m.textContent)).toEqual([
      "HEK293 cells",
    ]);
    expect(option.querySelector("b")).toBeNull();
    expect(option).toHaveAttribute("href", `/entities/NBK-000021/revisions/3/#block-${PROSE}`);
    await user.keyboard("{Enter}");
    expect(navigate).toHaveBeenCalledWith(`/entities/NBK-000021/revisions/3/#block-${PROSE}`);
  });
});
