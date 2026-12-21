# 0382. People move by what their identity provider vouched for

- Status: Accepted
- Date: 2026-12-11
- Refines: [0096](0096-bundles-carry-entities-between-deployments-with-their-history.md),
  [0378](0378-a-whole-project-moves-in-its-bundle-with-its-history.md),
  [0151](0151-a-first-sign-in-links-by-what-the-provider-vouches-for.md)
- Builds on: [0358](0358-personal-setup-uses-a-passkey-for-one-owner.md),
  [0360](0360-a-signed-installer-runs-iki-on-one-machine.md)

## Context

Roadmap row 62am moves a one-machine install's work, or a small server's, to
a larger deployment. The larger deployment signs people in through an
identity provider: Okta, Microsoft Entra ID, Google or Keycloak, over
OpenID Connect or SAML, usually provisioned over SCIM.

A bundle (ADR 0096) names everyone its records name in `people.ndjson`.
Each line has an ID, a kind, an email address and a name. The importing
deployment matched each person by email. Anyone it couldn't match became a
placeholder, and the first person to sign in with that address took the
placeholder over.

Matching by address is wrong in three ways once people move between
identity providers:

- **A personal install's owner typed their address** (ADR 0358). Nobody
  verified it. If a postdoc typed her institute address on her laptop,
  matching it would be right. If she typed a colleague's, matching would
  hand the colleague her records. Worse, the colleague's own signature on
  those records would then appear to be theirs.
- **The same person often has a different address on the target.** The
  postdoc used `priya.sharma@gmail.example.com` on her laptop, and the
  institute's Okta knows her as `p.sharma@institute.example.org`. Matching
  by address can't find her.
- **The address isn't the identity.** ADR 0151 already links a first
  sign-in only by what the provider vouches for, strongest first: the
  immutable ID it gave the person, then the SAML subject, then an address
  it verified. An import that matched by any address was weaker than
  signing in.

Precedent:

- **GitHub Enterprise Importer** makes mannequins for authors with no
  account on the target. An admin reclaims each mannequin for a real user,
  by hand or with a CSV mapping file. Reclaiming re-attributes the
  mannequin's contributions. It never edits what was recorded.
- **GitLab's project import** maps members by a _confirmed_ email only.
  Since GitLab 17, unmatched contributions go to placeholder users, which
  an owner reassigns with a CSV, and each assignee has to accept.
- **Part 11 practice:** a signature's manifestation (name, date, time and
  meaning) is part of the signed record (§11.50, §11.70). A migration that
  changes the signed record breaks the link between signature and record.

## Decision

The coordinator's decision for 62am, "C1+C2, people":

> People links map by verified email or placeholders (SSO/SCIM claim) plus
> an optional reviewed email-mapping file. Signatures and recorded
> attribution facts are never rewritten.

### What the bundle says about each person

A `people.ndjson` line gains three optional fields in `bundle/v1`:

- **`email_verified_by`**: the provider (`issuer` and `protocol`) that
  vouched for the person's address. It did this by verifying the address at
  their last sign-in, or by provisioning it over SCIM. When this field is
  absent, nobody vouched for the address.
- **`email_typed`**: the person is a personal install's passkey owner, who
  typed the address. Nobody verified it.
- **`identities`**: the IDs that providers gave the person, by issuer. An
  ID can be the subject the person signs in with (OpenID Connect's `sub`, or
  the SAML subject), Entra's object ID (lowercase, in the tenant the issuer
  names), SCIM's `externalId`, or SCIM's `userName`.

A line written before these fields existed counts as unverified, so older
bundles still read. Service accounts carry none of these fields.

A placeholder exported again passes on what its own source vouched for.
The export says what that source knew about the person, not what this
deployment knows.

To know this, a deployment now records who vouches for each account's
address (`User.email_verified_by`):

- the provider that verified the address at the person's last sign-in;
- or the enabled provider, when SCIM provisioned or changed the address.

A sign-in that doesn't verify a changed address clears it.

### The import plan's ladder

Each person in the plan is matched by the strongest rule that names exactly
one account. The ladder mirrors `accounts/linking.py`:

