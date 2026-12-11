/**
 * How a signature's signer was authenticated, as people read it (ADR 0124): each check Iki
 * can have made, and older signatures whose check wasn't recorded.
 */

import { describe, expect, it } from "vitest";

import {
  authenticationDetail,
  authenticationSummary,
  contextClaim,
  type Authentication,
} from "./signature-authentication";

function auth(overrides: Partial<Authentication>): Authentication {
  return {
    protocol: "oidc",
    issuer: "https://idp.example.com/realms/acme",
    subject: "uid-1",
    authenticated_at: "2026-11-18T14:03:20Z",
    methods: [],
    context: "",
    assurance: "re_sign_in",
    ...overrides,
  };
}

describe("how a signature was authenticated", () => {
  it.each([
    [
      "re_sign_in",
      auth({ assurance: "re_sign_in", methods: ["pwd"] }),
      "Signed by signing in again (no second factor required)",
    ],
    [
      "oidc_acr",
      auth({ assurance: "oidc_acr", context: "mfa" }),
      "Signed with a second factor, verified by the identity provider (acr: mfa)",
    ],
    [
      "oidc_amr",
      auth({ assurance: "oidc_amr", methods: ["pwd", "otp"] }),
      "Signed with a second factor, verified by the identity provider (amr: pwd, otp)",
    ],
    [
      "entra_acrs",
      auth({ assurance: "entra_acrs", context: "c1" }),
      "Signed with a second factor, verified by the identity provider (Microsoft Entra " +
        "authentication context: c1)",
    ],
    [
      "saml_context",
      auth({
        protocol: "saml",
        assurance: "saml_context",
        context: "urn:oasis:names:tc:SAML:2.0:ac:classes:MultiFactor",
      }),
      "Signed with a second factor, verified by the identity provider (SAML authentication " +
        "context: urn:oasis:names:tc:SAML:2.0:ac:classes:MultiFactor)",
    ],
    [
      "null",
      auth({ assurance: null, methods: ["pwd", "otp"] }),
      "How this sign-in was authenticated wasn’t recorded",
    ],
  ] as const)("says in one line how a %s signature was authenticated", (_, given, said) => {
    expect(authenticationSummary(given)).toBe(said);
  });

  it("says only that a re-sign-in signature signed in again, never a second factor", () => {
    const detail = authenticationDetail(auth({ assurance: "re_sign_in" }), "Ada Lovelace");
    expect(detail).toBe(
      "Iki checked that Ada Lovelace signed in again at the identity provider for this " +
        "signature. The provider decided what that sign-in asked for: Iki didn’t require a " +
        "second factor.",
    );
  });

  it.each([
    ["oidc_acr", auth({ assurance: "oidc_acr", context: "mfa" }), "signed ID token", "(acr)"],
    [
      "oidc_amr",
      auth({ assurance: "oidc_amr", methods: ["pwd", "otp"] }),
      "signed ID token",
      "(amr)",
    ],
    ["entra_acrs", auth({ assurance: "entra_acrs", context: "c1" }), "signed ID token", "(acrs)"],
    [
      "saml_context",
      auth({ protocol: "saml", assurance: "saml_context", context: "urn:mfa" }),
      "signed SAML assertion",
      "(AuthnContextClassRef)",
    ],
  ] as const)(
    "names the claim a %s signature's second factor was reported in, and leaves the factor to the provider",
    (_, given, answer, claim) => {
      const detail = authenticationDetail(given, "Ada Lovelace");
      expect(detail).toContain(`the provider’s ${answer}`);
      expect(detail).toContain(claim);
      expect(detail).toMatch(/The provider checks the factors themselves\.$/);
    },
  );

  it("claims no check for a signature whose check wasn't recorded", () => {
    const detail = authenticationDetail(auth({ assurance: null }), "Ada Lovelace");
    expect(detail).toBe(
      "Iki didn’t record which sign-in check it made for this signature. What the identity " +
        "provider reported is below.",
    );
    expect(detail).not.toContain("second factor");
  });

  it("says a personal install's signature was made with the signer's passkey", () => {
    const passkey = auth({
      protocol: "webauthn",
      issuer: "https://iki.example.org",
      methods: ["user_verification"],
      context: "user_verified",
    });
    expect(authenticationSummary(passkey)).toBe(
      "Signed with their passkey, verified on their device",
    );
    const detail = authenticationDetail(passkey, "Alex Rivera");
    expect(detail).toContain("Alex Rivera's passkey");
    expect(detail).not.toContain("identity provider");
    expect(contextClaim(passkey)).toBe("WebAuthn");
  });

  it("names the claim a context came from by protocol and check", () => {
    expect(contextClaim(auth({ assurance: "oidc_acr" }))).toBe("acr");
    expect(contextClaim(auth({ assurance: "entra_acrs" }))).toBe("acrs");
    expect(contextClaim(auth({ protocol: "saml", assurance: null }))).toBe("AuthnContextClassRef");
  });
});
