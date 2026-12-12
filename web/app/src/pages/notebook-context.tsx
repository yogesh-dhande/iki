/**
 * What a notebook entry's blocks need to know about the entry they're in, beyond
 * themselves: its ID, the installed types and, while it's written, the controller
 * that saves the draft before a result table's submission.
 */

import { createContext, useContext } from "react";

import type { EntityType } from "../entities";
import type { DraftController } from "../notebook-draft";

export interface EntryContextValue {
  entryId: string;
  types: readonly EntityType[];
  controller?: DraftController;
}

export const EntryContext = createContext<EntryContextValue | null>(null);

export function useEntryContext(): EntryContextValue | null {
  return useContext(EntryContext);
}
