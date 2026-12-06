# 0362. Comment threads stay on the revision they discuss

- Status: Proposed
- Date: 2026-12-04
- Refines: [0018](0018-collaboration-and-assistant-outside-core.md),
  [0335](0335-a-notebook-entry-is-an-entity-and-its-requests-track-each-sample.md),
  [0343](0343-inspection-copies-use-the-packs-frozen-evidence.md)
- Roadmap: [62aa](../roadmap.md)

## Context

A review question and its answer belong to the revision the reviewer saw.
The record may change before the author replies, and a signature must still
verify over the same content. The discussion needs the record's permission
checks, audit history and inspection evidence.

## Decision

### Anchors and lifecycle

A thread belongs to a record and one of its numbered revisions. The author
supplies the revision they read. Within that snapshot a thread can name a
notebook block by its stable ID or a captured observation by its stored
identity. A standalone observation record uses the record anchor. The server
validates an anchor against the pinned snapshot. The anchor response includes
the original revision and position, and the current revision and position
where the same stable identity exists. If it disappeared or the current
position is inaccessible, the response says so. Position comes from the
snapshot's order, with no matching by content, label or row number.

A thread and its ordered messages are separate from entity revisions, drafts,
signatures and review state. Opening a thread stores its first message in the
same transaction. A reply inherits the pin even during a concurrent record
edit. Resolution and reopening serialize with replies. A resolved thread
accepts new replies after reopening. Readers with comment write access can
start discussions and reply. Authors can edit or tombstone their own
messages. A thread's author or a project manager can resolve or reopen it.
Mutations of existing messages or thread state compare the version the caller
read, following [ADR 0300](0300-a-change-is-made-from-the-revision-read.md).
Edits append versions. Deletion appends a tombstone with actor and time.
Ordinary reads and search show the current text or tombstone. History keeps
prior versions with their attribution under the same target checks. Comment
writes leave signed content, signature proofs and locking states untouched
([ADR 0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md)).

### Permissions and delivery

Every route uses the target's existing read rules, including scope, project
and revision visibility. A hidden target yields no thread, match, count,
notification details, comment export, inspection content or realtime payload.
Comment write access also checks the caller's write scope and the installation's
write restrictions. The target's content editing lock is independent of
discussion. Mentions use explicit person IDs and carry no permission grant.
The write response identifies selected people who cannot open the target.
Unknown and unavailable recipients share the same outcome.
Mention suggestions list active people who are members, directly or by team,
at Viewer or above of the target's linked projects that the caller can read.
They reveal no membership of a project the caller can't read. A suggestion is
a convenience, not a check: delivery still checks each recipient's access.

The existing notification service delivers accessible mentions by the
recipient's preferences ([ADR 0030](0030-tasks-live-updates-and-notifications.md),
[ADR 0129](0129-types-declare-their-notifications.md)). It rechecks access before
inbox reads, email delivery and the reply action. Notification and realtime
payloads carry no comment text. A mention links to the pinned thread, and a
reply uses the same permission and lifecycle rules as any other reply.
Each newly mentioned recipient is notified once per message, including across
edits and retries. Realtime invalidation follows existing record and inbox
visibility and makes readers refetch through the same API.

### Evidence and machine access

The transaction that changes a thread or message writes a record audit event
with the action, pin, IDs and actor. Comment prose stays in message history.
Inspection freezes the eligible thread and message history with the pack's
record selection and cutoff. The manifest and PDF render the same snapshot,
including edits, tombstones, and resolution history for the included pins.
The task and download check target access again. Ordinary exports that include
discussion use the same filters.

REST exposes thread reads, search and mutations. MCP tools call the REST
endpoints in-process under the caller's token
([ADR 0049](0049-mcp-tools-call-the-rest-api.md)). History and audit preserve
both the agent and the person who authorized it. Comment text uses the MCP
data fence for user-authored content.

The body is literal text with a maximum of 4,000 characters and at most 20
distinct mentions per message. Reads are paginated. Comment mutations use the
existing API rate limiter and a shared per-person comment write budget of 60
per minute across session and token requests. Inspection uses the existing
pack bounds and reports omissions through its completeness contract.

## Consequences

Discussing a locked record needs no new entity revision or signature.
Historical discussion stays readable when its anchor moves or disappears.
Each reader and delivery surface must use the target checks, and each
inspection copy must freeze both record and discussion evidence.

## Pull request slices

1. Revision-pinned record, notebook and observation threads, with lifecycle,
   audit events, limits and REST. Cover lost updates, visibility, signed
   content and replies concurrent with record revision writes.
2. Mentions, preference-based notification delivery, reply from a
   notification and realtime invalidation. Test recipients without access
   and access loss between a write and delivery.
3. Permission-filtered comment search, audit reads, export and frozen
   inspection evidence. Test hidden targets on every read surface and
   agreement between the manifest and PDF.
4. MCP reads, search and writes through REST. Test OAuth scopes, agent and
   person attribution, and parity with the API.
5. The web app: threads beside the record and beside each notebook block,
   their pins, mentions picked from the suggestions, replies from the inbox,
   discussion in the audit trail, and comment matches in search everything.
   Thread reads give the resolver, the message count and whether the caller
   may resolve, so the page needs no read per thread to show them.

Each pull request has a UI follow-up section with the response fields and
actions the web app needs.

## Amendment of 2026-12-06 — a mention names its record and quotes the comment

A mention's notification said only "You were mentioned in a comment", so its reader
couldn't tell which record or what was asked without opening it. It now names the record
by its ID and title and quotes the first 200 characters of the comment, as GitHub and
Slack do. The quote isn't copied into the notification: it's read from the message when
the inbox shows it or the email is sent, under the same access checks, so an edit shows
there and a deleted comment shows as deleted. Realtime payloads still carry no comment
text, and an installation that keeps details out of email (ADR 0030) sends none.
