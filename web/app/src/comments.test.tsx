/**
 * Discussion on a record (ADR 0362), against a fake API: threads pinned to the revision
 * read, mentions picked from the people who read the record, replies, edits and deletions
 * made from the version read, resolving and reopening, each message's history, a block's
 * own button on a notebook entry, a mention's reply from the inbox, the record's audit trail
 * and the search palette. Text is literal everywhere: nothing a comment says is markup.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it } from "vitest";

import {
  anchorChoices,
  anchorLabel,
  blockOf,
  bodyOf,
  bodyPieces,
  mentionAt,
  mentionsIn,
  type CommentMessage,
  type CommentThread,
} from "./comments";
import { entity, field, nth, PROTEIN, PROTEIN_ID, renderApp, withTypes } from "./entity-fixtures";
import type { ServerBlock } from "./notebook";
import { commentExcerpt } from "./search-palette-body";
import {
  answer,
  calls,
  made,
  ME,
  notification,
  page,
  problem,
  stale,
  type Sent,
} from "./test-server";

const ADA = { id: "00000000-0000-7000-8000-0000000000a2", name: "Ada Lovelace" };
const MAURICE = { id: "00000000-0000-7000-8000-000000000002", name: "Maurice Wilkins" };
const ROSALIND = { id: ME.id, name: ME.name };
const T1 = "00000000-0000-7000-8000-0000000c0001";
const T2 = "00000000-0000-7000-8000-0000000c0002";
const M1 = "00000000-0000-7000-8000-0000000d0001";
const M2 = "00000000-0000-7000-8000-0000000d0002";
const THREADS = "/api/v1/entities/PRT-000001/comment-threads";
const PEOPLE = "/api/v1/entities/PRT-000001/comment-people";

function thread(overrides: Partial<CommentThread> = {}): CommentThread {
  return {
    id: T1,
    entity: PROTEIN_ID,
    revision: 2,
    anchor: "entity",
    block_id: null,
    row_id: null,
    original_position: null,
    current_revision: 2,
    current_position: null,
    author: ADA,
    created_at: "2026-11-30T09:00:00Z",
    resolved_at: null,
    resolved_by: null,
    message_count: 2,
    version: 1,
    can: { resolve: false },
    unavailable_mentions: [],
    ...overrides,
  };
}

function message(overrides: Partial<CommentMessage> = {}): CommentMessage {
  return {
    id: M1,
    thread: T1,
    author: ADA,
    agent: null,
    body: "Is the molecular weight from the mature chain or the precursor?",
    created_at: "2026-11-30T09:00:00Z",
    deleted_at: null,
    version: 1,
    mentions: [],
    unavailable_mentions: [],
    ...overrides,
  };
}

const REPLY = message({
  id: M2,
  author: ROSALIND,
  body: "Mature chain: the signal peptide is cut. @Ada Lovelace see the <b>UniProt</b> note.",
  created_at: "2026-11-30T10:00:00Z",
  mentions: [ADA],
});

function onProtein(threads: CommentThread[] = [thread()]): void {
  withTypes();
  answer("GET /api/v1/entities/PRT-000001", entity());
  answer("GET /api/v1/entities/PRT-000001/provenance", {});
  answer("GET /api/v1/entities/PRT-000001/signatures", { signatures: [], missing: [] });
  answer(`GET ${THREADS}`, page(threads));
  answer(`GET /api/v1/comment-threads/${T1}/messages`, page([message(), REPLY]));
  answer(`GET /api/v1/comment-threads/${T2}/messages`, page([message({ id: "m-t2", thread: T2 })]));
  answer(`GET ${PEOPLE}`, ({ query }: Sent) => {
    const q = (query.get("q") ?? "").toLowerCase();
    const everyone = [
      { ...ADA, email: "ada@example.com" },
      { ...MAURICE, email: "maurice@example.com" },
    ];
    return page(everyone.filter((p) => p.name.toLowerCase().includes(q)));
  });
}

async function discussion() {
  return screen.findByRole("region", { name: /^Discussion/ });
}

/** The record's Discussion, opened with its button: its threads load then. */
async function opened(user: { click: (element: Element) => Promise<void> }) {
  const region = await discussion();
  await user.click(await within(region).findByRole("button", { name: "Show the discussion" }));
  return region;
}

