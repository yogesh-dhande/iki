# 0031. Signed webhooks, sent by the task runner and governed by Org Admins

- Status: Accepted
- Date: 2026-11-10
- Refines: [0025](0025-append-only-audit-log-and-database-roles.md),
  [0028](0028-oauth-authorization-server.md),
  [0030](0030-tasks-live-updates-and-notifications.md)

## Context

Labs connect Iki to the systems around it, such as an ELN, a LIMS, a data
catalog or a chat bot. Those systems want to hear when something changes.
Events cover projects, their members, teams, people, records and the
outcomes of runs and workflows ([ADR 0426](0426-run-events-and-batch-waits.md)).

Webhooks send data out of Iki. In regulated companies, someone has to be able
to say where that data goes, and stop it. The receivers are often inside the
company's own network, behind an internal CA. And a server that makes HTTP
requests to addresses its users type in is a classic way to reach things it
shouldn't (server-side request forgery, or SSRF).

## Decision

**We follow [Standard Webhooks](https://www.standardwebhooks.com/).**

- **Headers.** Each message carries `webhook-id`, `webhook-timestamp` and
  `webhook-signature`.
- **Signature.** It is `v1,` and the base64 HMAC-SHA256 of
  `id.timestamp.body`, under a 256-bit secret shown once as `whsec_…`.
- **Libraries.** Receivers verify with the standard's libraries, in most
  languages, rather than code of ours.
- **Body.** Each signed message contains `type`, `timestamp`, `payload_version`
  and `data`. The integer payload version starts at 1 and is independent of
  the signature prefix.
- **Redelivery.** Retries and manual redeliveries keep the original message
  ID and payload version. Receivers can drop duplicates by ID.

**Subscriptions choose their version.** A new subscription defaults to the
latest version. Its manager may choose a supported `payload_version` on
creation and move to any supported newer version by PATCH. The change
applies to future messages. A repeated PATCH for the same version leaves
the selection in place. Settings expose both
`payload_version` and `latest_payload_version`. An upgrade preserves each
subscription's choice. Within a release line, changes are additive. A new
version can ship only at a minor release. Keep the preceding version
available through the end of the first LTS line shipping its successor,
at least 24 months under ADR 0394.

**Builders define the contract.** Each builder selects its fields, including
nested objects. The same models supply the data schemas for the OpenAPI
`webhooks` section. The event catalog defaults to the latest version. A
`payload_version` query selects that version's events and their
`schema_ref` pointers into the same document. Receivers can plan upgrades
with `GET /api/v1/webhook-payload-versions`. Each supported version lists
its first Iki release, summary, changes since the preceding version and
any documentation link, deprecation date and sunset date.

**Receivers read details with their own access.** This decision supersedes
the notification rule in ADR 0035. Project and organization notifications
identify revisions and changed fields. Attribution uses the person's ID,
recorded name and agent where disclosed. Defined labels, states, counts,
measurements and server-written alerts can travel with the event.
Reasons, descriptions, field contents and email addresses stay in Iki.
Project and team edits list changed field names. For a movement the receiver
looks up `location_event` in the record's location history. For a bundle
it reads the import by `import`. Each lookup checks the receiver's token.

**Events come from the audit log.** Each audited change becomes an event in
the same transaction, by way of a listener on `audit.record()`. So a change
sends exactly the events it was audited with, and a rolled-back change sends
nothing. A new kind of change needs a builder before it reaches webhooks. The
catalog at `/api/v1/webhook-events` lists what each kind of webhook may
choose: project webhooks get their project's events, organization webhooks
get every event.

**Deliveries are tasks** (ADR 0030), one row per message.

- **Retries.** A failure is retried after 5 seconds, then 5 minutes,
  30 minutes, 2 hours, 5 hours, and 10 hours twice. That is 8 attempts over
  about a day.
- **Failing webhooks are turned off.** After 5 days of nothing but failures,
  Iki turns the webhook off and tells its managers. Events that happen while
  a webhook is off are not sent later.
- **What's recorded.** Each attempt records the status code, the error and
  the duration, never the response body. The first terminal result stands.
  The log keeps deliveries for 30 days after they settle (ADR 0435).
- **Queued retries keep their place.** Maintenance closes abandoned
  deliveries while writes are open, two days after the latest attempt
  or scheduled send, whichever comes later.
- **Managers can act on it.** They see each delivery's body and attempts,
  can send any delivery again, and can send a test message (`ping`).

**Sending is SSRF-safe**, the same way as fetching apps' metadata documents
(ADR 0028).

- **Addresses are checked once.** Iki resolves the host once, and refuses it
  unless every address is public. IPv4 addresses embedded in IPv6 ones are
  decoded and checked too.
- **It connects to what it checked.** Iki then connects to that checked
  address, with the real name for TLS (SNI) and `Host`. A DNS answer that
  changes between the check and the connection can't redirect it.
- **No redirects.** Each attempt has one 15-second deadline.
- **HTTPS only.** Certificates are verified. Plain `http://` is for
  development only (`IKI_WEBHOOK_ALLOW_HTTP`, refused while HTTPS is on).
- **Internal receivers are explicit.** Operators list them by network
  (`IKI_WEBHOOK_ALLOWED_NETWORKS`), and can add an internal CA
  (`IKI_WEBHOOK_CA_FILE`).
- **Only task runners send.** The chart's network policy lets only task
  runners reach receivers, on public addresses and port 443 by default.

**Who manages them follows GitHub.**

- **Who adds them.** Project Admins manage their project's webhooks. Org
  Admins manage the organization's.
- **Tokens need a scope.** A token needs the `webhooks` scope, like GitHub's
  `admin:*_hook`. The scope is never implied by `write`.
- **Secrets.** A secret is shown once, when it's made. It is stored encrypted
  with the other secrets (`IKI_ENCRYPTION_KEYS`). Rotating it signs with both
  the old and the new secret for 24 hours, so receivers switch without
  missing a message.
- **Archived projects.** Their webhooks can't be changed.

**Org Admins govern project webhooks.**

- **An inventory.** It lists every project's webhooks: the project, the
  host, the events, and who added it. It never shows the full address, which
  may carry the receiver's token, or the deliveries.
- **A switch.** Org Admins can turn any project webhook off, and only an Org
  Admin can turn it back on.
- **A policy.** It decides whether project Admins may add webhooks at all.
  With it off, project webhooks stop sending.
- **Everything is audited.** Adding, changing, deleting, rotating, turning
  off and redelivering are all in the audit log. The audit log records the
  host, not the address.

## Consequences

- Receivers verify with off-the-shelf libraries, and we don't invent a
  signature scheme.
- Webhooks can only say what the audit log says. That keeps them honest,
  but each new kind of change needs an event builder and a test.
- Delivery is at least once and in no guaranteed order. Receivers dedupe on
  `webhook-id` and order by `timestamp`, as the standard recommends.
- Internal receivers need an operator to allow their network, and their CA
  if it's private. A project Admin can't point Iki at the network on their
  own.
- The development cluster runs a receiver, and the end-to-end checks verify
  the signatures of what the task runner sent.
