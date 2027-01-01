import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ReasonCause } from "./change-reasons";
import { nth } from "./entity-fixtures";
import { DraftController, draftTiming } from "./notebook-draft";
import type { Block, Draft, ServerBlock } from "./notebook";
import { answer, calls, made, problem, respond, stale, type Sent } from "./test-server";

const ID = "0d9a3c1e-1111-4a6b-9a4e-000000000001";
const DRAFT = `/api/v1/notebook-entries/${ID}/draft`;
const ME = "u-me";

const prose = (id: string, text: string): ServerBlock => ({
  block_id: id,
  kind: "prose",
  prose: [{ text }],
});

function draft(over: Partial<Draft> = {}): Draft {
  return {
    id: ID,
    revision: 3,
    edit: 1,
    pending: false,
    needs_signing_checkpoint: false,
    body: [prose("b1", "Seeded 2e5 HEK293")],
    correction: null,
    ...over,
  };
}

/** Iki's answer to a draft saved: new blocks given IDs, the edit one on. */
function saves(next: Partial<Draft> = {}) {
  let edit = 1;
  let n = 100;
  return (call: Sent) => {
    const body = (call.body as { body: ServerBlock[] }).body.map((b) =>
      b.block_id ? b : { ...b, block_id: `b${String((n += 1))}` },
    );
    edit += 1;
    return draft({ edit, pending: true, body, ...next });
  };
}

function typed(controller: DraftController, text: string, at = 0): Block[] {
  const blocks = controller
    .getSnapshot()
    .blocks.map((b, i) => (i === at && b.kind === "prose" ? { ...b, prose: [{ text }] } : b));
  controller.change(blocks);
  return blocks;
}

const timing = { ...draftTiming };

beforeEach(() => {
  Object.assign(draftTiming, {
    quiet: 5,
    most: 50,
    idle: 60_000,
    retry: 5,
    retryMost: 20,
    backup: 1,
  });
  window.localStorage.clear();
});

afterEach(() => {
  Object.assign(draftTiming, timing);
});

async function started(controller: DraftController): Promise<void> {
  controller.start();
  await vi.waitFor(() => {
    expect(controller.getSnapshot().loaded).toBe(true);
  });
}

