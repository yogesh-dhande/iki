# 0422. The SDKs and CLI ship with the API

- Status: Accepted
- Date: 2026-12-27
- Amends [0403](0403-a-releases-packages-are-published-from-tag-only-environments.md)
  and [0417](0417-sign-ins-and-retries-for-api-clients.md)
- Builds on [0411](0411-deprecated-interfaces-stay-through-an-lts-line.md)
  and [0421](0421-programs-and-agents-share-the-api-contract.md)

## Context

A lab installing a client needs to know which operations and fields its
server understands. Plugin authors also need the same validator, compiler
and migration engine as the deployment. A person checking a signed export
offline needs only the reader and its verification rules.

## Decision

A release ships `ikisci` and `iki-cli` on PyPI and `@ikisci/sdk` on npm.
Their version matches the tag and the generated OpenAPI document's
`info.version`, allowing Python's spelling of prereleases. A client works
with the matching server and later releases through the deprecation
window of each interface it uses (ADR 0411).

The CLI pins `ikisci`, `iki-spec`, `iki-codegen` and, on Python 3.14 and
later, `iki-server` to that exact version. The compiler and server pin
the same spec. Each is a separate wheel. The server and CLI import the
same offline bundle reader and electronic signature verifier from
`iki-spec`. The server supplies its optional member schemas at startup.
This lets a Python 3.12 installation verify an export without Django.
Migration and upgrade commands use the server on Python 3.14 or later.

The release builds the wheels from tracked sources and the verified
portable Wasm that goes into the server image. Only `iki-spec` carries
the modules, notices and runtime wheel. The build checks their contents
and installs the CLI from the wheels in empty environments on Python
3.12 and 3.14. Both run the installed command and verify a signed bundle
offline. The npm job tests the SDK and imports it from the packed tarball.

Only a push of a matching version tag can publish packages. Before a
publishing job can name an environment, the workflow checks that each
environment exists and admits only `v*` tags. Each project's trusted
publisher names this repository, `release.yml` and its registry's
environment. Jobs with publishing identity receive the checked artifacts
and run no builds. The CLI waits for all four of its dependencies to
publish. A registry refusal fails the job and identifies the project and
publisher settings to check.

Both SDKs share the four waits in ADR 0417 across 429 responses and
read-only 503 and connection failures. A 401 renewal has its own allowance.
The TypeScript `pages` iterator asks for each page only when needed. Iki's
web app keeps its query scheduler in charge of retries and cancellation.

## Consequences

Releasing a new version requires updating the Python projects and their
exact internal pins together and running `make client`. A release can
stop after a registry has accepted some packages. The failed jobs name
the remaining projects so maintainers can correct their registrations
and rerun those jobs.
