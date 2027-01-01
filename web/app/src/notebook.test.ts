import { describe, expect, it } from "vitest";

import {
  blockProblem,
  diffBodies,
  emptyBlock,
  firstLine,
  fromServer,
  grouped,
  hasMark,
  marksAt,
  mentionQuery,
  mentionSpan,
  mentionsOf,
  merge,
  normalize,
  ORDER_CONFLICT,
  orderRows,
  placedDifferently,
  replaceText,
  savable,
  serialize,
  stepOutcomes,
  textOf,
  timelineOf,
  toggleMark,
  wordDiff,
  type Block,
  type NotebookEdit,
  type ServerBlock,
  type StepOutcome,
} from "./notebook";

const section = (id: string, heading: string, date = "2026-11-30"): ServerBlock => ({
  block_id: id,
  kind: "section",
  date,
  heading,
});
const prose = (id: string, text: string, method = false): ServerBlock => ({
  block_id: id,
  kind: "prose",
  prose: [{ text }],
  ...(method ? { method: true } : {}),
});

describe("prose spans", () => {
  it("keeps spans as Iki does: joined, ordered marks, no empty text or null characters", () => {
    expect(
      normalize([
        { text: "Add 5 ", marks: [] },
        { text: "" },
        { text: "µL\u0000 ", marks: null },
        { text: "Tris", marks: ["italic", "bold"] },
      ]),
    ).toEqual([{ text: "Add 5 µL " }, { text: "Tris", marks: ["bold", "italic"] }]);
  });

  it("toggles a mark over a selection, and takes it off when all of it has it", () => {
    const spans = [{ text: "H2O at 37 C" }];
    const bold = toggleMark(spans, 0, 3, "bold");
    expect(bold).toEqual([{ text: "H2O", marks: ["bold"] }, { text: " at 37 C" }]);
    expect(hasMark(bold, 0, 3, "bold")).toBe(true);
    expect(hasMark(bold, 0, 4, "bold")).toBe(false);
    expect(toggleMark(bold, 0, 3, "bold")).toEqual([{ text: "H2O at 37 C" }]);
  });

  it("lets subscript and superscript exclude each other", () => {
    const sub = toggleMark([{ text: "H2O" }], 1, 2, "subscript");
    expect(sub[1]).toEqual({ text: "2", marks: ["subscript"] });
    const sup = toggleMark(sub, 1, 2, "superscript");
    expect(sup[1]).toEqual({ text: "2", marks: ["superscript"] });
  });

  it("carries the marks before the caret into what's typed", () => {
    const spans = [{ text: "Tris", marks: ["bold" as const] }, { text: " buffer" }];
    expect(marksAt(spans, 2)).toEqual(["bold"]);
    expect(marksAt(spans, 4)).toEqual(["bold"]);
    expect(marksAt(spans, 5)).toEqual([]);
    expect(replaceText(spans, 4, 4, "-HCl")).toEqual([
      { text: "Tris-HCl", marks: ["bold"] },
      { text: " buffer" },
    ]);
    expect(textOf(replaceText(spans, 0, 4, "HEPES", []))).toBe("HEPES buffer");
  });
});

