# 0403. An OAuth sign-in lasts the refresh lifetime, and an app is approved as people see it

- Status: Accepted
- Date: 2026-12-25
- Amends: [0028](0028-oauth-authorization-server.md)

## Context

ADR 0028 gives refresh tokens 30 days and rotates them on each use. The
toolkit measures those 30 days from the last access token, so a client that
refreshes at least monthly keeps its sign-in for ever. Without SCIM, a fresh
sign-in at the identity provider is the only way Iki learns that someone
left or lost access there. Browser sessions already end after 24 hours;
the CLI, SDK and MCP clients didn't.

ADR 0028 also says the consent page asks every time, and that a client
needs approval again when it changes where it sends people. The toolkit
reads an `approval_prompt=auto` query parameter that skips the page for a
client the person used recently, and a self-registered client could change
the name the consent page and **Settings → Apps** show without asking again.

## Decision

- **A sign-in's refresh tokens end when it is as old as the refresh
  lifetime** (`oauth.refreshTokenDays`, 30 days by default), however often
  its client refreshes. Iki keeps when each token family began, the
  authorization or device-flow sign-in that issued its first token, apart
  from the tokens themselves, so clearing rotated tokens doesn't make a
  family younger. A refresh after that answers `invalid_grant`, and the
  person signs in again through the consent page or the device flow, which
  takes a current sign-in at their identity provider. Delegations keep
  their own end date (ADR 0073).
- **The consent page shows on every authorization request.** Iki drops
  `approval_prompt` before the toolkit reads it.
- **A self-registered app is approved as people see it.** Changing its name
  or its redirect URIs needs an Org Admin's approval again. Every change to
  a self-registered app's registration is recorded as
  `oauth.client_registration_changed`, with each field's old and new value
  and the approval that follows. Deleting a registration is recorded as
  `oauth.client_registration_deleted`.

The CLI and the Python SDK already answer `invalid_grant` by forgetting the
stored sign-in and asking the person to run `iki.login()` again. MCP clients
start a new authorization, as the MCP authorization specification asks.
Iki's TypeScript SDK takes an access token from its caller and keeps no
refresh token.

## Consequences

- Positive: a person who has left keeps no OAuth access past one refresh
  lifetime, with or without SCIM.
- Positive: the consent page, its project choice and its unverified-app
  warning appear every time, as ADR 0028 promises.
- Positive: an Org Admin's approval names the app people actually see.
- Negative: people sign in to the CLI, SDK and MCP clients again every 30
  days, even while using them daily.
- Negative: an app that renames itself waits for an Org Admin again.

## Alternatives considered

- **Ending a refresh by the person's last browser sign-in:** someone who
  uses only the CLI would be signed out of it for not using the web app.
  The family's start is the sign-in that issued the token.
- **A separate, longer absolute lifetime:** a second setting for the same
  job; the refresh lifetime already says how long a sign-in may last.
