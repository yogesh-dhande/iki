/**
 * The note under an entry's status (CheckpointNote): what a checkpoint would make of what's
 * written. Both of its texts are always laid out, one shown, so a save answering or a
 * checkpoint being made changes which is shown without moving what's below. The browser test
 * (test_browser_feedback.py) measures that; this says which text is shown when.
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
});
