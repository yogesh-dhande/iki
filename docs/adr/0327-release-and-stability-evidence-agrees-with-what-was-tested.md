# 0327. Release and stability evidence agrees with what was tested

- Status: Accepted
- Date: 2026-11-29
- Refines: [0127](0127-plugins-rules-are-checked-at-every-save.md) (a `no_overlap` rule's
  `unless_same`), [0192](0192-lot-release-testing-pins-a-specification-and-issues-a-signed-certificate.md)
  (a certificate names the lot as it is), [0319](0319-stability-is-tested-against-its-shelf-life-specification.md)
  (what a specification serves for)

## Context

A material can have several approved specifications. ICH Q6A §2.2 distinguishes release
acceptance criteria, which a batch meets when it's released, from shelf-life acceptance
criteria, which it meets through its shelf life and which may be wider. ICH Q1A(R2)
§2.2.5 tests a stability study against the shelf-life criteria. A drug substance often
has one specification serving both. Iki's specification schedules have a free-text
`context` (ADR 0319), which labs name for markets, grades or uses, so its name can't say
which criteria a schedule states.

A certificate of analysis states the actual batch number of the lot it certifies (ICH
Q7 §11.41). A lot's number can be corrected after its testing opens, as when a batch
record's transcription error is fixed under a deviation. The tests then still belong to
that lot, under its corrected number.

A stability result is evidence for the storage its sample had (ICH Q1A(R2) §2.1.7). One
tube can supply several pulls at one condition, and several studies of a lot can share a
tube at the same condition. It can't be in two chambers at once.

## Decision

**A specification schedule says what its criteria serve for.** `iki/qc`'s
`SpecificationSchedule` has `serves`: `release` (the default), `shelf_life`, or
`release_and_shelf_life`. It's required, and fixed once the schedule is created, as its
context is. Its context still names it, however the lab likes. **Open lot release
testing** pins a version only from a schedule serving for release, and **Schedule
stability pulls** only from one serving for shelf life; each refuses another, naming
it, before it pins anything.

**A certificate names the lot as it is, and that's the lot tested.** A release case keeps
the lot's number as its testing opened. **Prepare a certificate of analysis** refuses
while the lot's number differs from the number the case tested it as. **Reconcile a
corrected lot number** records, on the open case, that the lot's corrected number is the
lot tested: the number before, the corrected number, the lot revision it's from, why,
and who said so (`renumbered`), each one kept. The certificate then states the lot's
number and the revision it was read at, both from the lot as it is; the evidence keeps
the number testing opened with and each reconciliation. A sealed case isn't reconciled:
a correction after its certificate is a new cycle's.

**A `no_overlap` rule can let alike records overlap.** `unless_same: [fields]` beside
`per` says records with the same values of those fields may overlap; others still may
not. A record with one of them empty is alike no other. The database holds it as it
holds every `no_overlap` rule: each range's row keeps what it's alike by, a JSON array
of those values, and the exclusion constraints refuse overlapping rows of the rule per
the same values only where that differs. A rule without `unless_same` keeps each row
alike only itself, its record's ID, so it refuses every overlap, as before. The types
it's allowed for are `per`'s, and a field can't be both, or an end of the range.

**A tube is stored one way at a time.** A stability pull keeps its condition's set
points as `storage`, written alike by every study (`25 °C / 60% RH`, or `5 °C` without
controlled humidity), and its study's start as `stored_from`. Its rule
`one_storage_at_a_time` is `no_overlap` from `stored_from` to `closes_on`, per `tube`,
`unless_same: [storage]`: two pulls of a tube at different storage, in one study or two,
can't have overlapping planned exposure; pulls at the same storage can, and a tube can
be stored another way once its last window at the first closes. Within a study,
scheduling still refuses two of its conditions on one tube, by name.

## Consequences

- Positive: a lot is released only against release criteria, and a study tested only
  against shelf-life criteria, whatever the schedules are called.
- Positive: a certificate's lot number and revision come from one read of the lot, and
  a corrected number reaches a certificate only through an attributed reconciliation
  that the evidence lists.
- Positive: `unless_same` is general: a plugin can keep any shared resource used one way
  at a time, such as a chamber at one set point.
- Negative / trade-offs: a lab whose one specification serves both says so on the
  schedule. Rules, like every `unique` and `no_overlap` rule, hold within a project: two
  projects' studies sharing a tube aren't compared.
- Negative / trade-offs: planned exposure runs to the close of a pull's window, so a
  tube pulled early isn't free for other storage until then.

## Alternatives considered

- **Read the purpose from the context's name.** Labs name contexts for markets and
  grades, so `Shelf life` can't be relied on, and a schedule serving both has no one
  name.
- **Copy the lot's current number into the case silently at preparation.** That changes
  what the case says was tested without anyone saying why.
- **Check a tube's other studies in the scheduling action.** A run reads only its
  inputs, so it can't see every other study's pulls, and two runs at once could each
  miss the other; the database sees every write.