1. **`here`**: the bundle is from this deployment and signed with its own
   key, so the person's ID is an account in this database.
   **`imported`**: an earlier applied import from the same deployment named
   this person, so they are whoever that import made them. Together these
   make importing again idempotent, because a placeholder is reused rather
   than duplicated.
2. **`external_id`**: an ID that the same provider (the same issuer) gave
   them is someone's here. That could be a sign-in subject, an Entra object
   ID, a SCIM `externalId` from the enabled provider, or a placeholder's
   source ID. A deactivated account matches too, because an ID is never
   reused.
3. **`user_name`**: their sign-in name at the provider this deployment
   uses is an active person's SCIM `userName`.
4. **`email`**: both providers verified the address. The source's provider
   verified it there, and it belongs to an active person here whose own
   address a provider here vouched for. It can also match a placeholder
   whose address is claimable, as described under claiming below.
5. **`mapping`**: the reviewed mapping confirms a matching address, or names
   the address that can claim a placeholder.
6. Otherwise the person becomes a **placeholder**.

**An unverified address never matches on its own.** A personal install's
owner, or anyone whose source didn't verify their address, may have the
same address as someone here. The plan shows that account as a _suggested_
match and explains why it didn't match (for example, "typed on a personal
install and never verified"). The admin confirms the match by adding it to
the mapping.

The same applies when the source verified the address but this deployment
hasn't verified the account's address.

**Ambiguity links nobody.** If two accounts answer to one rule, no rule
below it is tried and the plan says so, as linking does. Only the mapping
can name the person then, because an admin reviewed it: it confirms an
account with their address, or says which address can claim their
placeholder. Name rules (`user_name`, `email`) never match a deactivated
account, because a deactivated person's address or name may now be a
colleague's.

A service account matches the service account with the same address. Its
address is generated, so only the same account can have it. A service
account can't be mapped.

Each plan row keeps:

- the rule that matched (`matched_by`);
- why, in words;
- the suggested account, if any;
- for a placeholder, the address that claims it (`claimable_by`).

The reviewed-plan comparison covers all of these, so a change since the
admin reviewed the plan stops the apply (ADR 0096).

### The email mapping

An admin uploads an optional mapping to a planned import:
`PUT /imports/{id}/people-mapping`. The mapping is a CSV whose header names
a `source` and a `target` column. Any other columns, such as a note, are
ignored.

- A **source** is an email address from the bundle, or a person's ID in the
  bundle when two people in the bundle share an address.
- A **target** is the person's email address here.

The format follows GitHub's and GitLab's reassignment CSVs, so an admin
can prepare it in a spreadsheet.

The server reads the file before it changes anything. It refuses (422,
naming the line) a file that:

- isn't CSV;
- has no `source` and `target` header;
- has a line without a source or a target;
- has a source that is neither an address nor an ID;
- has a target that isn't an address;
- has more than 10,000 lines;
- is larger than 1 MB.

Uploading the mapping, or deleting it (`DELETE`), plans the import again.
The new plan has a new `planned_at`, so a plan reviewed before the change
can't be applied.

The new plan validates each line against the bundle and this deployment.
Each of the following is a problem that keeps the import from being
applied, so the admin's review stays explicit:

- the source is nobody in the bundle;
- the source matches more than one person in the bundle;
- the source is named twice;
- the source is a service account;
- the target is a deactivated account, a placeholder or a service
  account;
- two of the bundle's people would be the same account, or would claim the
  same address;
- the line contradicts a stronger rule. If a person's provider ID says
  they're Ana here, the mapping can't make them Ben.

A reviewed mapping can confirm an existing account when its address
matches the source person's address. For a different address or a new
account, the import keeps the person's records and signatures under a
placeholder. The mapping names its claim address. Claiming still requires
the evidence below. While that address belongs to another account, the two
stay separate, and the address can't claim the placeholder. Someone new here
who signs in or is provisioned with an ID the source knew them by can, if
this deployment's provider gave it. The plan says so when they can.

The plan says what each line did. The mapping is kept with the import:
its entries, who gave it, when, and the file's name. Uploading it is audited
(`bundle.import_people_mapped`, with its entries). The applied import's
`bundle.imported` event records the mapping and each person it mapped.

### Placeholders, and claiming them across providers

