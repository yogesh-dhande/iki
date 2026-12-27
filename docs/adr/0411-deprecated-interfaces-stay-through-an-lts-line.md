# 0411. Deprecated interfaces stay through an LTS line

- Status: Accepted
- Amended by [0421](0421-programs-and-agents-share-the-api-contract.md)
- Date: 2026-12-26
- Amends: [0016](0016-versioned-specs-compatibility-and-lts.md) and
  [0293](0293-a-plugin-made-for-one-iki-release-keeps-working-on-the-next.md)
- Extends: [0398](0398-mcp-tools-come-in-areas-and-retire-after-an-lts-line.md)

## Context

A lab can upgrade directly from one LTS line to the next. It may skip
every minor release between them. The lab needs to see a notice and try
the replacement while its scripts still work. An MCP tool or SDK method
also needs its backing API for as long as callers rely on it.

## Decision

**One window.** REST operations, parameters and fields, Python and
TypeScript SDK methods, CLI commands and options, and MCP tools keep a
deprecated form through the end of the first LTS line that includes its
deprecation. Every point release on that line keeps it for the full
24 months of support. New releases can drop it from the following LTS
line onwards, even while the two lines overlap
([0394](0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md)).
The release notes, SDK documentation and CLI help name the replacement.

**One notice.** Use `@deprecated(since="1.2", use="GET /items")` under
the route decorator. A parameter or property takes the same notice in
`Annotated`. OpenAPI publishes `deprecated: true`, `x-iki-deprecated-since`
and `x-iki-use`. The path stays `/api/v1` and `info.version` gives the Iki
release. The operation sends `Deprecation` from the publication date of
the named anchor, `Link` when a guide is available, and `Sunset` as soon
as the first LTS line carrying the notice has a publication date. Its
sunset is that line's support end. The Python SDK warns, the CLI shows
the warning on standard error and the TypeScript SDK calls the caller's
`onDeprecated` hook.

**A contract per release.** Until M1, `make client` refreshes the test's
working baseline in `web/packages/sdk/openapi.json`. To publish a minor
release, set its anchor's `released_on` to the ISO calendar date in
`migration_api.json` and run `make client` at version `X.Y.0`. Commit
`server/tests/openapi/X.Y.json.gz` with that anchor. The command writes each
snapshot once. Point releases keep the same baseline.

The contract test compares the server with the latest published document.
It skips operations the published document marks `x-iki-internal` (ADR 0421).
A public operation stays public throughout its support window.
At publication it also checks the preceding one. It checks paths,
operation IDs, parameters, status codes and the fields and types inside
request and response bodies. Removing or renaming a member or narrowing
its type requires a notice in the published document and a completed
window. New required inputs also fail the check. Optional additions can
ship throughout a line.

## Consequences

- Labs can validate an upgrade with both forms available.
- Each minor release adds a document to the repository. Regenerating SDK
  types leaves the published contract intact.
- The compatibility test checks the wire format. Changes to the meaning of
  a value or the behaviour of a CLI command still need behavioural tests.
