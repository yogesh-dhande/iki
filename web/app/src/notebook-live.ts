/**
 * The notebook drafts being written on this page, by entry ID: what the rest of a record's
 * page asks before signing (ADR 0335). A pending autosave, or a record block not yet
 * pinned, blocks signing until a signing checkpoint, so the Signatures card offers
 * "Checkpoint now" through this, without loading the editor itself.
 */

import { useSyncExternalStore } from "react";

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
