# 0124. Signing signs in again at the identity provider

- Status: Accepted. Amended for personal setup by [0357](0357-personal-setup-uses-a-passkey-for-one-owner.md).
- Date: 2026-11-18
- Refines: [0023](0023-sso-only-sign-in-and-setup-link-wizard.md),
  [0026](0026-saml-and-scim-provisioning.md)
- Accepted with [0126](0126-an-electronic-signature-is-bound-to-the-revision-it-signs.md),
  the signature it makes

## Context

21 CFR 11.200(a) wants each electronic signature to use at least two
distinct identification components, an ID and a password; a series of
signings in one continuous session may use only the password after the
first. Veeva Vault, Benchling and MasterControl ask for the password at each
signature. Iki keeps no passwords (ADR 0023): the organization's identity
provider signs people in, with whatever it requires (a password and a second
factor, a passkey). §11.300(d) wants attempts at unauthorized use detected
and reported at once to the organization's security unit.

A browser session isn't proof: it may be hours old, or someone else at an
unlocked screen. Asking Iki's own form for a password isn't possible, and
would be weaker than what the provider asks.

## Decision

**Every signature signs in again at the identity provider**, however
recently the person did. The organization's identity-provider configuration
in Iki says whether the provider decides what fresh sign-in needs or Iki also
requires verified second-factor evidence. An Org Admin changes the policy
in Admin → Sign-in and provisioning with a reason recorded in the audit log.
Setup saves the policy when the provider is enabled. A signing whose
provider or policy changed since it began must be started again.

- **OpenID Connect**: an authorization request with `prompt=login` and
  `max_age=0`, a fresh `state`, `nonce` and PKCE (S256) verifier, the
  person's email as `login_hint`. The ID token is
  checked as sign-in checks one (signature against the provider's keys, an
  allowed algorithm, issuer, audience, `azp`, expiry), then its `nonce` must
  be this request's, its `sub` the person's own account at the provider,
  and its `auth_time` present and no earlier than when they started signing
  (allowing a minute of clock skew). A provider that ignored `prompt=login`
  gives an old `auth_time`, and the signature fails.
- **SAML**: an AuthnRequest with `ForceAuthn="true"`. The response must answer it (`InResponseTo`), be signed
  as sign-in's are (ADR 0026), name the person, and its `AuthnInstant` must
  be no earlier than when they started signing.

When Iki requires a second factor, the provider's policy chooses the check:

- **OpenID Connect context** sends the configured values in `acr_values`
  and requires a signed ID token with one of those values as `acr`.
- **OpenID Connect methods** requests the `amr` ID token claim. The IdP must
  enforce MFA in its own policy. Iki requires either `mfa` or reported
  methods from two distinct factor types under RFC 8176.
- **Microsoft Entra ID** requests the configured Conditional Access context
  in the ID token's `acrs` via the `claims` parameter. The signed ID token
  must contain that context. The tenant binds the context to an MFA policy.
- **SAML context** sends `RequestedAuthnContext` with exact comparison and
  requires one of the configured `AuthnContextClassRef` values in the
  signed assertion.

Iki refuses and audits a signing when the required evidence is missing.
The signer can try again or ask an Org Admin to check the provider settings.
Both signing pages describe the configured check. The signed document stores
the check that passed alongside the provider's claims, including when Iki
checked fresh sign-in only. Older documents keep their original proof and
the API reports their assurance as unknown.

Regulated QC and signed flows of a procedure with
`annotations.signing_assurance: second_factor` require an MFA-configured
provider. Setup of these flows refuses weaker policies, and signing a record
already pinned to one also requires a second factor. A production deployment
check flags a provider without the requirement.

Both answer at the URLs sign-in already uses, so nothing more is registered
at the provider: Iki hands a callback to signing when its `state` (or
`RelayState`) is one of this session's signings, and to sign-in otherwise.
Signing in again signs nobody in and leaves the session as it was. What the
provider said (protocol, issuer, subject, when, `amr` or the authentication
context) goes into the signed document.

**A signing is short and bound to its session.** Starting one (`POST
/entities/{ref}/signatures`, with `If-Match` on the revision read) records
the record, revision, change, which signature, the reason and the
acknowledgment, for ten minutes, bound to a hash of the browser session; the
response says where to send the browser. Its answer is accepted once. Only
the web app, with a person's session, starts one: a token is refused.

**Failures are counted, reported and lock signing (§11.300(d)).** An answer
that doesn't prove the person signed in again (someone else's account, a
wrong `nonce`, an old `auth_time`, a bad signature) fails the signing, is in
the audit log, and tells Org Admins at once. Three within fifteen minutes
lock the person's signing, end their sessions and revoke their tokens, and
tell them and Org Admins; an Org Admin unlocks it in Settings → Signatures,
once they know who it was, and says so: the reason is in the audit log
(`signature.unlocked`). Nobody unlocks their own signing, since someone may
have been trying to sign as them, so another Org Admin does; and, as signing
is, unlocking is a person's act, signed in to Iki's web app: no token, app or
AI agent unlocks anyone's, whatever its scopes. Cancelling at the provider, or its own refusal to
sign someone in, fails the signing without counting.

## Consequences

- Each signature costs a round trip to the identity provider, as a password
  prompt costs one in other systems; providers keep the person signed in
  there, so it's often one sign-in screen.
- A provider must give `auth_time` (OIDC) or honour `ForceAuthn` (SAML).
  Keycloak, Okta and Entra ID do; one that doesn't can't be used for
  signing, and the signature says why.
- Operators configure the accepted evidence and verify that the IdP only issues
  it when the sign-in satisfies their multi-factor policy. See
  [Configure signing assurance](../guides/configure-signing-assurance.md).
