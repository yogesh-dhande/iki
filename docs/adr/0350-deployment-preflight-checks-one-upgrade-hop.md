# 0350. Deployment preflight checks one upgrade hop

- Status: Accepted (amended by [0394](0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md): one hop from an LTS line to the next)
- Date: 2026-12-03
- Builds on [0296](0296-plugin-migrations-use-ikis-operations-and-depend-on-release-anchors.md) and
  [0344](0344-deployment-migrations-start-from-a-verified-recovery-point.md)

## Context

An operator needs to decide whether to schedule an upgrade while the source
is serving traffic. The answer depends on the candidate's migration graph,
the source schema and records, and the space available during the migration.

## Decision

The candidate evaluates one forward hop in a repeatable-read, read-only
transaction on the source primary. It uses its installed plugin lockfile
and the actual ordered migration graph. It reads the applied migration
revision and matches the source image and lockfile with the most recent
successful deployment and saved plugin baseline. An operator supplies the
image identity observed from the running workload, including the exact
version and source revision from the verified image. New migration records
retain those build identifiers for comparison.

A hop can stay within a known release anchor or advance to the next anchor.
It can also go from a release of an LTS line to the next LTS line, whose
upgrade carries every anchor between them ([ADR 0394](0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md)).
Any other jump over anchors requires the named final release at each
intervening anchor. A development build reaches its own final release before advancing
to another anchor. A move to an earlier version or from an unknown anchor is unsupported.
For matching declared development versions the immutable image digest and
source revision identify the builds. Their migration graphs determine whether
the candidate can read and advance the applied schema. The signed release
manifest identifies the released image and anchor for a named hop. Which
releases start an LTS line comes only from the candidate's own anchor table,
which its signed release manifest lists as `lts_lines`; the report shows the
list it used, and the request can't supply one.

REST, CLI and the management command return the same report under
`iki.deployment-preflight/v1`. The report carries the observed source,
source deployment and migration revisions, candidate and anchor, version
path, ordered plan, plugin findings and capacity assessment. `approved`,
`intermediates_required`, `refused` and `incomplete` are stable verdicts.
Reasons have a stable code and an actionable message. The plan shows the
order of core migrations, purges, plugin reversals, plugin forwards and
plugin synchronization. Missing evidence, sampling and timeout can leave a
check incomplete. The operator can supply measured database headroom and
migration-specific space from a rehearsal.

The approved report carries an HMAC bound to the source database, report
schema, both builds and the exact hop. It covers the plan, findings, supplied
capacity and capacity verdict. The observed database size and the
requirement derived from it stay in the report as measurements. Under the
deployment advisory lock, apply verifies the HMAC, compares the current
identities and plan, and reruns the read-only checks. It recalculates the
exact capacity requirement and refuses the hop if the supplied headroom
is insufficient. An approved hop also requires a fresh, one-use
verified recovery point under ADR 0344. Only the migration command records
and consumes recovery evidence. A configuration-only invocation using the
same image and lockfile with an empty migration graph still runs the recovery
gate.

## Consequences

An operator can assess and repeat a check while the source is serving
traffic. They can review a link between a deployment revision and each
approved hop, including builds with the same declared version. Custom
migration code and provider storage limits can require measurements from a
rehearsal. A changed deployment revision, candidate or plugin lock calls for
a fresh assessment.

See [Preflight an Iki upgrade](../upgrade-preflight.md).
