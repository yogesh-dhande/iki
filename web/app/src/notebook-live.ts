/**
 * The notebook drafts being written on this page, by entry ID: what the rest of a record's
 * page asks before signing (ADR 0335). A pending autosave, or a record block not yet
 * pinned, blocks signing until a signing checkpoint, so the Signatures card offers
 * "Checkpoint now" through this, without loading the editor itself. A block that can't be
 * saved yet blocks signing and naming a reviewer on this page till it's put right: only what's
 * saved is in a revision.
 */

import { useMemo, useSyncExternalStore } from "react";

import { heldNames, type Block } from "./notebook";

export interface LiveState {
  /** Its draft is read: what follows is known. */
  loaded: boolean;
  /** The entry's latest revision, as its draft was saved over. */
  revision: number;
  /** Autosaves wait for a checkpoint. */
  pending: boolean;
  /** Typed and not yet saved. */
  dirty: boolean;
  /** Signing waits for a signing checkpoint, even with nothing pending (Iki says). */
  signingCheckpoint: boolean;
  checkpointing: boolean;
  /** The document as it's shown here. */
  blocks: readonly Block[];
  /** Blocks that can't be saved as they are yet, by editor key: Iki has each as it was last
   * saved, or not at all. */
  held: readonly string[];
}

export interface LiveDraft {
  getSnapshot: () => LiveState;
  subscribe: (listener: () => void) => () => void;
  checkpoint: (kind: "checkpoint" | "submit" | "sign") => Promise<boolean>;
}

const drafts = new Map<string, LiveDraft>();
const listeners = new Set<() => void>();

function told(): void {
  for (const listener of listeners) listener();
}

export function registerDraft(id: string, draft: LiveDraft): () => void {
  drafts.set(id, draft);
  told();
  return () => {
    if (drafts.get(id) === draft) {
      drafts.delete(id);
      told();
    }
  };
}

const NONE: LiveState = {
  loaded: false,
  revision: 0,
  pending: false,
  dirty: false,
  signingCheckpoint: false,
  checkpointing: false,
  blocks: [],
  held: [],
};
const noop = () => () => undefined;

/** The entry's draft being written on this page, and its state, if it is. */
export function useLiveDraft(id: string): { draft: LiveDraft | undefined; state: LiveState } {
  const draft = useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => drafts.get(id),
  );
  const state = useSyncExternalStore(draft?.subscribe ?? noop, () => draft?.getSnapshot() ?? NONE);
  return { draft, state };
}

/** The blocks of the entry's draft on this page that can't be saved yet, by name: none when
 * there are none, or no draft is being written here. */
export function useHeldBlocks(id: string): string[] {
  const { state } = useLiveDraft(id);
  return useMemo(() => heldNames(state.blocks, state.held), [state.blocks, state.held]);
}
