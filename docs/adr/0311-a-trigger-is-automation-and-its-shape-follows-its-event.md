# 0311. A trigger is automation, and its shape follows its event

- Status: Accepted
- Date: 2026-11-28
- Amends: [0080](0080-triggers-run-actions-when-entities-change.md),
  [0081](0081-scheduled-triggers-run-as-a-service-account.md),
  [0125](0125-a-state-is-a-field-each-state-says-who-sets-it.md),
  [0232](0232-a-service-orders-its-own-work-from-primitives.md) (manifest shape only)
- Refines: [0310](0310-a-calculation-is-declared-on-the-action-that-keeps-it.md)

## Context

Since ADR 0310, a value worked out from a record is a calculation declared on
its action, and `kind: Trigger` has one job: automation a project's Admin turns
on, which runs as that Admin (or, on a schedule or a request's arrival, as a
service account they choose), and whose runs' changes fire no trigger. ADR
0080's base rules hold for it again, without exceptions.

Its manifest still has the shape of the three jobs it used to do:

- One `on:` per trigger. A lab that wants the same automation when a record is
  made and when it changes writes two triggers that differ in one line.
- Which keys apply depends on `on:`, but the schema takes every key for every
  event and leaves it to prose: `schedule` and `timezone` only on a schedule,
  `fields` only for an update, `field` and `states` only for a state change,
  `type` everywhere but a schedule. An author learns the combinations from
  the validator's refusals.
- A state change (`entity.state_changed`, `field`, `states`) and a field change
  (`entity.updated`, `fields`) are two events, though a state is a field
  (ADR 0125) and a type's notifications already say both as "this field changed,
  to these values".

Precedent: GitHub Actions' `on:` takes one event or a list, each event with its
own filters (`branches`, `paths`, `types`), and a schedule is an event with its
own keys. Kubernetes' and OpenAPI's schemas discriminate a union on one key so
an editor offers only the keys that apply.

## Decision

**`kind: Trigger` is automation only.** It's opt-in in each project, runs as the
Admin who turned it on (or the service account they chose), is checked as any
of their runs would be, and what its runs write fires no trigger. It can't run
a calculation (ADR 0310).

**Its schema is a union discriminated on `on:`.** Each branch takes only the
keys its event has:

| `on:`                                                 | Keys                                                                      |
| ----------------------------------------------------- | ------------------------------------------------------------------------- |
| `created`, `registered`, `changed`, or a list of them | `type`; for `changed`, `field`, `to`, `from`; `where`; `input`, `related` |
| `received`                                            | `type` (a request type); `where`; `input`                                 |
| `schedule`                                            | `schedule`, `timezone`                                                    |

Every branch takes `action`, `params`, `label`, `description` and
`annotations`. A key outside its branch is a schema error naming the branch,
so an editor's completion offers only what applies.

**`on:` takes a list** of the entity events, such as `on: [created, changed]`:
one trigger fires on any of them. `field`, `to` and `from` narrow `changed`
only; `where` narrows each.

**One event vocabulary, the one ADR 0312 declares** for triggers and type
notifications alike:

- `created`: a record of the type made in a project.
- `registered`: a new registry entry of the type, once for each identity
  (ADR 0115).
- `changed`: an edit or a state change of a record. With `field` (a name, a
  list, or `ref.field` for a field of what a reference names), only when one
  of those changed; with `to` and `from`, only into or out of those values.
  `entity.updated` with `fields` and `entity.state_changed` with `field` and
  `states` are both `changed`.
- `received`: a request of the type arriving at the project as a service
  (ADR 0232). Its runs are launched as the service account the Admin chose.
- `schedule`: cron, as ADR 0081 says.

Pre-M1, the old names go: no aliases.

## Consequences

- Create-or-change automation is one trigger.
- A trigger's file says only what applies to its event, and editors complete
  it from the schema.
- A state change narrowed by `from` (a record leaving QC review) is now
  something a trigger can say, as notifications could.
- A trigger on a field of what a reference names (`field: instrument.service`)
  fires on each of the project's records that name it, at most 1,000, as a
  notification does; the change was made in that project, so the Admin who
  turned it on there is the authority it runs with.
- `released` (a request's result returned to the project that asked) is a
  notification event and not a trigger's yet. Adding it later is additive.

## Alternatives considered

- **Keep one flat schema and add `on:` lists.** It fixes the duplicate
  triggers and leaves the key combinations in prose.
- **Separate kinds** (`kind: Schedule`, `kind: Automation`). The authority,
  opt-in and loop rules are the same for all of them; only the event's keys
  differ, which a discriminated union says without a second kind.
