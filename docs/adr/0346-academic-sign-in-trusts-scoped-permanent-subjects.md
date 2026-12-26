# 0346. Academic sign-in trusts scoped permanent subjects

- Status: Accepted
- Amended by [0407](0407-an-account-answers-only-to-the-identities-iki-linked.md): CILogon
  admits only the upstream providers and email domains the lab names
- Date: 2026-12-02
- Refines: [0023](0023-sso-only-sign-in-and-setup-link-wizard.md),
  [0026](0026-saml-and-scim-provisioning.md),
  [0124](0124-signing-signs-in-again-at-the-identity-provider.md),
  [0151](0151-a-first-sign-in-links-by-what-the-provider-vouches-for.md)

## Context

University SAML assertions often carry several identifiers. A university may
reassign `eduPersonPrincipalName` (ePPN) to another person. An opaque
pairwise identifier can survive an email or name change, and some privacy
profiles send a permanent subject without releasing an email.

A research federation can vouch for which domains an institution is allowed to
use. A federation aggregate is a snapshot of many providers, but the lab’s
administrator chooses one IdP. CILogon exposes many upstream providers through
one OIDC issuer.

## Decision

- **Campus SAML accounts follow a permanent subject.** Prefer `subject-id`
  when both identifiers are present and use `pairwise-id` when it is the
  only identifier. They are single-valued and compared case-insensitively
  within separate namespaces under the one configured issuer. SCIM can link
  by this immutable ID as `externalId`. Existing installations with a
  legacy NameID mapping must reconcile affected accounts explicitly when
  moving to this mapping. EPPN, affiliation and academic NameID are never
  account keys or reconciliation hints. Signing checks the same subject
  mapping as sign-in.
- **The selected IdP vouches only for its own scopes.** Pin literal
  `shibmd:Scope` declarations in the IdP’s entity or SSO role metadata.
  Compare scopes exactly as the subject-identifier specification requires
  and refuse a sign-in with an out-of-scope subject, ePPN or scoped
  affiliation. Regex scopes are ignored. A provider with scopes must send
  at least one permanent subject. A federation import requires a literal
  scope. Affiliation never grants roles.
- **Mail and names are profile fields.** Prefer `displayName`, falling back
  to `givenName` and `sn`. For first-sign-in linking by address, academic
  SAML requires an explicit true `email_verified` attribute for a single
  released email. Setup and recovery retain the existing grant rule from
  ADR 0151. Without mail, show the campus IT instructions and create no
  account. Iki needs a unique email for accounts and notifications.
- **Federation metadata is checked during setup.** Verify the signature
  covering the unexpired aggregate or per-entity metadata using the explicit federation
  signing certificate, then select exactly one entity ID. Pin that IdP’s
  assertion signing certificate, redirect endpoint and scopes. Operator
  recovery is needed to change those settings. The SP registration metadata
  is public before setup and asks for a permanent subject.
- **For CILogon, the OIDC issuer and `sub` identify the person.** Iki
  requests the broker’s user-info scope and checks that the ID token and
  UserInfo agree on the subject. `idp`, `eppn`, `eptid` and `affiliation`
  carry context only. CILogon can link by `sub` as SCIM `externalId` or
  by an email the ID token explicitly verifies. The standard OIDC signing
  checks apply, including a current `auth_time`.

## Consequences

Campus operators keep the release of a permanent identifier stable as people
change names and addresses. Changing the identifier type requires explicit
account reconciliation. The lab can bring collaborators in through CILogon
by choosing it as its sign-in provider.

[OASIS SAML subject identifier and scope profile](https://docs.oasis-open.org/security/saml-subject-id-attr/v1.0/cs01/saml-subject-id-attr-v1.0-cs01.html) ·
[CILogon’s OIDC claims](https://sites.google.com/a/cilogon.org/www/oidc)
