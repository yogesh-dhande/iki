# Live identity-provider checks

Use a dedicated Okta Integrator org or Microsoft Entra test tenant and a
disposable Iki dev cluster. The commands create provider users, groups,
apps and scoped policies under `iki-live-`. Run one identity-provider
check at a time. These targets are opt-in and reject CI.

## Local configuration

Create the private directory `~/.config/iki-live/` and keep its files
readable only by your account. Assignments can also come from the environment.

| File        | Variables                                                            |
| ----------- | -------------------------------------------------------------------- |
| `okta.env`  | `IKI_LIVE_OKTA_ORG_URL` and, optionally, `IKI_LIVE_OKTA_USER_DOMAIN` |
| `entra.env` | `IKI_LIVE_ENTRA_TENANT_ID` and `IKI_LIVE_ENTRA_PRIMARY_DOMAIN`       |

The loader also accepts `OKTA_` and `ENTRA_` prefixes in their respective
files. The environment takes precedence over the provider file.

### Credential source

Set `IKI_LIVE_SECRET_COMMAND` in the environment or the matching provider
file to an executable path or a name on `PATH`. The harness calls the
executable directly with two arguments, the service and account. Write the
UTF-8 value to stdout and exit zero. The reader strips trailing newlines and
allows up to 30 seconds for each read. A failed lookup reports the service
and account and discards the helper's output.

Without this setting, macOS uses Keychain and setup generates and stores
fixture passwords there. Linux requires the executable. Both sources use
service `iki-live-okta` or `iki-live-entra` and the following account names.

| Credential                    | Account                                                                             |
| ----------------------------- | ----------------------------------------------------------------------------------- |
| Okta management token         | `api-token`                                                                         |
| Fixture user password         | The full fixture sign-in name, including `iki-live-` and the provider's user domain |
| Entra OIDC client secret      | `iki-live-client-secret-` followed by the app's Application (client) ID             |
| Entra Software OATH setup key | The full fixture sign-in name followed by `-totp`                                   |

`IKI_LIVE_OKTA_API_TOKEN` still takes precedence for the Okta management
token. With a helper, provision passwords for the `oidc`, `saml`, `overage`
and `scim` fixtures before setup. Setup applies these passwords when it
creates users. For existing users, supply their current passwords. After
Entra setup, create a client secret for the OIDC app and make it available
through the helper before the browser check. The helper only needs read
access. The runner generates each transient SCIM user's password at runtime.

For example, this executable maps each `service/account` pair to a Google
Secret Manager secret named `iki-live-` plus the SHA-256 digest of that pair.
Create the entries with the same naming scheme and authenticate `gcloud`
before running the harness.

```sh
#!/bin/sh
set -eu
key=$(printf '%s/%s' "$1" "$2" | sha256sum)
exec gcloud secrets versions access latest --secret="iki-live-${key%% *}" --quiet
```

Save the script as an executable and point `IKI_LIVE_SECRET_COMMAND` at it.

```sh
make setup
make live-idp-setup PROVIDER=okta
make live-idp PROVIDER=okta
```

Keep one active credential on the dedicated `iki-live-oidc` app and leave
the second slot free. Okta masks existing secrets. The check creates one
temporary credential, uses the creation response in memory to configure
Iki and records only IDs in `~/.config/iki-live/okta-oidc.ids`. On exit
it deactivates and deletes that credential, then verifies the original
is unchanged. After an interruption the next check can remove only the
temporary ID in that receipt. If both slots are occupied and the extra
credential has no receipt, the check stops for the operator to review.

Start the dev cluster and configure Keycloak before the browser check. The
check uses Iki’s recovery wizard against the local port at `localhost:8000`.
It temporarily enables the chart’s public HTTPS egress rule beside the dev
Keycloak rule, then restores the starting provider. The dev database keeps
the synthetic project and signing evidence for inspection. Use a dev cluster
built from this checkout to record the signing callback as well as the
initial login. Earlier images can capture SAML from the browser and redacted
sign-in claims from the dev database.

