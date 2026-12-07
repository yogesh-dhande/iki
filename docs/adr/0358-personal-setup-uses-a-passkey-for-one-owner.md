# 0358. Personal setup uses a passkey for one owner

- Status: Accepted
- Date: 2026-12-03
- Amends [0023](0023-sso-only-sign-in-and-setup-link-wizard.md) and
  [0124](0124-signing-signs-in-again-at-the-identity-provider.md) for personal setup.

## Context

Someone keeping their own lab records can administer Iki without running an
identity provider. They can later bring the same installation into a lab that
uses OIDC or SAML. The owner’s records and the people named in the audit
history must survive the change.

## Decision

The operator chooses the personal profile on an empty deployment. It
reserves initial setup for an invitation to one named administrator. The
organization profile continues to use OIDC or SAML for people’s sign-in.
An installation on which organization setup has started keeps that choice.

The bootstrap command writes a 30-minute invitation code to a new private
file. Iki stores a keyed digest under its deployment secret and binds the
grant to the recorded public origin and intended administrator. During
enrollment, the passkey must be discoverable and require user verification.
Iki verifies a separate assertion from the new credential before creating
the account, granting Org Admin, consuming the invitation, and recording
setup in the same transaction. An operator can replace an unused invitation
to recover from interruption or expiry. Completed setup disables initial
bootstrap. Subsequent sign-ins verify a discoverable assertion for the same
owner. There is no password or public enrollment path.

Each challenge expires after five minutes and is bound to the browser
session and its purpose. Postgres holds the state across process restarts
and idle activation. WebAuthn proof, the HTTP request, and the configured
public URL must agree on the exact origin. The RP ID is the public
hostname. Localhost HTTP is permitted for development. Iki stores the
credential's public key, counter, and backup eligibility. Private keys and
invitation codes stay out of URLs, audit data, and application logs.

For signing, use a fresh WebAuthn assertion with user verification
required, scoped to the owner's current session and the specific pending
signature. The signature proof records WebAuthn, the origin, the owner’s
user ID, and user verification. The record revision, signature authority,
acknowledgment, certification, and failed-attempt checks still apply. The OIDC and SAML
signing assurance settings continue to govern organization deployments.
Procedures that require evidence of a second factor still require a
provider that supplies that evidence.

An operator can stage a one-way switch to organization sign-in for a
specific OIDC or SAML subject. The existing owner keeps signing in with
their passkey until the staged subject completes verified SSO. That
callback links the provider identity to the existing owner’s user ID,
enables the provider, changes the profile, revokes personal browser
sessions, and removes the passkey. The switch preserves records, roles,
past signatures, and audit history. Iki checks the subject declared by the
operator and refuses an identity or email already owned by another
account.

## Consequences

Use a stable public hostname and a passkey the owner can recover through
their authenticator. If the owner loses access to the only enrolled
credential after setup, the operator can restore access by staging the
switch to SSO. Reissuing an initial invitation is available only before
setup completes. If signing is locked after failed reauthentication, the
rule requiring a different Org Admin to unlock it still applies. Switching
to SSO lets the operator arrange another Org Admin for that purpose.

Chromium's browser test uses its virtual authenticator to exercise native
WebAuthn APIs. Firefox and WebKit exercise the enrollment page and real
server verification with software responses injected at the credentials API.
Those runs cover keyboard access, accessible names, screen reader status
messages, and cancellation. Native Firefox and Safari authenticator
prompts and platform credential storage are outside that automated coverage.

## Amendment: the owner's reset on the machine (2026-12-06)

An owner who loses their only passkey can also recover through the
installation itself. `iki-server owner_link` issues a single-use invitation.
It uses the same keyed digest, origin binding and 30-minute expiry as the
initial one, and it is written to a new private file. Before setup, it
replaces the unused initial invitation. After setup, it invites the existing
owner to replace their passkey. The owner enrolls a new discoverable,
user-verified passkey and proves it with an assertion. In the same
transaction, Iki removes the old passkey, ends the owner's other sessions,
consumes the invitation and records `setup.owner_passkey_replaced`. Issuing
the invitation is recorded as `setup.owner_reset_invited`.

The one-machine installer runs this command as `install.py owner-reset`. That
needs root on the machine, so the right to recover access stays with whoever
administers the machine, as with the initial invitation. Invitations reach
the owner as a link whose code is in the URL fragment
([ADR 0360](0360-a-signed-installer-runs-iki-on-one-machine.md)). Browsers
don't send the fragment, so the code stays out of request URLs and logs.
