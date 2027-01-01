/**
 * Amending a signed notebook entry (ADR 0361), against a fake API: an entry's page says
 * first of all whether it's the current conclusion, and links the versions it's chained to
 * at their exact revisions, both ways; a released entry is amended from the revision read,
 * with a reason; and a search hit, a revision and a run's input each say which conclusion is
 * current without changing the version they show.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { entity, field, KINASE, nth, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import type { ServerBlock } from "./notebook";
import { answer, calls, made, page, problem } from "./test-server";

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
    field({ name: "amendment", label: "Amendment", type: "list" }),
  ],
};

/** A signed state: witnessed by a colleague, or released by QA's approval. */
function signedState(
  name: string,
  label: string,
  meaning: "witness" | "approval",
): Schemas["StateOut"] {
  return {
    name,
    label,
    description: null,
    set_by: [],
    locks: true,
    blocks_amount: false,
    reason: null,
    signatures: [
      {
        label,
        meaning,
        meaning_label: meaning === "witness" ? "Witness" : "Approval",
        roles: [],
        statement: `I sign this entry as ${label.toLowerCase()}.`,
        verb: meaning === "witness" ? "Witnessed" : "Approved",
      },
    ],
  };
}

/** The entry type with its review: a research flow's witness, or a regulated flow's QA. */
const REVIEWED_TYPE: Schemas["EntityTypeOut"] = {
  ...NOTEBOOK_TYPE,
  fields: [
    ...NOTEBOOK_TYPE.fields,
    field({
      name: "review",
      label: "Review",
      type: "state",
      initial: "recorded",
      states: [
        {
          name: "recorded",
          label: "Draft",
          description: null,
          set_by: [],
          locks: false,
          blocks_amount: false,
          reason: null,
          signatures: [],
        },
        signedState("witnessed", "Witnessed", "witness"),
        signedState("released", "QA released", "approval"),
      ],
    }),
  ],
};

// A thermal shift assay's chain: the signed original, the addendum that corrected its
// melting temperature, a second addendum that corrected that, and one in review.
const ORIGINAL = "00000000-0000-7000-8000-00000000ea10";
const FIRST_FIX = "00000000-0000-7000-8000-00000000ea12";
const SECOND_FIX = "00000000-0000-7000-8000-00000000ea14";
const IN_REVIEW = "00000000-0000-7000-8000-00000000ea15";

const NAMES: Record<string, [string, string]> = {
  [ORIGINAL]: ["NBK-000010", "ABL1 thermal shift, plate 2"],
  [FIRST_FIX]: ["NBK-000012", "Addendum to NBK-000010: Tm read from the wrong well"],
  [SECOND_FIX]: ["NBK-000014", "Addendum to NBK-000012: buffer blank subtracted twice"],
  [IN_REVIEW]: ["NBK-000015", "Addendum to NBK-000014: replicate 3 excluded"],
};

const REASON = "The Tm was read from well B4, the buffer blank, instead of B3.";

const BODY: ServerBlock[] = [
  {
    block_id: "00000000-0000-4000-8000-0000000000b1",
    kind: "prose",
    prose: [{ text: "ABL1 melts at 48.2 °C with 10 µM imatinib." }],
  },
];

function v(id: string, revision: number) {
  return { id, revision };
}

function entry(id: string, overrides: Partial<Schemas["EntityOut"]> = {}): Schemas["EntityOut"] {
  const [hrid, title] = NAMES[id] ?? ["NBK-000099", "Entry"];
  // As the server says it: a locked record isn't editable as itself.
  const locked = overrides.locked ?? true;
  return entity({
    can: { ...entity().can, edit: !locked },
    id,
    hrid,
    title,
    type: "iki/core.NotebookEntry",
    revision: 4,
    locked: true,
    locked_by: ["review"],
    values: { title, body: BODY },
    ...overrides,
  });
}

