/**
 * Admin → Moves (ADR 0380): for Org Admins, the work moving here from another deployment,
 * project by project, and this deployment's own work moving out. A move here shows each
 * project's state, why one stopped or waits, and its import's plan to review; applying,
 * retrying and the receipt are the command line's (`iki move`).
 */

import { useSuspenseQuery } from "@tanstack/react-query";
import { Link, useParams } from "@tanstack/react-router";

import { usePageTitle } from "../layout";
import {
  grouped,
  incomingMoveQuery,
  incomingMovesQuery,
  MOVE_STATE,
  outgoingMovesQuery,
  toCheck,
  type IncomingMove,
} from "../moves";
import {
  BUNDLE_IMPORT_STATE,
  MOVE_IMPORT_STATE,
  MOVE_PROJECT_STATE,
  OUTGOING_MOVE_STATE,
} from "../status-words";
import { Badge, PageHeader, RelativeTime } from "../ui";
import { PlanWarnings } from "./project-imports";

export function MovesPage() {
  usePageTitle("Moves");
  const incoming = useSuspenseQuery(incomingMovesQuery).data.items;
  const outgoing = useSuspenseQuery(outgoingMovesQuery).data.items;
  return (
    <>
      <PageHeader
        title="Moves"
        description="Work moving here from another deployment, such as a personal Iki, and this deployment's own work moving out. Start, import and end a move with iki move on the command line."
      />
      <section className="card card-wide" aria-labelledby="moves-here">
        <h2 className="section-title" id="moves-here">
          Moving here
        </h2>
        {incoming.length === 0 ? (
          <p className="muted">No other deployment's work has moved here.</p>
        ) : (
          <ul className="plain-list">
            {incoming.map((move) => (
              <li key={move.id}>
                <Link to="/admin/moves/$moveId/" params={{ moveId: move.id }}>
                  From {move.source.label}
                </Link>{" "}
                <Badge muted={move.state !== "review"}>{MOVE_IMPORT_STATE[move.state]}</Badge>{" "}
                <span className="muted">
                  started <RelativeTime value={move.created_at} />
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section className="card card-wide" aria-labelledby="moves-out">
        <h2 className="section-title" id="moves-out">
          Moving out
        </h2>
        {outgoing.length === 0 ? (
          <p className="muted">This deployment's work hasn't moved anywhere.</p>
        ) : (
          <ul className="plain-list">
            {outgoing.map((move) => (
              <li key={move.id}>
                {OUTGOING_MOVE_STATE[move.state]}: {move.reason}{" "}
                <span className="muted">
                  started by {move.started_by.name} <RelativeTime value={move.started_at} />
                  {move.finished_by
                    ? `, ${OUTGOING_MOVE_STATE[move.state].toLowerCase()} by ${move.finished_by.name}`
                    : ""}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}

/** While a move's mapping can still change: its plans are being made or reviewed. */
const CHANGING = new Set<IncomingMove["state"]>(["importing", "review", "stopped"]);

function Commands({ move }: { move: IncomingMove }) {
  if (move.state === "review" && move.plan) {
    return (
      <p>
        Review each project's plan, then apply them all:{" "}
        <code>
          iki move apply {move.id} --plan {move.plan} --reason "…"
        </code>
      </p>
    );
  }
  if (move.state === "stopped") {
    return (
      <p>
        Once what stopped is fixed: <code>iki move retry {move.id} FOLDER</code>
      </p>
    );
  }
  if (move.state === "complete") {
    return (
      <p>
        Save the receipt, then end the move where it's from with it:{" "}
        <code>iki move receipt {move.id} --to receipt.json</code>
      </p>
    );
  }
  return null;
}

export function MovePage() {
  const { moveId } = useParams({ from: "/admin/moves/$moveId" });
  const move = useSuspenseQuery(incomingMoveQuery(moveId)).data;
  const title = `Move from ${move.source.label}`;
  usePageTitle(title);
  const checks = toCheck(move.projects);
  return (
    <>
      <PageHeader
        title={title}
        crumbs={[<Link to="/admin/moves/">Moves</Link>, move.source.label]}
        badge={<Badge>{MOVE_IMPORT_STATE[move.state]}</Badge>}
        description={MOVE_STATE[move.state]}
      />
      <section className="card card-wide" aria-labelledby="move-about">
        <h2 className="section-title" id="move-about">
          Where it's from
        </h2>
        <dl className="summary">
          <dt>Deployment</dt>
          <dd>
            {move.source.label} <span className="muted">({move.source.deployment_id})</span>
          </dd>
          <dt>Started there by</dt>
          <dd>
            {move.source.started_by["name"]}: {move.source.reason}
          </dd>
          <dt>Imported here by</dt>
          <dd>
            {move.requested_by.name} <RelativeTime value={move.created_at} />
          </dd>
          <dt>Who its people are here</dt>
          <dd>
            {move.people_mapping ? (
              <>
                {move.people_mapping.name || "A mapping"}:{" "}
                {move.people_mapping.entries.length.toLocaleString()}{" "}
                {move.people_mapping.entries.length === 1 ? "line" : "lines"}, given{" "}
                <RelativeTime value={move.people_mapping.at} />, for all its projects.
              </>
            ) : (
              "Matched by what their identity provider vouched for; no mapping."
            )}
            {CHANGING.has(move.state) ? (
              <div className="muted">
                {move.people_mapping ? "Replace" : "Give"} it with{" "}
                <code>iki move people {move.id} --mapping FILE</code>: every plan not applied is
                made again.
              </div>
            ) : null}
          </dd>
          {move.applied_by ? (
            <>
              <dt>Applied by</dt>
              <dd>
                {move.applied_by.name}: {move.reason}
              </dd>
            </>
          ) : null}
        </dl>
        <Commands move={move} />
      </section>
      <section className="card card-wide" aria-labelledby="move-projects">
        <h2 className="section-title" id="move-projects">
          Projects, in the order they're applied
        </h2>
        {checks.length ? (
          <PlanWarnings
            heading="h3"
            lead="These don't keep the move from being applied:"
            items={checks.map(({ project, warning }) => ({
              key: `${project.source_project}:${warning}`,
              text: `${project.name}: ${warning}`,
            }))}
          />
        ) : null}
        <div className="table-scroll">
          <table className="table" aria-labelledby="move-projects">
            <thead>
              <tr>
                <th scope="col">There</th>
                <th scope="col">Here</th>
                <th scope="col">State</th>
                <th scope="col">Plan</th>
              </tr>
            </thead>
            <tbody>
              {grouped(move.projects).map(({ project, together }) => (
                <tr key={project.source_project}>
                  <td>
                    {project.name}
                    {together ? (
                      <div className="muted">Applied together with the one before</div>
                    ) : null}
                  </td>
                  <td>
                    <Link to="/projects/$slug/" params={{ slug: project.project.slug }}>
                      {project.project.name}
                    </Link>
                  </td>
                  <td>
                    {MOVE_PROJECT_STATE[project.state]}
                    {project.why ? <div className="muted">{project.why}</div> : null}
                  </td>
                  <td>
                    {project.bundle_import ? (
                      <Link
                        to="/projects/$slug/imports/$importId/"
                        params={{
                          slug: project.project.slug,
                          importId: project.bundle_import.id,
                        }}
                      >
                        {project.bundle_import.state === "planned"
                          ? "Review its plan"
                          : `Its import (${BUNDLE_IMPORT_STATE[project.bundle_import.state].toLowerCase()})`}
                      </Link>
                    ) : (
                      <span className="muted">Not sent yet</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
