# Connect CILogon

CILogon lets a lab use one OpenID Connect provider for people at InCommon
and eduGAIN institutions, and for people signing in with accounts such as
ORCID and Google. Choose it when the deployment needs collaborators from
multiple institutions.

## With the installer or operator bootstrap

The [installer](../installer.md#install) and
[operator bootstrap](../operator-bootstrap.md#organization-sign-in) read
these settings from the bootstrap file, with no setup wizard:

```json
{
  "protocol": "oidc",
  "organization_name": "Example Lab",
  "time_zone": "America/Chicago",
  "display_name": "CILogon",
  "issuer": "https://cilogon.org",
  "provider_id": "cilogon",
  "client_id": "<the CILogon client ID>",
  "client_secret": "<from your secret store>",
  "cilogon_allowed": "https://idp.example.edu/idp/shibboleth, example.edu",
  "admin_subject": "<the administrator's CILogon sub>"
}
```

- **The callback.** Register the client as the next section describes. Its
  callback URL ends in the `provider_id`:
  `https://iki.example.edu/accounts/oidc/cilogon/login/callback/` for this
  file. A different `provider_id` needs a different callback, and CILogon
  refuses a sign-in whose callback doesn't match exactly.
- **Who can sign in.** `cilogon_allowed` lists the institutions and email
  domains, separated by commas, as
  [Choose which institutions can sign in](#choose-which-institutions-can-sign-in)
  describes.
- **The subject.** `admin_subject` is the first administrator's CILogon
  `sub`, such as `http://cilogon.org/serverA/users/1234567`. CILogon gives a
  person a different one for each institution or account they sign in
  with, so take the one for the institution they'll use. Signed in at
  [cilogon.org](https://cilogon.org/), they can read it among their user
  attributes, as their CILogon user identifier. If setup refuses the
  sign-in, see
  [If setup refuses the administrator's sign-in](../operator-bootstrap.md#if-setup-refuses-the-administrators-sign-in).

To add an institution later, recover sign-in as
[Recover sign-in](../installer.md#recover-sign-in) shows.

## Register an OIDC client

In the setup wizard, choose **OpenID Connect** and select **Connect
CILogon**, then copy the displayed redirect URI. With a bootstrap file, use
the callback above. Use the
[CILogon client registration form](https://cilogon.org/oauth2/register) for
the basic service or your CILogon Registry’s **OIDC Clients** page if you
have a subscription.

| Registration field     | Enter                                                                                                                                                                                     |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Client name            | `Iki – <lab or institution name>`, for example `Iki – Example Lab`.                                                                                                                       |
| Contact email          | The address of the person or team that manages your Iki installation.                                                                                                                     |
| Home URL               | Your Iki home page, for example `https://iki.example.edu/`.                                                                                                                               |
| Client type            | **Confidential**.                                                                                                                                                                         |
| Callback URLs          | The exact URI shown by Iki, including the trailing slash. For a new production installation at the example domain, enter `https://iki.example.edu/accounts/oidc/cilogon/login/callback/`. |
| Scopes                 | `openid`, `email`, `profile`, `org.cilogon.userinfo`.                                                                                                                                     |
| Refresh token lifetime | Leave disabled. Iki exchanges an authorization code at each sign-in.                                                                                                                      |

For a newly configured dev cluster, the exact callback is
`http://localhost:8000/accounts/oidc/cilogon/login/callback/`. CILogon
integrations document HTTP callbacks on `localhost`, so use that host for
the dev cluster. Iki builds the URI from the name in the browser, and a
numeric loopback address is a different callback. For an existing CILogon
configuration, copy the address already shown by the wizard.
[CILogon OIDC registration and scopes](https://sites.google.com/a/cilogon.org/www/oidc) ·
[Galaxy’s localhost registration example](https://galaxyproject.org/authnz/config/oidc/idps/cilogon/)

After CILogon approves the registration, enter its client ID and secret
into Iki’s setup wizard with the issuer `https://cilogon.org`, and say who
can sign in (below). Iki uses authorization code with PKCE. Finish setup
using an account CILogon can authenticate with an email address, from an
institution you listed.

## Choose which institutions can sign in

CILogon signs in people from thousands of institutions, and from personal
Google, GitHub and ORCID accounts. Iki lets in only the ones you name in
**Who can sign in**, separated by commas:

- **An institution's identity provider ID**, as CILogon sends it in the
  `idp` claim: usually its SAML entity ID, such as
  `https://idp.example.edu/idp/shibboleth` or `urn:mace:incommon:example.edu`.
  The institution’s IT team can tell you its entity ID.
- **An email domain**, such as `example.edu`. Someone at that domain signs
  in when CILogon’s ID token verifies their address. A domain doesn't
  include its subdomains: list `med.example.edu` too if you need it.

Setup needs at least one; there is no setting that lets everyone in.
Anyone else sees a page asking them to contact an Iki administrator, and
the audit log records the refusal. To add an institution later, run the
setup link again. For operator bootstrap, set `cilogon_allowed` to the same
comma-separated list.

CILogon subscribers can also have CILogon enforce a server-side
authorization for the client, and `idphint` changes the institutions people
see in discovery. The signed token’s `idp` is the asserted institution.
[CILogon’s FAQ on restricting institutions](https://sites.google.com/a/cilogon.org/www/faq)

Iki takes the account key from CILogon’s `sub`. `idp`, `eppn`, `eptid`
and `affiliation` give institutional context and grant no Iki roles. Iki
takes profile email and names from the provider. An email can link a first
sign-in to a provisioned account or placeholder when the ID token
explicitly verifies that address. Set SCIM `externalId` to CILogon’s `sub`
to link by the immutable identifier. If the selected institution releases
no email, ask its IT team to make the email claim available to CILogon.

Iki asks for `prompt=login` and `max_age=0` when someone signs a record.
A signature needs the signer’s own subject and a current signed `auth_time`.
Confirm with your actual CILogon deployment and upstream institution that
the request causes fresh authentication before using it for electronic
signatures. CI exercises the protocol with a local stand-in.
