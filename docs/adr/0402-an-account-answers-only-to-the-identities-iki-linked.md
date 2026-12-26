# 0402. An account answers only to the identities Iki linked to it

- Status: Accepted
- Date: 2026-12-25
- Amends: [0151](0151-a-first-sign-in-links-by-what-the-provider-vouches-for.md),
  [0346](0346-academic-sign-in-trusts-scoped-permanent-subjects.md)
- Refines: [0023](0023-sso-only-sign-in-and-setup-link-wizard.md),
  [0026](0026-saml-and-scim-provisioning.md)

## Context

An Iki account is keyed by the identity provider's subject (ADR 0023), and
the audit trail and signatures name the person behind it. That holds only
if every identity that can sign in as an account got there through one of
Iki's own links: the first sign-in that created the account, the link to a
provisioned account or placeholder by what the provider vouches for
(ADR 0151, ADR 0382), or setup.

Three paths sat beside those links:

- **The sign-in library's other processes.** Besides signing in, allauth's
  provider callback can add a second identity to the signed-in account
  (`process=connect`), or redirect without signing in. Iki has no page for
  either.
- **SCIM taking over an existing account.** ADR 0026 lets SCIM adopt the
  account of someone who signed in before SCIM was on, matched by address.
  ADR 0151 stopped a sign-in from linking by an address the provider never
  verified, but provisioning matched an existing account's address however
  that address got there.
- **CILogon's many providers.** CILogon brokers thousands of upstream
  providers, Google, GitHub and ORCID among them, behind one issuer. ADR
  0346 treats its `idp` claim as context only, so anyone CILogon can
  authenticate got an account.

## Decision

- **A provider's callback only signs people in.** A sign-in whose process is
  anything but `login` is refused, with a page saying to sign out first and
  sign in with the other account, and recorded as
  `user.sign_in_refused` with reason `sign_in_only`. An identity added to an
  account any other way than a sign-in through these checks (the Django
  admin, a shell, a migration) is recorded as `user.identity_added`, with
  the provider and the subject.
- **SCIM takes over an existing account only when the provider vouches it is
  the person's.** Either the account's address is one the enabled provider
  verified (`email_verified_by`, ADR 0382), or the identity the account signs
  in with is the provider's ID for the person, sent as `externalId` (the same
  IDs ADR 0151's first rule reads). Otherwise SCIM answers `409 uniqueness`
  with what to do, changes nothing, and records `user.provisioning_refused`
  with reason `not_vouched`. Placeholders are claimed as ADR 0382 says.
- **CILogon admits only who the lab names.** Setup asks for at least one
  upstream provider ID, as CILogon sends it in `idp` (such as
  `https://idp.example.edu/idp/shibboleth`), or email domain. There's no
  default that admits everyone. A sign-in is admitted when its `idp` is
  listed, or its address is at a listed domain and CILogon's ID token
  verifies that address. Anyone else sees a page that names no institution
  and asks them to contact an Iki administrator, and the refusal is recorded
  with reason `cilogon_not_allowed`. This replaces ADR 0346's open admission;
  the rest of ADR 0346 stands, and `idp` still grants no roles. Operator
  bootstrap takes the same list as `cilogon_allowed`.

Sign-in is the same on every cloud and on a one-machine installation; none
of this depends on where Iki runs.

## Consequences

- Positive: the identities that sign in as an account are the ones its
  audit trail shows linked, so attribution and signatures name one person.
- Positive: an address someone typed in at a provider that doesn't verify
  addresses gets them nobody else's account, by sign-in or by provisioning.
- Positive: a CILogon deployment is open to the institutions the lab chose,
  without CILogon's paid server-side restriction.
- Negative: someone who signed in before SCIM, through a provider that
  didn't verify their address, isn't taken over until IT sends their
  provider ID as `externalId` or they sign in once with a verified address.
- Negative: a lab adding a CILogon collaborator from a new institution first
  adds that institution, or the collaborator's email domain, in setup.

## Alternatives considered

- **Requiring a fresh sign-in to connect a second identity:** Iki has no
  use for several identities on one account, and a second one splits which
  identity signs records.
- **Refusing to adopt any existing account:** loses the history of people
  who used Iki before SCIM, which ADR 0026 keeps on purpose.
- **A CILogon allowlist that defaults to everyone:** the safe setting has
  to be the one a lab gets without thinking about it.
