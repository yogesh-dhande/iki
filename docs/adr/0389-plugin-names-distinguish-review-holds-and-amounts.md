# 0389. Plugin names distinguish review, holds and amounts

- Status: Accepted
- Superseded in part by [0447](0447-each-manifest-setting-has-one-spelling.md) for accepted source spellings
- Amended by [0421](0421-programs-and-agents-share-the-api-contract.md)
- Date: 2026-12-12
- Refines: [ADR 0294](0294-a-manifest-says-each-thing-one-way.md) and
  [ADR 0383](0383-plugin-contracts-keep-their-meaning-across-releases.md)

## Context

A rule can keep a failing save pending review, a record can be placed on
hold, and a disposition can prevent drawing from its amount. Plugins used
the word hold for all three.

## Decision

A rule with `review_required` keeps a reasoned save pending independent
review. The `holds` capability still places a temporary hold on a record.
A state with `blocks_amount: true` prevents draws, transfers and splits
from the record's amount while it is in that state. The three lifecycles
and their audit evidence keep their existing behavior.

The type metadata API uses the same names as plugin declarations. It
reports a rule’s `review_required` and a state’s `blocks_amount` boolean
(ADR 0421). Search accepts `review_required` alongside `held` for open rule
reviews. If a type already has a field called `review_required`, that name
continues to address the field, and `held` addresses rule reviews.

`kind: Vocabulary` declares the choices a lab curates. An array field
continues to use `type: list`. Use `set_by_runs` for values runs set,
including fields from a group. Use `computed.cel` for values Iki derives
at save time. A plugin's visible name is its `label`, and triggers and
notifications select an `event`.

The earlier v1 spellings are aliases. Author validation gives a notice
with the preferred spelling. Equivalent declarations compile to the same
stored keys and keep the same tables and migrations.

## Consequences

Authors can distinguish a rule review from a record hold and a state that
blocks an amount. Schema versions, releases and procedure pins keep
their own roles, explained together in the generated version table.
