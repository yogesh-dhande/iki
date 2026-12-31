# Connect a campus identity provider over SAML

Iki keeps one sign-in provider. To serve collaborators from several
institutions through a single provider, see [CILogon](cilogon-sign-in.md).
With the installer or operator bootstrap, start at the
[bootstrap file](#with-the-installer-or-operator-bootstrap). In the setup
wizard, start with the setup link from `iki-server setup_link --operator "$USER"`
and choose **SAML 2.0**. An existing installation uses
`iki-server setup_link --operator "$USER" --recover`.

## With the installer or operator bootstrap

The [installer](../installer.md#install) and
[operator bootstrap](../operator-bootstrap.md#organization-sign-in) read
these settings from the bootstrap file, with no setup wizard:

```json
{
  "protocol": "saml",
  "organization_name": "Example University genomics core",
  "time_zone": "America/New_York",
  "display_name": "Example University sign-in",
  "metadata_url": "https://idp.example.edu/idp/shibboleth",
  "admin_subject": "subject-id:<the administrator's subject ID, lowercased>"
}
```

- **Iki's addresses.** Campus IT registers Iki as
  [Ask campus IT to register Iki](#ask-campus-it-to-register-iki) describes.
  The entity ID and ACS are the same for every SAML installation, relative
  to its address: `/accounts/saml/sso/metadata/` and `/accounts/saml/sso/acs/`.
- **The metadata.** `metadata_url` is the campus IdP's metadata, or put the
  XML itself in `metadata_xml`. For a signed federation aggregate, also set
  `aggregate_entity_id` and `federation_certificate`, as
  [Trust the campus IdP metadata](#trust-the-campus-idp-metadata) describes.
- **The subject.** `admin_subject` is the first administrator's
  `subject-id` or `pairwise-id` as the IdP releases it to Iki's entity ID,
  or their persistent NameID if it releases neither. A `pairwise-id` is
  different for each service, so take the one released to Iki. With
  `shibmd:Scope` in the metadata, lowercase it and add the `subject-id:` or
  `pairwise-id:` prefix, as here. If setup refuses the sign-in, see
  [If setup refuses the administrator's sign-in](../operator-bootstrap.md#if-setup-refuses-the-administrators-sign-in).

To import new metadata later, recover sign-in as
[Recover sign-in](../installer.md#recover-sign-in) shows.

## Ask campus IT to register Iki

Send your identity team the service provider metadata URL displayed in the
wizard, `https://iki.example.edu/accounts/saml/sso/metadata/` for this
example. It is also the SP entity ID, and it works before setup is finished.
The metadata lists the HTTP-POST ACS at
`https://iki.example.edu/accounts/saml/sso/acs/` and requests a SAML subject
identifier. Your team should enable HTTP-Redirect requests from Iki,
sign the assertion using SHA-256 or stronger, and send an unencrypted
assertion. Iki starts all sign-ins.

If your lab registers the SP in a federation, ask its registrar whether it
qualifies for the **REFEDS Research and Scholarship (R&S)** entity category.
Provide the service description and the contacts the registrar requires. The
registrar approves use of the category and adds it to the federation metadata.
Ask for the subject identifier explicitly when the R&S bundle alone would
release only ePPN or a legacy identifier.
[REFEDS R&S FAQ](https://wiki.refeds.org/spaces/ENT/pages/1606212/Research%2Band%2BScholarship%2BFAQ)

| Ask campus IT to release                                  | How Iki uses it                                                             |
| --------------------------------------------------------- | --------------------------------------------------------------------------- |
| `subject-id` or `pairwise-id`                             | A permanent account key. Keep the same identifier type and value over time. |
| `mail`                                                    | The account’s email address. Required.                                      |
| `displayName`, or `givenName` and `sn`                    | The person’s name in Iki and on electronic signatures.                      |
| `eduPersonPrincipalName` and `eduPersonScopedAffiliation` | Optional. Iki validates the scopes. Neither field grants access.            |

An email alone does not connect a first sign-in to a provisioned account or
an imported placeholder. For SCIM reconciliation, map the selected immutable
ID to `externalId`, using Iki’s `subject-id:` or `pairwise-id:` prefix and
lowercase value. An explicit true `email_verified` attribute can also
establish ownership of a single released email address. A user whose institution
releases no email is directed to campus IT and can try again once it releases
`mail`. Keep the same persistent identifier when changing release policy.

## Trust the campus IdP metadata

- **Direct metadata.** Enter the campus metadata URL or paste the XML the
  campus provides. Ask campus IT to include its literal `shibmd:Scope`
  domains in the entity or IdP role descriptor.
- **Federation aggregate.** Enter the aggregate URL in **Metadata URL** and
  open **Use signed federation metadata**. Enter the campus IdP’s exact entity
  ID and paste the federation signing certificate, in PEM, from the federation
  operator’s trusted distribution channel. Iki verifies the aggregate’s
  signature and expiration, selects one IdP, and pins the IdP’s signing
  certificate and scopes. Its scope checks use the literal domains from the
  selected IdP’s metadata. If your federation publishes a signed per-entity
  Metadata Query (MDQ) URL, you can enter that URL and the same entity ID.
  Use the certificate published for the metadata endpoint you select.
  [InCommon MDQ documentation](https://incommon.org/federation/metadata/)

When campus IT changes the signing certificate or scopes, use the recovery
wizard to import the new metadata and prove sign-in again. Iki uses the pinned
settings between setup runs.

For signing, test that campus IT’s IdP honors `ForceAuthn` with an existing
IdP session and returns a current `AuthnInstant`. If the lab requires
second-factor evidence, have the IdP enforce MFA and return its agreed SAML
authentication context, such as the REFEDS MFA profile.
[Configure signing assurance](configure-signing-assurance.md)