describe("mentions in text", () => {
  const PLASMID = "00000000-0000-7000-8000-00000000a001";
  const BUFFER = "00000000-0000-7000-8000-00000000a002";

  it("keeps a mention as a span of its own, never joined to the text beside it", () => {
    const spans = normalize([
      { text: "Transformed " },
      { text: "@", mention: PLASMID },
      { text: "@", mention: PLASMID },
      { text: " into DH5α" },
    ]);
    expect(spans).toEqual([
      { text: "Transformed " },
      mentionSpan(PLASMID),
      mentionSpan(PLASMID),
      { text: " into DH5α" },
    ]);
    expect(mentionsOf([...spans, mentionSpan(BUFFER)])).toEqual([PLASMID, BUFFER]);
    // What's typed straight after it is text, not part of the mention.
    expect(replaceText(spans, 13, 13, ",")).toEqual([
      { text: "Transformed " },
      mentionSpan(PLASMID),
      { text: "," },
      mentionSpan(PLASMID),
      { text: " into DH5α" },
    ]);
  });

  it("marks the text around a mention, and not the mention", () => {
    const spans = [{ text: "Lyse in " }, mentionSpan(BUFFER), { text: " on ice" }];
    const bold = toggleMark(spans, 0, 16, "bold");
    expect(bold).toEqual([
      { text: "Lyse in ", marks: ["bold"] },
      mentionSpan(BUFFER),
      { text: " on ice", marks: ["bold"] },
    ]);
    expect(hasMark(bold, 0, 16, "bold")).toBe(true);
  });

  it("finds what's typed after an @ that starts a word", () => {
    const typed = (text: string, caret = text.length) => mentionQuery([{ text }], caret);
    expect(typed("@")).toEqual({ start: 0, query: "" });
    expect(typed("Lysed in @RIPA")).toEqual({ start: 9, query: "RIPA" });
    expect(typed("Grown in (@LB br")).toEqual({ start: 10, query: "LB br" });
    expect(typed("See @SMP-12 and more", 11)).toEqual({ start: 4, query: "SMP-12" });
    // An email address, a space straight after the @, or a new line isn't one.
    expect(typed("ask lab@example.org")).toBeNull();
    expect(typed("@ RIPA")).toBeNull();
    expect(typed("@RIPA\nbuffer")).toBeNull();
    expect(typed("no at sign")).toBeNull();
  });

  it("never starts a search from a mention already made", () => {
    const spans = [{ text: "Used " }, mentionSpan(BUFFER), { text: "buff" }];
    expect(mentionQuery(spans, 10)).toBeNull();
    expect(mentionQuery([...spans, { text: " @Tr" }], 14)).toEqual({ start: 11, query: "Tr" });
  });
});

describe("saving blocks", () => {
  it("keeps result tables and typed cells through a draft save", () => {
    const table: ServerBlock = {
      block_id: "table",
      kind: "table",
      table: {
        type: "acme/protein.Sample",
        columns: [{ field: "concentration", unit: "ug/mL" }, { field: "reviewed" }],
        rows: [{ id: "row", cells: [0, false] }],
      },
    };
    expect(fromServer([table]).map(serialize)).toEqual([table]);
  });

  it("says what a block needs before it can be saved", () => {
    expect(blockProblem({ ...emptyBlock("section"), heading: " " } as Block)).toBe(
      "Give the section a heading.",
    );
    expect(blockProblem(emptyBlock("checklist"))).toBe("Write at least one step.");
    expect(blockProblem(emptyBlock("image"))).toBe("Upload the image.");
    expect(blockProblem({ ...emptyBlock("file"), file: "f1" } as Block)).toBe("Add a caption.");
    expect(blockProblem({ ...emptyBlock("prose"), prose: [{ text: "x" }] } as Block)).toBeNull();
  });

  it("sends complete blocks, the last saved version of incomplete ones, and skips new empty text", async () => {
    const [kept, edited] = fromServer([section("b1", "Transfection"), prose("b2", "Seeded")]);
    if (!kept || !edited) throw new Error("two blocks");
    const halfway = { ...kept, heading: "" } as Block;
    const typing: Block = {
      ...edited,
      kind: "prose",
      prose: [{ text: "Seeded 2e5 cells" }],
      method: false,
    };
    const blank = emptyBlock("prose");
    const checklist: Block = {
      ...emptyBlock("checklist"),
      kind: "checklist",
      steps: [
        { key: "s1", text: "Thaw cells", checked: true },
        { key: "s2", text: "  ", checked: false },
      ],
      method: true,
    };
    const lastSaved = new Map([["b1", section("b1", "Transfection")]]);
    const sent = await savable([halfway, typing, blank, checklist], lastSaved);
    expect(sent.body).toEqual([
      section("b1", "Transfection"),
      prose("b2", "Seeded 2e5 cells"),
      { kind: "checklist", steps: [{ text: "Thaw cells", checked: true }], method: true },
    ]);
    expect(sent.keys).toEqual(["b1", "b2", checklist.key]);
    expect(sent.held).toEqual(["b1"]);
  });

  it("round-trips a body through the editor unchanged", () => {
    const body: ServerBlock[] = [
      section("b1", "Day 1"),
      { block_id: "b2", kind: "prose", prose: [{ text: "Mix", marks: ["bold"] }], method: true },
      { block_id: "b3", kind: "image", image: "f1", caption: "Gel, lane 3" },
    ];
    expect(fromServer(body).map(serialize)).toEqual(body);
  });

  it("keeps a protocol's steps as Iki gave them, ready to save, among what's sent", async () => {
    const body: ServerBlock[] = [
      section("b1", "Transfection"),
      { block_id: "s1", kind: "step", instruction: "Add 2 µg pIKI-12 per well", required: true },
      prose("b2", "Seeded 2e5 cells"),
      { block_id: "s2", kind: "step", instruction: "Image at 48 h", required: false },
    ];
    const blocks = fromServer(body);
    expect(blocks.map(blockProblem)).toEqual([null, null, null, null]);
    const saved = new Map(body.map((b) => [b.block_id ?? "", b]));
    expect((await savable(blocks, saved)).body).toEqual(body);
  });
});

