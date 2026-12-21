# Sign in through Google Workspace

## OpenID Connect

1. Create a **Web application** OAuth client in Google Cloud. Under **Authorized
   redirect URIs**, paste the exact URI displayed in Iki’s setup wizard.
2. In Iki, choose **OpenID Connect**. Enter `https://accounts.google.com` as
   the issuer, the OAuth client ID and secret, and the Workspace domains
   that should have access, separated by commas. Include each domain Google
   reports for users who should sign in.
3. Finish the wizard with a Google Workspace account in one of those domains.
   To add domains to an existing installation, run
   `iki-server setup_link --operator "$USER" --recover` and finish the wizard again.

Iki admits only people whose Google ID token identifies one of those hosted
domains in its `hd` claim. An address ending in your domain is insufficient.
The same rule applies to Internal and External Google OAuth clients and to
returning Iki users. [Google’s OpenID Connect documentation](https://developers.google.com/identity/openid-connect/openid-connect#hd-param)

## Provisioning and offboarding

Google Workspace’s [automated provisioning catalog](https://knowledge.workspace.google.com/admin/users/advanced/about-automated-user-provisioning)
does not include Iki. Suspending someone at Google prevents their next sign-in
once Google stops authenticating the account. Iki’s existing browser sessions
expire after 8 hours idle or 24 hours after sign-in by default. An Org Admin can
deactivate the person in Iki for immediate offboarding.

A future integration could read [the Admin SDK Directory API](https://developers.google.com/workspace/admin/directory/reference/rest/v1/users/list)
with read-only access to the Workspace customer. It could reconcile suspended
and deleted users using immutable Google account IDs and then revoke access in Iki.

## Electronic signatures

Google Workspace over OIDC can’t be used for Part 11 signing in Iki. Google
can report `auth_time` when the client requests it and enables it in Google’s
settings. Its OIDC contract doesn’t document `max_age` or `prompt=login` as a
way to force a fresh authentication for each signature. An account chooser
or consent screen doesn’t give that proof. For signing, choose an identity
provider that meets Iki’s [signing assurance requirements](configure-signing-assurance.md).
[Google’s OIDC parameters](https://developers.google.com/identity/openid-connect/openid-connect#authenticationuriparameters)
· [Google’s authentication-time documentation](https://developers.google.com/identity/siwg/security-bundle)

## Custom SAML app

A Workspace administrator can create a [custom SAML app](https://knowledge.workspace.google.com/admin/apps/set-up-your-own-custom-saml-app).
Copy Iki’s ACS URL and entity ID from the SAML setup wizard and give Iki the
IdP metadata downloaded from Google. Leave **Signed Response** unchecked.
Google’s default signs the assertion, which is what Iki verifies. Assign
the app to the people who should have access, and start sign-in at Iki.
For Part 11 signing, the SAML provider must also honor `ForceAuthn` and
return a fresh `AuthnInstant`.