describe("autosave", () => {
  it("saves a moment after typing, from the revision read, and says when", async () => {
    answer(`GET ${DRAFT}`, draft());
    answer(`PUT ${DRAFT}`, saves());
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Seeded 2e5 HEK293 cells in 6-well plates");
    expect(controller.getSnapshot().dirty).toBe(true);
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(made(nth(calls("PUT", DRAFT), 0))).toEqual({
      "If-Match": '"3"',
      edit: 1,
      body: [prose("b1", "Seeded 2e5 HEK293 cells in 6-well plates")],
      reason: "",
    });
    const state = controller.getSnapshot();
    expect(state.savedAt).not.toBeNull();
    expect(state.pending).toBe(true);
    expect(state.edit).toBe(2);
  });

  it("keeps a protocol's steps through an autosave, exactly as they were read", async () => {
    const step = (id: string, instruction: string, required: boolean): ServerBlock => ({
      block_id: id,
      kind: "step",
      instruction,
      required,
    });
    const body = [
      step("s1", "Thaw one vial of HEK293 on ice", true),
      prose("b1", "Thawed"),
      step("s2", "Count with trypan blue", false),
    ];
    answer(`GET ${DRAFT}`, draft({ body }));
    answer(`PUT ${DRAFT}`, saves());
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Thawed vial 3 at 09:10", 1);
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect((nth(calls("PUT", DRAFT), 0).body as { body: ServerBlock[] }).body).toEqual([
      step("s1", "Thaw one vial of HEK293 on ice", true),
      prose("b1", "Thawed vial 3 at 09:10"),
      step("s2", "Count with trypan blue", false),
    ]);
    expect(controller.getSnapshot().blocks.map((b) => [b.kind, b.block_id])).toEqual([
      ["step", "s1"],
      ["prose", "b1"],
      ["step", "s2"],
    ]);
  });

  it("gives a new block the ID Iki made for it", async () => {
    answer(`GET ${DRAFT}`, draft());
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      expect(call.query.get("changes_only")).toBe("true");
      const { body, ...metadata } = saves()(call);
      return {
        ...metadata,
        block_count: body.length,
        changes: [{ index: 1, block: body[1] }],
      };
    });
    const controller = new DraftController(ID, ME);
    await started(controller);
    controller.change([
      ...controller.getSnapshot().blocks,
      { key: "new-1", kind: "prose", prose: [{ text: "Transfected at 24 h" }], method: false },
    ]);
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(controller.getSnapshot().blocks.map((b) => [b.key, b.block_id])).toEqual([
      ["b1", "b1"],
      ["new-1", "b101"],
    ]);
  });

  it("saves again from the new revision when only the record changed (412, same edit)", async () => {
    let reads = 0;
    answer(`GET ${DRAFT}`, () => {
      reads += 1;
      return reads === 1 ? draft() : draft({ revision: 4 });
    });
    let puts = 0;
    const save = saves({ revision: 4 });
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      puts += 1;
      return puts === 1 ? stale(4) : save(call);
    });
    const changed = vi.fn();
    const controller = new DraftController(ID, ME, changed);
    await started(controller);
    typed(controller, "Renamed meanwhile");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(calls("PUT", DRAFT).map((c) => c.headers.get("If-Match"))).toEqual(['"3"', '"4"']);
    expect(controller.getSnapshot().notice).toBeNull();
    expect(controller.getSnapshot().conflict).toBeNull();
    expect(changed).toHaveBeenCalled();
  });

  it("merges someone else's save to another block, and keeps the typing", async () => {
    let reads = 0;
    const base = [prose("b1", "Seeded"), prose("b2", "Imaged at 48 h")];
    answer(`GET ${DRAFT}`, () => {
      reads += 1;
      return reads === 1
        ? draft({ body: base })
        : draft({
            edit: 2,
            pending: true,
            body: [prose("b1", "Seeded"), prose("b2", "Imaged at 72 h")],
          });
    });
    answer(`GET /api/v1/notebook-entries/${ID}/edits`, {
      items: [{ sequence: 2, user: { id: "u-ana", name: "Ana Ruiz" }, agent: null }],
      next_cursor: null,
    });
    let puts = 0;
    const save = saves();
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      puts += 1;
      return puts === 1 ? problem(409, "stale_notebook_draft", "Someone saved it.") : save(call);
    });
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Seeded 2e5 cells");
    await vi.waitFor(() => {
      expect(calls("PUT", DRAFT)).toHaveLength(2);
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    const second = calls("PUT", DRAFT)[1]?.body as { edit: number; body: ServerBlock[] };
    expect(second.edit).toBe(2);
    expect(second.body).toEqual([prose("b1", "Seeded 2e5 cells"), prose("b2", "Imaged at 72 h")]);
    expect(controller.getSnapshot().notice).toBe(
      "Ana Ruiz changed 1 block while you were writing. Their changes and yours are both in the entry now.",
    );
  });

  it("puts a block both changed to the person, saves nothing until they choose, then keeps their choice", async () => {
    let reads = 0;
    answer(`GET ${DRAFT}`, () => {
      reads += 1;
      return reads === 1 ? draft() : draft({ edit: 2, body: [prose("b1", "Theirs")] });
    });
    answer(`GET /api/v1/notebook-entries/${ID}/edits`, { items: [], next_cursor: null });
    let puts = 0;
    const save = saves();
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      puts += 1;
      return puts === 1 ? problem(409, "stale_notebook_draft", "Someone saved it.") : save(call);
    });
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Mine");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().conflict?.conflicts.map((c) => c.key)).toEqual(["b1"]);
    });
    // Typing on doesn't save over theirs while it's unsettled; nothing typed is lost.
    typed(controller, "Mine, still typing");
    await new Promise((r) => setTimeout(r, 30));
    expect(calls("PUT", DRAFT)).toHaveLength(1);
    controller.resolve(new Map([["b1", "mine"]]));
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(calls("PUT", DRAFT)[1]?.body).toEqual({
      edit: 2,
      body: [prose("b1", "Mine, still typing")],
      reason: "",
    });
  });

  it("tries again when Iki can't be reached, and keeps the typing meanwhile", async () => {
    Object.assign(draftTiming, { retry: 300, retryMost: 300 });
    answer(`GET ${DRAFT}`, draft());
    let puts = 0;
    const save = saves();
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      puts += 1;
      return puts === 1 ? respond(503, { status: 503, detail: "Down" }) : save(call);
    });
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Lysed in RIPA");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().error?.kind).toBe("offline");
    });
    expect(window.localStorage.getItem(`iki.notebook.${ME}.${ID}`)).toContain("Lysed in RIPA");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(controller.getSnapshot().error).toBeNull();
    expect(window.localStorage.getItem(`iki.notebook.${ME}.${ID}`)).toBeNull();
  });

  it("says why Iki refused, sends nothing on its own, and tries again at the next change", async () => {
    answer(`GET ${DRAFT}`, draft());
    let puts = 0;
    const save = saves();
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      puts += 1;
      return puts === 1
        ? problem(409, "locked", "It’s locked by its review state, so it can’t change.")
        : save(call);
    });
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "After signing");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().error).toEqual({
        kind: "refused",
        message: "It’s locked by its review state, so it can’t change.",
      });
    });
    await new Promise((r) => setTimeout(r, 80));
    expect(calls("PUT", DRAFT)).toHaveLength(1);
    // Its review lifted the lock meanwhile: the next change is sent, and saved.
    typed(controller, "After signing, more");
    expect(controller.getSnapshot().error).toBeNull();
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(calls("PUT", DRAFT)).toHaveLength(2);
    expect(controller.getSnapshot().error).toBeNull();
    expect(window.localStorage.getItem(`iki.notebook.${ME}.${ID}`)).toBeNull();
  });

  it("names the block Iki refused in plain words, never its schema's, and saves once it's put right", async () => {
    const named: ServerBlock = {
      block_id: "v1",
      kind: "working_values",
      working_values: { mw: { value: 41551, unit: "g/mol" } },
    };
    answer(`GET ${DRAFT}`, draft({ body: [prose("b1", "Kinase buffer"), named] }));
    let puts = 0;
    const save = saves();
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      puts += 1;
      return puts === 1
        ? problem(422, "validation_failed", "Some values are invalid.", [
            {
              pointer: "#/values/body/1",
              detail: "doesn't fit its schema at `mw`: 'value' is a required property.",
            },
          ])
        : save(call);
    });
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Kinase buffer, 50 mL");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().error).toEqual({
        kind: "refused",
        message: "Something in a Named working values block isn’t complete yet.",
      });
    });
    typed(controller, "Kinase buffer, 50 mL, pH 7.5");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(controller.getSnapshot().error).toBeNull();
  });

  it("brings back what was typed before the page closed", async () => {
    window.localStorage.setItem(
      `iki.notebook.${ME}.${ID}`,
      JSON.stringify({
        edit: 1,
        revision: 3,
        base: draft().body,
        blocks: [
          {
            key: "b1",
            block_id: "b1",
            kind: "prose",
            prose: [{ text: "Unsaved words" }],
            method: false,
          },
        ],
        at: Date.now(),
      }),
    );
    answer(`GET ${DRAFT}`, draft());
    answer(`PUT ${DRAFT}`, saves());
    const controller = new DraftController(ID, ME);
    await started(controller);
    expect(controller.getSnapshot().notice).toMatch(/^Brought back what you wrote here/);
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect((calls("PUT", DRAFT)[0]?.body as { body: ServerBlock[] }).body).toEqual([
      prose("b1", "Unsaved words"),
    ]);
  });
});