describe("a protocol's steps", () => {
  const outcome = (block_id: string, entry_block_id: string): StepOutcome => ({
    block_id,
    entry_block_id,
    required: true,
    status: "pending",
    by: null,
    at: null,
    reason: null,
  });

  it("uses the exact link for identical instructions even after an old run lost a step", () => {
    const skipped = { ...outcome("p2", "e2"), status: "skipped" as const, reason: "Unavailable" };
    const done = { ...outcome("p3", "e3"), status: "done" as const };
    const entry: ServerBlock[] = [
      prose("note", "Observation"),
      {
        block_id: "e2",
        source_block_id: "p2",
        kind: "step",
        instruction: "Check status",
        required: true,
      },
      {
        block_id: "e3",
        source_block_id: "p3",
        kind: "step",
        instruction: "Check status",
        required: true,
      },
    ];
    const paired = stepOutcomes(entry, [outcome("p1", "e1"), skipped, done]);
    expect([...paired]).toEqual([
      ["e2", skipped],
      ["e3", done],
    ]);
  });
});

describe("comparing", () => {
  it("diffs words, keeping what's shared", () => {
    expect(wordDiff("Incubate 30 min at 37 C", "Incubate 45 min at 37 C")).toEqual([
      { op: "same", text: "Incubate " },
      { op: "removed", text: "30" },
      { op: "added", text: "45" },
      { op: "same", text: " min at 37 C" },
    ]);
    expect(wordDiff("", "")).toEqual([]);
    expect(wordDiff("a", "a")).toEqual([{ op: "same", text: "a" }]);
  });

  it("finds blocks added, removed, edited and moved, by block ID", () => {
    const before = [
      section("s", "Day 1"),
      prose("a", "one"),
      prose("b", "two"),
      prose("c", "three"),
      prose("e", "five"),
    ];
    const after = [
      section("s", "Day 1"),
      prose("c", "three"),
      prose("e", "five!"),
      prose("a", "one"),
      prose("d", "new"),
    ];
    const rows = diffBodies(before, after).map((r) => [r.change, (r.after ?? r.before)?.block_id]);
    expect(rows).toEqual([
      ["same", "s"],
      ["same", "c"],
      ["edited", "e"],
      ["moved", "a"],
      ["removed", "b"],
      ["added", "d"],
    ]);
    const both = diffBodies(
      [prose("a", "x"), prose("b", "y")],
      [prose("b", "y"), prose("a", "x2")],
    );
    expect(both.map((r) => r.change)).toEqual(["same", "edited-moved"]);
  });
});

