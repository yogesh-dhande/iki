import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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
    body: [prose("b1", "Seeded 2e5 HEK293")],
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
    answer(`PUT ${DRAFT}`, saves());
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

  it("stops trying when Iki refuses, and says why", async () => {
    answer(`GET ${DRAFT}`, draft());
    answer(
      `PUT ${DRAFT}`,
      problem(409, "locked", "It’s locked by its review state, so it can’t change."),
    );
    const controller = new DraftController(ID, ME);
    await started(controller);
    typed(controller, "After signing");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().error).toEqual({
        kind: "refused",
        message: "It’s locked by its review state, so it can’t change.",
      });
    });
    typed(controller, "After signing, more");
    await new Promise((r) => setTimeout(r, 30));
    expect(calls("PUT", DRAFT)).toHaveLength(1);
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

describe("checkpoints", () => {
  it("saves what's typed, then makes it a revision, and tells the page", async () => {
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
    expect(changed).toHaveBeenCalled();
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
