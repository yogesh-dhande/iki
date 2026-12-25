# 0357. Stock deployments record an explicit empty plugin lock

- Status: Accepted (the one-machine installer runs the first-party server image, which carries its own lock, amended by [0400](0400-a-one-machine-installation-runs-every-first-party-plugin.md))
- Date: 2026-12-03
- Builds on [0034](0034-deployment-lockfile-and-plugin-builds.md),
  [0344](0344-deployment-migrations-start-from-a-verified-recovery-point.md) and
  [0350](0350-deployment-preflight-checks-one-upgrade-hop.md)

## Context

A published server image can run with only the plugins built into Iki. The
absence of an installed plugin package leaves preflight without a loaded lock
digest. It also leaves a successful migration audit without a lock to compare
with the database's plugin baseline.

## Decision

An operator can supply the canonical empty deployment lock in an immutable
ConfigMap prepared for a verified image digest and build revision. The read-only
package uses Iki's existing plugin loader and refuses to load if the identity,
lock contents or hash differ, or if another installed plugin package is visible.
The Helm chart can mount it in the migrator and server workloads for the
digest-pinned image. Fresh installs record it through normal migration and
plugin synchronization. Preflight and apply keep the checks in ADR 0350.

For an existing database, reconciliation runs with the exact serving build.
Under the deployment lock, it checks the last successful deployment, the
applied migration fingerprint and graph, and the saved built-in plugin
baseline. A later unresolved deployment or a record of additional plugins stops
reconciliation. The operator verifies an independent recovery point with the
source's original configuration. Reconciliation consumes that evidence,
records the empty baseline and appends a successful deployment event without
running schema migrations. The operator can then roll out the lock with the
same serving image.

## Consequences

Operators can use published images directly and retain the evidence needed for
the next hop. Missing or contradictory deployment evidence leaves preflight
incomplete. A previously approved hop still applies only to the database,
builds and locks that were checked.

See [Preflight an Iki upgrade](../upgrade-preflight.md).
