/**
 * "Mentioned in" on a record's page (ADR 0335): the notebook entries whose latest revision
 * mentions the record in their text or shows it as a record block, as far as the reader can
 * open them. The record's Overview carries the first; the rest are read when asked for.
 */

import type { Schemas } from "@ikisci/sdk";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId, useState } from "react";

import { mentionedInQuery, type MentionedIn } from "../notebook-references";
import { Button } from "../ui";

export function MentionedInCard({
  recordId,
  first,
}: {
  recordId: string;
  /** The first page, from the record's Overview. */
  first: Schemas["Page_NotebookMentionOut_"] | undefined;
}) {
  const id = useId();
  const [all, setAll] = useState(false);
  const rest = useQuery({ ...mentionedInQuery(recordId), enabled: all });
  if (!first || first.items.length === 0) return null;
  const entries: readonly MentionedIn[] = all && rest.data ? rest.data : first.items;
  return (
    <section className="card rail-card" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        Mentioned in
      </h2>
      <ul className="rail-links">
        {entries.map((entry) => (
          <li key={entry.id}>
            <Link to="/entities/$ref/" params={{ ref: entry.hrid }}>
              <code>{entry.hrid}</code>
              {entry.title !== entry.hrid ? ` · ${entry.title}` : ""}
            </Link>
          </li>
        ))}
      </ul>
      {first.next_cursor && !(all && rest.data) ? (
        <Button
          variant="quiet"
          busy={all && rest.isPending}
          busyText="Reading them…"
          label="Show all the entries that mention it"
          onClick={() => {
            setAll(true);
          }}
        >
          Show all
        </Button>
      ) : null}
      {rest.error ? <p className="muted">Couldn’t read the rest. Try again in a moment.</p> : null}
    </section>
  );
}
