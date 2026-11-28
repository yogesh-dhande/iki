# Quality control testing

`iki/qc` declares the shape of a test, which every plugin that records one includes, so
each calls the tested property `test` and keeps its method, kind, unit, limits and result
under the same names. It has no records of its own: its three field groups become columns
of the types that include them ([ADR 0313](../../docs/adr/0313-a-type-includes-field-groups.md)).

| Group                        | Its fields                                                                                 | Included by                             |
| ---------------------------- | ------------------------------------------------------------------------------------------ | --------------------------------------- |
| `iki/qc.Test`                | `test`, `method` (with its revision), `kind` (numeric or conforms), `unit`                 | A stability protocol's tests            |
| `iki/qc.AcceptanceCriterion` | A test, and `lower` and `upper` as the specification states them, `rounding`, `acceptance` | A specification version's criteria      |
| `iki/qc.TestResult`          | A criterion, and `value`, `reported`, `result`, `observation`, `outcome`                   | A release test, a stability measurement |

A numeric test is a number checked against inclusive limits, stated to the place the
specification states them and compared rounded to it unless the criterion says unrounded
(USP General Notices 7.20). A conforming test meets a stated requirement or doesn't, such
as an identification or an appearance (ICH Q6A, Q6B). `TestResult`'s rule keeps a result
its test's kind: a value for a numeric test, conforms or doesn't for the other.

## Use it in your plugin

Depend on `iki/qc`, pinning the version of each group you include: your migrations made
your tables for that version's fields.

```yaml
# plugin.yaml
dependencies:
  iki/qc: { groups: { TestResult: 1 } }
```

```yaml
# types/potency_result.yaml
includes:
  - group: iki/qc.TestResult
    immutable: [test, method, kind, unit, lower, upper, rounding, acceptance]
    computed: [reported, outcome]
fields:
  plate: { type: ref, to: iki/plate_assays.AssayPlate, required: true }
```

When a group's next version changes its fields, release your plugin with new migrations
and the new pin: a deployment refuses a pin of another version than it installs.
