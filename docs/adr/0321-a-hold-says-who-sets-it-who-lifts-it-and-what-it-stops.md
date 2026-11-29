# 0321. A hold says who sets it, who lifts it and what it stops

- Status: Accepted
- Date: 2026-11-28
- Amends: [0211](0211-lots-inventory-samples-and-requests.md) (a container's hold is lifted
  by whom its type says, not by any Editor who gives a reason),
  [0264](0264-what-a-hold-covers-is-the-labs-procedure.md) (the scope is unchanged; a hold
  also says who lifts it, and a derived hold names a source it derives from)
- Extends: [0314](0314-a-capability-makes-the-fields-it-needs.md) (`holds:` makes its fields)

## Context

Material and equipment are kept from use four ways, each with its own controls:

- A container's hold is `on_hold` and `hold_reason`, set by any Editor and cleared by any
  Editor who gives a reason (ADR 0211). A QA hold on one vial after a deviation can be
  lifted by anyone who can edit the vial.
- A lot's hold is a disposition state, `on_hold`, set by QA or a stock keeper. Lifting it
  returns the lot to where it was, which a guard reads back from the state's history, so
  QA lifts a hold on a released lot and a stock keeper only one on an available lot.
- An instrument is `out_of_service`, a state of its service, which engineers and analysts
  set and engineers lift.
- A rule holds a record that broke it until someone reviews it (ADR 0127).

So a lab's hold procedure can't say who may lift a hold, and the answer is different on
each kind of record. Finding everything on hold takes three searches. A lot on hold has
no disposition of its own while it's held, though it still has one: a released lot under
investigation is still released, and its hold is a separate fact. And the action that
holds stock derived from a withdrawn container (ADR 0264) writes "Withdrawn stock
TUB-000123" on any container it's given, without checking it was made from TUB-000123.

EU GMP Chapter 5 and 21 CFR 211.84(a) and 211.87 keep material that's quarantined,
or under question, from use until the quality unit decides. Who decides is part of the
procedure, and the record shows who held and who released, when and why (21 CFR
211.188, 11.10(e)).

## Decision

**A type that can be held says so with `holds:`.** It names who sets a hold, who lifts
one and what a hold stops. Its roles are lab roles; one without a plugin's name is the
declaring plugin's own, as `qa` in `iki/lots` is `iki/lots.qa`:

```yaml
holds:
  set_by: [iki/lab_roles.analyst, iki/lab_roles.coordinator, iki/lab_roles.qa]
  # Who lifts a hold, by the role it was set as. A list: anyone in it lifts any hold.
  lifted_by:
    iki/lab_roles.qa: [iki/lab_roles.qa]
    iki/lab_roles.analyst: [iki/lab_roles.coordinator, iki/lab_roles.qa]
    iki/lab_roles.coordinator: [iki/lab_roles.coordinator, iki/lab_roles.qa]
  blocks: [draw, transfer, split]
```

- **It makes the hold's fields** (ADR 0314), named the same on every type: `on_hold`
  (yes or no, indexed), `hold_reason`, `held_as`, the role it was set as, and, for a
  derived hold, `held_because` and `held_because_revision`, the record and revision whose
  hold it extends. They're
  computed: a hold is set and lifted only as a hold, never by an edit, so one search,
  `on_hold eq true`, finds every held record of every type. They're made on the first type
  of a lineage that declares `holds:`, and a type that declares one of them is refused
  (`made-field-declared`). An update by a run can't change them (`updates-hold`); a `PATCH`
  that sends them is refused.
- **A reason, both ways.** Setting a hold and lifting one each need a reason, which the
  record's history keeps with who did it and when. Lifting a hold changes nothing else.
- **Who lifts it.** `lifted_by` is a list, or a map from the role a hold was set as to
  the roles that lift it. With a map, a QA hold is lifted by QA, whoever else may lift a
  stock keeper's. Whoever sets a hold holds one of `set_by`'s roles in the record's
  project and says which they're acting as when they hold more than one. A map's keys
  are `set_by`'s roles (`holds-lifted-by-not-set-by`), and each of them has a key
  (`holds-unlifted`).
- **What it stops.** `blocks` names what a held record can't take part in: `draw`,
  `transfer` and `split` for a record with an amount (ADR 0139), and `book` for a
  bookable one. The amount and booking services refuse those while it's held, and say
  why, with its reason. Nothing is transferred into a held record either, and a record
  whose amount follows a held one, such as a tube of a held lot, is kept from use with
  it. A concrete type whose hold blocks `draw`, `transfer` or `split` has an amount, its
  own or an ancestor's (`holds-blocks-without-an-amount`). A held record can still be
  edited, reviewed and set to its other states, so a lot can be rejected while it's held.
  A type's own guards may say more: a lot isn't released or made available while it's
  held, so its hold is looked into and lifted first.
- **Bookable.** Iki has no booking of its own: a type is booked when another type keeps
  its records' times apart with a `no_overlap` rule `per` a reference to it, as
  `iki/equipment.Booking` does per instrument (`holds-blocks-book-not-bookable`
  otherwise). A booking of a held record is refused when it's made, and when an edit
  changes its record or its times.
- **It's not a state.** A lot's disposition stays what it is while it's held: released and
  held, or available and held. The disposition state `on_hold` goes, and so does the
  guard that read where a lot was before it. An instrument's `out_of_service` goes too:
  it's a hold, with `blocks: [book]`, and `retired` stays its service's state. A lot's
  `held` notification fires as `on_hold` changes to true, and a booking's
  `instrument_down` as its instrument's does.