A placeholder keeps what its source said about the person
(`User.imported_identity`):

- the deployment it came from and the person's ID there;
- their address there;
- `email_verified_by`, `email_typed` and `identities`;
- `claimable_by`, the address whose verified owner may take it over.

`claimable_by` is the person's own address if the source verified it, or
the target the mapping names. Otherwise it is empty.

The placeholder's account address is its `claimable_by` address, if no
account here has it. Otherwise it is a made-up address under
`placeholders.iki.invalid` (RFC 2606). An address nobody vouched for
therefore never blocks its real owner from signing in, and never lets them
claim the placeholder. The API shows a placeholder by its address there
(`UserOut.email`), so nobody reads the made-up one.

When someone signs in for the first time, or SCIM provisions them, a
placeholder is claimed by the same ladder (`linking.placeholder_for`):

1. An ID that the signing-in provider gives them (`sub`, Entra's object ID,
   or the SAML subject; for SCIM, `externalId`) is in the placeholder's
   identities under the same issuer.
2. The provider verified their address and it is the placeholder's
   `claimable_by`. An address SCIM provisions counts as verified.

An unverified address claims nothing. If two placeholders answer to the
same rule, neither is claimed. While SCIM is on, only provisioning claims a
placeholder, as before. `user.placeholder_claimed` now records which rule
linked (`matched_by`).

### Attribution is never rewritten

Mapping and claiming decide which account the imported rows point to. They
never change what was recorded. The following keep the bundle's values:

- revisions' authors as the bundle names them (`ImportPerson` keeps each
  person's name and address there);
- signatures, with their signed documents, meanings, signer IDs and times;
- the source's audit events (`ImportedEvent`, with their actors'
  addresses there);
- comment versions.

Claiming makes the placeholder's own row the person's account. Their
address and name then follow their provider, as every account's do, but no
imported row is updated.

The mapping decides which account a person's rows point to **before** they
are written. A signature's read-through therefore records the account here
in its vouched `ids` change (ADR 0148), as for any match. The signed
document itself is never edited. Tests show that a signature still verifies
in two cases:

- it was imported under a placeholder that a different-address account
  later claims;
- it was imported under a mapped account.

### A personal install moves to a server

The laptop owner's line has `email_typed`, so they never match by address.
What the mapping says decides whose their records are here:

- If they typed the address their account here has, the mapping can confirm
  it. Their records point to that account.
- The mapping can name a different address that has no account yet. Their
  placeholder becomes that address's, and the person claims it when they
  first sign in with the address verified, or when SCIM provisions them.
- If the different address already has an account here, the two stay
  separate. A placeholder keeps their records and signatures, and the
  address can't claim it while it belongs to that account.
- With no mapping, they land as a placeholder that nothing claims by
  address. The admin should name them in the mapping before applying the
  import.

## Consequences

- An import is never weaker than signing in. A typed address can't
  attribute someone's records, or their signatures, to someone else.
- A person who changed address or provider between deployments keeps their
  records:
  - by their ID at the same provider;
  - or by one reviewed CSV line that names the address that can claim
    their placeholder.

  Every decision is in the plan with its reason, and in the audit log.

- Everyone the bundle names whom no provider vouched for needs a mapping
  line, or stays a placeholder. That is more review than matching by
  address, and it is deliberate.
- **A placeholder is never merged into another account.** Signatures and
  audit rows are append-only (ADR 0126, ADR 0378): their signer and actor
  stay the placeholder's row, which is why claiming turns that row into the
  person's account.

  This is a limit for some re-imports. An earlier import may have made a
  placeholder for someone who already has an account here. A later import's
  mapping then can't move that placeholder's records to the account, and
  the plan says so. The mapping can still name an address with no account
  yet, and that address claims the placeholder.

  Re-attributing an applied import's placeholder to an existing account
  would need its own reviewed, audited, append-only reassignment record. No
  slice is planned for it.

- The plan, its people page and the import's page show each person's rule,
  reason and suggestion. The import's page takes the mapping as a CSV
  upload. It says which address each placeholder is reserved for. Once
  someone claims a placeholder the mapping named, the page says it was
  claimed since: the mapping never confirmed that account. The reason the
  plan gave is then shown as what was planned.
