# 0281. An entry's change reaches the records holding it through the pipeline

- Status: Accepted (lock order and mode refined by [0334](0334-a-change-locks-entities-for-no-key-update-records-before-entries.md))
- Date: 2026-11-28
- Refines: [0280](0280-every-change-is-checked-and-written-by-one-pipeline.md),
  [0115](0115-registries-keep-identities-projects-keep-records.md),
  [0127](0127-plugins-rules-are-checked-at-every-save.md)

## Context

A registry entry's values are every holder's (ADR 0115). When a registrar curates a
fact, or a holder fills in an empty one, the records of the entry in other projects
read the new value as their own. The entry's change has to reach them:

- the results of their checks reading what changed are cleared, and each record says it
  needs re-verification (ADR 0080);
- they're checked against the rules reading what changed (ADR 0127). One breaking a
  rule that holds is held, and one breaking any other is reported. A rule it keeps again
  is cleared.

The change isn't refused for them. The person making it may not see those projects, and
must not learn of their records.

ADR 0280 put every write behind one pipeline. It left this fan-out to the two operations
that change an entry's values: curation and a holder's fill each called it after their
commit. An operation added later that changed an entry's values would have to remember
to call it too, and to lock the holders before the entry. If it forgot either, the
records holding the entry would read values their rules were never checked against.
That is the kind of gap ADR 0280 closed for records.

## Decision

**`commit` fans an entry's change out to the records holding it.** When it writes a
registry entry's values in a curation or an edit, it runs the fan-out with the
revision it wrote, after the entry's history and files. No operation calls the fan-out
itself.

A plan says how its change reaches the holders, as `Plan.holders`:

- whom their revisions and holds are by;
- the reason they're held for;
- the records the change's own save checks already, which are left out.

By default the holders' changes are by the change's author, for its reason. A holder's
fill is by no one, through the system, for a reason naming the entry and what it was
given: whoever filled it is told only in their own project (ADR 0115).

**Some entry revisions reach no holder:**

- a new entry has none yet;
- a deploy's reworked computed values: the deploy checks every record once all their
  values are worked out (ADR 0297);
- revisions that change no values (archiving, restoring, superseding): superseding
  tells the holders itself, and their records move to the replacement through their own
  edits.

**The pipeline locks an entry for a change.** `lock_entry` locks the entry's holders
first, in order, when the change would clear their checks' results, and then the entry.
This is the order an edit of a record locks in, so the two never deadlock. Curation and a
holder's fill both lock this way. A bulk import locks a batch's holders and entries
together, as before.

**The architecture test (ADR 0280) checks this too.** It fails when any module but the
pipeline calls the fan-out.

## Consequences

- A new operation that changes an entry's values reaches its holders by committing
  through the pipeline. It can't write without the fan-out, or with it in the wrong
  order.
- Curation and a holder's fill each name their holders' terms in their plan. They no
  longer each repeat the fan-out's call.
- A lab list's options are entries that no record holds, so reordering a list or
  changing an option asks for no holders. That check runs no query.
