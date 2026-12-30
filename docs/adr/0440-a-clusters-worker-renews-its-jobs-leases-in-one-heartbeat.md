# 0440. A cluster's worker renews its jobs' leases in one heartbeat

- Status: Accepted
- Date: 2026-12-29
- Amended by [0441](0441-every-worker-renews-and-watches-its-jobs-in-one-request-each.md): every worker renews its jobs' leases this way, and a job has no heartbeat route of its own
- Refines: [0043](0043-workers-lease-jobs.md),
  [0133](0133-a-slurm-cluster-runs-container-tier-jobs-its-templates-place.md),
  [0167](0167-a-clusters-worker-watches-its-jobs-in-one-request.md)

## Context

A worker keeps each job it holds by renewing the job's lease every 20
seconds (ADR 0043). Each worker may make 1,200 requests a minute, and every
request it makes counts: leases, heartbeats, watches, logs, Slurm reports
and results. A request past the limit is answered 429, whatever it is.

A Slurm cluster's worker holds up to `IKI_SLURM_MAX_JOBS` jobs at once,
from 100 by default up to 1,000 (ADR 0133). Renewing each job's lease with a
request of its own takes three requests a minute for each job: 300 a minute
at 100 jobs, the whole limit at 400, and 3,000 a minute at 1,000. Past 400
jobs, heartbeats alone fill the minute, and the worker's other requests,
such as a finished job's results, are refused with them.

There are two ways to make 1,000 jobs fit. One is a second limit for
heartbeats, sized from the jobs the server knows the worker holds, so that
only the server's own count decides how many it may send. The other is one
request that renews every lease at once.

## Decision

**One heartbeat renews every lease a worker holds.** `POST
/worker/v1/heartbeat` takes the worker's jobs, each with the lease token it
holds it by and where the job has got to (up to 1,000, as a job's own
heartbeat says of one). It answers for each job on its own, as its own
heartbeat would:

- each job whose lease it renewed, with when the lease ends, whether its
  run was cancelled, and how much of its log the server has;
- the jobs the worker doesn't hold any more, as `stale_lease` says of one;
- the jobs that can't go to the state given, with why, as `wrong_state`
  says of one. Their leases aren't renewed.

It locks and reads the jobs in the same few queries however many there
are, and one job's answer never changes another's. A job's own heartbeat
(`POST /worker/v1/jobs/{id}/heartbeat`) is the same code given one job, so
the two follow the same rules.

A cluster's worker sends one such heartbeat for all its jobs every 20
seconds, beside its one watch of them for cancels (ADR 0167): three
heartbeats a minute at 1,000 jobs, not 3,000. When it starts again, the jobs
it picks up are asked after together. Each job hears what the server said of
it alone: a cancelled run's Slurm job is `scancel`led, and a job whose lease
went elsewhere is let go. A worker holding one job renews its lease with its
job's own heartbeat, as before.

This follows the watch of ADR 0167, which already answers for each of up to
1,000 jobs in one request, and it keeps the one limit every worker request
shares. A separate allowance would still mean 3,000 requests a minute, each
authenticated, rate-counted and run in a transaction of its own. Sizing it
from the jobs held would also make the worker's limit depend on how many
jobs it has leased, which a stuck worker holding many jobs would then use
to send more of everything else.

The route ships in the same release as the worker that sends it, so every
server a cluster's worker meets has it.

**Workers waiting for a job are all woken when one is queued.** A `NOTIFY`
on a tier wakes every worker waiting on that tier, and each looks for work
(ADR 0043). With 32 workers waiting on four server processes and jobs queued
one at a time, from one every few tenths of a second to one every three
seconds, 32 to 38 lease attempts found nothing for each job leased. That is
24 to 31 more than the same workers make while idle, each taking about 15
ms: about as many as there are workers waiting, and paid only while they
have nothing else to do. Runs queued together, as a batch is, wake each
waiting worker once, and each finds one of them. Waking only one worker
would make a job wait for the next periodic look, ten seconds later,
whenever that worker couldn't take it: the job doesn't fit its capacity, its
plugins or its projects. So every waiting worker is still woken.

## Consequences

- A cluster's worker holding 1,000 jobs makes three heartbeats a minute,
  well within its limit. Its results, logs and leases aren't refused for
  want of room.
- A heartbeat of 1,000 jobs is one transaction that locks them all, in the
  order of their IDs, while it runs.
- `test_slurm.py` checks a minute of a cluster's worker holding 1,000 jobs
  (three heartbeats of them all, a watch, a lease and a job's end) against
  the limit, and that each job's own heartbeat would exceed it. The worker's
  tests check that it renews 1,000 jobs in one request each time, with each
  job's answer reaching that job.
