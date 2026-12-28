# 0421. Programs and agents share the API contract

- Status: Accepted
- Date: 2026-12-27
- Amends [0389](0389-plugin-names-distinguish-review-holds-and-amounts.md),
  [0404](0404-org-roles-reach-project-data-only-with-a-second-person.md)
  and [0411](0411-deprecated-interfaces-stay-through-an-lts-line.md)

## Context

A run can make hundreds of calls and keep many files. An agent may need
the last poll from one run or a single page of failed runs from a batch.
An export for an instrument needs the same records in the same order as
the search the person checked.

Programs also need to know which operations a token can use, what to
send on a change and how to interpret fields an installed plugin declares.

## Decision

- MCP uses the REST page and its cursor for a run’s `artifacts` and
  `api_calls`, and for a batch’s `runs`. Passing a run cursor fetches only
  the requested list. Attempts, formats, origins and makings stay whole.
- MCP search and export share the REST selection, including `run`,
  `exact_type` and the ordered `sort` fields of
  [0420](0420-record-references-and-the-api-glossary.md). An installed
  writer’s qualified ID is a format. Agents get current records by
  default and can explicitly include archived ones.
- OpenAPI describes OAuth authorization code and client credentials
  grants. Each operation lists the scopes for a token or identifies a
  browser session as the only way in. Roles, object access and project
  restrictions still apply.
- The six calls that assemble record, project and run pages carry
  `x-iki-internal: true`. Their types ship with the web client. They can
  change with the page. The compatibility check uses the published
  marker, so a public operation cannot leave the contract by adding it.
  The compute overview reports operational metrics and stays public.
- A write that requires `If-Match` declares a required string. A first
  receipt check, a conditional read and a choice of two preconditions
  each describe when to send the header. The server keeps its 428 for
  missing preconditions. Registration tokens made by the API are always
  self-hosted, so a request has no `tier`.
- Each type publishes `schema_version` and one values schema. The top-level
  `required` applies to creates. A writable quantity accepts a canonical
  number or a value with a unit. Conversion and range checks run on the
  server. Reads give canonical numbers.
- The API uses the same names as plugin declarations. Every state
  reports `blocks_amount` as a required boolean. A rule’s
  `review_required` policy names the roles that can review a save.

## Consequences

An agent can resume each result independently, and can pass search
criteria to a writer without translating them. Contract tests compare
the tool inputs and forwarded selection with REST. The generated clients
can flag a missing revision before a request leaves the program. Python
search hits include the matching notebook evidence.
