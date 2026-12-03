# Configure signing assurance

Open **Admin → Sign-in and provisioning → Signing assurance** as an Org
Admin. Choose **Signing in again only** to let the identity provider decide how
people authenticate again. Choose a **Second factor required** option to have
Iki verify the evidence below. Give a reason and save. The audit log records
the change. You can also choose the policy in the setup wizard.

Configure the identity provider first. Every context you enter needs to
represent a multi-factor policy at that provider. After saving, sign a
non-production record while you already have an identity-provider session.
Check that the provider asks for the intended factors and that Iki accepts the
signing. Use a test account that cannot satisfy the policy to check that Iki
refuses the signing.

## Keycloak over OpenID Connect

1. In the realm's ACR-to-LoA mapping, map `mfa` to level 2.
2. Configure a browser flow with username and password at level 1 and a
   required OTP Form at level 2. Set level 2's max age to 0 to ask again
   on each step-up. Bind the flow for Iki's client.
3. Enroll the signers' authenticators. In Iki, choose **Second factor required
   (OpenID Connect acr)** and enter `mfa`.

[Keycloak step-up authentication](https://www.keycloak.org/docs/latest/server_admin/#_step-up-flow)

## Okta over OpenID Connect

1. Configure the app sign-in and authenticator enrollment policies so signers
   can meet a two-factor requirement. Set reauthentication for the factors
   according to your organization's signing policy.
2. In Iki, choose **Second factor required (OpenID Connect acr)** and enter
   `urn:okta:loa:2fa:any`. Confirm that Okta returns this exact value in the
   ID token's `acr` on a successful signing.

[Okta step-up authentication using ACR values](https://developer.okta.com/docs/guides/step-up-authentication/)

## Microsoft Entra ID over OpenID Connect

1. In Conditional Access, create and publish an authentication context, for
   example `c1`.
2. Create and enable a Conditional Access policy targeting that context for
   the signers. Require multifactor authentication or an authentication
   strength that requires multiple factors. Review exclusions and
   session controls against your signing policy.
3. In the app registration's token configuration, add the `auth_time`
   optional claim to ID tokens.
4. In Iki, choose **Second factor required (Microsoft Entra authentication
   context)** and enter the context ID. Confirm that the ID token returns
   that ID in `acrs` and supplies a fresh `auth_time`.

[Microsoft Entra Conditional Access authentication context](https://learn.microsoft.com/entra/identity-platform/developer-guide-conditional-access-authentication-context) ·
[Microsoft ID-token step-up example](https://learn.microsoft.com/en-us/samples/azure-samples/ms-identity-msal-java-samples/java-servlet-webapp-authentication/) ·
[Set optional ID token claims](https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims)

## Google Workspace over OpenID Connect

Google Workspace OIDC supports [sign-in restricted to your Workspace domains](google-workspace-sign-in.md).
Iki requires a provider that can force fresh authentication for Part 11
signing, so this OIDC configuration cannot be used for electronic signatures.

## Other OpenID Connect and SAML providers

For an OpenID Connect provider that reports methods, choose **Second factor
required (OpenID Connect amr)**. Set the provider's policy to prompt for MFA
and return `amr` in the ID token. Iki accepts an explicit `mfa` or methods
from two different factor types, such as `pwd` and `otp`.
[RFC 8176](https://www.rfc-editor.org/rfc/rfc8176.html#section-2)

For SAML, choose **Second factor required (SAML authentication context)** and
enter the exact class references that the provider honors with `ForceAuthn`
and returns in the signed assertion. Separate multiple acceptable contexts
with spaces.

## Check how a signature was authenticated

Each signature records the check Iki made. On a record, its **Signatures**
section and its **Audit trail** say in one line how each signature was
authenticated, such as "Signed with a second factor, verified by the identity
provider (acr: mfa)". Open a signature for its own page: the check Iki made,
when the signer signed in again, the provider and the signer's account there,
and the authentication context and methods the provider reported. Signatures
given before Iki recorded its check say so. The API reports the same as
`authentication.assurance`, `authentication.context`,
`authentication.methods` and `authentication.authenticated_at`.

## Review readiness and deployment checks

Regulated QC needs an MFA-configured provider. To give a custom signed
review procedure the same requirement, declare this annotation in the
procedure's version:

```yaml
annotations:
  signing_assurance: second_factor
```

After migrating and setting up the identity provider, run
`iki-server check --deploy --database default` against the deployment.
`iki_signatures.W001` means signing has no second-factor requirement.
