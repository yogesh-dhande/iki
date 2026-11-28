# 0312. Triggers and notifications select events the same way

- Status: Accepted
- Date: 2026-11-28
- Amends: [0129](0129-types-declare-their-notifications.md),
  [0142](0142-a-request-tells-its-service-and-the-project-that-asked.md) (manifest shape only),
  [0080](0080-triggers-run-actions-when-entities-change.md)
- Refines: [0311](0311-a-trigger-is-automation-and-its-shape-follows-its-event.md)

## Context

"When this happens to a record" is one idea, and a plugin author learned it
twice:

- A trigger said `on: entity.updated` with `fields`, or `on:
entity.state_changed` with `field` and `states`, or `on: request.received`.
- A type's notification said `when: { field, to, from }`, `when: { created:
true }`, `when: { sent: true }` or `when: { released: true }`, with `where`.

Each could say things the other couldn't. Only a notification could fire on a
field of a record its reference names (`instrument.service`) or on leaving a
state (`from`), or narrow by a search condition (`where`). Only a trigger could
fire on registration. A request's arrival was `request.received` in one and
`sent: true` in the other. A lab that wants QA told and a check run when a
result leaves review wrote the condition twice, in two dialects, and the two
were matched by two pieces of server code.

Webhooks are a third catalogue: some 45 audit events (`entity.created`,
`run.finished`, `signature.signed`, ...) delivered to an Org Admin's endpoint,
with no type or field filter. They select the audit trail, not a type's records.

## Decision

**One event selector**, declared once in the spec's schemas and used by
triggers and type notifications:

```yaml
on: changed # or a list: [created, changed]
field: disposition # a field, a list of them, or ref.field
to: released # a value or a list; with one field
from: [quarantined, testing] # a value or a list; with one field
where: # a search condition, as the search API takes it
  all:
    - { field: expires_on, op: gte, value: "{{ now }}" }
```

- `on`: `created`, `registered`, `changed`, `received` (a request arriving at a
  service), `released` (a request's result returned to the project that asked),
  and, for triggers only, `schedule`. Triggers take `created`, `registered`,
  `changed`, `received` and `schedule`; notifications take `created`, `changed`,
  `received` and `released`. A registration is a record's creation, which
  `created` already tells of.
- `field`: the record's own field, or `ref.field`, a field of the record one of
  its references names. For `changed` only.
- `to`, `from`: states, an enum's values, or true or false, for one field.
- `where`: a search condition over the record, checked when the event happens.

Its keys sit at the top of a trigger and of a notification, beside what each
does with the event: a trigger's `action`, a notification's `notify` and
`message`. A notification's `when:` object goes, and `on` is required in both.

**One server-side matcher** decides whether a change matches a selector, for
both, including the fan-out to the records that name a changed record through
a reference. A trigger and a notification declared with the same selector fire
on exactly the same changes.

**Webhooks keep their catalogue.** They're subscriptions to the audit trail
(ADR 0031) across every type, plugin and kind of event, governed by Org Admins.
Forcing them into a type's selector would either take away events that have no
record (a sign-in, a plugin installed) or add keys that mean nothing for a
type.

## Consequences

- An author learns one way to say when; the trigger and notification guides
  share one section.
- Triggers gain `from`, `where` and `ref.field`; notifications use the same
  event names as triggers. `released` is not a trigger event yet (ADR 0311).
- Each consumer still checks what it alone needs: a notification's recipients
  (on `received`, only the service's lab roles), a trigger's `input` and
  `related`. The `material` key a notification's `when:` took goes with it:
  nothing read it, as a request's results name their material themselves.
- Pre-M1, every first-party manifest moves to the new shape and the old keys go.

## Alternatives considered

- **A nested `when:` object in both kinds.** It would keep notifications as
  they were and give triggers a second level. Triggers already put their event
  at the top, beside `type`, and a schedule's keys belong to the event too.
- **One selector for webhooks as well**, as the review proposed. Webhooks
  select audit events, most of which have no record of a type, so they'd use
  the selector's `on` and none of its other keys.
