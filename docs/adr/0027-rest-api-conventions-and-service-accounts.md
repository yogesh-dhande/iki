# 0027. REST API conventions, and service accounts

- Status: Accepted (preconditions amended by [0289](0289-a-change-names-the-revision-it-replaces-in-if-match.md); collections and filters amended by [0291](0291-every-collection-is-a-page-and-filters-share-one-glossary.md); problem codes amended by [0290](0290-every-problem-code-is-declared-and-described-by-its-code.md))
- Date: 2026-11-09
- Refines: [0003](0003-roles-and-permissions.md),
  [0004](0004-backend-stack-django.md),
  [0024](0024-project-access-and-org-admin-boundaries.md)
- Amended by [0410](0410-api-operations-keep-their-names-and-accept-only-declared-inputs.md) for request validation and operation names.
- Amended by [0414](0414-a-retried-post-reads-the-resource-it-created.md) for POST retries and conflict codes.

## Context

Everything Iki does will be reachable over `/api/v1`: the web UI, the
Python SDK, the CLI and MCP clients all use it. Conventions set now are
hard to change once SDKs and customers' scripts depend on them, so they
are settled before most endpoints exist.

Pharma and life-science customers automate a lot: LIMS and ELN syncs,
instrument pipelines, scheduled analyses. Their quality and security teams
expect that automation to act under its own identity, with least privilege,
an owner and an audit trail, and never under a person's account, which
would break attribution and stop working when that person leaves.

## Decision

**The API is django-ninja**, versioned in the path (`/api/v1`), and
described by an OpenAPI document at `/api/v1/openapi.json`. The bundled
Swagger UI is off: it needs scripts and styles Iki's CSP doesn't allow, and
any OpenAPI viewer can read the document.

**Errors are RFC 9457 problem details** (`application/problem+json`), for
every error under `/api/`, including unknown paths, unsupported methods and
crashes:

- `type` is `about:blank` and `title` is the HTTP status phrase. A stable
  `code` (`validation_failed`, `refused`, `csrf_failed`, `rate_limited`,
  ...) is for programs; `detail` is for people.
- Invalid input lists `errors`: body fields as JSON Pointers
  (`{"pointer": "#/name"}`), query and path parameters by name.
- Changes that would break an invariant return `409`. A specific code such
  as `already_exists` tells a client how to recover (ADR 0414). Other
  conflicts such as removing the last Admin use `refused`.
- `500`s carry the `request_id`, never internals.

**Authorization is the web's.** Every endpoint asks the permission service
(ADR 0003). Things the caller can't see answer `404`; things they can see
but not change answer `403`. A matrix test covers every operation for every
kind of principal and fails when an operation has no row.

**Lists use cursors**, as Slack's and Stripe's APIs do. A page is
`{"items": [...], "next_cursor": ...}`; `limit` is 1–100 (default 50).
Items come oldest first. IDs are UUIDv7, so ordering by ID is ordering by
creation and pages stay stable while rows are added. Cursors are signed,
so clients can't forge them to skip filters.

**Rate limits are per account and authentication method.** Browser sessions
share 1,200 requests per minute (`IKI_API_RATE_LIMIT_PER_MINUTE`). Bearer access
tokens share a separate 600 per minute for their account
(`IKI_API_TOKEN_RATE_LIMIT_PER_MINUTE`), including scripts, agents and service
accounts. Issuing or refreshing a token leaves that account's API allowance
in place. The OAuth token endpoint has its own request limit.
Unauthenticated requests share 60 per client address. Postgres counts each
allowance across web pods. Responses carry `RateLimit` and `RateLimit-Policy`
(draft-ietf-httpapi-ratelimit-headers). A `429` adds `Retry-After`.
One MCP request counts once against the bearer allowance. Internal API
calls check access again under that charge (ADR 0416).
Sign-in, SAML, SCIM and setup have their own counters.

Fresh signed-in Chromium loads of a registry record, project Overview,
project Entities and a queued run took 21, 25, 21 and 16 API requests before
consolidation and 8, 8, 8 and 7 afterward. Size the browser allowance for
richer pages using the heaviest baseline load. At 30 cold page loads per
minute, 25 requests each cost 750. Reserve another 120 per minute for writes,
refreshes and live stream reconnections across tabs. A 1,200 limit leaves 330
for bursts. Idle streams count when they connect. The token allowance stays
at 600. Four concurrent jobs at one write and one read-back per second use 480 per minute,
leaving 120 for discovery, pagination and other requests. The chart exposes
both settings so deployments can size automation separately. The dev
cluster keeps its larger browser allowance for accelerated journeys.

**Authentication, for now, is the browser session.** Unsafe methods need
the CSRF token in `X-CSRFToken`; pages carry it in a `csrf-token` meta tag
because the cookie is HttpOnly. OAuth 2.1 access tokens, for the SDK, the
CLI, MCP clients and service accounts, come with the OAuth server next;
`401`s already say `WWW-Authenticate: Bearer`.

**Changes are audited with `via=api`.**

**Service accounts are users of kind `service`.**

- Org Admins create, rename, deactivate and reactivate them. Each records
  who created it and a description, for access reviews.
- Each gets an address under `service-accounts.iki.invalid`, kept when it
  is renamed. The `.invalid` domain is reserved (RFC 2606), so the address
  can never be a mailbox or match anyone an identity provider vouches for,
  and project Admins add the account to projects by it, like a person.
  Google Cloud names its service accounts the same way.
- They hold project roles like people, granted per project. They can be
  Auditors or Compute Admins, but never Org Admins: an automation that
  could change who has access would be the easiest way to take over Iki.
- They don't join teams. Teams are people, often decided by identity
  provider groups (ADR 0026); each project a service account needs is a
  separate, visible grant.
- They never sign in through the identity provider, aren't provisioned or
  adopted over SCIM, and don't appear on the People page. A database
  constraint keeps them from looking like a person.
- Deactivating one removes all its access at once. Its OAuth credentials
  (next) will be revoked with it.

## Consequences

- Positive:
  - One error shape, one pagination style and one rate-limit report across
    every endpoint, so the generated SDK handles them once.
  - Automation is attributable to a named, owned account with only the
    project roles it was given, and an Org Admin can stop it at once.
  - Access reviews see service accounts and their grants on one page.
- Negative / trade-offs:
  - Until the OAuth server lands, only the browser can call the API, and
    service accounts have no way to authenticate.
  - Cursor pages can't jump to page N, and lists are ordered by creation
    only. Search and sorting will be filters on top.
  - Counting every request in Postgres costs one small write per request.
    The counter table is UNLOGGED and pruned hourly; a crash loses at most
    the current minute's counts.

## Alternatives considered

- **Personal access tokens now:** quick for scripts, but long-lived bearer
  secrets tied to a person are what pharma security reviews push back on.
  OAuth's device flow for people and client credentials for service
  accounts give short-lived tokens instead.
- **Service accounts as team members:** fewer grants to make, but a team's
  access would silently extend to automation, and identity provider groups
  would need to know about it.
- **Offset pagination (`?page=`):** simple, but pages shift as rows are
  added and deep pages get slow.
- **Rate limits in Django's cache:** per-process with the default cache, so
  limits multiply with replicas; Redis would add infrastructure Iki doesn't
  otherwise need (ADR 0005).
- **Django REST framework:** mature, but ninja's typed schemas generate a
  more precise OpenAPI document for the SDK (ADR 0004).
