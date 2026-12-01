/**
 * A record's calculations being worked out again (ADR 0310), followed while its page is
 * open: when a run working one out ends, what it wrote is read again wherever the page shows
 * it (refreshed-when.ts), so a plasmid's map draws itself once its annotation lands and the
 * Overview's note that its values are being worked out goes, on whichever tab is open.
 */

import { useQuery } from "@tanstack/react-query";

import type { Entity } from "../entities";
import { useRefreshWhenDone } from "../refreshed-when";
import { finished, runQuery, useRunUpdates } from "../runs";

/** A run's statuses before it ends, as a record's flag names them. */
const GOING = new Set<string>(["awaiting_approval", "queued", "running", "parked"]);

/** Each run working out one of the record's calculations, followed until it ends. */
export function CalculationsWatch({ entity }: { entity: Entity }) {
  const going = (entity.needs_recalculation ?? []).flatMap((flag) =>
    flag.run && GOING.has(flag.run.status) ? [flag.run.hrid] : [],
  );
  return (
    <>
      {[...new Set(going)].map((hrid) => (
        <WatchedRun key={hrid} hrid={hrid} />
      ))}
    </>
  );
}

/**
 * One run, as its own page follows it: its events while it goes, and what it changed read
 * again when it ends. The record said it was going, so a run that has ended by the time it's
 * read counts as ending now: the record is read again rather than left saying it's going.
 */
function WatchedRun({ hrid }: { hrid: string }) {
  const run = useQuery(runQuery(hrid));
  const done = run.data ? finished(run.data.status) : false;
  // Followed only once it's read: a run the reader can't read sends nothing.
  useRunUpdates(hrid, run.isSuccess && !done, () => undefined);
  useRefreshWhenDone(done, "run ended", hrid);
  return null;
}
