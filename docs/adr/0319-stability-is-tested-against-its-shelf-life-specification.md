# 0319. Stability is tested against its shelf-life specification

- Status: Accepted (refined by [0327](0327-release-and-stability-evidence-agrees-with-what-was-tested.md): a schedule says whether its criteria serve for release, shelf life or both)
- Date: 2026-11-28
- Refines: [0192](0192-lot-release-testing-pins-a-specification-and-issues-a-signed-certificate.md)
  (specifications are `iki/qc`'s, and a stability study pins one too),
  [0243](0243-a-stability-protocol-plans-its-own-pulls.md) (a study's tests are its
  specification's criteria), [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)
  (an abstract type's `pinned: {by}` can name a reference its subtypes narrow),
  [0313](0313-a-type-includes-field-groups.md) (a test result's outcome agrees with its
  limits)

## Context

A stability study lists its tests, each with a method, a kind and a unit (ADR 0243). Its
measurements keep their value and nothing else: no limits, no outcome, no
out-of-specification result. Release testing has all three (ADRs 0192, 0244), against a
specification its QA approved and published, and an OOS result there opens an
investigation.

21 CFR 211.166(a) asks for a written stability program with reliable, meaningful and
specific test methods, whose results decide storage conditions and expiration dates.
ICH Q6A §2.3 calls the criteria a product must meet through its shelf life its
_shelf-life acceptance criteria_, which may differ from release's, and ICH Q1A(R2)
§2.1.5 and §2.2.5 say a stability study tests the attributes susceptible to change
against them. A batch's failure to meet any of its specifications is investigated, and
the investigation documented (21 CFR 211.192), and FDA's guidance on investigating OOS
test results (2006, revised 2022) says how, for stability testing as for release. Iki
couldn't say a stability result was out of specification, so it couldn't open that
investigation.

The two plugins couldn't share one either. Specifications lived in `iki/qc_release`, and
a stability study had no way to name one. Its tests were free text, so "Purity (SEC)" in a
specification and "SEC purity" in a protocol were two tests.

## Decision

**Specifications are `iki/qc`'s.** `SpecificationSchedule` and `SpecificationVersion`, the
QA approval of a version and **Publish an approved specification version** move from
`iki/qc_release` to `iki/qc`, with its `successor_effective_dates` setting and an
environment to run it in, unchanged otherwise. Release testing and stability both
depend on `iki/qc`, and stability doesn't depend on release testing. A schedule's
`tested_through` advances with every date pinned from it: a release case's testing date,
and a study's start.

**A study is scheduled against its shelf-life specification.** Scheduling its pulls takes
a specification schedule for the study's material, usually in the `Shelf life` context,
and pins on the study the schedule, `specification_schedule`, the version in force on the
study's start date, `specification` and `specification_revision`, and that version's
`criteria` for the study's tests, as a release case pins the version in force on its
testing date. Publishing a successor later doesn't change it: a protocol amendment is a
new study revision (ADR 0243).

- **Its tests are the version's criteria.** Each test the study lists is one of the
  pinned version's, by name, with the criterion's method, kind and unit; scheduling
  refuses one the version doesn't have, or one whose method or unit differs, and says
  which. A study tests what's susceptible to change, so it lists some of the criteria,
  not necessarily all (ICH Q1A(R2) §2.2.5).
- **A measurement is evaluated as a release test is.** It keeps its criterion's limits,
  rounding and requirement, its reportable value, rounded to the limits' places (USP
  General Notices 7.20), and its outcome, `pass` or `oos`. Stability keeps its own copy of
  release testing's rounding, and a test checks the two agree. Its value or conformance
  is kept as recorded, as a release test's is, so an OOS result can't be edited into a
  pass: a mistaken one is investigated.
- **Regulated QC needs one.** A study pinned to a Regulated QC flow is scheduled against
  a specification. A research study may go without, as a formulation screen does before
  there's a specification. Its measurements then have values and no outcome, and open no
  investigation.

**An out-of-specification result opens one kind of investigation.** `iki/qc` declares the
abstract `OOSInvestigation`: the `original` result it investigates, who `observed_by` it,
the `investigator`, the testing `plan`, `findings`, the `resolution` (confirmed,
invalidated or inconclusive) and its `evidence`. Its review is declared once, there: a
signed state needs findings and a conclusion, and an invalidation needs evidence; whoever
observed the result or investigates it doesn't sign its review or release. Each plugin's
type extends it and says where it was found, `found_in`:

- `iki/qc_release.ReleaseOOSInvestigation`, a release case's, for a release test;
- `iki/stability.StabilityOOSInvestigation`, a study's, for a measurement.

Recording a result outside its criterion opens one in the same run, as recording a release
test did. An investigation is reviewed under the procedure its case or study was pinned to
(ADR 0302), so its signatures are the ones the rest of that testing has. A study's trend
draws each criterion's limits and marks each OOS result, and its **Investigations** tab
lists each investigation with its result and resolution, open ones first. The trend can't
show the resolution beside the point: a measurement is recorded before its investigation,
and a run's records refer only to records it made before them, so a measurement doesn't
name its investigation. An invalidated result stays, marked as invalidated, and a
confirmed or inconclusive one stands (FDA OOS guidance §V).

**An abstract type's review can follow a reference its subtypes narrow.** `pinned: {by:
found_in}` on `iki/qc.OOSInvestigation` names a reference to any record, which each
concrete subtype narrows (ADR 0283) to its case or study type. The validator checks each
concrete subtype's narrowed targets have a review to follow, and a starter governing
`ReleaseCase` or `Study` covers its investigations.

**A test result's outcome agrees with its limits.** `iki/qc`'s `TestResult` group gains a
rule: a numeric result is `oos` exactly when its reportable value is outside its
inclusive limits, and a conforming one exactly when it doesn't conform. A rule compares
the decimals as stated, so whichever plugin records a result, a pass can't be outside its
limits, nor an OOS within them.

**Tests stay the specification's words, not a lab list.** We considered making `test` and
`method` references to `iki/qc` lab lists (ADR 0270), and decided against it:

- A specification's tests, methods and their revisions are the content its QA signed
  (ADR 0126), and a certificate states them as the specification does (ICH Q7 §11.41). A
  lab list's options are curated by registrars, and relabelling one changes the words a
  signed specification shows without its approval, which ADR 0322 can mark but not
  prevent. A change to a test's name or method is a new specification version, under
  change control.
- What CR-411 needed joined, the protocol's tests and the specification's criteria, is now
  joined by the pinned version: a study's test is one of its criteria, by its name in that
  version, where names are unique.
- A plate assay fit is evidence for a criterion when the fit's endpoint is the criterion's
  test and its fit method and version are the criterion's method, both exact (ADR 0192),
  which a list wouldn't make any stricter.

A lab that names one test two ways across materials writes both specifications, and fixes
one with a new version.

## Consequences

- A stability measurement says whether it meets its shelf-life criterion, and an OOS one
  is investigated, reviewed and signed as a release test's investigation is.
- Lab QA approves and publishes one kind of specification for release and stability, in
  one place, with one set of effective dates per context.
- Stability no longer needs `iki/qc_release` installed to have specifications.
- The trend shows results against their limits, so a lab sees a result approaching its
  criterion before it fails. Out-of-trend detection isn't part of this.
- Pre-M1, the types' names change (`iki/qc.SpecificationVersion` and the rest) and the
  plugins' migrations are regenerated.

## Alternatives considered

- **A stability study with its own limits.** Then a product would have its shelf-life
  criteria in two places, one of them unapproved, and nothing would check they agree.
- **One concrete investigation type in `iki/qc` that names its case or study as any
  record.** Its review couldn't follow what it names: a reference to any record has no
  review to follow, and `iki/qc` can't name types of the plugins that depend on it.
- **Each plugin declares its investigation's review.** The two reviews would say the same
  thing in two places and drift.
- **Tests and methods as lab lists.** Above.
