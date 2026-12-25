# 0310. A calculation is declared on the action that keeps it

- Status: Accepted (results lock what the run read in the order of [0334](0334-a-change-locks-entities-for-no-key-update-records-before-entries.md))
- Date: 2026-11-28
- Supersedes in part: [0080](0080-triggers-run-actions-when-entities-change.md)
  (its 2026-11-24 amendment and the notes of 2026-11-27: rechecks,
  `watch_included` and calculation triggers)
- Refines: [0297](0297-a-value-worked-out-from-a-records-own-values-is-a-computed-field.md),
  [0298](0298-a-plugin-can-run-its-dependencies-actions.md)

## Context

A value an action works out from a record, such as a lot's concentration from
its A280 and its protein's extinction coefficient, is kept current today by
three declarations that don't know about each other:

- the action's input, with the references it `include`s, and its
  `effects.updates`, which say what it reads and writes;
- a trigger `on: entity.created` that works it out for a new record;
- a second trigger `on: entity.updated` with a hand-written `fields:` list and
  `watch_included:`, which says again what it reads.

Iki's own plugins have five such pairs: four lots and the compound batch's
formula weight. Nine more triggers work a value out once, as an entity is
created or registered. When an author adds a read to the action and forgets
the trigger, the value goes stale without a word: the build checks only that
what's watched is included.

The `Trigger` kind also does three jobs with different authority:

- opt-in automation, run as the Admin who turned it on;
- `recheck`, on by default and run with the editor's credential;
- `watch_included`, which fans a change out across a registry's holders and
  needs a loop exception.

ADR 0080's amendment of 2026-11-24 broke three of 0080's own rules (opt-in,
run as an Admin, "a triggered run's changes fire nothing") to make the
recheck work. They're different kinds of thing.

Precedent: a spreadsheet's formula, or a build system's rule, says what it reads
and what it writes, and the tool works out when to run it. Nobody lists a
formula's cells a second time to say when to recalculate.

## Decision

**An action says which record it keeps, and what of it and of its references it
reads.** Iki works out from that when it runs:

```yaml
kind: Action
name: compute_protein_lot
inputs:
  lot: { type: ProteinLot, include: [protein, concentration_method] }
effects:
  updates:
    lot: { fields: [concentration, molar_concentration, a280_corrected] }
keeps:
  lot:
    reads:
      - a280
      - path_length
      - dilution_factor
      - protein.molecular_weight
      - protein.extinction_coefficient_reduced
      - concentration_method.calculation
```

- `keeps` names one input, which its `effects.updates` writes. What it writes
  is that update's fields; `keeps` doesn't say them again.
- `reads` names the record's own fields, and fields of what its input includes
  as `reference.field`. Every reference the input includes is read: naming it
  alone (`protein`) says the calculation reads only its identity. A read can't
  be a state, nor one of the fields it writes.
- A calculation runs on the backend, is `deterministic`, and creates nothing,
  calls no API, uses no network and no secrets. An edit never starts VM or
  container spend by itself.

**When it runs.**

- A new record of the type, or of a subtype, is worked out as it's created. If
  everything the calculation writes is a registry fact, it's worked out once
  for each identity, when its entry is registered.
- An edit of anything it reads works it out again. So does a change to a read
  field of what a reference names, a move to a superseded entry's or a lab
  list option's replacement, and re-pointing a reference.
- With `recheck: <text field>`, an edit of what it reads also clears what it
  wrote, in the edit's transaction, and writes "Needs re-verification" to that
  field. A pending or older result can't authorize anything on the edited
  record. This is the 2026-11-24 amendment's rule, now a property of the
  calculation.

**Whose authority.** A calculation runs with the credential of the person whose
change it follows, within that credential's limits, and the run names the
calculation and the revision that prompted it. It's on in every project by
default. A project's Admin may turn one off for the project, with a reason the
audit trail keeps; edits still flag it, and a recheck still clears. Turning it
back on queues a batch for active records that waited, under the credential of
the Admin making that change. Records that still cannot run show the reason.

A change with no editor in a record's project, such as a registrar's change to
a registry fact or a holder's edit in another project, works the record out
again where that person may run the action. Elsewhere the record is flagged
as needing the calculation again, with the calculation named, and someone with
access runs it. No calculation ever runs on an Admin's standing credential.

**Calculations chain; nothing loops.** What a calculation writes wakes the
calculations that read it, under the same person, so a protein's weight worked
out on registration works out its lots. The build draws each type's fields as
a graph, from what each calculation reads to what it writes, through
references, and refuses a cycle (`calculation-cycle`), naming it. That replaces
0080's loop exception. Automation triggers keep 0080's rule: what a triggered
run writes fires no trigger.

**A trigger can't run a calculation.** A `kind: Trigger` whose action `keeps` a
record is refused (`trigger-runs-calculation`): it already runs by itself.
`recheck` and `watch_included` leave the `Trigger` kind, and the calculation
triggers leave Iki's plugins.

**The tests check the reads.** `iki plugin test` runs each action test of a
calculation again with each field it doesn't declare emptied, the record's own
and its references'. A field whose emptying changes the result is reported
(`keeps-reads-undeclared`), naming it, so a read the author forgot is a failing
test rather than a stale value.

## Consequences

- A plugin author says what a calculation reads once, where the code that
  reads it is declared. Adding a read and forgetting the trigger is no longer
  possible.
- Calculated values are current in every project without an Admin turning
  each one on. That's the behaviour labs expect of a computed column, and the
  one a GxP reviewer can rely on: a value shown is the value its inputs give,
  or the record says it needs working out again.
- A lab that relied on a calculation trigger being off gets the calculation.
  An Admin can turn it off with a reason.
- Triggers are automation only: opt-in, run as the Admin who turned them on,
  never chained. ADR 0311 gives them a schema of their own.
- Writes from a calculation's run fire calculations but no automation trigger,
  so a lab's automation never runs on a value it didn't see a person make.

## Alternatives considered

- **`kind: Calculation`**, a manifest beside the action. It would restate the
  action's input, its includes and its updates, and point back at the action:
  two declarations to keep in step again.
- **Keep the triggers and check them against the action.** The build could
  refuse a trigger that watches less than the action reads. It would keep two
  triggers for each calculation, and leave the Trigger kind doing three jobs.
- **Run background re-working as an Admin**, as calculation triggers did. It
  gives every holder project's Admin a standing credential that acts on
  changes they never saw. A flag and a person's run keep authority with
  people.
