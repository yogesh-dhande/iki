# 0387. Projects enable notifications from type extensions

- Status: Proposed
- Date: 2026-12-12
- Amends: [0129](0129-types-declare-their-notifications.md)
- Follows: [0312](0312-triggers-and-notifications-select-events-the-same-way.md) and
  [0383](0383-plugin-contracts-keep-their-meaning-across-releases.md)

## Context

A plugin can add fields and guards to another plugin's type. Labs also
need to tell their own staff about changes to those records. Installing a
plugin that declares such a notification should leave delivery under each
project's control.

## Decision

An `EntityTypeExtension` may declare `notifications` with the same names
and declaration shape an `EntityType` uses. The compiler qualifies each
extension notification's name with its declaring plugin, as it does lab
roles. For example, the extension's local name `needs_review` from
`acme/qa` on `iki/samples.ReviewedSample` has the notification kind
`iki/samples.ReviewedSample.acme/qa.needs_review`. The type and its
subtypes use that same kind. An extension's field references follow the
existing field naming and resolution rules.

Every extension notification starts off in each project. A project Admin
can see its declaring plugin, target type, event and recipients in the
project's notification policy and enable or disable that kind. The
project records and audits each change. For a request event the policy is
the receiving project's policy for `received` and the asking project's
policy for `released`, matching where the notification is sent.

Enabled notifications use the type notification machinery, including
recipient access checks, individual preferences, folding and email
redaction. A declaration may mark a notification required for recipients
once the project enables it. Disabling a kind stops new deliveries and
prevents an email worker from sending it while it is off. Delivered inbox
entries and their audit history remain subject to the existing access
rules.

This is an additive v1 declaration. Older compiled extensions without
notifications read as having none. Type-owned kinds keep their names,
delivery defaults and stored preferences. The project policy records the
stable kind keys, so one plugin's declaration cannot enable a different
plugin's notification. A detached extension stops sending while the
policy keeps the project's choices.

## Consequences

- Adding a plugin to a deployment gives project Admins an option in
  Settings. Enabling it in one project leaves every other project's
  policy independent.
- Notification kinds and delivery policy are application data. Every
  deployment uses the same implementation.