beforeAll(async () => {
  // The discussion loads when it's opened: compiled here, not in a test's wait for it.
  await import("./pages/record-discussion");
});

beforeEach(() => {
  Element.prototype.scrollIntoView = () => undefined;
});

describe("what a comment says", () => {
  it("finds the name being typed after an @, and only there", () => {
    expect(mentionAt("Ask @ad", 7)).toEqual({ start: 4, query: "ad" });
    expect(mentionAt("@Ada Love", 9)).toEqual({ start: 0, query: "Ada Love" });
    expect(mentionAt("rosalind@example.com", 20)).toBeNull();
    expect(mentionAt("Ask @ada\nnext", 13)).toBeNull();
    expect(mentionAt("@a b c d", 8)).toBeNull();
  });

  it("sends only the people the text still names, once each", () => {
    const picked = [ADA, MAURICE, ADA];
    expect(mentionsIn("@Ada Lovelace and @Ada Lovelace", picked)).toEqual([ADA.id]);
    expect(mentionsIn("No one now", picked)).toEqual([]);
  });

  it("marks mentions in text without reading any of it as markup", () => {
    expect(bodyPieces("Hi @Ada Lovelace, <b>bold</b>", [ADA])).toEqual([
      { text: "Hi ", mention: false },
      { text: "@Ada Lovelace", mention: true },
      { text: ", <b>bold</b>", mention: false },
    ]);
  });

  it("offers the record, each block and each observation as places for a thread", () => {
    const body: ServerBlock[] = [
      { block_id: "b1", kind: "section", date: "2026-11-30", heading: "Purity" },
      {
        block_id: "b2",
        kind: "table",
        table: {
          type: "acme/protein.PurityCheck",
          columns: [{ field: "purity" }, { field: "lot" }],
          rows: [{ id: "r1", cells: [97.1, "Lot 4"] }],
        },
      },
    ];
    expect(anchorChoices(body).map((c) => [c.key, c.label])).toEqual([
      ["entity", "The whole record"],
      ["b1", "Section “Purity”"],
      ["b2", "Result table “acme/protein.PurityCheck”"],
      ["b2:r1", "Result table “acme/protein.PurityCheck”, Row 1: 97.1, Lot 4"],
    ]);
    const on = thread({ anchor: "observation", block_id: "b2", row_id: "r1" });
    expect(anchorLabel(on, body)).toBe(
      "On Row 1: 97.1, Lot 4 of Result table “acme/protein.PurityCheck”",
    );
  });

  it("reads a revision's blocks as a draft has them, without the parts they haven't", () => {
    const body = bodyOf({
      body: [{ block_id: "b1", kind: "entity", entity_id: PROTEIN_ID, caption: null }],
    });
    expect(body).toEqual([{ block_id: "b1", kind: "entity", entity_id: PROTEIN_ID }]);
    expect(anchorChoices(body).map((c) => c.label)).toEqual(["The whole record", "Record"]);
  });

  it("reads a revision's body once, however many of its blocks ask for themselves", () => {
    const values = {
      body: [
        { block_id: "b1", kind: "entity", entity_id: PROTEIN_ID, caption: null },
        { block_id: "b2", kind: "heading", text: "Purity", level: 2 },
      ],
    };
    expect(bodyOf(values)).toBe(bodyOf(values));
    expect(blockOf(values, "b2")).toBe(bodyOf(values)[1]);
    expect(blockOf(values, "b1")).toEqual({
      block_id: "b1",
      kind: "entity",
      entity_id: PROTEIN_ID,
    });
    expect(blockOf(values, "b3")).toBeUndefined();
    expect(blockOf(undefined, "b1")).toBeUndefined();
  });

  it("cuts a long comment around what was searched for", () => {
    const body = `${"Calibrated the plate reader. ".repeat(6)}Lysozyme melted at 72 °C, then the rest.`;
    const excerpt = commentExcerpt(body, "melted", 60);
    expect(excerpt.startsWith("…")).toBe(true);
    expect(excerpt).toContain("Lysozyme melted at 72");
  });
});