describe("record pins, which are Iki's", () => {
  const SAMPLE = "00000000-0000-7000-8000-00000000a001";
  const pinned: ServerBlock = {
    block_id: "r1",
    kind: "entity",
    entity_id: SAMPLE,
    entity_revision: 2,
    entry_revision: null,
  };
  const unpinned: ServerBlock = { block_id: "r1", kind: "entity", entity_id: SAMPLE };

  it("never sends a pin, and drops the ones an ordinary save cleared, saving once", async () => {
    // As after a return for correction: the entry's revision still pins the block.
    answer(
      `GET ${DRAFT}`,
      draft({ body: [prose("b1", "Read at 30 min."), pinned], needs_signing_checkpoint: true }),
    );
    answer(`PUT ${DRAFT}`, saves({ needs_signing_checkpoint: true }));
    const controller = new DraftController(ID, ME);
    await started(controller);
    expect(controller.getSnapshot().blocks[1]).toMatchObject({ entity_revision: 2 });
    typed(controller, "Read at 30 min. ATP 100 µM.");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    typed(controller, "Read at 30 min. ATP 100 µM, fresh.");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    const sent = calls("PUT", DRAFT).map((c) => (c.body as { body: ServerBlock[] }).body[1]);
    expect(sent).toEqual([unpinned, unpinned]);
    const shown = controller.getSnapshot().blocks[1];
    expect(shown?.kind === "entity" && shown.entity_revision).toBeFalsy();
    expect(controller.getSnapshot().error).toBeNull();
  });

  it("doesn't count a pin as a change, nor bring back one this browser kept", async () => {
    window.localStorage.setItem(
      `iki.notebook.${ME}.${ID}`,
      JSON.stringify({
        edit: 1,
        revision: 3,
        base: [pinned],
        blocks: [
          { key: "b1", block_id: "b1", kind: "prose", prose: [{ text: "Unsaved" }], method: false },
          { key: "r1", block_id: "r1", kind: "entity", entity_id: SAMPLE, entity_revision: 2 },
        ],
        at: Date.now(),
      }),
    );
    answer(`GET ${DRAFT}`, draft({ body: [prose("b1", "Saved"), unpinned] }));
    answer(`PUT ${DRAFT}`, saves());
    const controller = new DraftController(ID, ME);
    await started(controller);
    const shown = controller.getSnapshot().blocks[1];
    expect(shown?.kind === "entity" && shown.entity_revision).toBeFalsy();
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect((nth(calls("PUT", DRAFT), 0).body as { body: ServerBlock[] }).body).toEqual([
      prose("b1", "Unsaved"),
      unpinned,
    ]);
  });
});