- **The same API, every type.** `POST /entities/{ref}/hold` and `POST
/entities/{ref}/hold/lift`, each with a reason, `If-Match`, and for a hold, the role
  it's set as. Each writes a revision of its own (`held`, `hold_lifted`) with the reason,
  and the audit log and webhooks say so as `entity.put_on_hold` and `entity.hold_lifted`.
  A record on hold already answers 409 `already_on_hold`, one that isn't 409
  `not_on_hold`, and a hold by someone with several of `set_by`'s roles who names none
  422 `hold_role_required`. A record's `hold` says why it's held, who held it, as which
  role and when, and who lifts it; its `can.hold` says whether the reader may hold it, as
  which roles, or lift it. The web app shows a held record's banner with its reason and
  who held it, and its Hold and Lift buttons to those who may. MCP has `hold_entity` and
  `lift_entity_hold`, and the Python SDK `entities.hold` and `entities.lift_hold`.

**The three types that hold.**

| Type                       | `set_by`                        | Lifted                                                 | `blocks`              |
| -------------------------- | ------------------------------- | ------------------------------------------------------ | --------------------- |
| `iki/inventory.Container`  | analyst, coordinator, QA        | QA's by QA; the others' by a coordinator or QA         | draw, transfer, split |
| `iki/lots.Lot`             | stock keeper, Lot QA            | Lot QA's by Lot QA; a stock keeper's by either         | draw, transfer, split |
| `iki/equipment.Instrument` | analyst, engineer, Equipment QA | QA's by Equipment QA; the others' by an engineer or QA | book                  |

The roles are the shared `iki/lab_roles.analyst`, `.coordinator`, `.engineer` and `.qa`
(Sample and result QA), and each plugin's own where it has one: `iki/lots.stock_keeper`,
Lot QA `iki/lots.qa` and Equipment QA `iki/equipment.qa`. So `iki/inventory` now depends
on `iki/lab_roles`.

A lab that wants a different procedure extends the type and narrows its `holds:`. Its
inheritance policy is `narrow`: a subtype has its parent's, and may set holds with fewer
of its roles, let fewer roles lift each one and block more, but never widen them
(`holds-widened`). Its records are its parent's too, so a hold its parent's procedure
keeps stays kept.

**A derived hold names a source it was made from.** The action that holds stock derived
from a withdrawn container (ADR 0264) refuses a container that wasn't split or
transferred from the source, up to ten steps on, as the trigger's are. An action input
says it's made from another with `derived_from: { input: source, edges: [aliquot,
transfer] }`; Iki checks it as the run is launched, walking the project's lineage as the
launcher reads it, and says so of each entity in the run's input (`derived_from`). The
action declares `effects: { holds: { tubes: { from: source } } }`
(`holds-from-not-derived` unless the input is made from that source), and its output's
`holds` lists the entities to hold. Each is held only while the source is still held, as
the run read it, and one already on hold keeps its own.

**A derived hold says who extended it, and why.** Its revision is the run's: by whoever
launched it or turned its trigger on, through the run's client and agent where an agent
asked for it (ADR 0072), as any change a run makes is. A hold only protects, so extending
one needs only that they may change the record. It's held as the one role of the type's
`set_by` they hold in its project, as the endpoint would choose it, and as none
(`held_as` empty) if they hold none or several: it never claims a role they don't hold.
`held_because` and `held_because_revision` name the source and the revision whose hold
it extends, and Iki writes its reason from that revision: "Held because TUB-000123 is on
hold (QA: Fridge FR-04 alarmed at 14 °C for 3 h)", with the launcher's own reason after
it, as an update's reason is only theirs. The record page, `hold.because` in the API and
MCP show the source, its hold's role, reason and setter, so a reader sees why it's held
and who set the hold it extends.

**A derived hold is lifted as the hold it extends.** Lifting it needs one of the roles
that lift a hold set as the source's was, at the revision it names: this type's
`lifted_by` for that role, or the source type's if this type sets no hold as it, and
followed back, up to ten records, when the source's hold is derived too. So a hold
extended from QA's is lifted only by QA, whoever extended it. A derived hold whose
sources name no role, or a role neither type lifts, is lifted by the roles that lift a
hold set as any of its type's `set_by` roles, the strictest: QA, on every first-party
type. If no role lifts them all, it's lifted by any role that lifts one.

**A rule's hold stays its own.** A record a rule holds (ADR 0127) is a result waiting for
review, cleared by a review with its own independence, and it stops the record being
locked, not its use. It keeps its name in the API, a record's `holds` (and its event
`entity.held`), beside the new `hold`, and the record page shows the two apart.

## Consequences

- A QA hold on a container, a lot or an instrument is lifted only by QA, unless the lab's
  type says otherwise.
- A search, a dashboard or a trigger finds everything on hold with one field.
- A lot's disposition and its hold are separate facts: QA can see a released lot is under
  investigation without losing that it was released.
- Pre-M1, the types' fields change (`on_hold` is made, not declared, and Lot and
  Instrument lose a state) and their migrations are regenerated. The plugins' versions
  rise: `iki/inventory` 0.4.0, `iki/lots` 0.15.0, `iki/equipment` 0.8.0.

## Alternatives considered

- **A hold as a state field the capability adds.** States already have roles, reasons and
  history. But a state's roles are who may set it, not who may lift the hold someone else
  set, and a record would have two state fields saying it can't be used.
- **One list of who lifts.** Then a lab must choose between letting stock keepers lift QA's
  holds and making QA lift every stock keeper's.
- **Fold rule holds in.** A rule's hold has its own clearing, by a review independent of
  the record's saver, and stops a different thing.
