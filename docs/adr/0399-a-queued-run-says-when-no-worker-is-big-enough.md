# 0399. A queued run says when no worker is big enough

- Status: Accepted (a backend run with no backend worker at all says so, amended by [0400](0400-a-one-machine-installation-runs-every-first-party-plugin.md))
- Date: 2026-12-25
- Builds on [0043](0043-workers-lease-jobs.md),
  [0112](0112-self-hosted-workers-belong-to-teams.md) and
  [0352](0352-durable-demand-wakes-managed-backend-workers.md)

## Context

A worker leases only a job whose resources fit what it says it can give one
job: CPUs, memory, GPUs, GPU memory and scratch disk
([ADR 0043](0043-workers-lease-jobs.md)). Backend and self-hosted workers
say so when they register, before any job is queued. Machines Iki starts
for the container and vm tiers come from templates, and the deployment's
check already refuses an action that no bound template fits.

A backend or self-hosted run that asks for more than every worker has would
wait in the queue for good. Its run page and the API said nothing about
why, and a managed backend pool that scales with demand
([ADR 0352](0352-durable-demand-wakes-managed-backend-workers.md)) counted
no demand for it, so no pod ever started to show what was missing.

## Decision

**A queued run that no worker could ever take says why, in its one waiting
reason.** `GET /runs/{ref}` gives it in `waiting`, and the run page shows
it as it shows the others:

> Waiting to start: No backend worker has 64 GiB of memory; the largest has
> 32 GiB. A Compute admin can give the backend workers more.

It names the first resource none of them has enough of, in the order CPUs,
memory, GPUs, memory per GPU, scratch disk, and the most any worker has.
When each resource is there on some worker but no one worker has them all,
it says that: "No backend worker has 8 CPUs and 32 GiB of memory at once."

**It weighs what a lease weighs.** The comparison is the lease's own, so the
reason and the queue never disagree. The workers it weighs are those that
could take the run if they were big enough:

- for a backend run, every approved, unrevoked backend worker, and the
  managed pool's size when the pool scales with demand. The chart gives
  the web pods that size as it gives the task runner, so the reason holds
  while the pool has no pods.
- for a self-hosted run, the approved, unrevoked machines that cover its
  project and have its labels ([ADR 0112](0112-self-hosted-workers-belong-to-teams.md)).
  Offline machines count, since they may come back. When they're all too
  small, that is the reason, rather than `needs_worker`'s offline or busy.

With no such worker at all, the run's other reasons stand: `needs_worker`
says `unregistered`, or the pool starts a pod.

The reason comes before a quota's: a quota frees up, and a worker's size
doesn't.

## Consequences

- Positive: a scientist sees at once why the run hasn't started, and who
  can fix it, in the same place as every other reason it waits.
- Positive: one reason, from the lease's own comparison, on every
  deployment: cloud, self-hosted and the one-machine installer alike.
- Negative: a crashed backend pod that never deregistered still counts
  until it's revoked, so a pool that shrank can hide the reason. The pool's
  configured size is the size runs are weighed against when it scales with
  demand.

## Alternatives considered

- **Checking each action's fit against the workers at install time.**
  Rejected: the reason covers the case people meet, a run that waits, with
  none of the extra checks, probes or reports to keep current.
- **Refusing the launch.** Rejected: a Compute admin can register a larger
  worker, or raise the pool's size, and the run then starts by itself.