describe("merging another person's save", () => {
  const base = [prose("a", "one"), prose("b", "two")];

  it("takes their change to a block only they changed, and keeps mine", () => {
    const mine = fromServer([prose("a", "one, mine"), prose("b", "two")]);
    const theirs = [prose("a", "one"), prose("b", "two, theirs")];
    const merged = merge(base, mine, theirs);
    expect(merged.conflicts).toEqual([]);
    expect(merged.blocks.map(serialize)).toEqual([
      prose("a", "one, mine"),
      prose("b", "two, theirs"),
    ]);
    expect(merged.taken).toEqual([prose("b", "two, theirs")]);
  });

  it("asks when both changed the same block differently, and settles as chosen", () => {
    const mine = fromServer([prose("a", "mine"), prose("b", "two")]);
    const theirs = [prose("a", "theirs"), prose("b", "two")];
    const merged = merge(base, mine, theirs);
    expect(merged.conflicts.map((c) => c.key)).toEqual(["a"]);
    expect(merge(base, mine, theirs, new Map([["a", "theirs"]])).blocks.map(serialize)).toEqual([
      prose("a", "theirs"),
      prose("b", "two"),
    ]);
  });

  it("matches a block saved here by its ID, and keeps the key the editor gave it", () => {
    // Made in this session: its editor key stays after Iki gives it the ID "a".
    const [made, kept] = fromServer([prose("a", "mine"), prose("b", "two")]).map((b, i) => ({
      ...b,
      key: `new-${String(i + 1)}`,
    }));
    const theirs = [prose("a", "theirs"), prose("b", "two, theirs")];
    if (!made || !kept) throw new Error("Two blocks expected.");
    const merged = merge(base, [made, kept], theirs);
    expect(merged.conflicts.map((c) => [c.key, c.mine?.key])).toEqual([["new-1", "new-1"]]);
    expect(merged.blocks.map((b) => [b.key, b.block_id])).toEqual([
      ["new-1", "a"],
      ["new-2", "b"],
    ]);
    const settled = merge(base, merged.blocks, theirs, new Map([["new-1", "theirs"]]));
    expect(settled.conflicts).toEqual([]);
    expect(settled.blocks.map((b) => [b.key, serialize(b)])).toEqual([
      ["new-1", prose("a", "theirs")],
      ["new-2", prose("b", "two, theirs")],
    ]);
  });

  it("keeps a paragraph under the heading I moved it to, with their edit to that heading", () => {
    const first = section("a", "Day 1");
    const paragraph = prose("p", "Recorded the measurement");
    const second = section("b", "Day 2");
    const edited = { ...second, heading: "Day 2: measurements" };

    const merged = merge([first, paragraph, second], fromServer([first, second, paragraph]), [
      first,
      paragraph,
      edited,
    ]);
    expect(merged.conflicts).toEqual([]);
    expect(merged.blocks.map(serialize)).toEqual([first, edited, paragraph]);
    expect(merged.taken).toEqual([edited]);
  });

  it("merges note moves around published steps and keeps the steps' source IDs", () => {
    const step = (id: string): ServerBlock => ({
      block_id: id,
      kind: "step",
      instruction: "Record the result",
      required: true,
      source_block_id: `protocol-${id}`,
    });
    const [first, second, third] = [step("a"), step("b"), step("c")] as const;
    const note = prose("note", "Setup");
    const observation = prose("observation", "Reading");
    const original = [first, note, second, observation, third];
    const local = fromServer([note, first, second, observation, third]);
    const remote = [first, note, second, third, observation];

    const merged = merge(original, local, remote);

    expect(merged.conflicts).toEqual([]);
    expect(merged.blocks.map(serialize)).toEqual([note, first, second, third, observation]);
  });

  it.each([
    ["their move", "abcd", "abcd", "adbc", "adbc"],
    ["the same move", "abcd", "bcad", "bcad", "bcad"],
    ["moves in separate sections", "abcdef", "bacdef", "abcdfe", "bacdfe"],
    ["moves past different anchors", "abcd", "bcad", "adbc", "dbca"],
    ["a move and inserts on both sides", "abcd", "baxcd", "abycd", "byaxcd"],
    ["a move and inserts after the same anchor", "abcd", "baxcd", "aybcd", "baxycd"],
    ["a move and removal of another block", "abcd", "bcad", "abc", "bca"],
    ["a move with an insert whose anchor was removed", "abcde", "cbde", "axbcde", "xcbde"],
  ])("merges %s", (_name, before, mine, theirs, expected) => {
    const original = before.split("").map((id) => prose(id, id));
    const local = fromServer(mine.split("").map((id) => prose(id, id)));
    const remote = theirs.split("").map((id) => prose(id, id));
    const merged = merge(original, local, remote);
    expect(merged.conflicts).toEqual([]);
    expect(merged.blocks.map((block) => block.key).join("")).toBe(expected);
  });

  it.each([
    ["different distances for the same block", "bacd", "bcad"],
    ["an ambiguous adjacent swap and a longer move", "acbd", "cabd"],
    ["incompatible relative orders", "acbd", "bacd"],
  ])("asks for a choice for %s and keeps the chosen order", (_name, mine, theirs) => {
    const original = "abcd".split("").map((id) => prose(id, id));
    const local = fromServer(mine.split("").map((id) => prose(id, id)));
    const remote = theirs.split("").map((id) => prose(id, id));
    const merged = merge(original, local, remote);
    expect(merged.conflicts).toHaveLength(1);
    expect(merged.conflicts[0]?.order).toEqual({ mine: mine.split(""), theirs: theirs.split("") });
    expect(merged.blocks.map((block) => block.key).join("")).toBe(mine);

    // The controller remerges its provisional document after the person chooses.
    const [conflict] = merged.conflicts;
    if (!conflict) throw new Error("Expected an order conflict");
    for (const [choice, expected] of [
      ["mine", mine],
      ["theirs", theirs],
    ] as const) {
      const settled = merge(original, merged.blocks, remote, new Map([[conflict.key, choice]]));
      expect(settled.conflicts).toEqual([]);
      expect(settled.blocks.map((block) => block.key).join("")).toBe(expected);
    }
  });

  it("keeps independent moves, inserted blocks and edits when settling an order conflict", () => {
    const original = "abcdef".split("").map((id) => prose(id, id));
    const local = fromServer("bacdfe".split("").map((id) => prose(id, id)));
    const remote = "bcadefz".split("").map((id) => prose(id, id === "a" ? "their edit" : id));
    const merged = merge(original, local, remote);
    expect(merged.conflicts).toHaveLength(1);
    const [conflict] = merged.conflicts;
    if (!conflict) throw new Error("Expected an order conflict");
    const settled = merge(original, merged.blocks, remote, new Map([[conflict.key, "theirs"]]));
    expect(settled.conflicts).toEqual([]);
    expect(settled.blocks.map((block) => block.key).join("")).toBe("bcadfze");
    expect(settled.blocks.map(serialize)).toContainEqual(prose("a", "their edit"));
  });

  it("shows each order as choosing it leaves the document, with moves that don't compete", () => {
    const original = "abcdef".split("").map((id) => prose(id, id));
    const local = fromServer("bacdfe".split("").map((id) => prose(id, id)));
    const remote = "bcadefz".split("").map((id) => prose(id, id));
    const merged = merge(original, local, remote);
    const [conflict] = merged.conflicts;
    expect(conflict?.key).toBe(ORDER_CONFLICT);
    // My swap of e and f is in both: only where a goes is the choice.
    expect(conflict?.order).toEqual({ mine: "bacdfe".split(""), theirs: "bcadfe".split("") });
    for (const choice of ["mine", "theirs"] as const) {
      const settled = merge(original, merged.blocks, remote, new Map([[ORDER_CONFLICT, choice]]));
      const shared = settled.blocks.map((block) => block.key).filter((key) => key !== "z");
      expect(shared).toEqual(conflict?.order?.[choice]);
    }
  });

  it.each(["mine", "theirs"] as const)(
    "asks if %s removed a block the other side moved",
    (side) => {
      const original = "abcd".split("").map((id) => prose(id, id));
      const moved = "bcad".split("").map((id) => prose(id, id));
      const deleted = "bcd".split("").map((id) => prose(id, id));
      const [local, remote] = side === "mine" ? [deleted, moved] : [moved, deleted];
      const merged = merge(original, fromServer(local), remote);
      expect(merged.conflicts.map((conflict) => conflict.key)).toEqual(["a"]);

      for (const choice of ["mine", "theirs"] as const) {
        const settled = merge(original, merged.blocks, remote, new Map([["a", choice]]));
        expect(settled.conflicts).toEqual([]);
        expect(settled.blocks.map(serialize)).toEqual(choice === side ? deleted : moved);
      }
    },
  );

  it("keeps my new blocks after the block they followed", () => {
    const fresh: Block = { key: "k-new", kind: "prose", prose: [{ text: "new" }], method: false };
    const [a, b] = fromServer(base);
    if (!a || !b) throw new Error("two blocks");
    const theirs = [prose("z", "theirs first"), ...base];
    const merged = merge(base, [a, fresh, b], theirs);
    expect(merged.blocks.map((x) => x.key)).toEqual(["z", "a", "k-new", "b"]);
  });

  it("accepts their removal of a block I didn't change", () => {
    const merged = merge(base, fromServer(base), [prose("b", "two")]);
    expect(merged.blocks.map((x) => x.key)).toEqual(["b"]);
    expect(merged.conflicts).toEqual([]);
  });
});

