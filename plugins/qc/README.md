# Quality control testing

`iki/qc` is what release testing and stability testing share: the shape of a test, the
specifications a lab's QA approves and publishes, and the investigation of a result out of
specification ([ADR 0319](../../docs/adr/0319-stability-is-tested-against-its-shelf-life-specification.md)).
`iki/qc_release` tests lots against the version in force on their testing date, and
`iki/stability` tests a study against the version in force on its start date.

## Tests

Every plugin that records a test includes `iki/qc`'s groups, so each calls the tested
property `test` and keeps its method, kind, unit, limits and result under the same names.
A group's fields become columns of the types that include them
([ADR 0313](../../docs/adr/0313-a-type-includes-field-groups.md)).

| Group                        | Its fields                                                                                 | Included by                                            |
| ---------------------------- | ------------------------------------------------------------------------------------------ | ------------------------------------------------------ |
| `iki/qc.Test`                | `test`, `method` (with its revision), `kind` (numeric or conforms), `unit`                 | A stability protocol's tests                           |
| `iki/qc.AcceptanceCriterion` | A test, and `lower` and `upper` as the specification states them, `rounding`, `acceptance` | A specification version's criteria, a study's criteria |
| `iki/qc.TestResult`          | A criterion, and `value`, `reported`, `result`, `observation`, `outcome`                   | A release test, a stability measurement                |

A numeric test is a number checked against inclusive limits, stated to the place the
specification states them and compared rounded to it unless the criterion says unrounded
(USP General Notices 7.20). A conforming test meets a stated requirement or doesn't, such
as an identification or an appearance (ICH Q6A, Q6B). `TestResult`'s rules keep a result
its test's kind, a value for a numeric test and conforms or doesn't for the other, and its
outcome its criterion's verdict: `oos` exactly when its reportable value is outside its
limits or it doesn't conform, whichever plugin or person records it.

## Specifications

A **Specification schedule** (`SPS`) is a material's specifications in one **context**:
`Release`, `Shelf life` (ICH Q6A §2.3), a market or a grade. A project has one schedule per
material and context. Its **Acceptance criteria for** says what its criteria are for:
`release`, the default, `shelf_life`, or `release_and_shelf_life`, as one specification
often is for a drug substance (ICH Q6A §2.2, Q1A(R2) §2.2.5). It's fixed once the schedule
is created. A release case is opened only against a schedule serving for release, and a
stability study scheduled only against one serving for shelf life, whatever the contexts
are called ([ADR 0327](../../docs/adr/0327-release-and-stability-evidence-agrees-with-what-was-tested.md)). A **Specification version** (`SPV`) in it has an effective date, a
controlled source and one acceptance criterion per test. QA signs **Approved for
publication** on it, and **Publish an approved specification version** appends it to its
schedule, keeping every earlier one. Release testing and stability pin the version in
force on a date, and the schedule's **Latest date pinned** advances with each. A successor
starts after its predecessor and after that date, so publishing never changes which
version a case or study was tested under
([ADR 0241](../../docs/adr/0241-a-specifications-successor-takes-effect-after-every-pinned-testing-date.md)).
The deployment's `successor_effective_dates` setting says how soon:

| Policy             | A successor may start                                                                                                                                       |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `future` (default) | After today in the project calendar pinned at launch.                                                                                                       |
| `same_day`         | Today, for a version effective on approval, unless a case or study already pinned its predecessor today.                                                    |
| `backdated`        | On an earlier date, as when importing a history of approved versions. Its publication says why, in **Why it took effect in the past**, which the run keeps. |

The publish action runs in the `iki/qc.qc-tools` environment, with Python's standard
library alone: bind it to a backend template under **Compute**. QA needs the shared
`iki/lab_roles.qa` role to approve a version.

[The shelf-life fixture](tests/data/mab07-drug-substance-shelf-life.json) is an
illustrative monoclonal antibody drug substance specification with the tests ICH Q6B §4.1
lists for a drug substance: appearance, identity, purity and impurities, here purity and
high molecular weight species by size-exclusion chromatography, and potency, with its pH.
Its methods, revisions and limits are a typical lab's, not any product's.
[ICH Q6B](https://database.ich.org/sites/default/files/Q6B%20Guideline.pdf)

## Out-of-specification investigations

`iki/qc.OOSInvestigation` is abstract: the result it investigates (`original`), the record
it was found in (`found_in`), who observed the result (`observed_by`), the
`investigator`, the testing `plan`, `findings`, the `resolution` (confirmed, invalidated or
inconclusive) and its `evidence`. Its review is declared once, here, pinned by `found_in`:
a signed state needs findings and a conclusion, an invalidation needs evidence, and neither
whoever observed the result nor the investigator signs its review or release (21 CFR
211.192; [FDA OOS guidance](https://www.fda.gov/media/158416/download)). Each testing
plugin extends it and narrows `found_in` and `original` to its own records:

| Type                                      | Prefix | Found in       | Investigates            |
| ----------------------------------------- | ------ | -------------- | ----------------------- |
| `iki/qc_release.ReleaseOOSInvestigation`  | `QOI`  | A release case | A release test          |
| `iki/stability.StabilityOOSInvestigation` | `STO`  | A study        | A stability measurement |

## Use it in your plugin

Depend on `iki/qc`, pinning the version of each group you include: your migrations made
your tables for that version's fields.

```yaml
# plugin.yaml
dependencies:
  iki/qc: { groups: { TestResult: 2 } }
```

```yaml
# types/potency_result.yaml
includes:
  - group: iki/qc.TestResult
    immutable: [test, method, kind, unit, lower, upper, rounding, acceptance]
    set_by_runs: [reported, outcome]
fields:
  plate: { type: ref, to: iki/plate_assays.AssayPlate, required: true }
```

When a group's next version changes its fields, release your plugin with new migrations
and the new pin: a deployment refuses a pin of another version than it installs.

To investigate your own results, extend `iki/qc.OOSInvestigation` with your own `hrid`,
narrow `found_in` to the record whose review it follows (with `review: {opens: true}` or
its own review) and `original` to your result type, and create one in the run that records
a result out of specification, with `observed_by` set to whoever recorded it.

```yaml
# types/potency_investigation.yaml
extends: iki/qc.OOSInvestigation
hrid: { prefix: API }
refines:
  found_in: { to: [AssayCampaign] }
  original: { to: [PotencyResult] }
```
