# 0420. Record references and the API glossary

- Status: Accepted
- Date: 2026-12-27
- Amends [0051](0051-the-python-sdk.md), [0232](0232-a-service-orders-its-own-work-from-primitives.md)
  and [0291](0291-every-collection-is-a-page-and-filters-share-one-glossary.md)

## Context

A person can paste a plate of printed IDs into one batch request. Two
projects can hold distinct records for one registry entry and share its
printed ID. Only the server has both the caller's current permissions and
the project's membership to hand. A text field can also contain the exact
UUID of a record referenced in the next column.

A saved search, the grid and a CSV export need to agree on order. A date
picked as the last day of a report needs to include that day's records.
Machine prices and costs can be smaller than a cent.

## Decision

- Request bodies accept a record's UUID or HRID. Iki resolves a batch's
  shared and varying inputs together. A supplied project selects its own
  record first, then a record linked into it. A unique readable match
  outside the project can be used where the operation permits it. The
  operation checks access to the resulting IDs as usual. Multiple matches
  answer `409 choose_project`. A bulk edit's revision map uses exact UUIDs
  so the revision stays bound to the record that was read.
- Clients look up a project or team by `?slug=` on its list. Paths and
  project filters use UUIDs. A cold web page can make one lookup for the
  slug in its address. Responses can include slugs for building links.
- Iteration preserves wire values. When building an entity DataFrame the
  Python SDK reads each relevant type once. It shows a readable HRID at
  a declared reference, including references in lists and row fields.
  It leaves all text and unresolved values intact.
- Write a sort field as `name` for ascending or `-name` for descending.
  Repeat `sort` in a query string for ties. In JSON use one ordered array,
  such as `["-priority", "name"]`. The four-field limit includes the first
  field. A saved search and its project bundle keep the search engine's
  representation internally.
- Date ranges include `from` and `to`. Python spells the keyword `from_`.
  A cost report covers UTC days through the last day requested. Querying
  to the following midnight as an exclusive bound includes every instant
  on that day exactly once.
- Money travels as decimal strings. Units of time and percentages retain
  their numeric types.

## Consequences

The OpenAPI glossary test checks published parameters and fields, including
nested request types. It names exceptions such as the `user` on a registry
role, the `since` instant on a waiting run and material amounts with units.
The generated clients and the pre-release baseline change together with
`make client`. A release anchor fixes the published contract under
[0411](0411-deprecated-interfaces-stay-through-an-lts-line.md).
