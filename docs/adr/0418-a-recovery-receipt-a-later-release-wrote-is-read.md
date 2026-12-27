# 0418. A recovery receipt a later release wrote is read

- Status: Accepted
- Date: 2026-12-27
- Amends: [0347](0347-recovery-reconciles-outside-effects-before-dispatch.md)
  (how receipts are versioned, and what reconciliation does with one it
  can't read)

## Context

Recovery keeps small acknowledgements outside the restorable database: a
worker's report, a webhook receiver's acceptance, a sent email, an outside
job or write (ADR 0347). Reconciliation reads them after a restore to settle
work the restored database still shows as pending, so it isn't done twice.

The most likely restore is the one after a failed upgrade: the database goes
back to the point taken before it, and the earlier release runs it again.
The receipts kept meanwhile were written by the newer release. If a receipt
layout refuses any field it doesn't know, a receipt with one more field
reads as nothing. A worker's "done" then leaves its job unresolved, as if no
one knew whether it ran, and reconciliation still records that it checked
the evidence. An operator who settles that job as safe to resume repeats
work that already happened.

## Decision

**A receipt says its layout's version, and readers take what they know.**
Each receipt carries `version: 1`. A later release may add fields without
changing the version. Every release reads, of a receipt of a version it
reads, the fields it knows, and ignores the rest. A release that changes
what a field means, or removes one, gives the layout the next version, which
earlier releases don't read.

**A receipt that can't be read is an unresolved item, never absent.** A
relevant receipt (one naming work the restored database has pending, or
one stored since the restore point) is unreadable when its version isn't one
this release reads, its document is malformed or too large, or its content
doesn't match its key. Reconciliation makes each such receipt an item of
kind `receipt`, unresolved, with its key as its reference, once however
often it runs. Its `deployment.recovery_evidence_checked` event counts them
(`unreadable`) beside the receipts it read. Recovery mode then ends only
when each is settled, as done or not done with the operator's evidence, or
accepted by its ID, as any unresolved item is. Settling or accepting one
changes no work: the operator settles the work it concerns on its own item.

## Consequences

- A restore to the release before a failed upgrade reads the receipts the
  newer release kept, and settles their work as done.
- A receipt no release here can read stops the resume until a person has
  looked at it, rather than hiding behind a completed scan.
- Adding a field to a receipt needs no version change and no migration. A
  change of meaning needs a new version, which an earlier release reports as
  unreadable rather than misreading.

## Alternatives considered

- **Refuse unknown fields.** A newer writer's receipt would read as absent,
  which is the failure this decision removes.
- **Fail reconciliation on an unreadable receipt.** One damaged object would
  stop recovery with no way forward. An item the operator settles keeps the
  scan useful and the decision recorded.
- **Count unreadable receipts on the session alone.** The existing items
  already carry settlement, acceptance and their audit, so an unreadable
  receipt is one of them.
