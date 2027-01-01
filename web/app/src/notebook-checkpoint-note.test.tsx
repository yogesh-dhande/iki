/**
 * The note under an entry's status (CheckpointNote): what a checkpoint would make of what's
 * written. Both of its texts are always laid out, one shown, so a save answering or a
 * checkpoint being made changes which is shown without moving what's below. The browser test
 * (test_browser_feedback.py) measures that; this says which text is shown when. A block the
 * editor can't save yet is named in their place.
 */

import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { DraftSnapshot } from "./notebook-draft";
import { CheckpointNote } from "./pages/notebook-editor";

const CLEAN: DraftSnapshot = {
  loaded: true,
  loadProblem: null,
  blocks: [],
  revision: 3,
  edit: 7,
  pending: false,
  signingCheckpoint: false,
  dirty: false,
  saving: false,
  checkpointing: false,
  savedAt: null,
  held: [],
  error: null,
  conflict: null,
  notice: null,
  correction: null,
  can: {},
  reasonNeeded: null,
  reason: "",
  awaitingReason: false,
  checkpointProblem: null,
};

const TABLE = { columns: [{ name: "amount", label: "Amount", unit: "uL" }], rows: [] };

const AHEAD = /^Autosaved and in the entry’s history\. Checkpoint to make it revision 4:/;
const CURRENT = "Everything written here is in revision 3.";

/** The note's texts: each laid out, and whether it's the one shown. */
function texts(draft: DraftSnapshot) {
  const { container } = render(<CheckpointNote draft={draft} />);
  const note = container.querySelector(".nb-turns");
  expect(note).not.toBeNull();
  return [...(note?.children ?? [])].map((each) => ({
    text: each.textContent,
    shown: !each.classList.contains("nb-turn-off") && each.getAttribute("aria-hidden") !== "true",
  }));
}

function shown(draft: DraftSnapshot) {
  const all = texts(draft);
  // Both are always there, keeping their room.
  expect(all).toHaveLength(2);
  expect(all[0]?.text).toMatch(AHEAD);
  expect(all[1]?.text).toBe(CURRENT);
  return all.filter((each) => each.shown).map((each) => each.text);
}

describe("CheckpointNote", () => {
  it("says everything's in the revision till something's written", () => {
    expect(shown(CLEAN)).toEqual([CURRENT]);
  });

  it("says what a checkpoint would make from the first keystroke, and keeps saying it", () => {
    for (const state of [
      { dirty: true },
      { saving: true },
      { pending: true },
      // Typing again after an autosave: it doesn't go away and come back as each save does.
      { pending: true, dirty: true },
      { pending: true, saving: true },
    ]) {
      const [only, ...rest] = shown({ ...CLEAN, ...state });
      expect(rest).toEqual([]);
      expect(only).toMatch(AHEAD);
    }
  });

  it("says nothing while a save waits on the person: the status and alerts say why", () => {
    for (const state of [
      { pending: true, dirty: true, error: { kind: "refused", message: "No." } as const },
      {
        pending: true,
        dirty: true,
        error: { kind: "offline", message: "Offline.", retryAt: 0 } as const,
      },
      { dirty: true, awaitingReason: true },
      {
        dirty: true,
        conflict: { theirs: { edit: 8, revision: 3, body: [] }, base: [], conflicts: [], by: [] },
      },
    ]) {
      expect(shown({ ...CLEAN, ...state } as DraftSnapshot)).toEqual([]);
    }
  });

  it("names each block not saved yet, rather than saying everything's in the revision", () => {
    const tables = [
      { key: "t1", block_id: "t1", kind: "working_table", working_table: TABLE },
      { key: "new-1", kind: "working_table", working_table: TABLE },
    ] as const;
    const image = { key: "new-2", kind: "image", image: null, caption: "Gel, lane 3" } as const;
    const blocks = [...tables, image] as unknown as DraftSnapshot["blocks"];
    const note = (held: string[], state: Partial<DraftSnapshot> = {}) =>
      texts({ ...CLEAN, ...state, blocks, held })
        .filter((each) => each.shown)
        .map((each) => each.text);
    // An edit to a block Iki has, and a block new here.
    expect(note(["t1"])).toEqual([
      "Working table 1 isn’t saved yet. Only what’s saved goes in a revision, so signing and naming a reviewer wait till it’s put right.",
    ]);
    expect(note(["new-2"], { pending: true })).toEqual([
      "Image “Gel, lane 3” isn’t saved yet. Only what’s saved goes in a revision, so signing and naming a reviewer wait till it’s put right.",
    ]);
    expect(note(["t1", "new-1"])).toEqual([
      "Working table 1 and Working table 2 aren’t saved yet. Only what’s saved goes in a revision, so signing and naming a reviewer wait till they’re put right.",
    ]);
  });
});