describe("checkpoints", () => {
  it("saves what's typed, telling the page, then makes it a revision", async () => {
    answer(`GET ${DRAFT}`, draft());
    answer(`PUT ${DRAFT}`, saves());
    answer(`POST /api/v1/notebook-entries/${ID}/checkpoints`, draft({ revision: 4, edit: 2 }));
    const changed = vi.fn();
    const controller = new DraftController(ID, ME, changed);
    await started(controller);
    typed(controller, "Ready to sign");
    expect(await controller.checkpoint("sign")).toBe(true);
    expect(made(nth(calls("POST", `/api/v1/notebook-entries/${ID}/checkpoints`), 0))).toEqual({
      "If-Match": '"3"',
      edit: 2,
      kind: "sign",
      reason: "",
    });
    expect(controller.getSnapshot()).toMatchObject({ revision: 4, pending: false, dirty: false });
    // The save told the page autosaves now wait for a revision. The checkpoint doesn't:
    // its own refresh (refreshes.ts) reads the record and its signatures again.
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it("makes a signing checkpoint with nothing pending when Iki says signing needs one", async () => {
    answer(`GET ${DRAFT}`, draft({ needs_signing_checkpoint: true }));
    answer(`POST /api/v1/notebook-entries/${ID}/checkpoints`, draft({ revision: 4 }));
    const changed = vi.fn();
    const controller = new DraftController(ID, ME, changed);
    await started(controller);
    expect(controller.getSnapshot()).toMatchObject({ pending: false, signingCheckpoint: true });
    // The editor's own checkpoint has nothing new to make a revision of.
    expect(await controller.checkpoint("checkpoint")).toBe(true);
    expect(calls("POST", `/api/v1/notebook-entries/${ID}/checkpoints`)).toHaveLength(0);
    expect(await controller.checkpoint("sign")).toBe(true);
    expect(made(nth(calls("POST", `/api/v1/notebook-entries/${ID}/checkpoints`), 0))).toEqual({
      "If-Match": '"3"',
      edit: 1,
      kind: "sign",
      reason: "",
    });
    expect(controller.getSnapshot()).toMatchObject({ revision: 4, signingCheckpoint: false });
    // The checkpoint's own refresh reads what can be signed again, not the page.
    expect(changed).not.toHaveBeenCalled();
    expect(calls("PUT", DRAFT)).toHaveLength(0);
  });

  it("checkpoints on its own after a pause in writing", async () => {
    Object.assign(draftTiming, { idle: 20 });
    answer(`GET ${DRAFT}`, draft());
    answer(`PUT ${DRAFT}`, saves());
    answer(`POST /api/v1/notebook-entries/${ID}/checkpoints`, draft({ revision: 4, edit: 2 }));
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Then a coffee");
    await vi.waitFor(() => {
      expect(calls("POST", `/api/v1/notebook-entries/${ID}/checkpoints`)).toHaveLength(1);
    });
    expect(calls("POST", `/api/v1/notebook-entries/${ID}/checkpoints`)[0]?.body).toMatchObject({
      kind: "idle",
    });
  });
});

describe("working tables at a signature", () => {
  const CHECKPOINTS = `/api/v1/notebook-entries/${ID}/checkpoints`;
  const ROW = "00000000-0000-4000-8000-0000000000d1";
  const SAMPLE = "00000000-0000-7000-8000-00000000a001";
  const table: ServerBlock = {
    block_id: "t1",
    kind: "working_table",
    working_table: {
      columns: [
        { name: "sample", label: "Sample" },
        { name: "mg", label: "Mass", unit: "mg", formula: "sample.concentration * 2" },
      ],
      rows: [{ id: ROW, cells: { sample: { entity_id: SAMPLE }, mg: 3 } }],
    },
  };

  it("shows the record revisions it recalculated from, without counting them as a change", async () => {
    answer(`GET ${DRAFT}`, draft({ pending: true, body: [table] }));
    const pins = { sample: { entity_id: SAMPLE, entity_revision: 4, entry_revision: null } };
    answer(`POST ${CHECKPOINTS}`, () =>
      draft({
        revision: 4,
        body: [
          {
            ...table,
            working_table: {
              ...table.working_table,
              rows: [{ id: ROW, cells: { sample: { entity_id: SAMPLE }, mg: 3 }, pins }],
            },
          },
        ],
      }),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    expect(await controller.checkpoint("sign")).toBe(true);
    const [shown] = controller.getSnapshot().blocks;
    expect(shown?.kind === "working_table" && shown.working_table.rows[0]?.pins).toEqual(pins);
    expect(controller.getSnapshot()).toMatchObject({ dirty: false, checkpointProblem: null });
  });

  it("says where it found other values, and keeps saving", async () => {
    answer(`GET ${DRAFT}`, draft({ pending: true, body: [prose("b1", "Diluted"), table] }));
    answer(`PUT ${DRAFT}`, saves());
    const detail = "The calculated value is 3.2. Refresh the table before signing.";
    answer(`POST ${CHECKPOINTS}`, () =>
      problem(422, "validation_failed", "Some values are invalid.", [
        { pointer: `#/values/body/1/working_table/rows/${ROW}/mg`, detail },
      ]),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    expect(await controller.checkpoint("sign")).toBe(false);
    const snapshot = controller.getSnapshot();
    expect(snapshot.error).toBeNull();
    expect(snapshot.checkpointProblem).toEqual({
      message: "Some values are invalid.",
      errors: [{ pointer: `#/values/body/1/working_table/rows/${ROW}/mg`, detail }],
      keys: snapshot.blocks.map((b) => b.key),
    });
    // Writing goes on, and puts the problem away until the next checkpoint says.
    typed(controller, "Diluted 1:10");
    expect(controller.getSnapshot().checkpointProblem).toBeNull();
    await vi.waitFor(() => {
      expect(calls("PUT", DRAFT)).toHaveLength(1);
    });
  });

  it("refuses as before for a problem outside its working tables", async () => {
    answer(`GET ${DRAFT}`, draft({ pending: true, body: [table] }));
    answer(`POST ${CHECKPOINTS}`, () =>
      problem(422, "validation_failed", "Some values are invalid.", [
        { pointer: "#/kind", detail: "Sign from the entry’s Signatures." },
      ]),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    expect(await controller.checkpoint("sign")).toBe(false);
    expect(controller.getSnapshot()).toMatchObject({
      checkpointProblem: null,
      error: { kind: "refused", message: "Sign from the entry’s Signatures." },
    });
  });
});

describe("after the entry's lock was lifted", () => {
  const CHECKPOINTS = `/api/v1/notebook-entries/${ID}/checkpoints`;
  const REVIEWER = {
    id: "00000000-0000-7000-8000-0000000000d1",
    email: "dana.okafor@example.com",
    name: "Dana Okafor",
    kind: "person" as const,
    active: true,
    imported_from: "",
  };
  const returned = (reason = "") =>
    draft({
      revision: 4,
      correction: {
        lifted: {
          revision: 4,
          user: REVIEWER,
          at: "2026-12-01T12:05:00Z",
          reason: "No positive control in lane 3",
          state_from: { name: "submitted", label: "Submitted" },
          state_to: { name: "recorded", label: "Draft" },
        },
        reason,
      },
    });
  /** Iki's answer to a save: the entry still asks for a reason. */
  const savesReturned = () => saves({ revision: 4, correction: returned().correction });
  const reasonsSent = () => calls("PUT", DRAFT).map((c) => (c.body as { reason: string }).reason);

  it("keeps changes until the person gives a reason, then sends it with each save and checkpoint", async () => {
    answer(`GET ${DRAFT}`, returned());
    answer(`PUT ${DRAFT}`, savesReturned());
    answer(`POST ${CHECKPOINTS}`, draft({ revision: 5, edit: 3 }));
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Lane 3: positive control added, 1.92 at 450 nm");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().awaitingReason).toBe(true);
    });
    await new Promise((r) => setTimeout(r, 30));
    expect(calls("PUT", DRAFT)).toHaveLength(0);
    expect(controller.getSnapshot()).toMatchObject({ dirty: true, error: null });

    controller.giveReason("  Added the positive control review asked for  ");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    typed(controller, "Lane 3: positive control added, 1.92 at 450 nm (blank-corrected)");
    await vi.waitFor(() => {
      expect(calls("PUT", DRAFT)).toHaveLength(2);
    });
    expect(reasonsSent()).toEqual([
      "Added the positive control review asked for",
      "Added the positive control review asked for",
    ]);
    expect(await controller.checkpoint("submit")).toBe(true);
    expect(made(nth(calls("POST", CHECKPOINTS), 0))).toMatchObject({
      kind: "submit",
      reason: "Added the positive control review asked for",
    });
  });

  it("carries on with the reason the person gave earlier in this round", async () => {
    answer(`GET ${DRAFT}`, returned("Added the positive control review asked for"));
    answer(`PUT ${DRAFT}`, savesReturned());
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Lane 4: duplicate read 1.89");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(reasonsSent()).toEqual(["Added the positive control review asked for"]);
  });

  it("asks again when Iki refuses the reason, and never sends the refused save again", async () => {
    const message = "Give a reason for editing this entry after lifting its lock.";
    // The lock was lifted after this page read the entry: it doesn't know to ask yet.
    answer(`GET ${DRAFT}`, draft());
    let refusing = true;
    const saved = savesReturned();
    answer(`PUT ${DRAFT}`, (call: Sent) =>
      refusing
        ? problem(422, "validation_failed", "Correcting this entry needs a reason.", [
            { pointer: "#/reason", detail: message },
          ])
        : saved(call),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Corrected the dilution to 1:1000");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().error).toEqual({ kind: "reason", message, causes: [] });
    });
    controller.retry();
    typed(controller, "Corrected the dilution to 1:1000 in PBS");
    await new Promise((r) => setTimeout(r, 30));
    expect(reasonsSent()).toEqual([""]);

    refusing = false;
    controller.giveReason("Dilution was misrecorded");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(reasonsSent()).toEqual(["", "Dilution was misrecorded"]);
    expect(controller.getSnapshot().error).toBeNull();
  });

  it("asks for a reason again when a checkpoint is refused for it", async () => {
    const message = "Give a reason for editing this record after its lock was lifted.";
    answer(`GET ${DRAFT}`, returned("Added the positive control review asked for"));
    answer(`PUT ${DRAFT}`, savesReturned());
    answer(
      `POST ${CHECKPOINTS}`,
      problem(422, "validation_failed", "Correcting this entry needs a reason.", [
        { pointer: "#/reason", detail: message },
      ]),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Lane 4: duplicate read 1.89");
    expect(await controller.checkpoint()).toBe(false);
    expect(controller.getSnapshot().error).toEqual({
      kind: "reason",
      message,
      causes: [],
      checkpoint: "checkpoint",
    });
  });
});

describe("reasons a regulated entry or a pending signature needs (ADR 0392)", () => {
  const CHECKPOINTS = `/api/v1/notebook-entries/${ID}/checkpoints`;
  const REGULATED = { archive_reason_required: true };
  const SIGNED = { edit_reason_required: true, archive_reason_required: true };
  const reasonsSent = () => calls("PUT", DRAFT).map((c) => (c.body as { reason: string }).reason);
  const sentText = (n: number) =>
    (nth(calls("PUT", DRAFT), n).body as { body: ServerBlock[] }).body.flatMap((b) =>
      b.kind === "prose" ? b.prose.map((t) => t.text) : [],
    );

  /** Iki's refusal to save, or to checkpoint, without a reason, for these causes. */
  const needsReason = (...causes: ReasonCause[]) =>
    problem(
      422,
      "notebook_reason_required",
      "Give a reason for these changes.",
      [{ pointer: "#/reason", detail: "Give a reason for these changes." }],
      { causes },
    );
  /** Refuses each save without a reason, for these causes, and saves the rest. */
  const refusing = (...causes: ReasonCause[]) => {
    const save = saves({ can: REGULATED });
    answer(`PUT ${DRAFT}`, (call: Sent) =>
      (call.body as { reason: string }).reason ? save(call) : needsReason(...causes),
    );
  };
  const refused = (controller: DraftController) =>
    vi.waitFor(() => {
      expect(controller.getSnapshot().error?.kind).toBe("reason");
    });
  const saved = (controller: DraftController) =>
    vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });

  it("saves a regulated entry's additions without asking for a reason", async () => {
    answer(`GET ${DRAFT}`, draft({ can: REGULATED }));
    answer(`PUT ${DRAFT}`, saves({ can: REGULATED }));
    const controller = new DraftController(ID, ME);
    await started(controller);
    expect(controller.getSnapshot()).toMatchObject({ reasonNeeded: null, error: null });
    for (const text of ["Viability 94%", "Viability 94% by trypan blue"]) {
      controller.change([
        ...controller.getSnapshot().blocks.slice(0, 1),
        { key: "k2", kind: "prose", prose: [{ text }], method: false },
      ]);
      await saved(controller);
    }
    expect(reasonsSent()).toEqual(["", ""]);
    expect(controller.getSnapshot()).toMatchObject({ awaitingReason: false, error: null });
  });

  it.each([
    "recorded_content",
    "other_author",
    "draft_age",
    "pending_signature",
    "reopened",
  ] as const)(
    "saves nothing more once Iki asks why (%s), then sends the same edit with the reason",
    async (cause) => {
      answer(`GET ${DRAFT}`, draft({ can: REGULATED }));
      refusing({ cause, block_ids: ["b1"] });
      const controller = new DraftController(ID, ME);
      await started(controller);
      typed(controller, "Seeded 2.5e5 HEK293");
      await refused(controller);
      expect(controller.getSnapshot()).toMatchObject({
        dirty: true,
        error: { kind: "reason", causes: [{ cause, block_ids: ["b1"] }] },
      });
      // Typing goes on, and waits with the rest.
      typed(controller, "Seeded 2.5e5 HEK293 per well");
      await new Promise((r) => setTimeout(r, 30));
      expect(calls("PUT", DRAFT)).toHaveLength(1);

      controller.giveReason(" Cell count was misread from the hemocytometer ");
      await saved(controller);
      const sent = calls("PUT", DRAFT);
      expect(made(nth(sent, 0))).toMatchObject({ "If-Match": '"3"', edit: 1, reason: "" });
      expect(made(nth(sent, 1))).toMatchObject({
        "If-Match": '"3"',
        edit: 1,
        reason: "Cell count was misread from the hemocytometer",
      });
      expect(sentText(1)).toEqual(["Seeded 2.5e5 HEK293 per well"]);
      expect(controller.getSnapshot().error).toBeNull();
    },
  );

  it("merges what someone else saved before the reason was given, and sends it with the reason", async () => {
    let theirs = false;
    answer(`GET ${DRAFT}`, () =>
      theirs
        ? draft({
            can: REGULATED,
            edit: 2,
            body: [prose("b1", "Seeded 2e5 HEK293"), prose("b2", "Imaged at 72 h")],
          })
        : draft({ can: REGULATED }),
    );
    answer(`GET /api/v1/notebook-entries/${ID}/edits`, {
      items: [{ sequence: 2, user: { id: "u-ana", name: "Ana Ruiz" }, agent: null }],
      next_cursor: null,
    });
    const save = saves({ can: REGULATED });
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      const sent = call.body as { edit: number; reason: string };
      if (!sent.reason) return needsReason({ cause: "recorded_content", block_ids: ["b1"] });
      if (sent.edit === 1) return problem(409, "stale_notebook_draft", "Someone saved it.");
      return save(call);
    });
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Seeded 2.5e5 HEK293");
    await refused(controller);
    theirs = true;
    controller.giveReason("Cell count was misread");
    await saved(controller);
    expect(calls("PUT", DRAFT).map((c) => (c.body as { edit: number }).edit)).toEqual([1, 1, 2]);
    expect(reasonsSent()).toEqual(["", "Cell count was misread", "Cell count was misread"]);
    expect(sentText(2)).toEqual(["Seeded 2.5e5 HEK293", "Imaged at 72 h"]);
  });

  it("sends the reason with each save up to the next checkpoint, an idle one too, then asks afresh", async () => {
    draftTiming.idle = 300;
    refusing({ cause: "recorded_content", block_ids: ["b1"] });
    // Iki's copy, as last saved.
    answer(`GET ${DRAFT}`, () => {
      const [, kept] = calls("PUT", DRAFT);
      return kept
        ? draft({
            can: REGULATED,
            edit: 2,
            pending: true,
            body: (kept.body as { body: ServerBlock[] }).body,
          })
        : draft({ can: REGULATED });
    });
    answer(`POST ${CHECKPOINTS}`, () =>
      draft({ revision: 4, edit: 2, can: REGULATED, body: [prose("b1", "Seeded 2.5e5 HEK293")] }),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Seeded 2.5e5 HEK293");
    await refused(controller);
    controller.giveReason("Cell count was misread");
    await saved(controller);
    // Reading the entry again keeps it.
    await controller.refresh();
    expect(controller.getSnapshot()).toMatchObject({
      revision: 3,
      reason: "Cell count was misread",
    });
    await vi.waitFor(() => {
      expect(controller.getSnapshot()).toMatchObject({ revision: 4, reason: "" });
    });
    expect(made(nth(calls("POST", CHECKPOINTS), 0))).toMatchObject({
      kind: "idle",
      reason: "Cell count was misread",
    });

    typed(controller, "Seeded 3e5 HEK293");
    await refused(controller);
    expect(reasonsSent()).toEqual(["", "Cell count was misread", ""]);
  });

  it("carries on with the reason given before a reload, until the checkpoint", async () => {
    answer(
      `GET ${DRAFT}`,
      draft({ can: REGULATED, edit: 2, pending: true, pending_reason: "Cell count was misread" }),
    );
    refusing({ cause: "recorded_content", block_ids: ["b1"] });
    answer(`POST ${CHECKPOINTS}`, draft({ revision: 4, edit: 3, can: REGULATED }));
    const controller = new DraftController(ID, ME);
    await started(controller);
    expect(controller.getSnapshot().reason).toBe("Cell count was misread");
    typed(controller, "Seeded 2.5e5 HEK293");
    await saved(controller);
    expect(reasonsSent()).toEqual(["Cell count was misread"]);
    expect(await controller.checkpoint()).toBe(true);
    expect(controller.getSnapshot()).toMatchObject({ revision: 4, error: null, reason: "" });
    typed(controller, "Seeded 3e5 HEK293");
    await refused(controller);
    expect(reasonsSent()).toEqual(["Cell count was misread", ""]);
  });

  it("makes the checkpoint Iki asked why for once the reason is given", async () => {
    answer(`GET ${DRAFT}`, draft({ can: REGULATED, pending: true }));
    answer(`POST ${CHECKPOINTS}`, (call: Sent) =>
      (call.body as { reason: string }).reason
        ? draft({ revision: 4, can: REGULATED })
        : needsReason({ cause: "recorded_content", block_ids: ["b1"] }),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    expect(await controller.checkpoint()).toBe(false);
    expect(controller.getSnapshot()).toMatchObject({
      dirty: false,
      error: { kind: "reason", checkpoint: "checkpoint" },
    });
    controller.giveReason("Cell count was misread");
    await vi.waitFor(() => {
      expect(controller.getSnapshot()).toMatchObject({ revision: 4, error: null, reason: "" });
    });
    expect(calls("POST", CHECKPOINTS).map((c) => (c.body as { reason: string }).reason)).toEqual([
      "",
      "Cell count was misread",
    ]);
  });

  it("saves again without a reason once the person has put back what needed one", async () => {
    answer(`GET ${DRAFT}`, draft({ can: REGULATED }));
    const save = saves({ can: REGULATED });
    let asks = true;
    answer(`PUT ${DRAFT}`, (call: Sent) =>
      asks ? needsReason({ cause: "recorded_content", block_ids: ["b1"] }) : save(call),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "Seeded 2.5e5 HEK293");
    await refused(controller);
    // Iki decides: refused again, it still needs one.
    controller.putBack();
    await vi.waitFor(() => {
      expect(calls("PUT", DRAFT)).toHaveLength(2);
    });
    await refused(controller);
    asks = false;
    typed(controller, "Seeded 2e5 HEK293, passage 12");
    controller.putBack();
    await saved(controller);
    expect(reasonsSent()).toEqual(["", "", ""]);
  });

  it("asks why for a change that lapses a pending signature, and stops asking once it has lapsed", async () => {
    answer(`GET ${DRAFT}`, draft({ can: SIGNED }));
    answer(`PUT ${DRAFT}`, saves({ can: SIGNED }));
    answer(`POST ${CHECKPOINTS}`, draft({ revision: 4, edit: 2, can: {} }));
    const changed = vi.fn();
    const controller = new DraftController(ID, ME, changed);
    await started(controller);
    expect(controller.getSnapshot().reasonNeeded).toBe("lapse");
    typed(controller, "Seeded 2e5 HEK293, passage 12");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().awaitingReason).toBe(true);
    });
    controller.giveReason("Added the passage number the signer asked for");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(reasonsSent()).toEqual(["Added the passage number the signer asked for"]);
    expect(await controller.checkpoint()).toBe(true);
    expect(made(nth(calls("POST", CHECKPOINTS), 0))).toMatchObject({
      reason: "Added the passage number the signer asked for",
    });
    // The signature lapsed with that revision: nothing more to explain.
    expect(controller.getSnapshot()).toMatchObject({ reasonNeeded: null, reason: "" });
    expect(changed).toHaveBeenCalled();
  });

  it("keeps what's typed when Iki refuses a save for its reason, and sends it with the reason given", async () => {
    const message = "Give a reason for this change. A pending signature will lapse.";
    // Someone signed after this page read the entry.
    let signed = false;
    answer(`GET ${DRAFT}`, () => draft(signed ? { can: SIGNED } : {}));
    const saved = saves({ can: SIGNED });
    answer(`PUT ${DRAFT}`, (call: Sent) =>
      (call.body as { reason: string }).reason
        ? saved(call)
        : problem(422, "validation_failed", "Some values are invalid.", [
            { pointer: "#/reason", detail: message },
          ]),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    signed = true;
    typed(controller, "Seeded 2e5 HEK293 at 37 °C");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().error).toEqual({ kind: "reason", message, causes: [] });
    });
    // Read again: it's the signature that needs the reason.
    await vi.waitFor(() => {
      expect(controller.getSnapshot().reasonNeeded).toBe("lapse");
    });
    expect(controller.getSnapshot()).toMatchObject({ dirty: true });
    const [shown] = controller.getSnapshot().blocks;
    expect(shown?.kind === "prose" && shown.prose[0]?.text).toBe("Seeded 2e5 HEK293 at 37 °C");

    controller.giveReason("Recorded the incubation temperature");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(reasonsSent()).toEqual(["", "Recorded the incubation temperature"]);
    expect(sentText(1)).toEqual(["Seeded 2e5 HEK293 at 37 °C"]);
    expect(controller.getSnapshot().error).toBeNull();
  });
});

