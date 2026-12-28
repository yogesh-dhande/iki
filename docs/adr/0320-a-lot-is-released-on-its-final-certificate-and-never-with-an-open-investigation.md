# 0320. A lot is released on its final certificate, and never with an open investigation

- Status: Accepted (refined by [0333](0333-a-signed-state-names-the-records-it-is-set-on.md): `iki/lots` reads the certificates issued for a lot)
- Date: 2026-11-28
- Refines: [0128](0128-guards-say-when-a-state-may-be-set.md) (a guard can read the
  records referring to its record, an extension can add guards, and a guard can stand),
  [0162](0162-a-lot-is-a-projects-record-of-an-entrys-material.md) (a lot's release),
  [0192](0192-lot-release-testing-pins-a-specification-and-issues-a-signed-certificate.md)
  (a certificate of analysis names its lot, and the revision of it it states)

## Context

QA releases a lot by signing for its `released` disposition (ADR 0162). Its guards check
the lot: that it has a certificate of analysis attached, says where it came from, and
isn't released by whoever made it. They can't read the records that refer to it, so a
lot's release couldn't ask that its release testing (ADR 0192) had finished, that its
certificate was final, or that no out-of-specification investigation of it was open. 21 CFR 211.165 and 211.192 ask that a batch is released only once its testing meets
its specification and any unexplained discrepancy is investigated. FDA's 2006 OOS guidance
(revised 2022) says a batch isn't released while its OOS investigation is open.

A guard is checked as its state is set. For release that isn't enough: an investigation
opened after release, or a certificate corrected since, should be seen on the released lot,
and QA told.

A lot bought and released on its supplier's certificate has none of this. Its release
must work as it does now.

`iki/lots` doesn't depend on `iki/qc_release`, and shouldn't: a lab without release
testing installs lots alone. Each first-party plugin also says only what it owns. So the
lots plugin can't name release cases, certificates or investigations in its own guards.

## Decision

Core gets three general primitives. `iki/qc_release` uses them, in an extension of
`iki/lots.Lot`, to say when a lot it tests is released. Nothing in core is specific to
lots or release testing.

### `referred_by`: the records referring to a record

A type, or an extension of it, names sets of the records that refer to its records:

```yaml
referred_by:
  investigations:
    type: iki/qc.OOSInvestigation # its subtypes too
    field: lot # a ref, or a list of refs, that can name this type
    where: record.archived != true # optional: CEL over the referring record
    revision: lot_revision # optional: its int field keeping our revision
```

Its states' guards read each set as `referrers.<name>`: a list of the referring records,
from every project, oldest first. Each member gives its `id`, `hrid`, `type`, `revision`,
whether it's `archived`, whether its review is `final` (in a final state of its review,
ADR 0301; false for a type without one), its `values` (references as IDs), its `states`,
and, for a set with a `revision`, `referred_revision` and `changed_since`. `changed_since`
lists this record's value fields that its revisions after `referred_revision` changed.

A set is inherited down the type's lineage, and accumulates. The validator checks that
its type exists, that its field is a reference that can name this type, and that its
`revision` is an int field. It type-checks its `where` against the referring record, and
type-checks each guard reading `referrers` against the sets declared. A guard can't read
a set its type doesn't have. Two plugins can't name a set alike on one type.

Archived referrers are members, so archiving an open investigation doesn't unblock a
release. A set reads at most 1,000 members of one record. A longer one can't be checked
whole, and its guards refuse, as a guard reading part of a list does.

### Extensions add guards to the states of the type they extend

An `EntityTypeExtension` can say `guards:`, by state field and state, beside or instead
of `fields:`. They're checked after the type's own, in the same way: in refusals, in
`can.states`, at each signature of a signed state, and on the type's flow. Each has its
name and message, and `added_by` says which plugin added it, in `StateOut.guards` and on
the record page. The validator checks that the field is a state field of the type, that
the state is one of its states, and that the name isn't one of the state's own guards.
An extension with no fields has no table.

### Standing guards: a guard that holds while the record is in the state

`standing: true` on a guard keeps it checked while the record is in the state, not only
as it's set. When a record in one of the record's sets is created or revised, in any
project, the record's standing guards for the state it's in are checked again. The same
happens when the record's own values change. A standing guard must read a set, and can't
read `actor`, `state` or `signatures`, since no one is acting when it's checked again.

One that no longer holds flags the record. The flag is a `GuardLapse` saying which guard,
its message, and which records' changes found it. It's shown on the record page beside
its holds, in `EntityOut.lapses` and through MCP's `get_entity`. It's audited
(`entity.guard_lapsed`), and the people holding a lab role that sets the state are told
(`entities.guard_lapsed`). It clears when the guard holds again, or when the record leaves
the state (`entity.guard_holds`). The lot stays released: a flag tells QA, and QA decides
what to do with the lot.

Every write path that can change a referring record, or the record, rechecks (see
Consequences).

`RuleBreach` (ADR 0127) isn't reused. A breach is a rule a deploy found broken, which a
deploy's recheck clears by key and the next save of the record clears. A lapse is a state
whose condition changed because other records changed, and it clears when those records
change again, or the state does. Sharing the table would have mixed both lifecycles and
put lapses in the `breaks` search.

### Who sees which records

**The server reads the referring records in every project. A refusal or a flag names
only those whoever reads it can open, and counts the others: "Iki also counted 1 record
in a project you can't open." It never shows what they are.**

