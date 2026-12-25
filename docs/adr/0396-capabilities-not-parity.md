# 0396. Capabilities, not parity

- Status: Accepted
- Date: 2026-12-25
- Builds on [0232](0232-a-service-orders-its-own-work-from-primitives.md) and
  [0270](0270-a-lab-curates-its-own-lists.md)

## Context

Much of what Iki builds is first seen in other lab software: Benchling,
LabWare, SciNote and others. A feature another tool offers shows that labs
need something. Its shape shows how that tool's model met the need, which
is often not how Iki's should.

Copying features one for one adds a second way to do what Iki already does,
with its own rules, permissions and tests. Many lab decisions also change
from one lab to the next, and over time within one lab. A product that
decides them for every lab is wrong for most.

## Decision

**Iki meets a need with its own primitives.** A competitor's feature is
evidence of what labs need, and an ADR or roadmap row can cite it as such.
The ADR or row says what the need is, then says which primitive meets it.
That's an existing primitive where one fits. Where none fits, it's a new
general one that other needs can use too.

**A lab's own decision becomes primitives and a template, never a policy.**
When labs decide a thing differently, Iki gives them the primitives to keep
their own rule, and a worked example plugin a lab copies and changes. Iki
doesn't build one lab's rule into the product.

Two decisions show the rule:

- **Dropdowns are registry entries.** Benchling's Dropdowns and LabWare's
  list tables are lists an administrator keeps. ADR 0270 met that need with
  registry entries, the primitive Iki already uses for identities, so options
  have codes, revisions, reasons and audit, and a field that uses a list is
  an ordinary reference.
- **A core's queue order is the core's own.** Which request a shared core
  works next depends on the core, and changes with each portfolio review.
  ADR 0232 added general primitives instead of a ranking setting: a run sees
  which project asked, a request type can add the service's own fields, a
  request's arrival can fire the service's triggers, an action can read the
  project's own records, and the queue sorts by several fields. The
  `request_priority` example plugin uses them to rank requests by an agreed
  project rank.

## Consequences

- Positive: each capability has one mechanism, which other needs reuse, and
  the rest of Iki (permissions, history, search, the API) covers it.
- Positive: a lab's rule lives in the lab's plugin and records, where its
  own people can change and review it.
- Negative: a lab moving from another tool may find the same capability
  under a different name and in a different place.
- Negative: a new general primitive can take more design than a copy of one
  tool's feature would.
