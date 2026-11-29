# 0322. A signed record says what was relabelled since

- Status: Accepted
- Date: 2026-11-28
- Refines: [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md)
  (what a signed record shows beside its signature),
  [0270](0270-a-lab-curates-its-own-lists.md) (what a relabel shows on the records naming
  the option)

## Context

A signature binds a record's content, and a reference in it by the ID of what it names
(ADR 0126). A lab list's option is named that way (ADR 0270): its code is its identity, and
its label is a fact its curators may change with a reason, as long as the meaning stays
the same. So a relabel never breaks a signature, which is right. The signer approved the
method the lab calls `sec`, not the words shown for it.

Records show an option by its label now, though, and so do their earlier revisions. A
curator outside the record's project can change the words shown beside a QA signature,
and nothing on the record says so. ADR 0270 keeps a relabel to the same meaning, but a
reviewer reading the record can't see that a relabel happened, or check it. The option's
own history has the earlier label. The record didn't point to it, and two docstrings said
the record's history kept it, which it doesn't.

21 CFR 11.10(e) asks that changes to a record not obscure what was recorded, and 11.50
that a signed record show the signature's meaning with it. Under EU GMP Annex 11 §9 and
ALCOA+, a reader should be able to see what the signer saw.

## Decision

**A record read signed or locked marks each option relabelled since: "relabelled since it
was signed: was ‘Size exclusion’".** Signatures stay bound to the option's ID, and
nothing a signature covers changes.

- **Which revisions.** A revision stands signed when a state field is in a state set by
  signing for it, or when a signature waits on it for the others the state needs. It
  stands locked when a state field is in a state that locks. A reversal's signatures don't
  count, since they set a state that needs none.
- **Compared from when.** The label is compared from the earliest signature, or the
  earliest unsigned lock, since the last change to anything but a state. A correction that
  edits the record starts over from its next signature. A revision that doesn't stand
  signed or locked isn't marked.
- **What it says.** The reference keeps the label it has now as its title. It gains
  `relabelled: {was, since, by}`: the label then, when the record was signed or locked,
  and which (`signed` or `locked`). A relabel back to the same words clears the mark.
- **Where.** On a record's own read, `GET /entities/{ref}`, and on a revision,
  `GET /entities/{ref}/revisions/{n}`, in the web app and through MCP. A page of records
  doesn't carry it, since a grid shows the label as a cell. Exports and signed reports name
  an option by its code, so a relabel doesn't change them.
- **Ordered by ID.** "Before the signature" means option revisions whose IDs come before
  the signature's, or before the locking revision's. Both are UUIDv7s, ordered as they
  were made (ADR 0027), whatever a database transaction's clock says.

## Consequences

- A reviewer or auditor sees, beside a signed method, the words its signer read, and can
  follow the option's link to its history: who relabelled it, when and why.
- A relabel is still one curator's reasoned change, seen everywhere at once. Nothing
  re-signs records and nothing is frozen.
- Reading a record that names options costs one more query for its options, and, when it
  stands signed or locked, a few for its revisions and signatures.

## Alternatives considered

- **Store the label in the signed content.** Then a relabel would break every signature
  over the option, or the record would have to keep two values for one meaning. ADR 0270
  rejected label-as-value for the same reason.
- **Show the label as it was at signing, in place of today's.** The record would then
  read differently from the list, the dropdown and every search, and one option would
  have two names on one page.
- **Refuse a relabel of an option a signed record names.** That would freeze a lab's
  vocabulary at the first signature, though a relabel keeps the meaning by rule.
