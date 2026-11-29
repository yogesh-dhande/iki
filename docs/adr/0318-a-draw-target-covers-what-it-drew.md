# 0318. A draw target covers what it drew

- Status: Accepted
- Date: 2026-11-29
- Amends: [0211](0211-lots-inventory-samples-and-requests.md) (a deliverable's coverage
  follows any draw target's draw, not only an `iki/samples.Sample`'s)

## Context

A service's deliverable names the material it covers (ADR 0195). A request is delivered
when its released deliverables cover each commissioned tube or lot. Core follows three
paths from a deliverable's material to what was commissioned:

- a split aliquot to the tube it came from;
- a registered aliquot to its declared source;
- a sample to the tube or lot its draw debited.

The third path was keyed on a name. Core asked whether the record's type was
`iki/samples.Sample` or one of its subtypes. Core knew one plugin's type, and only that
type's records stood for a draw.

The manifest already says which records stand for a draw. `draws.target` (ADR 0243,
ADR 0294) declares a record that awaits one draw from the container assigned to it,
in named states. The ledger refuses a second draw into it, or a draw from another
container. A pending sample declares one (`from: source`), and so does a scheduled
stability pull (`from: tube`, `source: lot`). A pull's measurement is what a stability
study's testing returns. If a core runs that testing for another project, its
deliverable names the pull, and the pull's draw didn't count.

`draws.received` is not that declaration. It names the field where a record keeps the
receipts of what was drawn into it. An experiment has it, and an experiment can take
many draws of many materials, so it doesn't stand for any one of them.

The precedent is that core reads a capability, not a plugin's type name. Core reads
`service.request` for requests (ADR 0132), `amount.aliquots` for aliquots (ADR 0139), and
`review.pinned` for review (ADR 0305).

## Decision

**A record whose type declares a draw target stands for the material of its matched
draw.**

- Coverage follows a record's recorded draw when its type, or an ancestor, declares
  `draws.target`. It reaches the tube or lot whose balance the draw debited, then that
  material's aliquot history, as before.
- Nothing in core names `iki/samples`. A lab's own type that awaits a draw, such as an
  LC-MS injection or a pull, covers its material with no change to Iki.
- A record that only receives draws (`draws.received` without a target), such as an
  experiment or a collection, doesn't cover what was drawn into it. That is the same as
  before.
- A draw from a tube covers that tube, not the lot it holds, as before. A request that
  commissions a lot is covered by a draw directly from the lot.

## Consequences

- A stability pull, or any plugin's draw target, can be a deliverable's material.
- Removing or renaming the samples plugin's types can't silently break coverage.
- The deliverable's message says what it accepts: the material on the request, an
  aliquot of it, or a record that received its draw.
