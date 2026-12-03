# Install Iki with operator bootstrap

An operator with deployment access can configure Iki's first sign-in without
running the setup wizard. Prepare a private JSON file with these settings for
OpenID Connect:

```json
{
  "protocol": "oidc",
  "organization_name": "Example Lab",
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
  iki-server operator_bootstrap --config - < bootstrap.json
```

After setup completes, the command refuses further bootstrap requests. If
you issued an invitation by mistake or want to switch to the wizard before
completion, run `iki-server setup_link` inside the deployment to withdraw
the operator invitation and start manual setup. Use the existing
`setup_link --recover` flow if you later need to recover sign-in.
