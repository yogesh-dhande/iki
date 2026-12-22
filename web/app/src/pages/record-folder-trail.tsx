/**
 * A record's folder changes (ADR 0337), on its Audit trail after its revisions: each time
 * it was added to a folder, moved, or taken out of one, and each time a folder holding it
 * was renamed or moved, with who did it, how, when (in UTC), in which project, and the
 * names and paths as they were then. They're apart from its revisions because filing changes
 * nothing in the record: no revision, and no signature touched.
 */

import { useInfiniteQuery } from "@tanstack/react-query";

import { problemOf } from "../api";
import { apiRef, recordedName, type Entity } from "../entities";
import { organizationEventsQuery, pathText, type OrganizationEvent } from "../folders";
import { Button, ProblemAlert } from "../ui";
import { FolderIcon } from "./folder-dialogs";
import { UtcTime, VIA } from "./revision-text";

export function FolderChanges({ entity, person }: { entity: Entity; person: string | undefined }) {
  const events = useInfiniteQuery(organizationEventsQuery(apiRef(entity), person));
  const items = events.data?.pages.flatMap((p) => p.items) ?? [];
  // Only where there's something to say: most records are never filed.
  if (events.isPending || (events.isSuccess && items.length === 0)) return null;
  const several = new Set(items.map((e) => e.project.id)).size > 1;
  return (
    <section aria-labelledby="folder-changes-title" className="folder-changes">
      <div className="trail-heading">
        <h2 className="section-title" id="folder-changes-title">
          Folder changes
        </h2>
      </div>
      <p className="muted">
        Filing isn’t a revision. Adding a record to a folder, moving it or taking it out changes
        nothing in the record, and never touches its signatures.
      </p>
      {events.error ? <ProblemAlert problem={problemOf(events.error)} /> : null}
      <ol className="folder-events">
        {items.map((event) => (
          <li key={event.id} className="folder-event">
            <span className="folder-event-icon" aria-hidden="true">
              <FolderIcon />
            </span>
            <div>
              <p className="row-title">{eventText(event)}</p>
              <p className="trail-meta">
                By {event.actor_name || event.actor_email || "someone no longer recorded"} ·{" "}
                <UtcTime value={event.occurred_at} /> · {VIA[event.via] ?? event.via}
                {several
                  ? ` · in ${recordedName(event.recorded_project_name, event.project.name)}`
                  : ""}
              </p>
            </div>
          </li>
        ))}
      </ol>
      {events.hasNextPage ? (
        <div className="actions">
          <Button
            busy={events.isFetchingNextPage}
            busyText="Loading…"
            label="Show older folder changes"
            onClick={() => void events.fetchNextPage()}
          >
            Show older
          </Button>
        </div>
      ) : null}
    </section>
  );
}

/** What happened, with the paths as they were: "Moved from Cloning › Round 1 to Assays". */
export function eventText(event: OrganizationEvent): string {
  const before = pathText(event.before);
  const after = pathText(event.after);
  switch (event.action) {
    case "folder.record_added":
      return `Added to ${after}`;
    case "folder.record_removed":
      return `Removed from ${before}`;
    case "folder.record_moved":
      return `Moved from ${before} to ${after}`;
    case "folder.path_changed":
      return `Folder ${before} is now ${after}`;
  }
}
