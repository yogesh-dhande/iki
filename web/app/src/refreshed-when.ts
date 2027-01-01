/**
 * What each end the app watches changed: a run, a batch or a workflow run ending, an import
 * applied, a spreadsheet's rows written, files checked, a signing done. A page that sees one
 * end reads again what it changed, wherever it shows, with useRefreshWhenDone or refreshFor.
 * What each write refreshes is in refreshes.ts.
 */

import { useQueryClient, type QueryClient, type QueryKey } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef } from "react";

import { ENTITIES } from "./entities";
import { FILES } from "./files";
import { artifactsQuery, attemptsQuery, RUNS } from "./runs";
import { useMessages } from "./ui";

/** Every list of runs: a project's, a batch's, a workflow's, and their counts by status. */
export const RUN_LISTS = [...RUNS, "list"] as const;

/**
 * What each end the app watches for changed, which is read again wherever it shows: a run
 * ending, an import applied. Each takes what ended.
 */
export const REFRESHED_WHEN = {
  /** A run ended: what it changed, its attempts and artifacts, and the lists it's in. */
  "run ended": (ref: string) => [
    ENTITIES,
    attemptsQuery(ref).queryKey,
    artifactsQuery(ref).queryKey,
    RUN_LISTS,
  ],
  /** A run in a list ended: what it changed, and the project's counts. */
  "run in a list ended": () => [ENTITIES],
  "batch ended": () => [ENTITIES, RUN_LISTS],
  "workflow run ended": () => [ENTITIES, RUN_LISTS],
  /** A bundle's records, files and runs, once it's applied. */
  "import applied": () => [ENTITIES, FILES, RUN_LISTS],
  /** A spreadsheet's rows, once they're written: its records and the runs they start. */
  "spreadsheet imported": () => [ENTITIES, RUN_LISTS],
  /** Files sent and checked, each ready to list or refused. */
  "files uploaded": () => [FILES],
  /** A record moved to its registry entry's new ID, once the page is the moved record's. */
  "record moved": () => [ENTITIES],
  /** Signed at the identity provider: the record's signatures and state. */
  "signing signed": () => [ENTITIES],
} satisfies Record<string, (...args: never[]) => readonly QueryKey[]>;

export type Ending = keyof typeof REFRESHED_WHEN;

/** Reads again what an end changed, wherever it shows: for an end found out other than by
 * watching one thing turn done, such as a transfer of files finishing. */
export function refreshFor<E extends Ending>(
  client: QueryClient,
  ending: E,
  ...of: Parameters<(typeof REFRESHED_WHEN)[E]>
): void {
  const keys = (REFRESHED_WHEN[ending] as (...args: unknown[]) => readonly QueryKey[])(...of);
  for (const queryKey of keys) void client.invalidateQueries({ queryKey });
}

/**
 * When `done` turns true as the page watches: `onEnd` runs, as the page last gave it.
 * Undefined while it isn't known yet, so a page that opens on something already done runs
 * nothing.
 */
function useWhenEnded(done: boolean | undefined, onEnd: () => void): void {
  const was = useRef(done);
  const ended = useRef(onEnd);
  useLayoutEffect(() => {
    ended.current = onEnd;
  });
  useEffect(() => {
    if (done === true && was.current === false) ended.current();
    if (done !== undefined) was.current = done;
  }, [done]);
}

/**
 * When `done` turns true as the page watches, as when an import or a run it's showing ends,
 * what that end changed is read again wherever it shows. A page that opens on something
 * already done reads nothing again.
 */
export function useRefreshWhenDone<E extends Ending>(
  done: boolean | undefined,
  ending: E,
  ...of: Parameters<(typeof REFRESHED_WHEN)[E]>
): void {
  const client = useQueryClient();
  useWhenEnded(done, () => {
    refreshFor(client, ending, ...of);
  });
}

/**
 * When `done` turns true as the page watches, the page says `said`, as a confirmation is
 * said, so a screen reader announces how it ended wherever focus is. Said once, on the end
 * itself: never for something already done when the page opens.
 */
export function useSayWhenDone(done: boolean | undefined, said: string | undefined): void {
  const { say } = useMessages();
  useWhenEnded(done, () => {
    if (said) say(said);
  });
}
