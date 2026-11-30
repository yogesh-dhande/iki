# 0018. Collaboration and the in-app assistant stay out of core

- Status: Accepted (amended 2026-11-22: no assistant of Iki's own; amended 2026-11-30: comments and mentions are part of core)
- Date: 2026-11-09

## Context

Users will want comments, tags, notes, watching entities, and an assistant
inside the app. These features are valuable but not essential to Iki's
core job: typed entities, actions, and provenance. Every feature in core
must meet the M1 quality bar in security, accessibility and tests, and
core must stay small enough to secure well. Iki already has a plugin system
that can add types, UI and actions (ADR 0006).

## Decision

- **Comments and mentions are part of core** (amended 2026-11-30, see below).
  Tags and free-form notes are not; they're left to plugins.
- **Iki builds no assistant of its own,** in core or as a plugin. People
  bring the agent they already use, such as Claude, and connect it through
  the MCP server (ADR 0013). It acts with the same checks, approvals and
  attribution as the person it acts for (ADRs 0050, 0072). Iki's job is to
  make those tools and their answers good, not to compete with the agents.
- Core provides the hooks those plugins need:
  - **polymorphic refs** (a `ref` field to `core.Entity` can point at any
    entity type), so a comment can attach to anything;
  - **UI slots** on entity, run and project pages (ADR 0012);
  - a **notifications API** (in-app, email and signed webhooks) that
    plugins can call;
  - **triggers** (ADR 0011), so plugins can react to events.
- AI agents reach Iki through the MCP server (ADR 0013), which is in core.

## Consequences

- Positive: core stays focused and the M1 scope stays achievable at full
  quality.
- Positive: building these features as plugins proves that the extension
  hooks are good enough for real use.
- Positive: enterprises that do not want them, or want their own, can
  leave them out.
- Negative: M1 ships without comments or tags, and with no assistant inside
  the app; someone without an agent of their own has none.
- Negative: the hooks must be designed now, before their main consumers
  exist, so some may need revision later.

## Amendment, 2026-11-30: comments and mentions are part of core

Iki is becoming the lab's notebook (roadmap 62t–62ab), not only the records
beside another ELN. In a notebook, comments are part of review. When QA asks
why a value is out of range on an observation and the scientist answers, that
exchange belongs to the record of the review: it must say who wrote it and when,
stay pinned to the revision discussed, never edit signed content, and appear in
the record's audit trail and its inspection copy (62z). A comment must be
exactly as visible as what it's on. A plugin could only do this by reaching
into core's permissions, revision pinning, search, export and audit, or by
copying their rules, which is where leaks happen. Watching records and
notifications, listed above as collaboration, are already in core.

- Comments and mentions are core (roadmap 62aa): a thread on any record, an
  entry section or an observation, pinned to a revision, mentioning people who
  are notified, resolved and reopened.
- There is no setting to turn them off. A lab that doesn't want them doesn't
  use them; GitHub, Slack and Benchling don't offer one either.
- Tags and free-form notes stay outside core. The hooks above remain for
  plugins.
- The reasons for keeping core small still hold for everything else: a feature
  joins core only when its rules can't be kept right outside it.