describe("a record's discussion", () => {
  it("shows each thread on the revision it's pinned to, its messages as text", async () => {
    onProtein([thread({ revision: 1, current_revision: 2 })]);
    const { user } = await renderApp("/entities/PRT-000001/");
    const region = await discussion();
    expect(region).toHaveTextContent("they don’t change its values, its revisions or its");
    // Until it's opened, the section says how many threads there are, and nothing of them.
    expect(await within(region).findByText("1 open thread.")).toBeVisible();
    expect(within(region).queryByRole("article")).not.toBeInTheDocument();
    await user.click(within(region).getByRole("button", { name: "Show the discussion" }));
    const card = await within(region).findByRole("article", { name: "On the record" });
    // Opening it puts focus on its first thread.
    await waitFor(() => {
      expect(within(card).getByRole("heading", { name: "On the record" })).toHaveFocus();
    });
    expect(card).toHaveTextContent("On revision 1. The record is at revision 2 now.");
    expect(within(card).getByRole("link", { name: "Open revision 1" })).toHaveAttribute(
      "href",
      "/entities/PRT-000001/revisions/1/",
    );
    const messages = await within(card).findByRole("list", { name: /^Messages/ });
    const items = within(messages).getAllByRole("listitem");
    expect(items[1]).toHaveTextContent("see the <b>UniProt</b> note.");
    expect(items[1]?.querySelector("b")).toBeNull();
    expect(within(items[1] ?? card).getByText("@Ada Lovelace")).toHaveClass("comment-mention");
    // Only its author can resolve it.
    expect(within(card).queryByRole("button", { name: /^Resolve/ })).not.toBeInTheDocument();
  });

  it("starts a thread from the revision read, mentioning someone picked by keys", async () => {
    onProtein([]);
    answer(`POST ${THREADS}`, () => {
      answer(`GET ${THREADS}`, page([thread({ id: T2 })]));
      return thread({ id: T2, unavailable_mentions: [MAURICE.id] });
    });
    const { user } = await renderApp("/entities/PRT-000001/");
    const region = await discussion();
    await user.click(await within(region).findByRole("button", { name: "Start a discussion" }));
    const box = await within(region).findByRole("textbox", { name: "Your comment" });
    expect(box).toHaveFocus();
    expect(region).toHaveTextContent("It’s on revision 2, as you read it.");
    await user.type(box, "Could @ma");
    const list = await within(region).findByRole("listbox", { name: "Mention someone" });
    await waitFor(() => {
      expect(within(list).getAllByRole("option")).toHaveLength(1);
    });
    await user.keyboard("{Enter}");
    expect(box).toHaveValue("Could @Maurice Wilkins ");
    expect(within(region).queryByRole("listbox")).not.toBeInTheDocument();
    await user.type(box, "rerun the gel?");
    await user.click(within(region).getByRole("button", { name: "Comment" }));
    await waitFor(() => {
      expect(calls("POST", THREADS)).toHaveLength(1);
    });
    expect(made(nth(calls("POST", THREADS), 0))).toEqual({
      revision: 2,
      anchor: "entity",
      body: "Could @Maurice Wilkins rerun the gel?",
      mentions: [MAURICE.id],
    });
    // Whom the server didn't tell, by name, in the new thread.
    expect(await within(region).findByText(/Not told: Maurice Wilkins\./)).toBeInTheDocument();
  });

  it("never picks someone the text no longer names, while the answer for it is coming", async () => {
    onProtein([]);
    const { user } = await renderApp("/entities/PRT-000001/");
    const region = await discussion();
    await user.click(await within(region).findByRole("button", { name: "Start a discussion" }));
    const box = await within(region).findByRole("textbox", { name: "Your comment" });
    await user.type(box, "@");
    const list = await within(region).findByRole("listbox", { name: "Mention someone" });
    await waitFor(() => {
      expect(within(list).getAllByRole("option")).toHaveLength(2);
    });
    // Ada is first; "ma" names only Maurice, before its own answer comes.
    await user.type(box, "ma{Enter}");
    expect(box).toHaveValue("@Maurice Wilkins ");
  });

  it("closes the suggestions with Esc, and cancels the comment with a second Esc", async () => {
    onProtein([]);
    const { user } = await renderApp("/entities/PRT-000001/");
    const region = await discussion();
    const start = await within(region).findByRole("button", { name: "Start a discussion" });
    await user.click(start);
    const box = await within(region).findByRole("textbox", { name: "Your comment" });
    await user.type(box, "@ad");
    await within(region).findByRole("listbox", { name: "Mention someone" });
    await user.keyboard("{Escape}");
    expect(within(region).queryByRole("listbox")).not.toBeInTheDocument();
    expect(box).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(within(region).queryByRole("textbox")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(within(region).getByRole("button", { name: "Start a discussion" })).toHaveFocus();
    });
  });

  it("replies, and edits and deletes its writer's own message from the version read", async () => {
    onProtein();
    answer(`POST /api/v1/comment-threads/${T1}/messages`, message({ id: "new", author: ROSALIND }));
    answer(`PATCH /api/v1/comment-threads/${T1}/messages/${M2}`, stale(2));
    answer(`DELETE /api/v1/comment-threads/${T1}/messages/${M2}`, {
      ...REPLY,
      body: null,
      deleted_at: "2026-11-30T11:00:00Z",
      version: 2,
    });
    const { user } = await renderApp("/entities/PRT-000001/");
    const region = await opened(user);
    const card = await within(region).findByRole("article", { name: "On the record" });
    await user.type(within(card).getByRole("textbox", { name: "Reply" }), "Thanks, agreed.");
    await user.click(within(card).getByRole("button", { name: "Reply" }));
    await waitFor(() => {
      expect(calls("POST", `/api/v1/comment-threads/${T1}/messages`)).toHaveLength(1);
    });
    await waitFor(() => {
      expect(within(card).getByRole("textbox", { name: "Reply" })).toHaveValue("");
    });

    // Only Rosalind's own message has Edit and Delete.
    expect(within(card).getAllByRole("button", { name: "Edit your comment" })).toHaveLength(1);
    await user.click(within(card).getByRole("button", { name: "Edit your comment" }));
    const edit = within(card).getByRole("textbox", { name: "Edit your comment" });
    expect(edit).toHaveFocus();
    await user.clear(edit);
    await user.type(edit, "Mature chain.");
    // Someone (an agent acting for Rosalind) edited it meanwhile: it's read again first.
    answer(
      `GET /api/v1/comment-threads/${T1}/messages`,
      page([message(), { ...REPLY, version: 2 }]),
    );
    await user.click(within(card).getByRole("button", { name: "Save" }));
    expect(made(nth(calls("PATCH", `/api/v1/comment-threads/${T1}/messages/${M2}`), 0))).toEqual({
      "If-Match": '"1"',
      body: "Mature chain.",
      mentions: [],
    });
    expect(await within(card).findByText(/This message changed since you started/)).toBeVisible();
    await user.click(within(card).getByRole("button", { name: "Cancel" }));

    await user.click(within(card).getByRole("button", { name: "Delete your comment" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Delete your comment?" });
    expect(dialog).toHaveTextContent("What it said stays in its history");
    await user.click(within(dialog).getByRole("button", { name: "Delete it" }));
    await waitFor(() => {
      expect(calls("DELETE", `/api/v1/comment-threads/${T1}/messages/${M2}`)).toHaveLength(1);
    });
    expect(
      calls("DELETE", `/api/v1/comment-threads/${T1}/messages/${M2}`)[0]?.headers.get("If-Match"),
    ).toBe('"2"');
  });

  it("shows an edited message's history, and a deletion's author", async () => {
    onProtein();
    answer(
      `GET /api/v1/comment-threads/${T1}/messages`,
      page([
        message({ version: 2, body: "Is the weight from the mature chain?" }),
        { ...REPLY, body: null, deleted_at: "2026-11-30T11:00:00Z", version: 2 },
      ]),
    );
    answer(`GET /api/v1/comment-threads/${T1}/messages/${M1}/history`, {
      items: [
        {
          number: 1,
          body: "Is it the precursor?",
          actor: ADA,
          agent: null,
          at: "2026-11-30T09:00:00Z",
        },
        {
          number: 2,
          body: "Is the weight from the mature chain?",
          actor: ADA,
          agent: { client_id: "c1", name: "Claude Code", grant: null },
          at: "2026-11-30T09:05:00Z",
        },
      ],
      next_cursor: null,
    });
    const { user } = await renderApp("/entities/PRT-000001/");
    const card = await within(await opened(user)).findByRole("article", { name: "On the record" });
    expect(await within(card).findByText(/Deleted by Rosalind Franklin/)).toBeVisible();
    await user.click(within(card).getByRole("button", { name: "edited: show its history" }));
    const dialog = await screen.findByRole("dialog", { name: "History of Ada Lovelace’s comment" });
    const versions = await within(dialog).findAllByRole("listitem");
    expect(versions[0]).toHaveTextContent("Written by Ada Lovelace");
    expect(versions[0]).toHaveTextContent("Is it the precursor?");
    expect(versions[1]).toHaveTextContent("Edited by Ada Lovelace, through Claude Code");
  });

  it("says where and when each version an import brought was written", async () => {
    onProtein();
    answer(
      `GET /api/v1/comment-threads/${T1}/messages`,
      page([
        message({ version: 3, body: "Lot 24-0117 of the precursor, per the CoA." }),
        { ...REPLY, body: null, deleted_at: "2026-10-15T08:00:00Z", version: 2 },
      ]),
    );
    answer(`GET /api/v1/comment-threads/${T1}/messages/${M1}/history`, {
      items: [
        {
          number: 1,
          body: "Which lot was this measured on? The lot number is missing.",
          actor: ADA,
          agent: null,
          at: "2026-10-14T13:20:00Z",
          imported_from: "Boston Biofoundry",
        },
        {
          number: 2,
          body: "Which lot of the precursor was this measured on?",
          actor: ADA,
          agent: null,
          at: "2026-10-14T13:25:00Z",
          imported_from: "Boston Biofoundry",
        },
        {
          number: 3,
          body: "Lot 24-0117 of the precursor, per the CoA.",
          actor: ADA,
          agent: null,
          at: "2026-12-01T09:30:00Z",
          imported_from: null,
        },
      ],
      next_cursor: null,
    });
    answer(`GET /api/v1/comment-threads/${T1}/messages/${M2}/history`, {
      items: [
        {
          number: 1,
          body: REPLY.body,
          actor: ROSALIND,
          agent: null,
          at: "2026-10-14T14:00:00Z",
          imported_from: "Boston Biofoundry",
        },
        {
          number: 2,
          body: null,
          actor: ROSALIND,
          agent: null,
          at: "2026-10-15T08:00:00Z",
          imported_from: "Boston Biofoundry",
        },
      ],
      next_cursor: null,
    });
    const { user } = await renderApp("/entities/PRT-000001/");
    const card = await within(await opened(user)).findByRole("article", { name: "On the record" });
    await user.click(within(card).getByRole("button", { name: "edited: show its history" }));
    let dialog = await screen.findByRole("dialog", { name: "History of Ada Lovelace’s comment" });
    const [written, there, here] = await within(dialog).findAllByRole("listitem");
    expect(written).toHaveTextContent(
      "Written by Ada Lovelace · 14 Oct 2026, 13:20 UTC · version 1" +
        "At Boston Biofoundry, before a bundle import brought it here.",
    );
    expect(there).toHaveTextContent("Edited by Ada Lovelace · 14 Oct 2026, 13:25 UTC · version 2");
    expect(there).toHaveTextContent("At Boston Biofoundry");
    expect(here).toHaveTextContent("Edited by Ada Lovelace · 1 Dec 2026, 09:30 UTC · version 3");
    expect(here).not.toHaveTextContent(/Boston Biofoundry|bundle import/);
    await user.click(within(dialog).getByRole("button", { name: "Close" }));

    await user.click(within(card).getByRole("button", { name: "Show its history" }));
    dialog = await screen.findByRole("dialog", { name: "History of Rosalind Franklin’s comment" });
    const versions = await within(dialog).findAllByRole("listitem");
    expect(versions[1]).toHaveTextContent("Deleted by Rosalind Franklin");
    expect(versions[1]).toHaveTextContent("Its text was deleted at Boston Biofoundry.");
  });

  it("resolves from the version read, and moves focus on to the resolved threads", async () => {
    onProtein([thread({ can: { resolve: true } })]);
    answer(`PATCH /api/v1/comment-threads/${T1}`, () => {
      answer(
        `GET ${THREADS}`,
        page([
          thread({
            can: { resolve: true },
            resolved_at: "2026-11-30T12:00:00Z",
            resolved_by: ROSALIND,
            version: 2,
          }),
        ]),
      );
      return thread({ resolved_at: "2026-11-30T12:00:00Z", version: 2 });
    });
    const { user } = await renderApp("/entities/PRT-000001/");
    const region = await opened(user);
    const card = await within(region).findByRole("article", { name: "On the record" });
    await user.click(
      within(card).getByRole("button", { name: "Resolve the thread on the record" }),
    );
    expect(made(nth(calls("PATCH", `/api/v1/comment-threads/${T1}`), 0))).toEqual({
      "If-Match": '"1"',
      resolved: true,
    });
    const toggle = await within(region).findByRole("button", { name: "Show 1 resolved thread" });
    await waitFor(() => {
      expect(toggle).toHaveFocus();
    });
    await user.click(toggle);
    const resolved = within(region).getByRole("list", { name: "Resolved threads" });
    expect(resolved).toHaveTextContent("Resolved by Rosalind Franklin");
    expect(resolved).toHaveTextContent("It’s resolved. Reopen it to reply.");
    expect(within(resolved).getByRole("button", { name: /Show the conversation/ })).toBeVisible();
  });

  it("opens the thread a link names, resolved or not, and focuses it", async () => {
    onProtein([
      thread(),
      thread({ id: T2, resolved_at: "2026-11-30T12:00:00Z", resolved_by: ADA, version: 2 }),
    ]);
    await renderApp(`/entities/PRT-000001/?comment_thread=${T2}`);
    const region = await discussion();
    const resolved = await within(region).findByRole("list", { name: "Resolved threads" });
    const heading = within(resolved).getByRole("heading", { name: "On the record" });
    await waitFor(() => {
      expect(heading).toHaveFocus();
    });
    expect(await within(resolved).findByText(message().body ?? "")).toBeVisible();
  });

  it("says when a linked thread isn't one the reader can see", async () => {
    onProtein([]);
    await renderApp(`/entities/PRT-000001/?comment_thread=${T2}`);
    expect(
      await within(await discussion()).findByText(/The thread you followed isn’t here/),
    ).toBeVisible();
  });

  it("shows the server's word on a comment it refused", async () => {
    onProtein();
    answer(
      `POST /api/v1/comment-threads/${T1}/messages`,
      problem(409, "refused", "Reopen this thread before replying."),
    );
    const { user } = await renderApp("/entities/PRT-000001/");
    const card = await within(await opened(user)).findByRole("article", { name: "On the record" });
    await user.type(within(card).getByRole("textbox", { name: "Reply" }), "Late");
    await user.click(within(card).getByRole("button", { name: "Reply" }));
    expect(await within(card).findByText("Reopen this thread before replying.")).toBeVisible();
  });
});

// --- A notebook entry's blocks ------------------------------------------------------------

const ENTRY_ID = "00000000-0000-7000-8000-00000000eb01";
const B1 = "00000000-0000-4000-8000-0000000000b1";
const B2 = "00000000-0000-4000-8000-0000000000b2";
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
const BODY: ServerBlock[] = [
  { block_id: B1, kind: "section", date: "2026-11-30", heading: "Transfection" },
  {
    block_id: B2,
    kind: "prose",
    prose: [{ text: "Seeded 2e5 HEK293 cells per well." }],
    method: false,
  },
];

function onEntry(threads: CommentThread[]): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, NOTEBOOK_TYPE]));
  answer(
    "GET /api/v1/entities/NBK-000001",
    entity({
      id: ENTRY_ID,
      hrid: "NBK-000001",
      title: "HEK293 transfection",
      type: "iki/core.NotebookEntry",
      revision: 3,
      values: { title: "HEK293 transfection", body: BODY },
      can: { ...entity().can, edit: false },
    }),
  );
  answer("GET /api/v1/entities/NBK-000001/provenance", {});
  answer("GET /api/v1/entities/NBK-000001/signatures", { signatures: [], missing: [] });
  answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/draft`, {
    id: ENTRY_ID,
    revision: 3,
    edit: 4,
    pending: true,
    needs_signing_checkpoint: true,
    body: [
      ...BODY,
      { block_id: null, kind: "prose", prose: [{ text: "Not saved yet" }], method: false },
    ],
    correction: null,
  });
  answer(`GET /api/v1/notebook-entries/${ENTRY_ID}/children`, page([]));
  answer("GET /api/v1/entities/NBK-000001/comment-threads", page(threads));
  answer(`GET /api/v1/comment-threads/${T1}/messages`, page([message()]));
}

describe("a notebook entry's blocks", () => {
  it("start a thread on a block from its own button, pinned to the latest revision", async () => {
    onEntry([]);
    answer(
      "POST /api/v1/entities/NBK-000001/comment-threads",
      thread({ anchor: "section", block_id: B1 }),
    );
    const { user } = await renderApp("/entities/NBK-000001/");
    await user.click(
      await screen.findByRole("button", { name: "Comment on Section “Transfection”" }),
    );
    const region = await discussion();
    const box = await within(region).findByRole("textbox", { name: "Your comment" });
    await waitFor(() => {
      expect(box).toHaveFocus();
    });
    expect(within(region).getByRole("combobox", { name: "On" })).toHaveValue(B1);
    expect(region).toHaveTextContent(
      "It’s on revision 3, as you read it: changes written since and not yet in a revision aren’t in it.",
    );
    await user.type(box, "Which passage number?");
    await user.click(within(region).getByRole("button", { name: "Comment" }));
    await waitFor(() => {
      expect(calls("POST", "/api/v1/entities/NBK-000001/comment-threads")).toHaveLength(1);
    });
    expect(calls("POST", "/api/v1/entities/NBK-000001/comment-threads")[0]?.body).toEqual({
      revision: 3,
      anchor: "section",
      block_id: B1,
      body: "Which passage number?",
      mentions: [],
    });
  });

  it("count a block's open threads, which its button shows, and says when it changed", async () => {
    onEntry([
      thread({
        anchor: "section",
        block_id: B2,
        revision: 3,
        current_revision: 3,
        current_position: { block_index: 1, row_index: null },
      }),
    ]);
    const { user } = await renderApp("/entities/NBK-000001/");
    const button = await screen.findByRole("button", {
      name: "1 open thread on Text “Seeded 2e5 HEK293 cells per well.”",
    });
    // A block only in what's being written has no button: a thread needs a revision.
    expect(screen.queryByRole("button", { name: /Not saved yet/ })).not.toBeInTheDocument();
    await user.click(button);
    const heading = await screen.findByRole("heading", {
      name: "On Text “Seeded 2e5 HEK293 cells per well.”",
    });
    await waitFor(() => {
      expect(heading).toHaveFocus();
    });
    await user.click(screen.getByRole("button", { name: /^Show in the entry/ }));
    expect(document.activeElement?.id).toBe(`block-${B2}`);
  });
});

// --- Elsewhere ----------------------------------------------------------------------------

describe("a mention's notification", () => {
  it("is answered from the inbox, in the thread it names", async () => {
    withTypes();
    const note = notification({
      id: "00000000-0000-7000-8000-0000000000n9",
      kind: "comment.mention",
      kind_label: "Mentioned in a comment",
      title: "You were mentioned in a comment",
      path: `/entities/${PROTEIN_ID}?comment_thread=${T1}`,
      comment_thread: T1,
      entities: [{ id: PROTEIN_ID, hrid: "PRT-000001", type: "iki/protein.Protein" }],
    });
    answer("GET /api/v1/notifications", page([note]));
    answer(`POST /api/v1/notifications/${note.id}/reply`, message({ id: "r", author: ROSALIND }));
    answer(`PATCH /api/v1/notifications/${note.id}`, { ...note, read_at: "2026-11-30T12:00:00Z" });
    const { user } = await renderApp("/notifications/");
    const reply = await screen.findByRole("button", {
      name: "Reply: You were mentioned in a comment",
    });
    await user.click(reply);
    const box = await screen.findByRole("textbox", {
      name: "Reply to: You were mentioned in a comment",
    });
    expect(box).toHaveFocus();
    await user.type(box, "On it.");
    await user.click(screen.getByRole("button", { name: "Reply" }));
    await waitFor(() => {
      expect(calls("POST", `/api/v1/notifications/${note.id}/reply`)).toHaveLength(1);
    });
    expect(calls("POST", `/api/v1/notifications/${note.id}/reply`)[0]?.body).toEqual({
      body: "On it.",
      mentions: [],
    });
    await waitFor(() => {
      expect(reply).toHaveFocus();
    });
    const link = screen.getByRole("link", { name: /You were mentioned/ });
    expect(link).toHaveAttribute("href", `/entities/${PROTEIN_ID}?comment_thread=${T1}`);

    // It opens the record at its thread, which has focus rather than the page's title.
    onProtein();
    answer(`GET /api/v1/entities/${PROTEIN_ID}`, entity());
    answer(`GET /api/v1/entities/${PROTEIN_ID}/comment-threads`, page([thread()]));
    answer(`GET /api/v1/comment-threads/${T1}/messages`, page([message()]));
    await user.click(link);
    const heading = await screen.findByRole("heading", { name: "On the record" });
    await waitFor(() => {
      expect(heading).toHaveFocus();
    });
  });
});

describe("a record's audit trail", () => {
  it("lists its discussion, with the person, the agent and the text each version wrote", async () => {
    onProtein();
    answer("GET /api/v1/entities/PRT-000001/contributors", page([]));
    answer("GET /api/v1/entities/PRT-000001/revisions", page([]));
    answer("GET /api/v1/entities/PRT-000001/organization-events", page([]));
    answer("GET /api/v1/entities/PRT-000001/comment-audit", ({ query }: Sent) =>
      page(
        [
          {
            id: "e2",
            at: "2026-11-30T10:00:00Z",
            action: "comment.edited",
            actor_id: ADA.id,
            actor_name: ADA.name,
            actor_email: "ada@example.com",
            agent: { client_id: "c1", name: "Claude Code", grant: null },
            via: "mcp",
            revision: 1,
            thread: T1,
            message: M1,
            version: 2,
            anchor: "entity" as const,
            block: null,
            row: null,
            body: "Is the weight from the mature chain?",
          },
          {
            id: "e1",
            at: "2026-11-30T09:00:00Z",
            action: "comment.resolved",
            actor_id: ROSALIND.id,
            actor_name: ROSALIND.name,
            actor_email: "rosalind@example.com",
            agent: null,
            via: "web",
            revision: 1,
            thread: T1,
            message: null,
            version: 2,
            anchor: "entity" as const,
            block: null,
            row: null,
            body: null,
          },
        ].filter((e) => !query.get("person") || e.actor_id === query.get("person")),
      ),
    );
    await renderApp(`/entities/PRT-000001/audit/?person=${ADA.id}`);
    const section = await screen.findByRole("region", { name: "Discussion" });
    const items = within(section).getAllByRole("listitem");
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent("Edited a comment (version 2) on revision 1");
    expect(items[0]).toHaveTextContent("By Ada Lovelace, through Claude Code");
    expect(items[0]).toHaveTextContent("Is the weight from the mature chain?");
    expect(
      within(items[0] ?? section).getByRole("link", { name: "Open the thread" }),
    ).toHaveAttribute("href", `/entities/PRT-000001/?comment_thread=${T1}`);
    expect(calls("GET", "/api/v1/entities/PRT-000001/comment-audit")[0]?.query.get("person")).toBe(
      ADA.id,
    );
  });
});