For each protocol the check signs in normally, waits 65 seconds so the
original authentication is outside Iki’s clock allowance, then expires
only that browser’s Iki session. It keeps the provider’s cookies. The check
requires a 401 from Iki, checks the next request for OIDC `max_age=0` or
SAML `ForceAuthn`, then checks the new sign-in event for the same person
and provider. It prints `fresh_sign_in=confirmed`, `not_confirmed` or
`not_stated`. A successful sign-in can have any of those results.

Okta signs in a user with more than 100 group memberships. Iki uses SCIM for
team membership. Okta’s org authorization server rejects an explicit group
claim request when more than 100 groups match, so the test uses Iki’s normal
scopes. Entra’s application requests security group claims. For more than
200 groups Microsoft issues the overage claim, and the test checks that the
user can sign in without receiving an Iki org role. [Okta OAuth reference](https://developer.okta.com/docs/api/openapi/okta-oauth/guides/overview) · [Entra group claims](https://learn.microsoft.com/en-us/entra/identity/hybrid/connect/how-to-connect-fed-group-claims)

### Set up Microsoft Entra ID

Install Azure CLI and sign in as an administrator in the dedicated test
tenant. Setup checks Azure CLI’s active tenant. It uses Microsoft Graph
through `az rest`. Entra Free needs the delegated scopes
`Application.ReadWrite.All`, `AppRoleAssignment.ReadWrite.All`,
`Group.ReadWrite.All` and `User.ReadWrite.All`. The SCIM provisioning
check also needs `Synchronization.ReadWrite.All`.

```sh
make live-idp-setup PROVIDER=entra
make live-idp PROVIDER=entra
```

Free signs in with the normal OIDC and SAML apps, provisions individual
users, and uses the signed `auth_time` claim when forced OIDC authentication
prompts for the password again. Conditional Access authentication contexts
and automated group provisioning require P1 or higher and report a skip
on Free. [Microsoft Entra licensing](https://learn.microsoft.com/en-us/entra/id-governance/licensing-fundamentals) · [Microsoft OIDC optional claims](https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference)

For a licensed tenant, set `IKI_LIVE_ENTRA_P1=1` and use Azure CLI with
`Policy.Read.All` and `Policy.ReadWrite.ConditionalAccess` as well.
If the tenant has an ordinary sign-in MFA requirement, its administrator
can exclude only the `iki-live-users` group. Keep the signing context’s
MFA requirement in force. Security Defaults apply tenant-wide. Setup leaves
them and existing policies untouched. [Microsoft Conditional Access guidance](https://learn.microsoft.com/en-us/entra/identity-platform/developer-guide-conditional-access-authentication-context)

When Entra prompts a fixture for MFA, the browser check uses a Software
OATH verification code. If Microsoft offers Software OATH enrollment, store
the setup key in the configured credential source with service `iki-live-entra`
and the fixture user’s principal name followed by `-totp`. The check computes a fresh verification
code at sign-in. Apply any Software OATH policy setup only to the test
group. [Microsoft Software OATH tokens](https://learn.microsoft.com/en-us/entra/identity/authentication/concept-authentication-oath-tokens)

For SAML, verify **Enterprise applications →
iki-live-saml → Single sign-on → SAML Certificates → Edit** is set to sign
the assertion with SHA-256. The configured signing certificate is managed
through Graph. [Microsoft SAML signing options](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/certificate-signing-options)

## SCIM through a temporary dev tunnel

Use a `cloudflared` release published at least three days ago. Install the
qualified release through Homebrew. Quick tunnels use a temporary
`trycloudflare.com` hostname without a Cloudflare account. Run this against
a disposable `kind-iki` cluster containing test data. [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

```sh
make live-idp-setup PROVIDER=okta
make live-idp PROVIDER=okta SCIM=1
```

The command opens the tunnel for this run, allows only the SCIM routes with
this run’s bearer token, and keeps Playwright sign-in on localhost.
It checks the tunnel relay rejects anonymous SCIM reads and excludes the
login page. The run creates a fresh fixture user so the check proves the first
SAML sign-in links the already provisioned user and records the SAML shape
alongside the SCIM requests. It observes profile and
group changes, deactivation of an open session, and reactivation of the
same account. On exit it stops its own tunnel process, revokes the Iki
token, and removes the provider’s temporary provisioning connection.
On older dev images that allow a single live SCIM token, it suspends
the previous fixture token during the test and restores it on exit.

Okta uses the SCIM 2.0 Header Auth catalog integration for outbound
provisioning and the separate custom SAML app for browser sign-in.
When the runner reports that the console window is ready, open
**Applications and Resources → Applications → `iki-live-scim`** in the
Okta Admin Console. Copy each value separately and paste it before copying
the next. The token includes its `Bearer ` prefix. With a credential command,
the runner shows the private temporary directory containing
`iki-live-scim-base-url` and `iki-live-scim-bearer`. Copy each file's contents
to the clipboard on the machine where the console is open. With Keychain,
use these commands.

```sh
security find-generic-password -s iki-live-okta -a iki-live-scim-base-url -w | pbcopy
security find-generic-password -s iki-live-okta -a iki-live-scim-bearer -w | pbcopy
```

Under **Provisioning → Integration → Configure API Integration**, check
**Enable API Integration** and paste the values into **Base URL** and
**API Token**. Click **Test API Credentials** and **Save**. Under
**Provisioning → To App → Edit**, enable **Create Users**,
**Update User Attributes** and **Deactivate Users**, then save. The runner
sees Okta's authenticated connection check and waits for provisioning.
The tunnel closes within 30 minutes and cleanup removes both temporary
credential entries and the temporary Okta app. [Okta private SCIM integration](https://developer.okta.com/docs/guides/scim-provisioning-integration-connect/)

The quick tunnel's URL and bearer token change each run, so each Okta
SCIM run uses this console step. A named Cloudflare Tunnel on a subdomain
of an existing Cloudflare-managed domain is the lowest-cost way to keep the
same URL. Okta would need one persistent test-only provisioning connection
and a stable, scoped dev SCIM credential to make that a one-time console
step. Start the tunnel connector only during tests. Cloudflare requires a
domain for the public hostname and offers this without a paid Access plan.
Okta's published provisioning connection API covers specific catalog apps.
The SCIM 2.0 Header Auth test connector is outside that documented list.
[Cloudflare Tunnel setup](https://developers.cloudflare.com/tunnel/get-started/) ·
[Cloudflare published applications](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/routing-to-tunnel/) ·
[Okta provisioning connection API](https://developer.okta.com/docs/guides/app-provisioning-connection/main/)

Entra provisions from its non-gallery enterprise app. The temporary
Graph synchronization job validates the connection and maps Entra object
IDs to SCIM `externalId`. Free checks user provisioning, profile updates
and session revocation. Licensed tenants can also enable group
provisioning. [Microsoft Graph provisioning guide](https://learn.microsoft.com/en-us/entra/identity/app-provisioning/application-provisioning-configuration-api)

## Replay fixtures

A live check refreshes the matching provider/stage file under
[`server/tests/data/live_idp`](../../../server/tests/data/live_idp).
The recorder substitutes synthetic identity values before writing any capture.
Review each changed fixture for redaction before merging. Files with a capture
date come from live exchanges. The contract files come from documented
protocol examples and exercise provisioning and Entra behaviour while
live captures are being accumulated. The ordinary server suite replays
provisioning requests and issues new test signatures over the captured
identity shapes. Live credentials are needed only for the opt-in targets.

## Remove provider fixtures

Confirm the CLI is pointing at the dedicated test account before removing
everything prefixed `iki-live-` there.

```sh
make live-idp-setup PROVIDER=okta REMOVE=1
make live-idp-setup PROVIDER=entra REMOVE=1
```

Use `IKI_LIVE_ENTRA_P1=1` on removal if you created licensed Conditional
Access fixtures.