/** An entry's page: the entry, its draft as readers read it, and each entry it names. */
function onEntry(shown: Schemas["EntityOut"]): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
  answer(`GET /api/v1/entities/${shown.hrid}`, shown);
  answer(`GET /api/v1/entities/${shown.hrid}/signatures`, { signatures: [], missing: [] });
  answer(`GET /api/v1/notebook-entries/${shown.id}/draft`, {
    id: shown.id,
    revision: shown.revision,
    edit: shown.revision,
    pending: false,
    needs_signing_checkpoint: false,
    body: BODY,
    correction: null,
  });
  answer(`GET /api/v1/notebook-entries/${shown.id}/children`, page([]));
  answer("GET /api/v1/projects", page([KINASE]));
  for (const id of Object.keys(NAMES)) answer(`GET /api/v1/entities/${id}`, entry(id));
}

async function status() {
  return screen.findByRole("note", { name: /conclusion|Superseded/ });
}

function chain(overrides: Partial<Schemas["NotebookAmendmentChain"]>) {
  return {
    amends: null,
    amended_by: null,
    pending: null,
    current: null,
    reason: null,
    ...overrides,
  } satisfies Schemas["NotebookAmendmentChain"];
}

describe("a signed entry's page", () => {
  it("says a superseded version isn't the current conclusion, and links the one that is", async () => {
    onEntry(
      entry(ORIGINAL, {
        amendment_chain: chain({ amended_by: v(FIRST_FIX, 6), current: v(SECOND_FIX, 5) }),
      }),
    );
    await renderApp("/entities/NBK-000010/");
    const note = await status();
    expect(within(note).getByRole("heading", { level: 2 })).toHaveTextContent(
      "Superseded by NBK-000012",
    );
    expect(note).toHaveTextContent(
      "This version isn’t the current conclusion. NBK-000010 was signed and released, and NBK-000012 amends it; NBK-000012 has since been superseded too. The current conclusion is NBK-000014, revision 5.",
    );
    expect(
      within(note).getByRole("link", {
        name: "NBK-000012 · Addendum to NBK-000010: Tm read from the wrong well, revision 6",
      }),
    ).toHaveAttribute("href", "/entities/NBK-000012/revisions/6/");
    expect(
      within(note).getByRole("link", {
        name: "NBK-000014 · Addendum to NBK-000012: buffer blank subtracted twice, revision 5",
      }),
    ).toHaveAttribute("href", "/entities/NBK-000014/revisions/5/");
    expect(
      within(note).getByRole("link", { name: "Open the current conclusion, NBK-000014" }),
    ).toHaveAttribute("href", "/entities/NBK-000014/");
    // It comes before the signatures and the document, which stay as they were signed.
    const main = screen.getByRole("main");
    const first = main.querySelector(".record-main")?.firstElementChild;
    expect(first).toBe(note);
    // Nothing offers to amend a superseded version: the current conclusion is amended.
    expect(screen.queryByRole("button", { name: "Amend with a signed addendum" })).toBeNull();
  });

  it("says the current conclusion amends the version it supersedes, and why", async () => {
    onEntry(
      entry(FIRST_FIX, {
        amendment_chain: chain({
          amends: v(ORIGINAL, 4),
          current: v(FIRST_FIX, 6),
          pending: v(IN_REVIEW, 2),
          reason: REASON,
        }),
      }),
    );
    await renderApp("/entities/NBK-000012/");
    const note = await status();
    expect(within(note).getByRole("heading", { level: 2 })).toHaveTextContent(
      "The current conclusion, with an addendum in review",
    );
    expect(note).toHaveTextContent(
      "NBK-000012 is the current signed conclusion. It amends NBK-000010, revision 4, which it supersedes. NBK-000015 amends it and is in review: until that addendum is signed and released, NBK-000012 stays the current conclusion.",
    );
    expect(
      within(note).getByRole("link", {
        name: "NBK-000010 · ABL1 thermal shift, plate 2, revision 4",
      }),
    ).toHaveAttribute("href", "/entities/NBK-000010/revisions/4/");
    expect(within(note).getByText(REASON)).toBeInTheDocument();
    // An addendum in review has no signed release yet: it opens as it is.
    expect(
      within(note).getByRole("link", {
        name: "NBK-000015 · Addendum to NBK-000014: replicate 3 excluded",
      }),
    ).toHaveAttribute("href", "/entities/NBK-000015/");
    expect(within(note).getByRole("link", { name: "This entry, revision 6" })).toHaveAttribute(
      "href",
      "/entities/NBK-000012/revisions/6/",
    );
    // An addendum is in review already, so another can't be started.
    expect(screen.queryByRole("button", { name: "Amend with a signed addendum" })).toBeNull();
  });

  it("says an addendum in review isn't the current conclusion yet, and what to write", async () => {
    onEntry(
      entry(IN_REVIEW, {
        locked: false,
        locked_by: [],
        revision: 2,
        values: {
          title: NAMES[IN_REVIEW]?.[1],
          body: BODY,
          amendment: [{ entity_id: SECOND_FIX, entity_revision: 5, reason: REASON }],
        },
        amendment_chain: chain({
          amends: v(SECOND_FIX, 5),
          current: v(SECOND_FIX, 5),
          reason: REASON,
        }),
      }),
    );
    await renderApp("/entities/NBK-000015/");
    const note = await status();
    expect(within(note).getByRole("heading", { level: 2 })).toHaveTextContent(
      "An addendum in review: not the current conclusion",
    );
    expect(note).toHaveTextContent(
      "NBK-000015 isn’t the current conclusion yet. It amends NBK-000014, revision 5, and is signed under the same review procedure. It becomes the current conclusion once it’s signed and released; until then, the current conclusion is NBK-000014, revision 5. Write what changed and the corrected conclusion in the entry, then sign it.",
    );
    expect(note).toHaveClass("alert-warning");
    // Its link to what it amends is the status's, not a value among its others.
    expect(screen.queryByText("Amendment")).toBeNull();
  });

  it("starts a reasoned addendum from the released revision read, and opens it", async () => {
    onEntry(entry(SECOND_FIX, { revision: 5 }));
    answer(
      `GET /api/v1/notebook-entries/${SECOND_FIX}/amendments`,
      chain({ current: v(SECOND_FIX, 5) }),
    );
    answer(`POST /api/v1/notebook-entries/${SECOND_FIX}/amendments`, {
      ...entry(IN_REVIEW, { locked: false, revision: 1 }),
      warnings: [],
    });
    answer("GET /api/v1/entities/NBK-000015", entry(IN_REVIEW, { locked: false, revision: 1 }));
    answer("GET /api/v1/entity-types", page([PROTEIN, REVIEWED_TYPE]));
    answer(
      "GET /api/v1/entities/NBK-000014",
      entry(SECOND_FIX, {
        revision: 5,
        values: { title: "Buffer", body: BODY, review: "released" },
      }),
    );
    const { user, router } = await renderApp("/entities/NBK-000014/");
    const doc = await screen.findByRole("region", { name: /: Entry$/ });
    expect(
      await within(doc).findByText(/It’s signed and released, so it can’t change\./),
    ).toBeInTheDocument();
    await user.click(within(doc).getByRole("button", { name: "Amend with a signed addendum" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Amend NBK-000014 with a signed addendum",
    });
    expect(dialog).toHaveTextContent(
      "NBK-000014, revision 5, stays exactly as it was signed, with its signatures.",
    );
    expect(within(dialog).getByRole("textbox", { name: "Addendum title" })).toHaveValue(
      "Addendum to NBK-000014: Addendum to NBK-000012: buffer blank subtracted twice",
    );
    await user.click(within(dialog).getByRole("button", { name: "Start the addendum" }));
    expect(
      within(dialog).getByText("Say why the signed conclusion needs amending."),
    ).toBeInTheDocument();
    expect(calls("POST", `/api/v1/notebook-entries/${SECOND_FIX}/amendments`)).toHaveLength(0);
    await user.type(
      within(dialog).getByRole("textbox", { name: "Reason for the amendment" }),
      "Replicate 3 was pipetted from the wrong master mix.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Start the addendum" }));
    await waitFor(() => {
      expect(calls("POST", `/api/v1/notebook-entries/${SECOND_FIX}/amendments`)).toHaveLength(1);
    });
    expect(
      made(nth(calls("POST", `/api/v1/notebook-entries/${SECOND_FIX}/amendments`), 0)),
    ).toEqual({
      "If-Match": '"5"',
      title: "Addendum to NBK-000014: Addendum to NBK-000012: buffer blank subtracted twice",
      reason: "Replicate 3 was pipetted from the wrong master mix.",
    });
    expect(
      await screen.findByText("Started NBK-000015, an addendum to NBK-000014, revision 5."),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/entities/NBK-000015/");
  });

  it("says a witnessed entry is signed, not released: its flow has no release", async () => {
    onEntry(entry(SECOND_FIX, { revision: 5 }));
    answer(
      `GET /api/v1/notebook-entries/${SECOND_FIX}/amendments`,
      chain({ current: v(SECOND_FIX, 5) }),
    );
    answer("GET /api/v1/entity-types", page([PROTEIN, REVIEWED_TYPE]));
    answer(
      "GET /api/v1/entities/NBK-000014",
      entry(SECOND_FIX, {
        revision: 5,
        values: { title: "Buffer", body: BODY, review: "witnessed" },
      }),
    );
    await renderApp("/entities/NBK-000014/");
    const doc = await screen.findByRole("region", { name: /: Entry$/ });
    expect(
      await within(doc).findByText(
        /^It’s signed, so it can’t change\. A correction is a signed addendum that amends it\./,
      ),
    ).toBeInTheDocument();
    expect(within(doc).queryByText(/released/)).toBeNull();
  });

  it("says why an addendum can't be started when another was meanwhile", async () => {
    onEntry(entry(SECOND_FIX, { revision: 5 }));
    answer(
      `GET /api/v1/notebook-entries/${SECOND_FIX}/amendments`,
      chain({ current: v(SECOND_FIX, 5) }),
    );
    answer(
      `POST /api/v1/notebook-entries/${SECOND_FIX}/amendments`,
      problem(409, "amendment_exists", "This version already has an amendment."),
    );
    const { user } = await renderApp("/entities/NBK-000014/");
    await user.click(await screen.findByRole("button", { name: "More for NBK-000014’s entry" }));
    await user.click(
      await screen.findByRole("menuitem", { name: "Amend with a signed addendum…" }),
    );
    const dialog = await screen.findByRole("alertdialog");
    await user.type(
      within(dialog).getByRole("textbox", { name: "Reason for the amendment" }),
      "Replicate 3 was pipetted from the wrong master mix.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Start the addendum" }));
    expect(
      await within(dialog).findByText("This version already has an amendment."),
    ).toBeInTheDocument();
  });

  it("offers no addendum for an entry locked in review, before its release", async () => {
    onEntry(entry(SECOND_FIX, { revision: 5 }));
    answer(`GET /api/v1/notebook-entries/${SECOND_FIX}/amendments`, chain({}));
    const { user } = await renderApp("/entities/NBK-000014/");
    const doc = await screen.findByRole("region", { name: /: Entry$/ });
    await waitFor(() => {
      expect(calls("GET", `/api/v1/notebook-entries/${SECOND_FIX}/amendments`)).toHaveLength(1);
    });
    expect(
      within(doc).getByText("It’s locked by its review state, so it can’t change."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "More for NBK-000014’s entry" }));
    await screen.findByRole("menuitem", { name: "History and differences" });
    expect(screen.queryByRole("menuitem", { name: /Amend/ })).toBeNull();
  });

  it("offers no addendum to a reader who doesn't edit in its project", async () => {
    onEntry(entry(SECOND_FIX, { revision: 5 }));
    answer(
      `GET /api/v1/notebook-entries/${SECOND_FIX}/amendments`,
      chain({ current: v(SECOND_FIX, 5) }),
    );
    answer("GET /api/v1/projects", page([{ ...KINASE, can: { ...KINASE.can, edit: false } }]));
    await renderApp("/entities/NBK-000014/");
    const doc = await screen.findByRole("region", { name: /: Entry$/ });
    expect(
      await within(doc).findByText("It’s locked by its review state, so it can’t change."),
    ).toBeInTheDocument();
    expect(within(doc).queryByRole("button", { name: /Amend/ })).toBeNull();
  });

  it("says on a past revision of a superseded entry which conclusion is current", async () => {
    onEntry(
      entry(ORIGINAL, {
        amendment_chain: chain({ amended_by: v(FIRST_FIX, 6), current: v(FIRST_FIX, 6) }),
      }),
    );
    answer(`GET /api/v1/entities/NBK-000010/revisions/4`, {
      number: 4,
      kind: "state",
      entry: false,
      changed_fields: ["review"],
      reason: "",
      via: "web",
      client: "",
      agent: null,
      run_withheld: false,
      user: null,
      state: null,
      created_at: "2026-11-20T17:00:00Z",
      title: NAMES[ORIGINAL]?.[1],
      values: { title: NAMES[ORIGINAL]?.[1], body: BODY },
      changes: [],
    });
    await renderApp("/entities/NBK-000010/revisions/4/");
    const note = await status();
    expect(within(note).getByRole("heading", { level: 2 })).toHaveTextContent(
      "Superseded by NBK-000012",
    );
    expect(
      within(note).getByRole("link", { name: "Open the current conclusion, NBK-000012" }),
    ).toHaveAttribute("href", "/entities/NBK-000012/");
  });
});

