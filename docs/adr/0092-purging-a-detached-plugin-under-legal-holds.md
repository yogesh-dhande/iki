# 0092. Purging a detached plugin, under legal holds

- Status: Accepted
- Date: 2026-11-15
- Refines: [0008](0008-archive-first-deletion-with-purge-and-tombstones.md),
  [0091](0091-a-detached-plugins-data-is-kept-and-frozen.md)

## Context

A detached plugin's data is kept and frozen (ADR 0091). Some day a lab
wants it gone: the retention its records needed is over, or it never
needed keeping. ADR 0008 makes purge the way entity data leaves Iki: an
explicit step that only a detached plugin can take, with a dry-run
report, a typed confirmation, legal holds respected, a retention window,
and tombstones.

Legal holds come first. A lab under litigation, an inspection or a
regulator's request must keep what the matter covers, whatever its
retention says. Slack, Google Vault and Microsoft Purview call this a
legal hold. It suspends deletion, it's placed by the people who answer
for compliance, and the people it covers aren't told.

## Decision

**An Org Admin puts a project on legal hold, for a matter.** The hold
names the matter, such as a case, an inspection or a request, and can
carry a note. A project can be under several holds, one per matter. While
any is on, Iki preserves the following material:

- project records and files, including discarded draft files;
- run artifacts past their retention;
- record and bundle exports for the project, including inspection copies;
- uploaded bundle archives, even after the unapplied plan is discarded.
  Maintenance revisits discarded archives after the last hold is released.

Checkpoints, spreadsheet previews and unfinished transfer staging are temporary.
The uploaded workbook stays. For an export of records from several
projects, a hold on any of them keeps the whole file. A bundle follows
the hold on the project for which it was made.

A hold also protects against deletion through plugin removal.
No plugin can be purged while any of its data is owned by the project
or shared into it.

Cleanup of artifacts, discarded archives, drafts and exports takes a shared
transaction lock for each project, in project ID order. Each export expires
in its own transaction. Placing a hold takes the lock exclusively. Cleanup
checks for holds again after taking the lock and records the change before
deleting bytes.
A waiting hold can take effect between batches. Storage requests share a
short deadline. Ordinary edits and audit events proceed during deletion.

People keep working in the project as usual. Archiving still works,
since an archived project keeps everything.

**Holds are confidential.** They're listed under Settings → Legal holds,
which Org Admins manage and Auditors can read. Placing and releasing a
hold are audited. The project's members aren't shown it, and its webhooks
aren't sent it. An artifact kept past its retention says only that.

**Purge starts with a report, and a person's typed confirmation.** An
Org Admin asks for one on the Plugins page. First, a dry run lists what
would go:

- each type's entity count;
- the counts of distinct signed records and currently locked records.
  A record can count in both groups. Signatures stay, but removing their
  record history prevents verification. If either count is positive the
  Org Admin must acknowledge this effect. Iki keeps that decision with
  the report and allows the purge;
- the projects they're in, and any of those on hold;
- what still refers to them: other plugins' entities, collections, saved
  views, apps and runs.

A hold refuses the purge outright. Otherwise, the Org Admin gives a
reason and types the plugin's name, as GitHub has you type a repository's
name before deleting it.

**The confirmation is for the report they read.** The form carries the
report's SHA-256, and the request makes the report again in its own
transaction. If anything in it has changed, such as a record signed since
the page was opened, nothing is scheduled: the page shows the new report,
keeps the reason and asks for the rest again (ADR 0207). The audit log
keeps the SHA-256 beside the counts.

**Reattaching a plugin cancels its scheduled purge.** The plugin must
stay detached throughout the wait (30 days by default, at least 7 days
with `IKI_PURGE_WAIT`). The deploy records the cancellation and reattachment
in one transaction. Detaching the plugin again requires a fresh report,
confirmation and wait. A version or commit update that keeps the plugin
detached preserves the start of its detachment in `PluginState.changed_at`.

**The first tombstone commits the purge.** Until then an Org Admin can
cancel it or a deploy can reattach the plugin. Maintenance takes the
shared deploy lock and locks the request for each batch. It checks that
the plugin has been detached since the request and cancels a request
from an earlier detachment before deleting any records. Once the first
tombstone exists, Iki refuses both cancellation and reattachment. A legal
hold pauses the remaining batches until the last applicable hold ends.

**Each entity leaves a tombstone.** Its core row stays, with its ID,
HRID, type, owner project and creation, so references, runs and lineage
still resolve. It gains when it was purged, by whom, why, and a SHA-256
of its last values, which proves what existed without keeping it. Its
values, history and lists go with the plugin's tables. The HRID is never
handed out again. Lineage and references show the entity as purged
instead of failing. Reading it answers 410 Gone with its tombstone, to
those who could read it; to anyone else it's 404, as it was.

**The deploy drops the tables.** Maintenance writes the tombstones once
the wait is over. Then a lockfile with `state: purged` lets the migrate
Job finish, in one transaction. It refuses, changing nothing and saying
why, unless the purge is due and tombstoned, no hold has come, and
nothing still installed depends on the plugin. It then:

- drops the plugin's tables whole, with its fields on other plugins'
  types;
- deletes what its entities hold in tables they inherit from other
  plugins (a DNA sequence's `core_sequence` row), history included;
- deletes their unique values and identity hashes;
- forgets the plugin's migrations, marks the purge done and audits it.

It drops the tables instead of reversing the plugin's migrations from
their stored copies (ADR 0034). A reversal runs the plugin's own reverse
code, which could change rows Iki keeps, such as the types the
tombstones name. History is append-only for every role, so only the
migrate Job lifts that, for those rows, inside its transaction. The
Plugins page keeps the purged plugin on record: who asked, why, what it
deleted and when.

## Consequences

- Positive: a lab can retire a plugin's data for good, through one
  reviewed, audited, delayed, reversible-until-late path.
- Positive: legal holds preserve evidence across routine cleanup and purge.
- Positive: tombstones keep lineage, HRIDs and proof of what existed.
- Negative: purging takes at least a week and a deploy, by design.
- Negative: a hold on a busy project keeps every artifact in it, so
  storage grows until it's released.
- Negative: holds are as wide as a project. A matter that covers only
  some of a project's entities still holds all of it.
