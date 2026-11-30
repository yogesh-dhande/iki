# 0334. A change locks entities FOR NO KEY UPDATE, records before entries

- Status: Accepted
- Date: 2026-11-30
- Refines: [0281](0281-an-entrys-change-reaches-its-holders-through-the-pipeline.md),
  [0310](0310-a-calculation-is-declared-on-the-action-that-keeps-it.md)

## Context

A record's references are foreign keys to `iki_entity`, and Django makes them deferred:
Postgres checks each one as the transaction commits, taking `FOR KEY SHARE` on the row it
names. Of Postgres's row locks, only `FOR UPDATE` conflicts with `FOR KEY SHARE`.
`FOR NO KEY UPDATE`, which an `UPDATE` that leaves the key alone takes anyway, doesn't.

Most entity locks were Django's default `select_for_update()`, which is `FOR UPDATE`. A
plasmid recorded just after its sequence was registered failed with a deadlock. Its
commit checked its reference to the sequence's entry and took that entry's `FOR KEY
SHARE`. Then it checked the sequence's record, which its calculation's run had read, and
waited: the sequence's own calculation (ADR 0310) was writing its length and GC content,
and had locked that record `FOR UPDATE`. That transaction then asked for the entry
`FOR UPDATE` and waited for the plasmid's commit.

Writing a calculation's results also locked what the run read in ID order. An entry's ID
comes before its records', so that was entry first. Editing a record locks the record and
then its entry (ADR 0281). The two could deadlock with each other.

## Decision

**A change locks the entities it changes `FOR NO KEY UPDATE`:**
`select_for_update(no_key=True)`. This includes a plugin type's model, whose rows join
`iki_entity`, and an entity a query joins (`of=("entity",)`). Changes still wait for each
other, because `FOR NO KEY UPDATE` conflicts with itself. Reference checks don't wait for
these locks, and the locks don't wait for the checks.

`FOR NO KEY UPDATE` only lets a reference check through while the key stays the same.
The key is the columns of a unique index with no condition and no expression. On
`iki_entity` that is the ID alone: its other unique indexes (an ID's one entry, an
identity's one entry in a registry, a project's one record of an entry) all have a
condition. Nothing changes an entity's ID, and nothing deletes an entity row: a purge
marks it (ADR 0008). A transaction that did either would need `FOR UPDATE`, and would
have to say why.

**Several entities are locked records first, then entries, each in ID order.** This is
the order an edit of a record already takes (ADR 0281). `pipeline.lock_each` locks a set
in this order. Writing a calculation's results uses it for what the run read, and so does
replacing one entry with another.

**Tests enforce both.** Every statement the server tests run goes through a guard that
fails the test if it locks `iki_entity` rows `FOR UPDATE`. This covers each test's
threads and plugin types' models. A static check also flags `Entity.objects` locks and
`of=("entity",)` locks without `no_key=True`, including on paths no test runs. A third
test fails if `iki_entity` gets a key other than its ID. Two tests reproduce the
deadlocks with two connections and explicit lock steps.

## Consequences

- Positive: recording or registering a record that refers to an entity no longer waits
  for, or deadlocks with, a change to that entity. That covers a calculation writing its
  results, an edit, a signature or a state change.
- Positive: entity changes take one lock order, so a calculation's results and an edit
  of the same record and entry don't deadlock.
- Negative / trade-offs: a key column on `iki_entity` would break the reasoning behind
  this. The key test makes adding one a deliberate decision, not a silent change.
- Negative / trade-offs: other tables' locks are still `FOR UPDATE`. They have the same
  conflict with reference checks, but no deadlock through one has been found yet. Each
  can move to `no_key=True` the same way if one turns up.

## Alternatives considered

- **Retry the deadlocked transaction.** That hides the cycle instead of removing it, and
  each retry costs a full save and its checks.
- **Make the references `NOT DEFERRABLE`.** Each check would then run when its row is
  written, and still take `FOR KEY SHARE`, so the cycle would remain.