describe("a notebook's list of entries", () => {
  it("labels a superseded hit and links its own revision and the current conclusion's", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
    const row = (id: string, overrides: Partial<Schemas["NotebookEntrySummaryOut"]>) => ({
      id,
      hrid: NAMES[id]?.[0] ?? "",
      title: NAMES[id]?.[1] ?? "",
      entry_kind: "experiment" as const,
      type: "iki/core.NotebookEntry",
      revision: 4,
      review: "signed",
      review_label: "Signed",
      signed: true,
      archived: false,
      part_of: null,
      locked: true,
      created_by: null,
      created_at: "2026-11-20T09:00:00Z",
      checkpointed_at: "2026-11-20T17:00:00Z",
      edited_at: "2026-11-20T17:00:00Z",
      edited_by: null,
      pending: false,
      ...overrides,
    });
    answer(
      `GET /api/v1/projects/${KINASE.id}/notebook/entries`,
      page([
        row(ORIGINAL, {
          amendment_chain: chain({ amended_by: v(FIRST_FIX, 6), current: v(FIRST_FIX, 6) }),
        }),
        row(FIRST_FIX, {
          revision: 6,
          amendment_chain: chain({
            amends: v(ORIGINAL, 4),
            current: v(FIRST_FIX, 6),
            reason: REASON,
          }),
        }),
      ]),
    );
    await renderApp("/projects/kinase-atlas/notebook/");
    const table = await screen.findByRole("table", { name: /Entries/ });
    const superseded = within(table).getByRole("group", { name: "Superseded" });
    expect(superseded).toHaveTextContent(
      "Superseded This hit is revision 4. The current conclusion is NBK-000012, revision 6.",
    );
    expect(within(superseded).getByRole("link", { name: "revision 4" })).toHaveAttribute(
      "href",
      `/entities/${ORIGINAL}/revisions/4/`,
    );
    expect(
      within(superseded).getByRole("link", { name: "NBK-000012, revision 6" }),
    ).toHaveAttribute("href", "/entities/NBK-000012/revisions/6/");
    const current = within(table).getByRole("group", { name: "Current conclusion" });
    expect(current).toHaveTextContent("Current conclusion Amends NBK-000010, revision 4.");
    // Both are listed already: neither is read again to be named.
    expect(calls("GET", `/api/v1/entities/${ORIGINAL}`)).toHaveLength(0);
    expect(calls("GET", `/api/v1/entities/${FIRST_FIX}`)).toHaveLength(0);
  });
});

