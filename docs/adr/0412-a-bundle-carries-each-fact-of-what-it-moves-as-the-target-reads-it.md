# 0412. A bundle carries each fact of what it moves, as the target reads it

- Status: Accepted
- Date: 2026-12-26
- Amends: [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md)
  (a run carries the entry revisions it read, its image, its attempts' provenance
  and where it ran first) and
  [0378](0378-a-whole-project-moves-in-its-bundle-with-its-history.md) (every
  column of a carried table is written, or said to be rebuilt or the
  deployment's own)
- Builds on [0115](0115-registries-keep-identities-projects-keep-records.md),
  [0138](0138-an-identity-reads-sequences-and-sets-of-parts-as-what-they-are.md),
  [0148](0148-a-signature-reads-its-record-through-what-migrations-did-since.md)
  and [0397](0397-a-bundles-parts-stay-bounded-however-large-its-project.md)

## Context

A bundle moves a project's work to another deployment, and from there it can
move again. Each move must arrive with the same facts the record had where it
was made: what a revision changed and how it was first given, which registry
entry a record held, what a run read and ran in, and where a run ran first. A
reader decades later has only the bundle and its schema, so each fact must be
written in it, in terms the target reads the same way.

Three things make that harder than copying rows. A plugin's migration can
rename a field after a revision was written: the revision keeps the name as
written, and a deployment reads it through what migrations did since
(ADR 0148). A registry entry the target already holds keeps its own history,
so the source's entry revisions may not exist there (ADR 0115). And a run
imported once is, at the next export, a record of facts from elsewhere rather
than a run of this deployment's.

## Decision

`bundle/v2` carries these facts in place; it isn't a new format.

### A revision is written as it was, with its names now beside it

- **`changed_fields` and `state.field` are written as the revision named them**,
  and `renamed` maps each that a migration has renamed since to its name now,
  as the record's history and values name it. An import stores the names now:
  the type's schema there is the source's, so the same migrations ran.
- **A signature keeps the field it was signed for** (`field`), as its document
  says. Every check that compares it with a revision reads both in today's
  names: the signature's through what was done to its record's history since
  (`since`), the revision's through its deployment's migrations.
- **A record's first revision keeps the identity as it was given** (`submitted`,
  ADR 0138) where it's spelled other than its entry's, and a record that moved
  names the entry it held before (`moved_from`, ADR 0115). An import keeps
  `moved_from` when that entry is registered there.

### A run carries what it read, ran in and resumed

- **Each input and inclusion of a record of a registry entry names the entry
  revision it read** (`entry`): the entry, the revision's number and its ID. An
  import maps the ID to the entry's history there, which keeps the revisions'
  IDs for an entry it registers. A revision no history there holds is listed
  in the run's `unpinned`, and the run is refused for reproducing exactly
  there: what it read isn't there to read.
- **Each effect on a record of an entry names the entry and the revisions the
  run made of it**, by number and ID, mapped the same way.
- **A run names the image it ran in by digest** (`environment_image`). The
  secret it was pulled with is the deployment's and never goes.
- **Each attempt carries the names of the secrets its worker was given, the
  labels its worker had, the bytes of log it sent** (more than the log, when
  the limit dropped some) **and which earlier attempt it resumed**: from a
  checkpoint (ADR 0069) or a parked outside API job (ADR 0130), by attempt
  number. A run carries the format of its stored spec (`format_version`) and
  the run it follows, for a calculation (ADR 0310).

### A run imported before keeps where it ran first

A run the source had imported carries `origin`: the deployment it ran at, by
label and ID, its HRID there, each deployment it came through since with its
HRID there, the links, approval and consent it had there (people by name), what
it read there through inputs, references and parents that didn't come, its
`unpinned`, and its attempts' workers. The next import reads it as the run's
first home, appends the source to `through`, and keeps the rest as they were.
However many moves a run makes, and whatever HRIDs it's given, its first
deployment and HRID stay its own.

`iki-server verify_imported_history` compares each kept audit line's fields with
the line, the deployment it names by ID as well as by label.

### Every column is a decision

Each table a bundle carries lists, in `iki_server/bundles/coverage.py`, where
its rows are written in `bundle/v2.json`, the columns written under another
name there, and each column not written, with why: rebuilt by an import from
what's carried, or the deployment's own. A test reads every concrete column of
every carried table against the schema, whose lines a reader checks with
unknown properties refused, so a column added later is written or decided
before it ships.

Those not written include a run's queue priority, lease, live progress and
labels for leasing, the certificates of its egress gateway, its waits for this
deployment's scans, the token or session it was launched with, and its usage
accounting; and a registration's own checking state, whose file goes with its
address, object version and SHA-256.

## Consequences

- A record's history, signatures and runs read the same at every deployment
  they reach, and an inspector's offline check reads a signed field and the
  revision that set it in the same names.
- A run reproduced elsewhere either reads exactly what it read, or is refused.
- New bundle facts change `bundle/v2` and its README section together, and the
  column test names any column nobody decided.