A lot is one physical thing. If another project investigates it, QA's release in this
project must account for that investigation, even when QA can't open it. Reading only
QA's projects would let a lot be released past an open investigation because of how the
lab arranged its projects. Showing the other project's records would leak what that
project keeps to itself. A count tells QA there's something to ask about, and whom to ask.

The guard decides on every member. Its message is worked out again over only the members
the reader can open, and core appends the count. A flag's message is worked out the same
way each time it's read, for whoever reads it. `since` names the records that person can
open, and `unseen` counts the rest. So messages are written to read well with an empty
list: `{{ list.exists(...) ? ". Still open: " : "" }}{{ list }}`.

### `iki/qc_release` says when a lot it tests is released

`lot_release.yaml` extends `iki/lots.Lot` with four sets:

- `release_cases`: the lot's current release cases (not superseded by a later cycle);
- `records`: its certificate records, each naming the case it was assembled from;
- `certificates`: the certificates of analysis issued for it, by their `lot_revision`,
  each naming its certificate record;
- `investigations`: every `iki/qc.OOSInvestigation` of it, a stability study's included.

It also adds four guards on `released`:

- `no_open_investigation` (standing): every investigation of it is final;
- `certified`: each current release case has a certificate of analysis;
- `on_its_final_certificate` (standing): each current case's certificate is final;
- `states_it_as_it_is` (standing): no current case's certificate was issued before the
  lot's number, made, retest or expiry date changed.

`available` gets `no_open_investigation` too, standing.

All four are checked as the lot is released. Three of them stand. **What lapses a release
is a certificate it was released on being revised or no longer final (a corrected
certificate issued for it, still in review, counts), the values a certificate states of
the lot changing, or an investigation of the lot opening. A new release cycle being
opened doesn't.** A retest or shelf-life cycle opened on a released lot leaves its
release standing until the cycle concludes, and the lot's own states, such as Due for
retest, handle the cycle. So `certified` isn't standing.

To support them, `CertificateOfAnalysis` now records its `lot` and the `lot_revision`
its certificate states, which the action issuing it fills. It doesn't record its case:
what's sent holds the certificate's signed values, and names nothing of the evidence
(ADR 0192). The guards reach a certificate's case through its record. An
`OOSInvestigation` records its `lot`, which `iki/qc` declares as any entity and each
subtype narrows to `iki/lots.Lot`. Release testing fills it from the case, and stability
from the study.

"Covers its current revision" is decided by field, not by revision number. A certificate
covers the lot while none of the fields it states has changed since the revision it
states. Attaching a file to the lot, or changing who's responsible for it, doesn't make
its certificate stale.

A bought lot has no release case, certificate or investigation, so every set is empty
and every guard holds. It's released as before.

### Why an extension, not a dependency

`iki/lots` could depend on `iki/qc_release` and guard its own states. Then every lab
installing lots would need release testing, and a plugin would state another's policy.
With an extension, the plugin that owns release testing says what release testing
requires of a lot, and a lab that doesn't test lots for release never sees those guards.

## Consequences

- Plugin authors can make a state depend on the records that refer to its record, in
  any type, through `referred_by` and `referrers`, without either plugin depending on the
  other beyond the reference.
- Labs testing lots for release can't release one before its testing is certified and
  its investigations concluded. Once released, a lot is flagged for QA when that stops
  being true.
- A refusal or flag can name a count of records in projects the reader can't open. It
  reveals that such records exist, and nothing more.
- No write path leaves a lapse unflagged. Each that can change a referring record, or
  the record, checks standing guards again:
  - a save through the write pipeline, whether by hand, through the API or MCP, by a
    run's output, by signing, or by archiving, restoring or moving it;
  - an edit applied to many records at once, as a check clears their results;
  - a bulk import, for the records it creates, and the records it matches through the
    pipeline;
  - a bundle brought in, for the records it creates and updates;
  - a registry entry's change, for the records holding it;
  - a deploy, after its migrations and the rules' recheck, for the records in a state
    of each type whose check changed, clearing flags on guards that are gone;
  - a plugin's purge, for the records its purged records referred to.

  Linking a record into a project, or taking it out, changes who reads what and not
  what a guard decides: messages are worked out for each reader as they read them.

- A deploy doesn't check every lot again. `StandingChecked` keeps, for each type, a
  digest of its standing guards, its sets, and the versions of the plugins of it and of
  every type whose records may be in its sets. A deploy rechecks a type's records only
  when that digest changed. A migration or a state move comes with a new version, so the
  recheck still catches what it changes. Flags of a type left with no standing guards, or
  no longer installed, are cleared on every deploy.
- Each recheck reads the referring records of the records referred to, so a set should
  stay small per record. 1,000 members is the limit.
- Names that freeze at M1: `referred_by` (its `type`, `field`, `where`, `revision`,
  `description`), `referrers` and its members' fields, `standing`, an extension's
  `guards`, `EntityOut.lapses` (`LapseOut`), `GuardOut.standing` and `added_by`, the
  audit actions `entity.guard_lapsed` and `entity.guard_holds`, the notification kind
  `entities.guard_lapsed`, and the validator's codes `referred-by-name-taken`,
  `referred-by-not-a-reference`, `referred-by-revision`, `referrers-undeclared`,
  `standing-without-referrers`, `standing-reads-change`, `extension-guard-field`,
  `extension-guard-state` and `extension-guard-name-taken`.
