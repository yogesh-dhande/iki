# 0435. Webhook deliveries keep their place and result

- Status: Accepted
- Date: 2026-12-28
- Amends [0030](0030-tasks-live-updates-and-notifications.md) and [0031](0031-signed-webhooks.md)

## Context

One receiver can hold many sends open for the full 15 seconds each.
Email and workflow tasks share the runner. A read-only window can also
last longer than the retry schedule, and an attempt can finish after
another runner has claimed its lease.

## Decision

Each webhook send takes a long task slot. With four threads, two can
wait on receivers while the other two handle short work. All receivers
share the queue and its ordering by priority and due time.

Iki queues a delivery and records its task ID and first due time in
one transaction. Queued and running tasks keep ownership through
read-only windows and retries. While writes are open, maintenance can
close a pending delivery whose task has ended or left the queue. It
waits two days from the latest scheduled send, task attempt or recorded
send attempt. A single conditional update checks eligibility, appends
the reason and marks the delivery failed.

The first terminal result fixes the status and finish time. A late
attempt adds only its diagnostic entry to the bounded history. The
receiver's failure clock stays as it was. Delivery logs and payloads
remain available for 30 days from settlement.

## Consequences

Large imports and slow receivers share capacity. A second receiver
can wait its turn behind the first. A runner with one thread handles
all work in sequence. During a long pause the queue and pending
payloads grow together. Managers get the full inspection period
once delivery resumes.
