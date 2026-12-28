# 0429. The API reference is checked against the server

- Status: Accepted
- Date: 2026-12-28
- Extends [0027](0027-rest-api-conventions-and-service-accounts.md) and
  [0427](0427-names-across-clients.md).

## Context

A program can discover which inputs Iki accepts from the OpenAPI document.
Its author also needs to know what each input means, what comes back and how
to follow a change. Some operations return a stream that stays open.

## Decision

Build the reference at the same point that serves the document and generates
the clients. Each public operation, parameter and declared response header
has a description. The same rule covers webhook operations and their headers.
Local declarations take precedence. For recurring inputs, share descriptions
by the resource a path variable identifies, the meaning of a filter or the
name of a header. Each public resource family, identified by its OpenAPI tag,
has a JSON request or response example checked against its schema.

Declare `Location` for the responses that carry it, including redirects and
the reuse of an existing entity. A creation link supports GET with the
same permissions as reading the resource. A worker registration link returns
its metadata. Only creation reveals the secret. The access matrix checks
the header on real responses and follows creation links. A replay can read
back the resource without repeating the link.

The async views that serve live updates share their URL registrations and
operation names with the reference. Declare each stream as `text/event-stream`,
with the initial event and the names of the changes to expect. Check the
published set against Django's URL patterns. The stream tests exercise access
and delivery alongside the request and response matrix.

## Consequences

The guide programs run in tests. They exercise a scoped service credential,
paging, revision checks, retries, batch jobs, live updates and signed deliveries.
The Python SDK's signature example runs from its README. A tool call in a test
or performance harness uses the same declared arguments as any other caller.