describe("a run's inputs", () => {
  it("links the version used, and the current conclusion beside it", async () => {
    // Imported lazily: the run fixtures need their own types answered first.
    const { run } = await import("./run-fixtures");
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer(`GET /api/v1/projects/${KINASE.id}`, KINASE);
    answer("GET /api/v1/actions", page([]));
    answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
    answer("GET /api/v1/runs/RUN-000001/artifacts", page([]));
    answer(`GET /api/v1/entities/${FIRST_FIX}`, entry(FIRST_FIX));
    answer(`GET /api/v1/entities/${IN_REVIEW}`, entry(IN_REVIEW));
    answer(
      "GET /api/v1/runs/RUN-000001",
      run({
        inputs: [
          {
            name: "entry",
            entity: ORIGINAL,
            hrid: "NBK-000010",
            revision: 4,
            amendment_chain: chain({
              amended_by: v(FIRST_FIX, 6),
              current: v(FIRST_FIX, 6),
            }),
          },
        ],
      }),
    );
    await renderApp("/runs/RUN-000001/");
    const inputs = await screen.findByRole("region", { name: "Inputs" });
    expect(within(inputs).getByRole("link", { name: "revision 4" })).toHaveAttribute(
      "href",
      "/entities/NBK-000010/revisions/4/",
    );
    expect(
      await within(inputs).findByRole("link", { name: "NBK-000012, revision 6" }),
    ).toHaveAttribute("href", "/entities/NBK-000012/revisions/6/");
    expect(within(inputs).getByText(/The version used is superseded\./)).toHaveTextContent(
      "The version used is superseded. The current conclusion is NBK-000012, revision 6.",
    );
  });
});

