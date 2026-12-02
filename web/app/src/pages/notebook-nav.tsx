/**
 * The notebook's own pages: its entries, and its library of protocols and templates
 * (ADR 0335), kept beside the entries they start.
 */

import { Link } from "@tanstack/react-router";

export type NotebookPage = "entries" | "protocols" | "templates";

export function NotebookNav({ slug, current }: { slug: string; current: NotebookPage }) {
  const link = (page: NotebookPage) =>
    current === page ? { "aria-current": "page" as const } : {};
  return (
    <nav className="nb-nav" aria-label="Notebook">
      <Link
        to="/projects/$slug/notebook/"
        params={{ slug }}
        className="nb-nav-link"
        {...link("entries")}
      >
        Entries
      </Link>
      <Link
        to="/projects/$slug/notebook/protocols/"
        params={{ slug }}
        className="nb-nav-link"
        {...link("protocols")}
      >
        Protocols
      </Link>
      <Link
        to="/projects/$slug/notebook/templates/"
        params={{ slug }}
        className="nb-nav-link"
        {...link("templates")}
      >
        Templates
      </Link>
    </nav>
  );
}
