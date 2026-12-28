# 0426. Projects receive run events and clients wait by batch

- Status: Accepted
- Date: 2026-12-27
- Refines [0031](0031-signed-webhooks.md),
  [0055](0055-batches-and-packing.md) and
  [0421](0421-programs-and-agents-share-the-api-contract.md)

## Context

A pipeline can leave Iki working and come back when a run ends. A script
that stays connected may need just a few results from a batch of 1,000.
Project members can read the runs. An export belongs to its requester.

## Decision

**Project webhooks carry run and workflow events.** The transaction that
records a final outcome queues `run.ended` or `workflow.ended` for the
project's subscribers. A workflow and each action it launches have their
own outcomes. A worker retry leaves the run open. Receivers verify the
signature and deduplicate by `webhook-id` across retries and redeliveries.

The event identifies the project and run, names the action or workflow
and gives its final status and error code. Inputs, results and error
messages stay in Iki. The receiver reads them with its own access.
The [payloads](../../server/README.md#run-and-workflow-events) are additions
to version 1.

**Exports report readiness to their requester by polling.** The requester
reads a record or inspection export by ID. Each read checks access again.
A project admin manages the project's subscriptions and can read their
deliveries. Reading the organization's activity log requires the separate
Auditor role even when filtering to a single project. Keeping export
readiness with the requester preserves that boundary for the existence
and timing of exports as well as their contents.

**A batch wait reads pages in launch order.** Both SDKs group the requested
runs by the batch each carries. For each poll they start at the first page of
`GET /runs?batch=…&limit=100`, following the cursor until they have seen
each pending reference. MCP callers use `list_runs` with the same filter
and cursor. A run given without a batch takes one individual read per poll.
The SDKs check deadlines between reads and return results in caller order,
including repeats.

## Consequences

A full batch takes at most ten page requests per poll. A subset can still
cost ten pages if it includes the last run. A failed run outside the
selection has no bearing on the wait. A missing reference ends the wait
with an error. Timing out leaves the runs going.
