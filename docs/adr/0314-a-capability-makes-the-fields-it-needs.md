# 0314. A capability makes the fields it needs

- Status: Accepted (extended by [0321](0321-a-hold-says-who-sets-it-who-lifts-it-and-what-it-stops.md): `holds:` makes `on_hold`, `hold_reason` and `held_as`, `made_by: holds`)
- Date: 2026-11-28
- Amends: [0132](0132-a-request-is-owned-by-the-project-that-asks-and-served-by-another.md)
  (a result's and a work item's reference to their request, and when a reviewed result
  goes back), [0294](0294-a-manifest-says-each-thing-one-way.md) (the shapes of
  `service.result`, `service.work_item` and `draws.received`)
- Follows: [0301](0301-a-review-procedure-is-declared-once-and-a-type-says-what-it-needs.md)
  and [0302](0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md), whose `review:`
  block already adds the fields it needs

## Context

A capability block names fields that the author must also declare, in exactly the shape
the capability needs. Get the shape wrong and the validator refuses it with one of the
codes that taught it:

- A request's result declared `service: { result: { of: request, … } }`, and then
  `request: { type: ref, to: Request, required: true, immutable: true }`. Anything else
  was `result-of-not-a-request` or `result-of-changes`. Its work item did the same
  (`work-item-of-*`).
- A reviewed result said when it goes back to the asking project,
  `released: { field: review, states: [accepted, signed_off, released] }`, which repeated
  its `review.needs.final` word for word. Every first-party result did.
- A record that receives draws named a ledger field, `draws: { received: material_draws }`,
  and declared `material_draws: { type: json, computed: true }`. Any other shape was
  `draws-received-field`. The samples plugin called it `receipt`, and experiments called it
  `material_draws`.

The review block is the precedent. `review:` adds its state field, `review_procedure` and
`review_flow` to the type, and refuses a declared field with one of their names. Django's
`ForeignKey` makes its `_id` column, and Benchling's result schemas add their own run and
sample links. A capability that knows the one shape a field must have makes it.

## Decision

**A capability makes each field whose shape it alone sets**, as `review:` does. The field
is the type's own: a column of its table, in its history and the effective declaration,
and its subtypes have it. Each made field says what made it (`made_by`), and the type's
page and the API show it.

| Capability                               | Makes                                                     |
| ---------------------------------------- | --------------------------------------------------------- |
| `service: { result: { request: T } }`    | `request`: a required, immutable reference to the request |
| `service: { work_item: { request: T } }` | `request`, the same                                       |
| `draws: { received: true }`              | `material_draws`: the computed JSON ledger of draws in    |
| `review:` (ADR 0302)                     | the review state field, `review_procedure`, `review_flow` |

- **Names are fixed.** Every result, deliverable and work item refers to its request as
  `request`, and every record that receives draws keeps them in `material_draws`, so a
  join, an export or a search reads one name. A type that declares a field with a made
  field's name is refused (`made-field-declared`, which replaces `review-field-declared`).
- **`T` must be a request type**, one with `service.request`, or a subtype of one
  (`result-request-not-a-request`, `work-item-request-not-a-request`). A subtype answers
  only its own request type by narrowing the field it inherits, as before (ADR 0235):
  `refines: { request: { to: AnalyticalRequest } }`.
- **A reviewed result goes back when its review is final.** A result type with a review
  (its own or an ancestor's) is released to the asking project in its review's
  `needs.final` states, and doesn't say `released` (`result-released-by-review`). A result
  without a review still names its state field and states (`released: { field, states }`),
  and a result with neither is refused (`result-released-missing`). The built plugin holds
  the resolved field and states, so the server reads one shape.

**A field that holds the lab's data stays the lab's.** A result's `material`, an
amount's `concentration` and `material`, a request's `completed` state, `sends`,
`materials` and `receives`, and a draw target's `from` name fields with a meaning of their
own, such as a plate result's `sample` or a tube's `contents`. These blocks keep naming
them, and the validator keeps checking their shapes.

## Consequences

- A plugin author declares a request's result in two lines. The validator no longer has
  `result-of-not-a-request`, `result-of-changes`, `work-item-of-not-a-request`,
  `work-item-of-changes`, `review-field-declared` or, for a field's shape, `draws-received-field`.
- The samples plugin's `receipt` field is now `material_draws`, as experiments' is.
- A result's review and its release can't disagree: the states a QA signs to finish the
  review are the ones that return it.

## Alternatives considered

- **The author names each made field**, as `review.field` names the review state field.
  Two names for one thing (`receipt`, `material_draws`) is what this decision ends, and the
  review field is named only because a type can have state fields of its own.
- **Make `material` too.** A result's material is the lab's record of what was tested
  (an assay result's `sample`, a deliverable's `material`). Making it would duplicate the
  field a parent already has.
- **Keep `released` on reviewed results.** It could only repeat `needs.final`, or differ
  from it and release a result before its review finished.
