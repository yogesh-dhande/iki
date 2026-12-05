/**
 * A notebook entry block's discussion button (ADR 0362), beside the block on the entry's
 * Overview, as Google Docs and Benchling put comments beside what they're on: how many open
 * threads are on the block, which it shows in the record's Discussion, or, with none, a
 * thread to start on it there. A block that isn't in the entry's latest revision yet (only
 * in what's being written) has none: a thread is pinned to a revision someone read.
 *
 * It shows only on the record's Overview, where the entry's blocks are written or read
 * (EntryContext); the same document elsewhere, at a past revision say, has none.
 */

import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";

import { askDiscussion, bodyOf, threadsQuery } from "../comments";
import { apiRef } from "../entities";
import { blockLabel } from "../notebook";
import { useEntryContext } from "./notebook-context";
import { useRecordPage } from "./entity-header";

export function BlockDiscussion({ blockId }: { blockId: string | null | undefined }) {
  const entry = useEntryContext();
  if (!entry || !blockId) return null;
  return <BlockDiscussionButton entryId={entry.entryId} blockId={blockId} />;
}

function BlockDiscussionButton({ entryId, blockId }: { entryId: string; blockId: string }) {
  const entity = useRecordPage().record;
  const threads = useQuery(threadsQuery(apiRef(entity))).data ?? [];
  const body = useMemo(() => bodyOf(entity.values), [entity.values]);
  if (entity.id !== entryId) return null;
  const block = body.find((b) => b.block_id === blockId);
  const open = threads.filter((t) => t.block_id === blockId && !t.resolved_at);
  if (!block && !open.length) return null;
  const what = block ? blockLabel(block) : "this block";
  const label = open.length
    ? `${String(open.length)} open ${open.length === 1 ? "thread" : "threads"} on ${what}`
    : `Comment on ${what}`;
  return (
    <button
      type="button"
      className="button button-quiet button-icon nb-discuss"
      data-open={open.length ? "" : undefined}
      aria-label={label}
      title={label}
      onClick={() => {
        askDiscussion(
          entity.id,
          open.length
            ? { kind: "show", block: blockId }
            : { kind: "start", at: { anchor: "section", block_id: blockId } },
        );
      }}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1.1-4.4A8 8 0 1 1 21 12z" />
      </svg>
      {open.length ? <span className="nb-discuss-count">{open.length}</span> : null}
    </button>
  );
}