describe("a grid of records", () => {
  // jsdom lays nothing out; the grid draws the rows that fit in its scrolling region.
  const sizes = { clientHeight: 600, clientWidth: 1000, offsetHeight: 600, offsetWidth: 1000 };
  const saved: Record<string, PropertyDescriptor | undefined> = {};
  beforeAll(() => {
    for (const [name, value] of Object.entries(sizes)) {
      saved[name] = Object.getOwnPropertyDescriptor(HTMLElement.prototype, name);
      Object.defineProperty(HTMLElement.prototype, name, { configurable: true, get: () => value });
    }
  });
  afterAll(() => {
    for (const [name, descriptor] of Object.entries(saved)) {
      if (descriptor) Object.defineProperty(HTMLElement.prototype, name, descriptor);
    }
  });

  it("marks a superseded entry, linking the current conclusion's exact revision", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
    answer(
      "POST /api/v1/entities/search",
      page([
        entry(ORIGINAL, {
          amendment_chain: chain({ amended_by: v(FIRST_FIX, 6), current: v(FIRST_FIX, 6) }),
        }),
      ]),
    );
    await renderApp("/entities/?type=iki/core.NotebookEntry");
    const grid = await screen.findByRole("table", { name: /notebook entr/i });
    expect(
      await within(grid).findByRole("link", {
        name: "Superseded: open the current conclusion, revision 6",
      }),
    ).toHaveAttribute("href", `/entities/${FIRST_FIX}/revisions/6/`);
    // Nothing is read to say so.
    expect(calls("GET", `/api/v1/entities/${FIRST_FIX}`)).toHaveLength(0);
  });
});