describe("sections", () => {
  it("groups blocks under the section before them", () => {
    const groups = grouped([prose("p", "x"), section("s", "Day 2"), prose("q", "y")]);
    expect(groups.map((g) => [g.section?.block_id ?? null, g.blocks.length])).toEqual([
      [null, 1],
      ["s", 2],
    ]);
  });
});

describe("history", () => {
  const edit = (sequence: number, revision: number | null): NotebookEdit =>
    ({
      sequence,
      revision,
      kind: revision === null ? "autosave" : "checkpoint",
      created_at: "2026-11-30T10:00:00Z",
      changes: [],
      user: null,
      agent: null,
    }) as unknown as NotebookEdit;

  it("puts each checkpoint with the autosaves it made a revision of, newest first", () => {
    const groups = timelineOf([
      edit(6, null),
      edit(5, 3),
      edit(4, null),
      edit(3, null),
      edit(2, 2),
      edit(1, null),
    ]);
    expect(
      groups.map((g) => [g.checkpoint?.sequence ?? null, g.autosaves.map((a) => a.sequence)]),
    ).toEqual([
      [null, [6]],
      [5, [4, 3]],
      [2, [1]],
    ]);
  });
});

describe("showing an order conflict", () => {
  it("names a block by its first line, or by its kind and what it's called", () => {
    expect(firstLine(prose("p", "\n  Lysed in RIPA on ice\nSpun 10 min"))).toBe(
      "Lysed in RIPA on ice",
    );
    expect(firstLine(prose("p", ""))).toBe("Empty text");
    expect(firstLine(prose("p", "x".repeat(80)))).toBe(`${"x".repeat(63)}…`);
    expect(
      firstLine({
        block_id: "c",
        kind: "checklist",
        steps: [{ text: "Thaw cells", checked: false }],
      }),
    ).toBe("Checklist “Thaw cells”");
  });

  it.each([
    ["one block moved further", "bacd", "bcad", "ac"],
    ["a block moved from the start to the end", "bcdea", "abcde", "a"],
    ["the same order", "abcd", "abcd", ""],
  ])("highlights the blocks placed differently: %s", (_name, a, b, expected) => {
    expect([...placedDifferently(a.split(""), b.split(""))].sort().join("")).toBe(expected);
  });

  it("keeps the blocks either side of a moved block and counts the longer stretches", () => {
    const order = "abcdefghij".split("");
    expect(orderRows(order, new Set(["e"]))).toEqual([
      { same: 3 },
      { id: "d", moved: false },
      { id: "e", moved: true },
      { id: "f", moved: false },
      { same: 4 },
    ]);
    // A single block between two kept ones is shown rather than counted.
    expect(orderRows("abcde".split(""), new Set(["a", "e"]))).toEqual([
      { id: "a", moved: true },
      { id: "b", moved: false },
      { id: "c", moved: false },
      { id: "d", moved: false },
      { id: "e", moved: true },
    ]);
  });
});
