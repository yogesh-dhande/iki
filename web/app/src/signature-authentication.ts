/**
 * How a signature's signer was authenticated when they signed in again (ADR 0124), as
 * people read it: the check Iki made, and what the identity provider reported. Iki checks
 * the provider's signed answer; the provider checks the factors themselves, so nothing here
 * says Iki checked a factor.
 */

import type { Schemas } from "@ikisci/sdk";

export type Authentication = Schemas["SignatureAuthenticationOut"];
export type Assurance = NonNullable<Authentication["assurance"]>;

/** The check, named as Admin → Sign-in and provisioning names it. */
export const ASSURANCE_LABEL: Record<Assurance, string> = {
  re_sign_in: "Signing in again only",
  oidc_acr: "Second factor required (OpenID Connect acr)",
  oidc_amr: "Second factor required (OpenID Connect amr)",
  entra_acrs: "Second factor required (Microsoft Entra authentication context)",
  saml_context: "Second factor required (SAML authentication context)",
};

/** The claim the provider reported the second factor in, and its value. */
function reported(auth: Authentication): { claim: string; value: string } | null {
  switch (auth.assurance) {
    case "oidc_acr":
      return { claim: "acr", value: auth.context };
    case "oidc_amr":
      return { claim: "amr", value: auth.methods.join(", ") };
    case "entra_acrs":
      return { claim: "Microsoft Entra authentication context", value: auth.context };
    case "saml_context":
      return { claim: "SAML authentication context", value: auth.context };
    default:
      return null;
  }
}

/**
 * One line for a list of signatures: “Signed with a second factor, verified by the identity
 * provider (acr: mfa)”, “Signed by signing in again (no second factor required)”, or, for
 * a signature whose check wasn't recorded, that it wasn't.
 */
export function authenticationSummary(auth: Authentication): string {
  if (auth.protocol === "webauthn") return "Signed with their passkey, verified on their device";
  if (auth.assurance === null) return "How this sign-in was authenticated wasn’t recorded";
  if (auth.assurance === "re_sign_in") {
    return "Signed by signing in again (no second factor required)";
  }
  const said = reported(auth);
  return said?.value
    ? `Signed with a second factor, verified by the identity provider (${said.claim}: ${said.value})`
    : "Signed with a second factor, verified by the identity provider";
}

/** What the provider sent back: an OpenID Connect ID token or a SAML assertion. */
function answer(auth: Authentication): string {
  return auth.protocol === "saml" ? "signed SAML assertion" : "signed ID token";
}

/** What Iki checked, in full, for a signature's own page. */
export function authenticationDetail(auth: Authentication, signer: string): string {
  if (auth.protocol === "webauthn") {
    return (
      `Iki checked ${signer}'s passkey for this signature, and that their device verified ` +
      "them (user verification: a PIN or biometric). The device checks that itself."
    );
  }
  const signedIn = `Iki checked that ${signer} signed in again at the identity provider for this signature`;
  switch (auth.assurance) {
    case null:
      return (
        "Iki didn’t record which sign-in check it made for this signature. What the " +
        "identity provider reported is below."
      );
    case "re_sign_in":
      return (
        `${signedIn}. The provider decided what that sign-in asked for: Iki didn’t require ` +
        "a second factor."
      );
    case "oidc_acr":
      return (
        `${signedIn}, and that the provider’s ${answer(auth)} gave an authentication context ` +
        `(acr) Iki accepts as a second factor: ${auth.context}. The provider checks the ` +
        "factors themselves."
      );
    case "oidc_amr":
      return (
        `${signedIn}, and that the provider’s ${answer(auth)} listed authentication methods ` +
        `(amr) Iki accepts as a second factor: ${auth.methods.join(", ")}. The provider ` +
        "checks the factors themselves."
      );
    case "entra_acrs":
      return (
        `${signedIn}, and that the provider’s ${answer(auth)} included the Microsoft Entra ` +
        `authentication context (acrs) Iki requires: ${auth.context}. The provider checks ` +
        "the factors themselves."
      );
    case "saml_context":
      return (
        `${signedIn}, and that the provider’s ${answer(auth)} gave an authentication context ` +
        `(AuthnContextClassRef) Iki accepts as a second factor: ${auth.context}. The ` +
        "provider checks the factors themselves."
      );
  }
}

/** The name of the claim a signature's context came from. */
export function contextClaim(auth: Authentication): string {
  if (auth.protocol === "saml") return "AuthnContextClassRef";
  if (auth.protocol === "webauthn") return "WebAuthn";
  return auth.assurance === "entra_acrs" ? "acrs" : "acr";
}

export const PROTOCOL_LABEL: Record<Authentication["protocol"], string> = {
  oidc: "OpenID Connect",
  saml: "SAML 2.0",
  webauthn: "Passkey (WebAuthn)",
};
