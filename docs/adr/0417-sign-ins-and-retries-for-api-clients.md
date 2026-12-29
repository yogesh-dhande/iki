# 0417. Sign-ins and retries for API clients

- Status: Accepted
- Amended by [0422](0422-the-sdks-and-cli-ship-with-the-api.md)
  and [0432](0432-keyed-submissions-are-sent-again-under-their-key.md)
- Date: 2026-12-27
- Amends [0027](0027-rest-api-conventions-and-service-accounts.md)
  and [0051](0051-the-python-sdk.md)

## Context

A pipeline can run for longer than its access token lasts. An hour into a
job, a new token must represent the same account with the same requested
scopes. A connection can also fail after a change has reached Iki. The
caller needs to distinguish that uncertainty from a refusal with a known
time to retry.

## Decision

The Python SDK and CLI share one device sign-in per deployment. The OS
keyring holds the tokens where available. The private file and renewal lock
follow ADR 0051. The CLI offers `iki login`, `iki whoami` and `iki logout`.

The Python SDK and the TypeScript SDK in server programs accept
`IKI_CLIENT_ID`, `IKI_CLIENT_SECRET` and `IKI_ISSUER`. Iki issues tokens at
its own origin. A configured `IKI_URL` can supply that origin. A program
can supply the same settings directly. The SDK sends the credential to
`/oauth/token/` with HTTP Basic authentication and the client credentials
grant. It can request a subset of the credential's scopes. The credential
and token stay in memory. A delegated upload still exchanges its delegation
so the work records the person it represents (ADR 0073).

Concurrent requests share the grant. The SDK renews it before expiry by
the shorter of one minute and a tenth of the issued lifetime. A 401 allows
one renewal and one resend with the same submission key. This also applies
to a person's renewable sign-in. A caller supplying a fixed bearer token
owns its replacement.

The Python SDK allows four waits per API call, shared by 429 responses
and, for GET and HEAD, 503 responses and transport failures. Renewal has
its own allowance. A requested wait over a minute returns the refusal to
the caller immediately. A transport failure on a write or an exhausted
read raises `iki.Unreachable`. A change may have committed, so a caller
repeating a submission keeps its key (ADR 0414).

Each authenticated MCP request costs one request against the account's
bearer allowance. Each internal API call checks the token, scope and
permissions again. The server marks these calls in the ASGI scope after
charging the outer request. An outer 429 carries HTTP `Retry-After`. For
an inner refusal with this header, the tool gives the delay in text and
includes the problem with `retry_after` in `_meta["org.ikisci/problem"]`.
The SDK errors carry the delay in seconds as Python `retry_after` and
TypeScript `retryAfter`.

## Consequences

Long jobs can use ordinary short-lived access tokens. Revoking a credential
ends its access. One tool can read several pages for one charge, so the
number of internal reads can exceed the number of requests counted.
