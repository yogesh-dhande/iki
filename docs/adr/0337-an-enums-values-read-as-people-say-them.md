# 0337. An enum's values read as people say them

- Status: Accepted
- Date: 2026-12-01
- Extends: [0032](0032-plugin-manifest-spec-v1.md) (an enum's `value_labels`),
  [0316](0316-a-quantity-keeps-the-unit-it-was-entered-in.md) (a unit enum's readings,
  `value_symbols`, are now its `value_labels`)

## Context

An enum field keeps its values as names, such as a test result's outcome `pass` or
`oos`, or its conformance `does_not_conform`. The manifest had nowhere to say how
people read them, so pages showed them as they were stored: a stability measurement's
Outcome read `oos`, a release test's Conforms read `does_not_conform`, a plasmid's
biosafety level `bsl2` and an antibody's isotype `igg1`. Only an enum of UCUM units had
readings (`value_symbols`, µL for `uL`). An analyst, a reviewer or an auditor reading a
record should see what the lab calls it: Out of specification, Does not conform, BSL-2,
IgG1.

## Decision

**A type names how people read its enum's values.** An enum field, a list of them's
items, and an action's enum param may give `value_labels`, a label by value
(`{ oos: Out of specification }`). A label for a value the enum hasn't got is refused
(`value-label-unknown`). Labels are only for reading: records, rules, CEL, migrations,
exports and the API keep and take the values.

**Every value has a reading.** A value reads as its label; otherwise a UCUM unit as
people write it (`uL` reads µL); otherwise a lower-case name with its underscores as
spaces and a capital first (`does_not_conform` reads Does not conform); otherwise as it
is written (`IC50`, `siRNA-strand`). Plugins label only the values that would read wrong
that way: abbreviations, symbols and proper names. `iki_spec.titles.value_label` is the
one rule, used by display titles, notifications and the API.

**The API sends the readings, and pages show only them.** A field's and a param's
`value_labels` (which replaces `value_symbols`) gives every one of its `values`, in order.
The web app shows an enum's value through `valueLabel` or `valueText`: on a record, in
the grid, a revision's changes, a form's and a filter's choices, a filter's chip, a
grid's sort, and a run's params. A spreadsheet import's columns offer the readings
(`choice_labels`), and a cell may say a value either way. status-words.test.ts fails a
page that puts a status, a state or an enum's value on the page as it's stored.

## Consequences

- Positive: records read in the lab's words wherever they're shown, and a plugin author
  writes a label only where the default reads wrong.
- Positive: one rule serves titles, notifications, the API and the pages, so a value
  reads the same everywhere.
- Negative: a title that names an enum reads its label, so a lower-case value inside a
  title now starts with a capital (Mycoplasma · Negative).
- Negative: labels are English, as the rest of a manifest's text is.

## Alternatives considered

- Values as `{name, label}` objects in `values`: every reader of `values` (CEL, migrations,
  codegen, the API) would change, for what only pages read.
- Readings in the web app alone: titles, notifications and other clients would still say
  the values, and the app would keep a table of other plugins' words.