describe("a table held in this browser, through a reload", () => {
  const CHECKPOINTS = `/api/v1/notebook-entries/${ID}/checkpoints`;
  const BACKUP = `iki.notebook.${ME}.${ID}`;
  const ROW = "00000000-0000-4000-8000-0000000000e1";
  const OTHER_ROW = "00000000-0000-4000-8000-0000000000e2";
  type Table = Extract<Block, { kind: "working_table" }>;

  /** A buffer's volume, in µL, as a working table in the editor. */
  const volumes = (key: string, row: string, item: string, amount: number): Table => ({
    key,
    kind: "working_table",
    working_table: {
      columns: [
        { name: "item", label: "Item", type: "text" },
        { name: "amount", label: "Amount", unit: "uL" },
      ],
      rows: [{ id: row, cells: { item, amount } }],
    },
  });

  /** The table with `text` typed in its Amount, which isn't a number: held, not sent. */
  const mistyped = (table: Table, text: string): Table => {
    const [row] = table.working_table.rows;
    if (!row) throw new Error("The table has no row.");
    return {
      ...table,
      working_table: {
        ...table.working_table,
        rows: [
          {
            ...row,
            cells: Object.fromEntries(
              Object.entries(row.cells).filter(([name]) => name !== "amount"),
            ),
          },
        ],
      },
      typed: { [`${row.id}:amount`]: text },
    };
  };

  /** The table with `amount` in its Amount, and nothing held. */
  const corrected = (table: Table, amount: number): Table => {
    const [row] = table.working_table.rows;
    if (!row) throw new Error("The table has no row.");
    return {
      ...table,
      working_table: {
        ...table.working_table,
        rows: [{ ...row, cells: { ...row.cells, amount } }],
      },
      typed: {},
    };
  };

  /** The entry as Iki keeps it, across sessions: each save checked as Iki checks one, with
   * an edit from before another save refused, and a block Iki doesn't have refused too. */
  function entry(body: ServerBlock[]) {
    const kept = { revision: 3, edit: 1, pending: false, body };
    let n = 200;
    const now = () => draft({ ...kept, body: kept.body.map((b) => ({ ...b })) });
    answer(`GET ${DRAFT}`, now);
    answer(`PUT ${DRAFT}`, (call: Sent) => {
      const sent = call.body as { edit: number; body: ServerBlock[] };
      if (sent.edit !== kept.edit) return problem(409, "stale_notebook_draft", "Someone saved.");
      const ids = new Set(kept.body.map((b) => b.block_id));
      const unknown = sent.body.findIndex((b) => b.block_id && !ids.has(b.block_id));
      if (unknown >= 0) {
        return problem(422, "validation_failed", "Some values are invalid.", [
          {
            pointer: `#/values/body/${String(unknown)}/block_id`,
            detail: "isn't one of this record's rows.",
          },
        ]);
      }
      kept.body = sent.body.map((b) => (b.block_id ? b : { ...b, block_id: `t${String(++n)}` }));
      kept.edit += 1;
      kept.pending = true;
      return now();
    });
    answer(`POST ${CHECKPOINTS}`, () => {
      kept.revision += 1;
      kept.pending = false;
      return now();
    });
    answer(`GET /api/v1/notebook-entries/${ID}/edits`, {
      items: [{ sequence: 99, user: { id: "u-ana", name: "Ana Ruiz" }, agent: null }],
      next_cursor: null,
    });
    return kept;
  }

  const amountIn = (body: readonly ServerBlock[], id: string | null | undefined) => {
    const block = body.find((b) => b.block_id === id);
    return block?.kind === "working_table"
      ? block.working_table.rows[0]?.cells["amount"]
      : undefined;
  };

  /** Writes, saves and checkpoints each table, then mistypes each one's amount and closes
   * the page before it's put right: this browser keeps the typing. */
  async function mistypeAndClose(
    controller: DraftController,
    tables: (blocks: Block[]) => Block[],
  ): Promise<void> {
    await started(controller);
    controller.change(tables(controller.getSnapshot().blocks));
    await vi.waitFor(() => {
      expect(controller.getSnapshot().dirty).toBe(false);
    });
    expect(await controller.checkpoint("checkpoint")).toBe(true);
    const blocks = controller
      .getSnapshot()
      .blocks.map((b) => (b.kind === "working_table" ? mistyped(b, "25 uL") : b));
    controller.change(blocks);
    await vi.waitFor(() => {
      const held = controller.getSnapshot().held;
      expect(held).toHaveLength(blocks.filter((b) => b.kind === "working_table").length);
      expect(window.localStorage.getItem(BACKUP)).toContain("25 uL");
    });
    controller.dispose();
  }

  /** Opens the entry again, and waits for what this browser kept to be settled. */
  async function reopened(): Promise<DraftController> {
    const controller = new DraftController(ID, ME);
    await started(controller);
    await vi.waitFor(() => {
      const state = controller.getSnapshot();
      expect(state.notice).toMatch(/^Brought back what you wrote here/);
      expect(state).toMatchObject({ dirty: false, saving: false });
    });
    return controller;
  }

  it("keeps the saved table on Iki, and saves the correction without rebuilding it", async () => {
    const kept = entry([prose("b1", "Made 50 mL kinase buffer, pH 7.5")]);
    const first = new DraftController(ID, ME);
    await mistypeAndClose(first, (blocks) => [
      ...blocks,
      volumes("new-volumes", ROW, "ATP, 10 mM", 17),
    ]);
    const puts = calls("PUT", DRAFT).length;
    const [, table] = kept.body;
    expect(amountIn(kept.body, table?.block_id)).toBe(17);

    const controller = await reopened();
    // Opening the entry again removes nothing from it.
    expect(calls("PUT", DRAFT)).toHaveLength(puts);
    expect(amountIn(kept.body, table?.block_id)).toBe(17);
    // What was typed is still here to put right, and still held.
    const shown = controller.getSnapshot().blocks.find((b) => b.kind === "working_table");
    expect(shown?.kind === "working_table" && shown.typed).toEqual({ [`${ROW}:amount`]: "25 uL" });
    expect(controller.getSnapshot().held).toEqual([shown?.key]);

    controller.change(
      controller
        .getSnapshot()
        .blocks.map((b) => (b.kind === "working_table" ? corrected(b, 25) : b)),
    );
    await vi.waitFor(() => {
      expect(controller.getSnapshot()).toMatchObject({ dirty: false, held: [], error: null });
    });
    expect(kept.body.map((b) => b.block_id)).toEqual(["b1", table?.block_id]);
    expect(amountIn(kept.body, table?.block_id)).toBe(25);
  });

  it("keeps both tables, one read from Iki and one made here, and saves both corrections", async () => {
    const saved: ServerBlock = { ...serverTable(volumes("t1", OTHER_ROW, "MgCl2, 1 M", 5)) };
    const kept = entry([prose("b1", "Made 50 mL kinase buffer, pH 7.5"), saved]);
    const first = new DraftController(ID, ME);
    await mistypeAndClose(first, (blocks) => [
      ...blocks,
      volumes("new-volumes", ROW, "ATP, 10 mM", 17),
    ]);
    const ids = kept.body.map((b) => b.block_id);
    expect(ids).toHaveLength(3);
    const puts = calls("PUT", DRAFT).length;

    const controller = await reopened();
    expect(calls("PUT", DRAFT)).toHaveLength(puts);
    expect(kept.body.map((b) => b.block_id)).toEqual(ids);
    expect(controller.getSnapshot().held).toHaveLength(2);

    controller.change(
      controller
        .getSnapshot()
        .blocks.map((b) => (b.kind === "working_table" ? corrected(b, 25) : b)),
    );
    await vi.waitFor(() => {
      expect(controller.getSnapshot()).toMatchObject({ dirty: false, held: [], error: null });
    });
    expect(kept.body.map((b) => b.block_id)).toEqual(ids);
    expect(amountIn(kept.body, ids[1])).toBe(25);
    expect(amountIn(kept.body, ids[2])).toBe(25);
  });

  it("merges a save made meanwhile, keeping its removal and the held table", async () => {
    const saved: ServerBlock = { ...serverTable(volumes("t1", OTHER_ROW, "MgCl2, 1 M", 5)) };
    const kept = entry([prose("b1", "Made 50 mL kinase buffer, pH 7.5"), saved]);
    const first = new DraftController(ID, ME);
    // Only the table made here is mistyped: the one read from Iki is left as it was.
    await started(first);
    first.change([...first.getSnapshot().blocks, volumes("new-volumes", ROW, "ATP, 10 mM", 17)]);
    await vi.waitFor(() => {
      expect(first.getSnapshot().dirty).toBe(false);
    });
    expect(await first.checkpoint("checkpoint")).toBe(true);
    const made = kept.body[2]?.block_id;
    first.change(
      first
        .getSnapshot()
        .blocks.map((b) =>
          b.block_id === made && b.kind === "working_table" ? mistyped(b, "25 uL") : b,
        ),
    );
    await vi.waitFor(() => {
      expect(first.getSnapshot().held).toHaveLength(1);
      expect(window.localStorage.getItem(BACKUP)).toContain("25 uL");
    });
    first.dispose();
    // Someone else, meanwhile, rewords the text and removes the MgCl2 table.
    kept.body = [prose("b1", "Made 50 mL kinase buffer, pH 7.4"), ...kept.body.slice(2)];
    kept.edit += 1;

    const controller = await reopened();
    expect(controller.getSnapshot().conflict).toBeNull();
    expect(kept.body.map((b) => b.block_id)).toEqual(["b1", made]);
    expect(kept.body[0]).toEqual(prose("b1", "Made 50 mL kinase buffer, pH 7.4"));
    expect(amountIn(kept.body, made)).toBe(17);
    expect(controller.getSnapshot().blocks.map((b) => b.block_id)).toEqual(["b1", made]);

    controller.change(
      controller
        .getSnapshot()
        .blocks.map((b) => (b.kind === "working_table" ? corrected(b, 25) : b)),
    );
    await vi.waitFor(() => {
      expect(controller.getSnapshot()).toMatchObject({ dirty: false, held: [], error: null });
    });
    expect(kept.body.map((b) => b.block_id)).toEqual(["b1", made]);
    expect(amountIn(kept.body, made)).toBe(25);
  });

  it("puts a table both changed to the person as one block, with what's typed here", async () => {
    const kept = entry([prose("b1", "Made 50 mL kinase buffer, pH 7.5")]);
    const first = new DraftController(ID, ME);
    await mistypeAndClose(first, (blocks) => [
      ...blocks,
      volumes("new-volumes", ROW, "ATP, 10 mM", 17),
    ]);
    const made = kept.body[1]?.block_id;
    // Someone else, meanwhile, sets the same amount to 20.
    kept.body = kept.body.map((b) =>
      b.block_id === made && b.kind === "working_table"
        ? {
            ...b,
            working_table: {
              ...b.working_table,
              rows: [{ id: ROW, cells: { item: "ATP, 10 mM", amount: 20 } }],
            },
          }
        : b,
    );
    kept.edit += 1;

    const controller = new DraftController(ID, ME);
    await started(controller);
    await vi.waitFor(() => {
      expect(controller.getSnapshot().conflict).not.toBeNull();
    });
    const conflicts = controller.getSnapshot().conflict?.conflicts ?? [];
    expect(conflicts).toHaveLength(1);
    expect(conflicts[0]?.mine?.kind === "working_table" && conflicts[0].mine.typed).toEqual({
      [`${ROW}:amount`]: "25 uL",
    });
    expect(controller.getSnapshot().blocks.filter((b) => b.kind === "working_table")).toHaveLength(
      1,
    );
    // Nothing is saved till the person chooses.
    expect(amountIn(kept.body, made)).toBe(20);
  });
});

/** A table as Iki has it, with its key as its ID. */
function serverTable(table: Extract<Block, { kind: "working_table" }>): ServerBlock {
  return { block_id: table.key, kind: "working_table", working_table: table.working_table };
}
