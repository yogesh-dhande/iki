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
files. For Okta, put the management API token in macOS Keychain with service
`iki-live-okta` and account `api-token`. The setup commands generate fixture
passwords and keep them in the corresponding Keychain service.

```sh
make setup
make live-idp-setup PROVIDER=okta
make live-idp PROVIDER=okta
```

Start the dev cluster and configure Keycloak before the browser check. The
check uses Iki’s recovery wizard against the local port at `localhost:8000`.
It temporarily enables the chart’s public HTTPS egress rule beside the dev
Keycloak rule, then restores the starting provider. The dev database keeps
the synthetic project and signing evidence for inspection. Use a dev cluster
built from this checkout to record the signing callback as well as the
initial login. Earlier images can capture SAML from the browser and redacted
sign-in claims from the dev database.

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
`Group.ReadWrite.All` and `User.ReadWrite.All`. The GCP provisioning
stage also needs `Synchronization.ReadWrite.All`.

```sh
make live-idp-setup PROVIDER=entra
make live-idp PROVIDER=entra
```

Free signs in with the normal OIDC and SAML apps, provisions individual
users, and uses the signed `auth_time` claim when forced OIDC authentication
prompts for the password again. Conditional Access authentication contexts
and automated group provisioning require P1 or higher and report a skip
on Free. [Microsoft Entra licensing](https://learn.microsoft.com/en-us/entra/fundamentals/licensing) · [Microsoft OIDC optional claims](https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference)

For a licensed tenant, set `IKI_LIVE_ENTRA_P1=1` and use Azure CLI with
`Policy.Read.All` and `Policy.ReadWrite.ConditionalAccess` as well.
If the tenant has an ordinary sign-in MFA requirement, its administrator
can exclude only the `iki-live-users` group. Keep the signing context’s
MFA requirement in force. Security Defaults apply tenant-wide. Setup leaves
them and existing policies untouched. Enroll `iki-live-oidc` in software OATH
and put its setup key in Keychain service `iki-live-entra`, under the fixture
user’s principal name followed by `-totp`. Select **Use a verification
code** as the fixture’s second factor. [Microsoft Conditional Access guidance](https://learn.microsoft.com/en-us/entra/identity-platform/developer-guide-conditional-access-authentication-context)

For SAML, verify **Enterprise applications →
iki-live-saml → Single sign-on → SAML Certificates → Edit** is set to sign
the assertion with SHA-256. The configured signing certificate is managed
through Graph. [Microsoft SAML signing options](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/certificate-signing-options)

## SCIM in the GCP live run

Use the billable `make check-gcp-live` suite with
`IKI_LIVE_IDP_PROVIDER=okta` or `entra` and an
`IKI_LIVE_IDP_PUBLIC_ORIGIN` of a public HTTPS route you control. Point
the relay upstream at `http://127.0.0.1:18081`, or choose the port with
`IKI_LIVE_IDP_RELAY_PORT`. Preserve the public Host header and set
`X-Forwarded-Proto: https` at the relay. Use a publicly trusted TLS
certificate. The suite forwards this port to its existing web pod during the
optional stage and closes it when the deployment tears down. Forward the
SCIM and identity-provider setup, login, and API routes for this stage.
The private GCP Gateway still serves the rest of the live run. Obtain
approval for the cloud run before starting it.

### Configure the Okta connection

Okta’s public provisioning connection API supports only selected catalog
integrations for header-token provisioning. The custom SAML app uses the
Admin Console to enable SCIM. The live check creates a bearer token for
this run and keeps it temporarily in the `iki-live-okta` Keychain service
under account `iki-live-gcp-scim`. When the check says it is waiting for
Okta, use these steps.

1. Open **Applications and Resources → Applications → iki-live-saml**.
   Under **General → App Settings**, select **Edit**, set **Provisioning**
   to **SCIM**, and save.
2. Open **Provisioning → Integration → Edit**. Enter the live HTTPS origin
   followed by `/scim/v2` as the connector base URL and `userName` as the
   unique identifier field. Enable **Push New Users**, **Push Profile
   Updates**, and **Push Groups**.
3. Choose **HTTP Header** authentication. In Keychain Access, copy the
   password of the run’s `iki-live-gcp-scim` item and paste it into
   **Authorization**. Run **Test Connector Configuration**, then save.
4. Under **Provisioning → To App → Edit**, enable **Create Users**,
   **Update User Attributes**, and **Deactivate Users**, then save.
   The runner assigns the fixture user and pushes the fixture group via
   Okta’s API.

These are run-by-run credentials for a disposable Iki deployment. [Okta custom SCIM integration](https://help.okta.com/en-us/Content/Topics/Apps/Apps_App_Integration_Wizard_SCIM.htm) · [Okta provisioning connection API](https://developer.okta.com/docs/guides/app-provisioning-connection/main/)

Entra setup uses the non-gallery SAML app as its provisioning enterprise app.
The GCP stage creates the synchronization job, validates the SCIM connection
and maps Entra object IDs to SCIM `externalId`. Tests compare the provisioned
user’s ID with the first SAML sign-in, verify a profile update, and check
that deactivation revokes a still-open Iki session and reactivation
keeps the same account. Licensed Entra tenants and Okta also exercise group
membership updates. [Microsoft Graph provisioning guide](https://learn.microsoft.com/en-us/entra/identity/app-provisioning/application-provisioning-configuration-api)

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
