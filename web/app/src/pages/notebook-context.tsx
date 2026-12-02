/**
 * What a notebook entry's blocks need to know about the entry they're in, beyond
 * themselves: its ID, for its result tables' checks and submissions, and, while it's
 * written, its draft, which a submission saves first and whose reason it carries.
 */

import { createContext, useContext } from "react";

import type { EntityType } from "../entities";
import type { DraftController, DraftSnapshot } from "../notebook-draft";

export interface EntryContextValue {
  entryId: string;
  types: readonly EntityType[];
  /** While it's written here: its draft. */
  draft?: DraftSnapshot;
  controller?: DraftController;
}

export const EntryContext = createContext<EntryContextValue | null>(null);

export function useEntryContext(): EntryContextValue | null {
  return useContext(EntryContext);
}
