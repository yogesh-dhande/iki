/**
 * My work's tabs: what's assigned to you, what's open to your lab roles, the reviews you're
 * named for (ADR 0340) and, for a project's Admins, the reviews that need someone else.
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";

import { projectsQuery } from "../api";
import type { WorkFilter } from "../people";

export function WorkTabs({
  admin,
  search = {},
}: {
  /** Whether to offer the reviews that need someone else: to a project's Admins. */
  admin?: boolean;
  /** The filter shown: each tab keeps what it can of it. */
  search?: WorkFilter;
}) {
  const projects = useQuery(projectsQuery).data;
  const manages = admin ?? (projects ?? []).some((p) => p.can.manage && !p.archived);
  const project = search.project ? { project: search.project } : {};
  // Each tab is current only where its address and filter are the page's.
  const exact = { exact: true };
  return (
    <nav className="tabs" aria-label="Show">
      <Link to="/work/" search={{ ...search, open: undefined }} activeOptions={exact}>
        Assigned to me
      </Link>
      <Link to="/work/" search={{ ...search, open: true }} activeOptions={exact}>
        Open to my lab roles
      </Link>
      <Link to="/work/reviews/" search={project} activeOptions={exact}>
        Reviews
      </Link>
      {manages ? (
        <Link to="/work/substitutes/" search={project} activeOptions={exact}>
          Need someone else
        </Link>
      ) : null}
    </nav>
  );
}
