# 0435. Worker reports across write windows

- Status: Accepted
- Date: 2026-12-28

## Context

A worker can finish a command while the operator has paused writes. An
ordinary job renews a one-minute lease. A Slurm attempt can spend hours
in the cluster queue and has a ten-minute lease. Both can finish during
even a very short pause.

## Decision

For a final job or setup report, the worker keeps the same outcome and
lease token in memory. HTTP 409 with `deployment_read_only` or
`deployment_recovery_mode` uses the existing backoff and five-minute
reporting deadline. Heartbeats continue while the report waits. A stale
lease, a revoked credential or a permanent refusal ends delivery. Slurm
also retries its final accounting within its existing one-minute deadline.
Submitting a cluster job stays separate from reporting its outcome.

The first read-only or recovery switch records the start on the local
deployment mode row. Switches serialize under the standby control lock.
The final switch off adds the elapsed time once to worker leases that
were live at entry. Changing the reason or overlapping modes preserves
the first start. A short standby drain uses its existing local guard time
and the same lease update. A guard copied from another PostgreSQL server
earns no time on the copy.

Single-job and cluster watches check expiry against the paused clock so
they can keep watching for cancellation. Each write still requires the
current worker, a live lease and the original token. The server clears
source lease tokens when a restore captures work for reconciliation.
A held job stays held. A job released for replay needs a new lease.

When an upgrade rolls back by restoring its recovery point, the installer
clears job and setup tokens and marks their leases expired in the restored
database before starting the previous release. Repeating this step on
resume is safe. The ordinary expiry sweep applies the retry policy. A
rollback that kept its database can resume the original leases.

## Consequences

Operators get a count of live jobs when a pause starts. Each packed job
counts once. The command's execution timeout still applies. A worker that
exits or exhausts its reporting time can leave a job to the usual expiry
and retry policy. Long maintenance windows are best scheduled after
running work has finished.
