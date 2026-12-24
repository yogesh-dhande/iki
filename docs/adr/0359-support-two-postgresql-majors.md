# 0359. Support two PostgreSQL majors

- Status: Proposed
- Date: 2026-12-03
- Builds on [0005](0005-postgres-only-data-infrastructure.md),
  [0350](0350-deployment-preflight-checks-one-upgrade-hop.md) and
  [0353–0355](0353-database-cutover-seals-one-source-position.md)

## Context

Iki's managed database modules and test deployments can run different
PostgreSQL majors. Operators need a support window they can plan an upgrade
against, and both versions in that window need test coverage.

## Decision

Iki supports the current qualified PostgreSQL major and the previous major,
currently 18 and 17. Qualification requires general availability on Amazon
RDS and Cloud SQL, passing Nightly checks for both majors in the proposed
window, and an upgrade rehearsal. Announce the planned shift in advance in
the release notes. The release that adds the newly qualified major drops the
oldest one at the same time and records both changes in its release notes.
That release is a minor release: a point release on an LTS line keeps the
majors its line supports
([ADR 0394](0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md)).

The server verifies the database version when it opens a connection and
during readiness. Process startup and liveness remain independent of the database. Upgrade
preflight reports the live database major and refuses a major outside the
same window. New deployments created by the AWS and Google Cloud modules
default to 18, the newest major generally available from both providers.
CI keeps PostgreSQL 18. Nightly also runs the full server suite on
PostgreSQL 17.

Run upgrade preflight before changing majors. Use the provider's supported
in-place upgrade, or use a verified cutover as one stage of a move and
upgrade. Verified cutover compares two endpoints on the same major.
Complete and verify a same-major move before upgrading the destination, or
upgrade the source before sealing a move to a destination on that major.

## Consequences

Existing deployments can explicitly keep their current supported major.
Operators confirm both majors' Nightly checks passed at the release commit
and repeat preflight after the database major changes.

See [PostgreSQL versions](../postgresql-versions.md).
