# Install Iki with operator bootstrap

An operator with deployment access can configure Iki's first sign-in without
running the setup wizard. Choose organization sign-in through OIDC or SAML,
or choose a [personal passkey](#personal-passkey-setup) for a single owner.

## Organization sign-in

Prepare a private JSON file with these settings for OpenID Connect:

```json
{
  "protocol": "oidc",
  "organization_name": "Example Lab",
  "time_zone": "America/Los_Angeles",
  "display_name": "Example sign-in",
  "issuer": "https://login.example.org/realms/lab",
  "provider_id": "lab-sso",
  "client_id": "iki",
  "client_secret": "<from your secret store>",
  "admin_subject": "<the designated person's sub claim for this client>"
}
```

Register `https://iki.example.org/accounts/oidc/lab-sso/login/callback/` at
the identity provider, using your Iki hostname and chosen `provider_id`.
For Google Workspace, also set `google_workspace_domains` to a comma-separated
string of the permitted Workspace domains, such as `"example.edu, lab.example.org"`.
For CILogon, set `cilogon_allowed` to the institutions' identity provider IDs
and email domains that can sign in, such as
`"https://idp.example.edu/idp/shibboleth, example.edu"`
([Connect CILogon](guides/cilogon-sign-in.md#choose-which-institutions-can-sign-in)).
For SAML, set `protocol` to `saml` and replace `issuer`, `provider_id`,
`client_id` and `client_secret` with either `metadata_url` or `metadata_xml`.
Register `/accounts/saml/sso/metadata/` as the service provider's entity ID
and `/accounts/saml/sso/acs/` as its ACS URL, both relative to your Iki origin.
Configure signed assertions and set `admin_subject` to the designated
person's stable SAML subject ID, or persistent NameID if your provider sends
no subject ID. Obtain that identifier from the identity provider. Iki
compares it exactly. An email address alone cannot claim the invitation.

For campus metadata with `shibmd:Scope`, prefix the lowercased
administrator identifier with `subject-id:` or `pairwise-id:`, for example
`subject-id:person-1@campus.example.edu`. When the source is a signed
federation aggregate, add `aggregate_entity_id` and `federation_certificate`
with the university’s IdP entity ID and the federation’s PEM signing certificate.

You can also declare `signing_assurance` and `signing_contexts` using the
settings in the [signing assurance guide](guides/configure-signing-assurance.md).

Each sign-in guide lists the fields its provider needs:
[Google Workspace](guides/google-workspace-sign-in.md),
[a campus identity provider over SAML](guides/campus-saml-sign-in.md) and
[CILogon](guides/cilogon-sign-in.md).

Choose an IANA time zone for `time_zone`. New projects start with that zone.

## Run through Helm

Create a Secret containing the settings before the initial install. Pass
its name to Helm and use your normal deployment values.

```sh
kubectl -n iki create secret generic iki-initial-sign-in --from-file=bootstrap.json
helm install iki ./deploy/helm/iki -n iki -f production-values.yaml \
  --set-string operatorBootstrap.existingSecret=iki-initial-sign-in
```

The Job runs after the migration Job and verifies the identity provider's
metadata. The designated administrator opens Iki normally within 30 minutes
and signs in. Iki completes setup after the verified sign-in, grants Org
Admin, and consumes the invitation in the same transaction. Both issuing
and claiming the invitation produce audit events. The SSO client secret is
stored encrypted. Remove the temporary Kubernetes Secret after the Job
completes.

## Run from the server

With permission to run commands in the Iki deployment, pass the same file
on standard input. This also replaces an expired or outstanding operator
invitation if the deployment is still being set up.

```sh
kubectl -n iki exec -i deploy/iki-web -c web -- \
  iki-server operator_bootstrap --operator "$USER" --config - < bootstrap.json
```

After setup completes, the command refuses further bootstrap requests. If
you issued an invitation by mistake or want to switch to the wizard before
completion, run `iki-server setup_link --operator "$USER"` inside the deployment to withdraw
the operator invitation and start manual setup. Use the existing
`setup_link --recover` flow if you later need to recover sign-in.

## If setup refuses the administrator's sign-in

When the designated administrator signs in and Iki answers "Initial setup
requires a current invitation for your identity", the sign-in didn't match
the invitation. Iki keeps only a digest of `admin_subject`, and it doesn't
say which identity arrived. Check each of these with your identity
provider's administrator:

1. **The issuer.** `issuer` is the realm, tenant or authorization server the
   person signs in through. For SAML, the metadata is that of the identity
   provider the person uses.
2. **The app registration.** `client_id` is the client that Iki's callback
   is registered on. Many providers give one person a different subject in
   each client.
3. **That client's subject.** `admin_subject` is the `sub` claim this client
   receives for the person. It isn't their email address, their username or
   an ID from another app. For SAML, it's the subject ID, pairwise ID or
   persistent NameID the provider releases to Iki's entity ID, with the
   prefix described above for campus metadata.
4. **The account.** The person signs in with that account, not another one
   the browser is already signed in to. A private browser window starts
   without one.
5. **The invitation's age.** An invitation works for 30 minutes after it's
   staged, and staging another one replaces it.

Correct the bootstrap file, stage a new invitation as
[Run from the server](#run-from-the-server) shows, or as
[Stage a new invitation](installer.md#stage-a-new-invitation) shows on a
one-machine installation, and sign in again.

Where the subject comes from depends on the provider:

| Provider           | `admin_subject`                                                                                                                                                                                                                                        |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Keycloak           | The user's **ID** on their **Details** tab in the realm. Keycloak sends it as `sub`.                                                                                                                                                                   |
| Okta               | The user's Okta ID, which starts with `00u`. It ends the address of their profile under **Directory → People**.                                                                                                                                        |
| Microsoft Entra ID | The `sub` in an ID token issued to Iki's own app registration. Entra gives each app registration a different `sub`, and its admin center doesn't show it. Use the tenant's issuer, `https://login.microsoftonline.com/<tenant ID>/v2.0`, not `common`. |
| Google Workspace   | See [Sign in through Google Workspace](guides/google-workspace-sign-in.md#with-the-installer-or-operator-bootstrap).                                                                                                                                   |
| CILogon            | See [Connect CILogon](guides/cilogon-sign-in.md#with-the-installer-or-operator-bootstrap).                                                                                                                                                             |
| Campus SAML        | See [Connect a campus identity provider over SAML](guides/campus-saml-sign-in.md#with-the-installer-or-operator-bootstrap).                                                                                                                            |

## Personal passkey setup

Use this profile on an empty installation. Set the public URL to the exact
HTTPS origin the owner will use, including the port when it differs from 443. The Helm chart sets it from `publicUrl`. For local testing, an HTTP
localhost address also works. Keep that origin stable after enrollment.

Prepare a private `personal.json` file.

```json
{
  "profile": "personal",
  "organization_name": "My Lab Notebook",
  "time_zone": "America/Los_Angeles",
  "admin_name": "Notebook Owner",
  "admin_email": "owner@example.org"
}
```

Run the command inside a migrated deployment, using the web pod or the
task pod. Pass a private, unused output path. The following example uses
the name of a specific task pod in `TASK_POD` so both commands use the same
filesystem.

```sh
kubectl -n iki exec -i "$TASK_POD" -c tasks -- \
  iki-server operator_bootstrap --operator "$USER" --config - --invitation-out /tmp/first-admin.code \
  < personal.json
(umask 077; set -C; kubectl -n iki exec "$TASK_POD" -c tasks -- \
  cat /tmp/first-admin.code > ./first-admin.code)
```

Give the code to the designated administrator through a private channel.
Remove the copied files after delivery. The code expires in 30 minutes.
The owner opens Iki's usual sign-in page, enters the code, creates a
passkey, then signs in with it. Iki grants Org Admin after user verification
and records completion in the audit log. The owner can use the passkey for
later sign-ins and to verify a signature.

Before completion, run the command again with a fresh output path if the
invitation expires or enrollment is interrupted. The replacement
invalidates the previous code and its challenges. Once enrollment completes,
Iki accepts only the enrolled passkey for personal sign-in. Keep access to
that passkey through your authenticator's recovery options.

## Switch a personal deployment to SSO

Prepare the [organization bootstrap configuration](#organization-sign-in)
with the current organization name and the SSO subject of the same owner.
Check the subject directly with the identity provider. Register the
callback as described above and stage the switch in the deployment.

```sh
kubectl -n iki exec -i "$TASK_POD" -c tasks -- \
  iki-server operator_bootstrap --operator "$USER" --convert-to-sso --config - < bootstrap.json
```

The owner signs out, opens the usual sign-in page, and chooses **Transfer
my sign-in to** followed by the provider name. That option is available
until the invitation expires in 30 minutes. The designated subject's
verified sign-in switches the deployment to organization sign-in. Iki
keeps the same account, its permissions, its records, and its audit
history. Existing passkey sessions end and later sign-ins use SSO.
If the owner has lost their passkey, they can use this option from a new
browser session. Re-run the command to replace an incomplete switch.
