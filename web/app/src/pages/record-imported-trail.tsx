/**
 * What happened to a record before a bundle import brought it here (ADR 0378), at the end
 * of its Audit trail: the source deployment's audit events about it and its registry
 * entry, newest first, each with what was done, who did it as the source recorded them
 * and who that is here, how, when (in UTC), and the import that brought it. They're the
 * source's record, kept as its bundle signed them, and never part of this deployment's
 * trail, which starts with the import. Narrowed to a person as the rest of the trail is;
 * shown only for a record that has them.
 */

import { useInfiniteQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId } from "react";

import { problemOf } from "../api";
import { importedHistoryQuery, type ImportedEvent } from "../audit-trail";
import { apiRef, recordedName, type Entity } from "../entities";
import { Button, buttonClass, ProblemAlert } from "../ui";
import { UtcTime, VIA } from "./revision-text";

const AND = new Intl.ListFormat("en", { type: "conjunction" });

/** Who acted, by the name the source recorded, and who the import matched them to here,
 * by today's name. */
export function importedActorText(event: ImportedEvent): string {
  const there = event.recorded_actor_name ?? event.actor_label;
  const here = event.actor?.name;
  if (!there)
    return here ? `By ${recordedName(null, here)}` : "By someone the source didn’t record";
  return here && here !== there ? `By ${there}, who is ${here} here (current name)` : `By ${there}`;
}

export function ImportedHistory({
  entity,
  person,
}: {
  entity: Entity;
  person: string | undefined;
}) {
  const ids = useId();
  const events = useInfiniteQuery(importedHistoryQuery(apiRef(entity), person));
  const items = events.data?.pages.flatMap((p) => p.items) ?? [];
  // Only where there's something to say: most records were made here.
  if (events.isPending || (events.isSuccess && items.length === 0)) return null;
  const deployments = [...new Set(items.map((e) => e.deployment).filter(Boolean))];
  const where = deployments.length ? AND.format(deployments) : "another deployment";
  const several = deployments.length > 1;
  return (
    <section aria-labelledby={`${ids}-title ${ids}-where`} className="imported-history">
      <div className="trail-heading">
        <h2 className="section-title" id={`${ids}-title`}>
          Before it came here
        </h2>
        <span className="trail-heading-count" id={`${ids}-where`}>
          At {where}
        </span>
      </div>
      <p className="muted">
        These events happened at {where}, before a bundle import brought this record here. They’re
        kept exactly as the bundle signed them, so its signature verifies them. They aren’t part of
        this deployment’s audit trail, which starts with the import.
      </p>
      {events.error ? <ProblemAlert problem={problemOf(events.error)} /> : null}
      <ol className="folder-events">
        {items.map((event) => (
          <li key={event.id} className="folder-event">
            <span className="folder-event-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" focusable="false">
                <path d="M12 3v12m0 0-4-4m4 4 4-4M4 17v3h16v-3" />
              </svg>
            </span>
            <div>
              <p className="row-title">
                {event.action_label}
                {event.target.id === entity.entry?.id ? ", on its registry entry" : ""}
              </p>
              <p className="trail-meta">
                {importedActorText(event)}
                {event.agent ? `, through ${event.agent.name}` : ""} ·{" "}
                <UtcTime value={event.occurred_at} /> · {VIA[event.via] ?? event.via}
                {event.recorded_project_name ? ` · in ${event.recorded_project_name}` : ""}
                {several ? ` · at ${event.deployment}` : ""}
              </p>
              {event.bundle_import && event.import_project_slug ? (
                <Link
                  className={buttonClass("quiet")}
                  to="/projects/$slug/imports/$importId/"
                  params={{ slug: event.import_project_slug, importId: event.bundle_import }}
                >
                  Open the import
                </Link>
              ) : null}
            </div>
          </li>
        ))}
      </ol>
      {events.hasNextPage ? (
        <div className="actions">
          <Button
            busy={events.isFetchingNextPage}
            busyText="Loading…"
            label={`Show older events from ${where}`}
            onClick={() => void events.fetchNextPage()}
          >
            Show older
          </Button>
        </div>
      ) : null}
    </section>
  );
}
