# 0410. API operations keep their names and accept only declared inputs

- Status: Accepted
- Date: 2026-12-26
- Amends: [0027](0027-rest-api-conventions-and-service-accounts.md) and
  [0291](0291-every-collection-is-a-page-and-filters-share-one-glossary.md)

## Context

A scientist who asks for one project's records relies on that filter when
exporting the result. A misspelt filter can turn that request into one for
every project the scientist can read. A script that changes a record needs
to know whether Iki understood every field it sent.

Client generators use OpenAPI's `operationId` to name methods. Moving a
handler between modules is an internal change that should leave those
methods intact.

## Decision

Each REST operation accepts only the query parameters and request members
it declares. Iki checks the query names on the wire, including aliases,
before running the handler. Repeated parameters such as `type` keep all
their values. The project query parameter is `project` throughout the API,
including notebook libraries, copy previews and file actions. A path such
as `/projects/{project_id}/members` keeps its path parameter.

An unknown name gives HTTP 422 with `code` set to `validation_failed`.
Each error identifies the query parameter by name or the body member by
JSON Pointer. Iki suggests the glossary spelling when the operation takes
it. For example, `GET /entities?project_id=…` suggests `project`.

Request schemas share a base that closes each fixed object, including
nested objects. Maps such as an entity's `values` accept the keys defined
by the plugin. Each MCP tool uses the same argument model for its listing
and its calls. An undeclared argument gives a tool error naming it.

Each REST operation's `operationId` is the handler's function name. These
names are unique across the API and form part of its public contract.
Where two resources have a similar operation, the name identifies the
resource, as in `list_team_members` and `list_project_members`.

## Consequences

A client can correct a spelling before acting on a result. A newer client
that uses an optional input needs a server that understands it. Moving a
handler keeps generated method names stable. Renaming one requires the
same care as changing the route.
