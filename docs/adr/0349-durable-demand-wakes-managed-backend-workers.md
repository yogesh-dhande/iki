# 0349. Durable demand wakes managed backend workers

- Status: Proposed
- Date: 2026-12-03
- Refines: [0043](0043-workers-lease-jobs.md), [0081](0081-scheduled-triggers-run-as-a-service-account.md), [0347](0347-recovery-reconciles-outside-effects-before-dispatch.md)

## Context

The managed backend pool can be empty when a schedule creates work. The task
runner still has a connection to the deployment's durable queue and starts
scheduled runs.

## Decision

The chart exposes a private worker-demand Service on the task runner. Its
backend endpoint counts queued attempts that match the configured worker
image's built plugin code and environments and the pool's capacity. It uses
the same selection as a lease, including retry time, file scanning and
checkpoint prerequisites. Read-only and recovery modes report zero demand.
A database failure reports an unavailable signal. The autoscaler connects
to this release's task Service and controls this release's backend Deployment.

A managed worker receiving SIGTERM stops asking for leases and finishes
the one it holds through its configured Kubernetes termination grace period.
Heartbeats and fenced reporting continue during drain. If Kubernetes stops
the pod before the lease is finished, the normal lease expiry and retry
rules apply.

## Consequences

Operators refresh the plugin inventory when they update the worker image.
The task runner stays available for schedules, queue observation and other
background tasks while web and workers are idle.
