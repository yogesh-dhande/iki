# 0419. A computed value names the evaluator that worked it out

- Status: Accepted
- Date: 2026-12-27
- Amends: [0297](0297-a-value-worked-out-from-a-records-own-values-is-a-computed-field.md)
  (what a deploy works computed values out again for, and what a revision
  records of how its values were worked out)
- Builds on [0127](0127-plugins-rules-are-checked-at-every-save.md),
  [0320](0320-a-lot-is-released-on-its-final-certificate-and-never-with-an-open-investigation.md) and
  [0344](0344-deployment-migrations-start-from-a-verified-recovery-point.md)

## Context

A computed field's value is what its CEL expression gives for its record's
own values (ADR 0297), and a deploy works every record out again when a
type's expressions change. What an expression gives also depends on what
evaluates it: iki-wasm's CEL, built from the `cel` crate, and the values the
server gives it and keeps of what it answers (a date read as midnight UTC, a
time given to a date field kept as its date). A release can change any of
these without changing an expression. A new `cel` may count operators
differently, round a conversion differently or format a number another way.
The same holds for rules and standing guards, which a deploy checks again
when their expressions change (ADR 0127, ADR 0320).

Data integrity guidance for calculations asks that the version of a
calculation be known and its result reproducible. A reader decades later
needs to know which evaluator gave a value, not only which expression.

The module's bytes change far more often than its answers. A `serde` or
`serde_json` release changes every byte of every module built from the
worker workspace, and the module carries other exports too (HELM, DNA
annotation, melting temperatures). Working every record out again on each
such rebuild would write a revision on every record of every type with a
computed field, for no change in any value.

## Decision

**What evaluating an expression means is numbered.** `iki_spec.rules`
declares `SEMANTICS`, the number of the semantics this release evaluates
with: iki-wasm's CEL and the server's conversions around it. A release that
changes what any expression works out to gives it the next number. A rebuild
that answers every expression as before keeps it. A test pins semantics 1's
answers for the kinds of value computed fields, rules and guards work with
(arithmetic and integer division, conversions, durations and timestamps,
text, enums, conditions, and what's empty or an error), so a build that
answers otherwise fails until the number moves.

**The number is in every digest of what records were worked out and checked
by.** A type's computed digest, which its rules digest includes, and its
standing guards' digest each include `SEMANTICS`. A deploy whose number
differs works every computed value out again and checks every rule and
standing guard again, as for a changed expression. Locked records keep the
values they were locked with, and the deploy's `plugin.computed_worked_out`
event counts them, as ADR 0297 decides. The module's own digest isn't in
these digests, so an unrelated rebuild works nothing out again.

**A deploy records its evaluator once.** `iki_evaluator` holds each
evaluator a deploy recorded: the SHA-256 of the portable iki-wasm module,
which a precompiled one is checked against before it loads, and the
semantics number. The migrator writes a row after `migrate` (its
`post_migrate` signal), once per module and number, and the app role can
only read the table. Each `deployment.migration_finished` (or
`deployment.schema_migrated`) event names the evaluator of the build that
deployed, as `evaluator: {module_sha256, semantics}`. A row is never
changed or removed.

**A revision that sets a computed value names its evaluator.** Its
`evaluator` is the recorded evaluator of the server that wrote it: a save in
the web app, the API, MCP or the CLI, a run's results, a bulk import's
lines, and a deploy's or a bundle's working out again. A web pod of the
previous build during a rolling deploy names that build's evaluator, which
its own deploy recorded. A revision that sets no computed value names none,
and history a bundle brought from another deployment names none of this
deployment's: an import works its records' computed values out again here,
and those revisions name this deployment's evaluator. The bundle coverage
lists the column as the deployment's own.

So a revision's computed value can be traced to its expression (the plugin
version installed when it was saved), to the exact module that evaluated it,
and to the release that deployed that module.

## Consequences

- A change in what an expression means reaches every stored value the next
  deploy, with a `migrated` revision on each record whose value changes, and
  a reason that says its expressions or what evaluating them means changed.
- Dependency updates that only rebuild the module change no record.
- A release that bumps `SEMANTICS` rechecks every record of every type with
  rules, computed fields or standing guards. That's what the lab's change
  control reviews before the upgrade, as for a changed expression.
- The number is a promise kept by review and by the pinned answers. A change
  in answers that the pinned expressions don't exercise needs the author to
  move the number.
- Revisions of computed values carry two bytes more. The table of
  evaluators grows by one row per deployed build.

## Alternatives considered

- **The module's digest in the per-type digests.** Every rebuild, whatever
  its cause, would work every computed value out again and check every
  record again, and the digest kept per type is overwritten at each deploy,
  so it can't say which build produced an older value anyway.
- **The number in the Rust crate, read from the module.** The server's
  conversions around the module are part of what an expression means, and
  they're Python. One number beside the evaluator's Python interface covers
  both.
- **Stamping revisions with the database's latest deploy.** During a
  rolling deploy, pods of the previous build keep saving after the new
  build's migrations finish, and would name an evaluator that didn't
  evaluate their values.
- **Keeping a copy of each module.** The digest names the module the
  release published and signed. The release keeps the module, so the
  deployment doesn't need to.
