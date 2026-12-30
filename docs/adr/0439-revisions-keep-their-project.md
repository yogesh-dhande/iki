# 0439. Revisions keep their project

- Status: Accepted
- Date: 2026-12-29
- Builds on [0025](0025-append-only-audit-log-and-database-roles.md),
  [0115](0115-registries-keep-identities-projects-keep-records.md) and
  [0176](0176-the-app-is-laid-out-around-a-sidebar-and-what-you-can-read.md)

## Context

A lab can work in a small project alongside a large archive. Its Auditor
needs the changes made in the small project. Its members want the latest
changes to the records they can read there today. A record shared into
the project belongs in the second list and keeps its own project's
history in the first.

## Decision

Every record revision stores its owner's project ID when written. This
includes bulk edits, run imports and plugin migrations. An entry revision
keeps the project through which it was registered or filled in. A
registrar's own changes have no project. Bundle imports assign the
destination project to the record history and to changes made through the
source project. Recorded names and addresses travel with the history.

The audit trail and its CSV use this project directly. An index on
`(project_id, created_at DESC, id DESC)` serves the project filter in
page order and the foreign key lookup. The deployment-wide index serves
the combined history. A team filter follows the recorded project's team.

An address search uses the address recorded on each revision. Only
revisions with an empty address use the IDs of people whose current
address matches. A search by actor ID follows the person across address
changes. The Who field also matches the recorded target of an event.

Overview and the paged changes list use current project links. A record
must pass the same visibility check as the record list before it can take
a place on the page. Pages keep their descending revision UUID order
and cursor, including for imported history.

## Consequences

Each revision writes one ordered project index in place of a project-only
index. The audit trail can read a quiet project's history in order even
when the archive has many newer revisions. Sharing and unsharing take
effect on the next Overview read. The [first-page budgets](0379-performance-checks-enforce-fixed-budgets.md)
cover both lists.
