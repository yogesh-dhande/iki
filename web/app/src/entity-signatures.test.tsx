/**
 * A record's electronic signatures (ADR 0126) on its page, against a fake API: the
 * signatures a state needs, signing (which leaves for the identity provider), what came of
 * it once back, and every signature as people read it, checked again on request, with
 * whether the record's current values match its latest revision, signed or not.
 */

import type { Schemas } from "@ikisci/sdk";
import { act, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { entity, field, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import { leave } from "./pages/entity-signatures";
import { answer, calls, ME, page, problem } from "./test-server";

const LOT_ID = "00000000-0000-7000-8000-00000000e701";
const SIGNATURE_ID = "00000000-0000-7000-8000-00000000e7a1";
const SIGNING_ID = "00000000-0000-7000-8000-00000000e7b1";

const IN_REVIEW: Schemas["StateOut"] = {
  name: "in_review",
  label: "In review",
  description: null,
  set_by: ["acme/lims.analyst"],
  locks: false,
  blocks_amount: false,
  reason: null,
  signatures: [],
};

const STATUS = field({
  name: "status",
  label: "Status",
  type: "state",
  plugin: "acme/lims",
  initial: "in_review",
  states: [
    IN_REVIEW,
    {
      ...IN_REVIEW,
      name: "approved",
      label: "Approved",
      set_by: ["acme/lims.reviewer"],
      locks: true,
      reason: "required",
      signatures: [
        {
          meaning: "review",
          meaning_label: "Review",
          verb: "Reviewed",
          label: "Review",
          statement: "I reviewed this record and found it in order.",
          roles: ["acme/lims.reviewer"],
        },
        {
          meaning: "approval",
          meaning_label: "Approval",
          verb: "Approved",
          label: "QA approval",
          statement: "I approve this lot.",
          roles: ["acme/lims.qa"],
        },
      ],
    },
  ],
});

const LOT: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "acme/lims.Lot",
  plugin: "acme/lims",
  label: "Lot",
  label_plural: "Lots",
  description: null,
  hrid_prefix: "LOT",
  identity: [],
  fields: [...PROTEIN.fields.slice(0, 1), STATUS],
};

const APPROVAL: Schemas["SignatureCan"] = {
  index: 1,
  meaning: "approval",
  meaning_label: "Approval",
  label: "QA approval",
  statement: "I approve this lot.",
  roles: ["acme/lims.qa"],
  role_labels: ["QA"],
  given: null,
  allowed: true,
  why_not: null,
  lapsed: null,
};

const REVIEW: Schemas["SignatureCan"] = {
  ...APPROVAL,
  index: 0,
  meaning: "review",
  meaning_label: "Review",
  label: "Review",
  statement: "I reviewed this record and found it in order.",
  roles: ["acme/lims.reviewer"],
  role_labels: ["Reviewer"],
  allowed: false,
  why_not: "It needs someone with the Reviewer role in Kinase Atlas.",
};

const GIVEN: Schemas["SignatureOut"] = {
  id: SIGNATURE_ID,
  manifestation:
    "Reviewed by Ada Lovelace on 2026-11-18 at 14:03:22 UTC. Meaning: Review. Reason: Data checked.",
  entity: LOT_ID,
  hrid: "LOT-000001",
  revision: 2,
  entry_revision: null,
  change: {
    field: "status",
    field_label: "Status",
    from: "in_review",
    from_label: "In review",
    to: "approved",
    to_label: "Approved",
  },
  index: 0,
  of: 2,
  meaning: "review",
  meaning_label: "Review",
  label: "Review",
  statement: "I reviewed this record and found it in order.",
  roles: ["acme/lims.reviewer"],
  signer: { id: ME.id, name: ME.name },
  signer_name: ME.name,
  signer_email: ME.email,
  signed_at: "2026-11-18T14:03:22Z",
  reason: "Data checked",
  authentication: {
    protocol: "oidc",
    issuer: "https://idp.example.com",
    subject: "uid-1",
    authenticated_at: "2026-11-18T14:03:20Z",
    methods: ["pwd", "otp"],
    assurance: "oidc_amr",
    context: "",
  },
  deployment: "iki.example.com",
  key: "ed25519:abc",
  status: "pending",
  status_detail: "Setting it to Approved waits for 1 more signature.",
  carried_by: null,
  document: "{}",
  signature: "x",
  evidence: [],
};

function lot(overrides: Partial<Schemas["EntityOut"]> = {}): Schemas["EntityOut"] {
  return entity({
    id: LOT_ID,
    hrid: "LOT-000001",
    type: "acme/lims.Lot",
    title: "LOT-000001",
    revision: 2,
    values: { name: "Lot A", status: "in_review" },
    locked: false,
    locked_by: [],
    can: {
      edit: true,
      correct: false,
      edit_amount: false,
      draw: false,
      states: {
        status: [
          {
            name: "approved",
            label: "Approved",
            locks: true,
            reason: "required",
            allowed: false,
            why_not: "It’s set by signing for it: see its signatures.",
            signed: true,
          },
        ],
      },
      sign: [
        {
          field: "status",
          field_label: "Status",
          to: "approved",
          to_label: "Approved",
          reason: "required",
          allowed: true,
          why_not: null,
          reversal: false,
          signatures: [REVIEW, APPROVAL],
          evidence: [],
        },
      ],
    },
    ...overrides,
  });
}

function onLot(signatures: Schemas["SignatureOut"][] = []): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, LOT]));
  answer("GET /api/v1/entities/LOT-000001", lot());
  answer("GET /api/v1/entities/LOT-000001/provenance", {});
  answer("GET /api/v1/entities/LOT-000001/projects", page([]));
  answer("GET /api/v1/entities/LOT-000001/signatures", { signatures, missing: [] });
  answer("GET /api/v1/me/signing", {
    can_sign: true,
    why_not: null,
    acknowledged: false,
    acknowledgment:
      "My electronic signature is the legally binding equivalent of my handwritten signature.",
    provider: "Acme SSO",
    requires_second_factor: false,
    locked: false,
  });
}

/** The record's signatures checked again: each signature's result and the record's own. */
function checking(
  current: Schemas["CurrentCheckOut"],
  signatures: Schemas["SignatureOut"][] = [],
  valid = true,
): void {
  answer("GET /api/v1/entities/LOT-000001/signatures", (call: { query: URLSearchParams }) => {
    const verify = call.query.get("verify") === "true";
    return {
      ...(verify ? { current } : {}),
      signatures: signatures.map((s) => ({
        ...s,
        verification: verify
          ? {
              current,
              valid,
              verified_at: "2026-11-18T15:00:00Z",
              checks: valid
                ? []
                : [
                    {
                      name: "entity",
                      ok: false,
                      detail: "The record's history isn't what was signed.",
                    },
                  ],
            }
          : null,
      })),
      missing: [],
    };
  });
}

/** What Iki says of a record whose type isn't installed. */
const UNCHECKED =
  "The record type acme/lims.Lot isn’t installed. " +
  "Iki can’t check this record until the type is installed.";

/** How many times the page checked them again. */
function checks(): number {
  return calls("GET", "/api/v1/entities/LOT-000001/signatures").filter(
    (call) => call.query.get("verify") === "true",
  ).length;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("a record's signatures", () => {
  it.each([
    [3, true],
    [4, false],
  ] as const)(
    "marks only the revision that carried the signature as signed (revision %d)",
    async (revision, signed) => {
      onLot([{ ...GIVEN, status: "carried", carried_by: 3 }]);
      answer("GET /api/v1/entities/LOT-000001", lot({ revision }));
      await renderApp("/entities/LOT-000001/");
      // Wait for the shared signatures query. The record still lists its past signatures.
      expect(await screen.findByText("Carried")).toBeInTheDocument();
      expect(Boolean(screen.queryByText("Signed", { selector: ".badge" }))).toBe(signed);
    },
  );

  it("reads a carried signature in the record's details as it does in its signatures", async () => {
    onLot([{ ...GIVEN, status: "carried", carried_by: 2 }]);
    await renderApp("/entities/LOT-000001/");
    const details = await screen.findByRole("region", { name: "Details" });
    // The same words and UTC time everywhere (ADR 0126), never a local date beside it.
    expect(await within(details).findByText(GIVEN.manifestation)).toBeInTheDocument();
    const section = screen.getByRole("region", { name: "Signatures" });
    expect(within(section).getByRole("link", { name: GIVEN.manifestation })).toBeInTheDocument();
  });

  it("lists the signatures a state needs, each one this person may give or why not", async () => {
    onLot();
    await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    const wanted = within(section).getByRole("list", { name: "Signatures for Approved" });
    const review = within(wanted).getByRole("button", { name: "Sign: Review" });
    expect(review).toHaveAttribute("aria-disabled", "true");
    expect(review).toHaveAccessibleDescription(
      "It needs someone with the Reviewer role in Kinase Atlas.",
    );
    expect(within(wanted).getByRole("button", { name: "Sign: QA approval" })).not.toHaveAttribute(
      "aria-disabled",
    );
  });

  it.each([false, true])(
    "lists the decisions given first, and a reversal only to whoever may give it (may: %s)",
    async (allowed) => {
      const approved = lot({
        values: { name: "Lot A", status: "approved" },
        locked: true,
        locked_by: ["status"],
      });
      const why = allowed ? null : "It needs someone with the Reviewer role in Kinase Atlas.";
      const reversal: Schemas["SignCan"] = {
        field: "status",
        field_label: "Status",
        to: "in_review",
        to_label: "In review",
        reason: "required",
        allowed,
        why_not: why,
        reversal: true,
        signatures: [
          {
            ...REVIEW,
            label: "Reversal of Review",
            statement: "I reverse the decision signed as Review.",
            allowed,
            why_not: why,
          },
        ],
        evidence: [],
      };
      onLot([{ ...GIVEN, status: "carried", carried_by: 3 }]);
      answer(
        "GET /api/v1/entities/LOT-000001",
        lot({ ...approved, can: { ...approved.can, sign: [reversal] } }),
      );
      await renderApp("/entities/LOT-000001/");
      const section = await screen.findByRole("region", { name: "Signatures" });
      const given = await within(section).findByRole("list", { name: "Signatures given" });
      const back = within(section).queryByRole("list", { name: "Signatures for In review" });
      if (!allowed) {
        // Whoever can't reverse it has nothing to do there: it isn't offered them.
        expect(back).toBeNull();
        expect(within(section).queryByText(/Reversal of Review/)).toBeNull();
        return;
      }
      expect(back).not.toBeNull();
      if (!back) return;
      expect(
        within(back).getByRole("button", { name: "Sign: Reversal of Review" }),
      ).not.toHaveAttribute("aria-disabled");
      expect(given.compareDocumentPosition(back) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    },
  );

  it("signs with a reason and an acknowledgment, then leaves to sign in again", async () => {
    onLot();
    const left = vi.spyOn(leave, "to").mockImplementation(() => undefined);
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    await user.click(within(section).getByRole("button", { name: "Sign: QA approval" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Sign LOT-000001: QA approval" });
    expect(dialog).toHaveTextContent("Approval. I approve this lot.");
    expect(dialog).toHaveTextContent("Next, Acme SSO asks you to sign in again");
    const go = within(dialog).getByRole("button", { name: "Sign in again to sign" });
    // The reason it requires, then the agreement before a first signature: said before asking Iki.
    await user.click(go);
    expect(
      await within(dialog).findByText("Say why: it’s signed with your signature."),
    ).toBeInTheDocument();
    await user.type(within(dialog).getByRole("textbox", { name: "Reason" }), "Specs met");
    await user.click(go);
    expect(
      await within(dialog).findByText("Agree to this before your first signature."),
    ).toBeInTheDocument();
    expect(calls("POST", `/api/v1/entities/${LOT_ID}/signatures`)).toHaveLength(0);
    await user.click(within(dialog).getByRole("checkbox", { name: "I agree" }));
    answer(`POST /api/v1/entities/${LOT_ID}/signatures`, {
      id: SIGNING_ID,
      status: "started",
      message: "",
      entity: LOT_ID,
      hrid: "LOT-000001",
      field: "status",
      field_label: "Status",
      to: "approved",
      to_label: "Approved",
      index: 1,
      sign_in_url: `/accounts/signing/${SIGNING_ID}/`,
      expires_at: "2026-11-18T14:13:22Z",
      signature: null,
      set: false,
      state: "in_review",
    });
    await user.click(go);
    await waitFor(() => {
      expect(left).toHaveBeenCalledWith(`/accounts/signing/${SIGNING_ID}/`);
    });
    const sent = calls("POST", `/api/v1/entities/${LOT_ID}/signatures`).at(-1);
    expect(sent?.body).toEqual({
      field: "status",
      state: "approved",
      index: 1,
      reason: "Specs met",
      acknowledge: true,
      return_to: "/entities/LOT-000001/",
    });
    expect(sent?.headers.get("If-Match")).toBe('"2"');
  });

  it("names the records a state is signed on, each opening in a new tab", async () => {
    // A lot released on the certificate of analysis issued for it (ADR 0333): its
    // signature names the certificate at its revision, and the dialog opens it.
    onLot([
      {
        ...GIVEN,
        evidence: [
          {
            name: "certificate",
            label: "Certificate of analysis",
            entities: [
              { hrid: "COA-000002", type: "iki/qc_release.CertificateOfAnalysis", revision: 3 },
            ],
            unseen: 0,
          },
        ],
      },
    ]);
    const signed = lot();
    const change = signed.can.sign[0];
    if (!change) throw new Error("The lot has a signed state.");
    answer("GET /api/v1/entities/LOT-000001", {
      ...signed,
      can: {
        ...signed.can,
        sign: [
          {
            ...change,
            evidence: [
              {
                name: "certificate",
                label: "Certificate of analysis",
                description: null,
                entities: [
                  {
                    id: "00000000-0000-7000-8000-00000000c0a2",
                    hrid: "COA-000002",
                    title: "Certificate of analysis · COA-000002",
                    type: "iki/qc_release.CertificateOfAnalysis",
                    type_label: "Certificate of analysis",
                    revision: 3,
                    final: true,
                  },
                ],
                unseen: 1,
              },
            ],
          },
        ],
      },
    });
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    expect(section).toHaveTextContent(
      "on this revision and on the records below, as they are now.",
    );
    expect(within(section).getByText("On its certificate of analysis:")).toBeInTheDocument();
    // The signature opens the certificate at the revision it was given on.
    expect(within(section).getByRole("link", { name: "COA-000002 revision 3" })).toHaveAttribute(
      "href",
      "/entities/COA-000002/revisions/3/",
    );
    await user.click(within(section).getByRole("button", { name: "Sign: QA approval" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Sign LOT-000001: QA approval" });
    expect(dialog).toHaveTextContent(
      "for setting its status to Approved, on these records as they are now:",
    );
    const link = within(dialog).getByRole("link", {
      name: "Certificate of analysis · COA-000002 (opens in a new tab)",
    });
    expect(link).toHaveAttribute("href", "/entities/COA-000002/");
    expect(link).toHaveAttribute("target", "_blank");
    expect(dialog).toHaveTextContent("Certificate of analysis, revision 3, final");
    expect(dialog).toHaveTextContent("Iki also found 1 record in a project you can’t open.");
  });

  it("waits for whether it's a first signature before it can be signed", async () => {
    onLot();
    // What Iki knows of the signer comes later than the dialog opens.
    let release = (): void => undefined;
    answer(
      "GET /api/v1/me/signing",
      () =>
        new Promise((resolve) => {
          release = () => {
            resolve({
              can_sign: true,
              why_not: null,
              acknowledged: false,
              acknowledgment: "My electronic signature is legally binding.",
              provider: "Acme SSO",
              requires_second_factor: false,
              locked: false,
            });
          };
        }),
    );
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    await user.click(within(section).getByRole("button", { name: "Sign: QA approval" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Sign LOT-000001: QA approval" });
    const go = within(dialog).getByRole("button", { name: "Sign in again to sign" });
    expect(go).toHaveAttribute("aria-disabled", "true");
    await user.click(go);
    expect(calls("POST", `/api/v1/entities/${LOT_ID}/signatures`)).toHaveLength(0);
    await act(async () => {
      release();
      await Promise.resolve();
    });
    // Its agreement shows before it can be pressed, not after.
    expect(await within(dialog).findByRole("checkbox", { name: "I agree" })).not.toBeChecked();
    expect(go).not.toHaveAttribute("aria-disabled");
  });

  it("requires a new reason and uses the newly displayed revision after a stale signing", async () => {
    onLot();
    const left = vi.spyOn(leave, "to").mockImplementation(() => undefined);
    answer("GET /api/v1/me/signing", {
      can_sign: true,
      why_not: null,
      acknowledged: true,
      acknowledgment: "",
      provider: "Acme SSO",
      requires_second_factor: false,
      locked: false,
    });
    const route = `/api/v1/entities/${LOT_ID}/signatures`;
    // Another editor saved a valid replacement: Iki refuses revision 2, and the page reads 3.
    answer(`POST ${route}`, () => {
      answer(
        "GET /api/v1/entities/LOT-000001",
        lot({ revision: 3, values: { name: "Lot B", status: "in_review" } }),
      );
      return problem(412, "stale", "It changed: revision 3 is the latest.");
    });
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    await user.click(within(section).getByRole("button", { name: "Sign: QA approval" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.type(within(dialog).getByRole("textbox", { name: "Reason" }), "Specs met");
    await user.click(within(dialog).getByRole("button", { name: "Sign in again to sign" }));
    expect(await screen.findByText(/You sign revision 3/)).toBeInTheDocument();
    expect(left).not.toHaveBeenCalled();
    expect(calls("POST", route).map((call) => call.headers.get("If-Match"))).toEqual(['"2"']);
    const refreshed = screen.getByRole("alertdialog");
    expect(within(refreshed).getByRole("status")).toHaveTextContent("enter your reason again");
    const reason = within(refreshed).getByRole("textbox", { name: "Reason" });
    const sign = within(refreshed).getByRole("button", { name: "Sign in again to sign" });
    expect(reason).toHaveValue("");
    await user.click(sign);
    expect(
      await within(refreshed).findByText("Say why: it’s signed with your signature."),
    ).toBeInTheDocument();
    expect(calls("POST", route)).toHaveLength(1);
    answer(`POST ${route}`, { sign_in_url: `/accounts/signing/${SIGNING_ID}/` });
    await user.type(reason, "Reviewed the updated lot");
    await user.click(sign);
    await waitFor(() => {
      expect(left).toHaveBeenCalledWith(`/accounts/signing/${SIGNING_ID}/`);
    });
    expect(calls("POST", route).at(-1)?.headers.get("If-Match")).toBe('"3"');
    expect(calls("POST", route).at(-1)?.body).toMatchObject({ reason: "Reviewed the updated lot" });
  });

  it("shows what came of signing once back from the identity provider", async () => {
    onLot();
    answer(`GET /api/v1/signings/${SIGNING_ID}`, {
      id: SIGNING_ID,
      status: "failed",
      message: "The identity provider didn’t ask you to sign in again just now.",
      entity: LOT_ID,
      hrid: "LOT-000001",
      field: "status",
      field_label: "Status",
      to: "approved",
      to_label: "Approved",
      index: 1,
      sign_in_url: "",
      expires_at: "2026-11-18T14:13:22Z",
      signature: null,
      set: false,
      state: "in_review",
    });
    const { user, router } = await renderApp(`/entities/LOT-000001/?signing=${SIGNING_ID}`);
    const section = await screen.findByRole("region", { name: "Signatures" });
    const alert = await within(section).findByRole("alert");
    expect(alert).toHaveTextContent(
      "Your signature wasn’t given. The identity provider didn’t ask you to sign in again just now.",
    );
    await user.click(within(alert).getByRole("button", { name: "Dismiss" }));
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
  });

  it("says which state the last signature set, and the state is set only by signing", async () => {
    onLot();
    answer(`GET /api/v1/signings/${SIGNING_ID}`, {
      id: SIGNING_ID,
      status: "signed",
      message: "",
      entity: LOT_ID,
      hrid: "LOT-000001",
      field: "status",
      field_label: "Status",
      to: "approved",
      to_label: "Approved",
      index: 1,
      sign_in_url: "",
      expires_at: "2026-11-18T14:13:22Z",
      signature: SIGNATURE_ID,
      set: true,
      state: "approved",
    });
    await renderApp(`/entities/LOT-000001/?signing=${SIGNING_ID}`);
    const section = await screen.findByRole("region", { name: "Signatures" });
    expect(await within(section).findByRole("status")).toHaveTextContent(
      "You signed LOT-000001. Its Status is Approved now.",
    );
    // Its state field offers the signed state only through its signatures.
    const states = screen.getByRole("region", { name: "States" });
    const set = within(states).getByRole("button", { name: "Set Status" });
    expect(set).toHaveAttribute("aria-disabled", "true");
    expect(set).toHaveAccessibleDescription(/It’s set by signing for it: see its signatures\./);
  });

  it("shows each signature as people read it, checks them again, and withdraws one", async () => {
    onLot([GIVEN]);
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    const given = await within(section).findByRole("list", { name: "Signatures given" });
    expect(given).toHaveTextContent(GIVEN.manifestation);
    expect(given).toHaveTextContent("Waiting for others");
    checking({ revision: 2, entry_revision: null, ok: true }, [GIVEN], false);
    await user.click(within(section).getByRole("button", { name: "Check record and signatures" }));
    expect(await within(given).findByRole("alert")).toHaveTextContent(
      "This signature doesn’t verify:The record's history isn't what was signed.",
    );
    answer(`POST /api/v1/signatures/${SIGNATURE_ID}/withdrawal`, { ...GIVEN, status: "withdrawn" });
    await user.click(
      within(given).getByRole("button", { name: "Withdraw your signature: Review" }),
    );
    const dialog = await screen.findByRole("alertdialog", {
      name: "Withdraw your signature on LOT-000001?",
    });
    const withdraw = within(dialog).getByRole("button", { name: "Withdraw" });
    expect(withdraw).toHaveAttribute("aria-disabled", "true");
    await user.type(within(dialog).getByRole("textbox", { name: /^Reason/ }), "Wrong lot");
    await user.click(withdraw);
    expect(await screen.findByText("You withdrew your signature on LOT-000001.")).toBeVisible();
    expect(calls("POST", `/api/v1/signatures/${SIGNATURE_ID}/withdrawal`).at(-1)?.body).toEqual({
      reason: "Wrong lot",
    });
  });
});

describe("checking a record's current values", () => {
  /** A lot with no signed state: nothing to sign, nothing signed. */
  function unsignedLot(): void {
    onLot();
    const plain = lot();
    answer("GET /api/v1/entities/LOT-000001", { ...plain, can: { ...plain.can, sign: [] } });
  }

  it("checks an unsigned record, and again on request", async () => {
    unsignedLot();
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    expect(section).toHaveTextContent("No signatures on this record.");
    expect(within(section).queryByRole("list", { name: "Signatures given" })).toBeNull();
    checking({ revision: 2, entry_revision: null, ok: true });
    const check = within(section).getByRole("button", { name: "Check record" });
    await user.click(check);
    // No registry entry, so none is named.
    expect(await within(section).findByRole("status")).toHaveTextContent(
      /^Verified This record’s current values match revision 2\.$/,
    );
    checking({ revision: 2, entry_revision: null, ok: false });
    await user.click(check);
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "This record’s current values don’t match revision 2. Ask an Auditor to review it.",
    );
    expect(within(section).queryByRole("status")).toBeNull();
    expect(checks()).toBe(2);
  });

  it("says the record's result once, above its verified signatures, with its entry", async () => {
    onLot([GIVEN]);
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    expect(section).not.toHaveTextContent("No signatures on this record.");
    checking({ revision: 2, entry_revision: 1, ok: true }, [GIVEN]);
    await user.click(within(section).getByRole("button", { name: "Check record and signatures" }));
    const result = await within(section).findByRole("status");
    expect(result).toHaveTextContent(
      "Verified This record’s current values match revision 2 and registry entry revision 1.",
    );
    const given = within(section).getByRole("list", { name: "Signatures given" });
    expect(
      within(given).getByText(/what it signed and the record’s history all check out/),
    ).toBeVisible();
    expect(within(section).getAllByText(/current values match/)).toHaveLength(1);
    // Above the signatures it was checked with.
    expect(result.compareDocumentPosition(given) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("says a signature still verifies when the record's current values don't match", async () => {
    onLot([GIVEN]);
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    checking({ revision: 3, entry_revision: 2, ok: false }, [GIVEN]);
    await user.click(within(section).getByRole("button", { name: "Check record and signatures" }));
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "This record’s current values don’t match revision 3 and registry entry revision 2. " +
        "Ask an Auditor to review it.",
    );
    // What revision 2 signed still holds: its own result.
    const given = within(section).getByRole("list", { name: "Signatures given" });
    expect(within(given).getByText("Verified")).toBeVisible();
    expect(within(given).queryByRole("alert")).toBeNull();
  });

  it("says when a record can't be checked, as neither a match nor a mismatch", async () => {
    unsignedLot();
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    checking({ revision: 2, entry_revision: null, ok: null, detail: UNCHECKED });
    await user.click(within(section).getByRole("button", { name: "Check record" }));
    expect((await within(section).findByRole("status")).textContent).toBe(UNCHECKED);
    expect(within(section).queryByRole("alert")).toBeNull();
    expect(section).not.toHaveTextContent("Verified");
    expect(section).not.toHaveTextContent("current values");
  });

  it("says when the check fails, and shows no earlier result", async () => {
    unsignedLot();
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    checking({ revision: 2, entry_revision: null, ok: true });
    const check = within(section).getByRole("button", { name: "Check record" });
    await user.click(check);
    expect(await within(section).findByRole("status")).toHaveTextContent("match revision 2");
    answer(
      "GET /api/v1/entities/LOT-000001/signatures",
      problem(404, "not_found", "No entity LOT-000001."),
    );
    await user.click(check);
    expect(await within(section).findByRole("alert")).toHaveTextContent("No entity LOT-000001.");
    expect(within(section).queryByRole("status")).toBeNull();
  });
});

describe("how each signature was authenticated", () => {
  const ACR: Schemas["SignatureOut"] = {
    ...GIVEN,
    authentication: { ...GIVEN.authentication, assurance: "oidc_acr", context: "mfa", methods: [] },
  };

  it("says in the record's signatures how each was authenticated, and opens its page", async () => {
    onLot([ACR]);
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}`, ACR);
    const { user, router } = await renderApp("/entities/LOT-000001/");
    const given = await screen.findByRole("list", { name: "Signatures given" });
    expect(given).toHaveTextContent(
      "Signed with a second factor, verified by the identity provider (acr: mfa).",
    );
    await user.click(within(given).getByRole("link", { name: GIVEN.manifestation }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(
        `/entities/LOT-000001/signatures/${SIGNATURE_ID}/`,
      );
    });
    expect(
      await screen.findByRole("heading", { level: 1, name: "Review signature on LOT-000001" }),
    ).toBeVisible();
  });

  it("shows a signature's evidence in full on its own page, and checks it again", async () => {
    onLot([ACR]);
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}`, ACR);
    const { user } = await renderApp(`/entities/LOT-000001/signatures/${SIGNATURE_ID}/`);
    expect(
      await screen.findByRole("heading", { level: 1, name: "Review signature on LOT-000001" }),
    ).toBeVisible();
    // Its own page, not the record's tabs: those are the record as it is now.
    expect(screen.queryByRole("navigation", { name: "Record" })).toBeNull();
    const how = await screen.findByRole("region", { name: "How it was authenticated" });
    expect(how).toHaveTextContent(
      "Signed with a second factor, verified by the identity provider (acr: mfa).",
    );
    expect(how).toHaveTextContent(
      `Iki checked that ${ME.name} signed in again at the identity provider for this signature, ` +
        "and that the provider’s signed ID token gave an authentication context (acr) Iki " +
        "accepts as a second factor: mfa. The provider checks the factors themselves.",
    );
    const facts = Object.fromEntries(
      within(how)
        .getAllByRole("term")
        .map((term) => [term.textContent, term.nextElementSibling?.textContent]),
    );
    expect(facts).toEqual({
      "Check Iki made": "Second factor required (OpenID Connect acr)",
      "Signed in again": "18 Nov 2026, 14:03:20 UTC",
      "Identity provider": "OpenID Connect · https://idp.example.com",
      "Account at the provider": "uid-1",
      "Authentication context (acr)": "mfa",
      "Authentication methods (amr)": "None reported",
    });
    const what = screen.getByRole("region", { name: "What it signed" });
    expect(what).toHaveTextContent("Review. I reviewed this record and found it in order.");
    expect(within(what).getByRole("link", { name: "LOT-000001 revision 2" })).toHaveAttribute(
      "href",
      "/entities/LOT-000001/revisions/2/",
    );
    expect(what).toHaveTextContent("Setting status from In review to Approved, signature 1 of 2");
    expect(what).toHaveTextContent("“Data checked”");
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}/verification`, {
      current: { revision: 2, entry_revision: null, ok: true },
      valid: true,
      verified_at: "2026-11-18T15:00:00Z",
      checks: [],
    });
    const check = screen.getByRole("region", { name: "Check it" });
    await user.click(within(check).getByRole("button", { name: "Check this signature" }));
    await waitFor(() => {
      expect(
        within(check)
          .getAllByRole("status")
          .map((s) => s.textContent),
      ).toEqual([
        "Verified Its key, what it signed and the record’s history all check out.",
        "Verified This record’s current values match revision 2.",
      ]);
    });
  });

  it("says on a signature's page when the record can't be checked", async () => {
    onLot([ACR]);
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}`, ACR);
    const { user } = await renderApp(`/entities/LOT-000001/signatures/${SIGNATURE_ID}/`);
    const check = await screen.findByRole("region", { name: "Check it" });
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}/verification`, {
      current: { revision: 3, entry_revision: null, ok: null, detail: UNCHECKED },
      valid: true,
      verified_at: "2026-11-18T15:00:00Z",
      checks: [],
    });
    await user.click(within(check).getByRole("button", { name: "Check this signature" }));
    await waitFor(() => {
      expect(
        within(check)
          .getAllByRole("status")
          .map((s) => s.textContent),
      ).toEqual([
        "Verified Its key, what it signed and the record’s history all check out.",
        UNCHECKED,
      ]);
    });
    expect(within(check).queryByRole("alert")).toBeNull();
  });

  it("checks a signature apart from the record's current values on its own page", async () => {
    onLot([ACR]);
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}`, ACR);
    const { user } = await renderApp(`/entities/LOT-000001/signatures/${SIGNATURE_ID}/`);
    const check = await screen.findByRole("region", { name: "Check it" });
    expect(check).toHaveTextContent(
      "It also checks the record’s current values against its latest revision.",
    );
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}/verification`, {
      current: { revision: 3, entry_revision: 2, ok: false },
      valid: true,
      verified_at: "2026-11-18T15:00:00Z",
      checks: [],
    });
    const button = within(check).getByRole("button", { name: "Check this signature" });
    await user.click(button);
    // The signature still holds revision 2, which it signed.
    expect(await within(check).findByRole("status")).toHaveTextContent(
      "Verified Its key, what it signed and the record’s history all check out.",
    );
    expect(within(check).getByRole("alert")).toHaveTextContent(
      "This record’s current values don’t match revision 3 and registry entry revision 2. " +
        "Ask an Auditor to review it.",
    );
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}/verification`, {
      current: { revision: 3, entry_revision: 2, ok: true },
      valid: true,
      verified_at: "2026-11-18T15:05:00Z",
      checks: [],
    });
    await user.click(button);
    await waitFor(() => {
      expect(within(check).queryByRole("alert")).toBeNull();
    });
    expect(within(check).getAllByRole("status")[1]).toHaveTextContent(
      "This record’s current values match revision 3 and registry entry revision 2.",
    );
  });

  it("says when how a signature was authenticated wasn't recorded, and claims no check", async () => {
    const older: Schemas["SignatureOut"] = {
      ...GIVEN,
      authentication: { ...GIVEN.authentication, assurance: null },
    };
    onLot([older]);
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}`, older);
    await renderApp(`/entities/LOT-000001/signatures/${SIGNATURE_ID}/`);
    const how = await screen.findByRole("region", { name: "How it was authenticated" });
    expect(how).toHaveTextContent("How this sign-in was authenticated wasn’t recorded.");
    expect(how).toHaveTextContent("Check Iki madeNot recorded");
    // What the provider reported is still shown, as it reported it.
    expect(how).toHaveTextContent("Authentication methods (amr)pwd, otp");
    expect(how).not.toHaveTextContent("verified by the identity provider");
  });

  it("shows a SAML signature's context without OpenID Connect's methods", async () => {
    const saml: Schemas["SignatureOut"] = {
      ...GIVEN,
      authentication: {
        ...GIVEN.authentication,
        protocol: "saml",
        methods: [],
        assurance: "saml_context",
        context: "urn:oasis:names:tc:SAML:2.0:ac:classes:MultiFactor",
      },
    };
    onLot([saml]);
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}`, saml);
    await renderApp(`/entities/LOT-000001/signatures/${SIGNATURE_ID}/`);
    const how = await screen.findByRole("region", { name: "How it was authenticated" });
    expect(how).toHaveTextContent(
      "Authentication context (AuthnContextClassRef)" +
        "urn:oasis:names:tc:SAML:2.0:ac:classes:MultiFactor",
    );
    expect(how).toHaveTextContent("Identity providerSAML 2.0 · https://idp.example.com");
    expect(how).not.toHaveTextContent("amr");
  });

  it("doesn't show another record's signature under this record", async () => {
    onLot([]);
    answer(`GET /api/v1/signatures/${SIGNATURE_ID}`, {
      ...GIVEN,
      entity: "00000000-0000-7000-8000-00000000e799",
      hrid: "LOT-000009",
    });
    await renderApp(`/entities/LOT-000001/signatures/${SIGNATURE_ID}/`);
    expect(await screen.findByRole("heading", { level: 1, name: "Not found" })).toBeVisible();
  });

  it("says in the Sign dialog when Iki requires a second factor", async () => {
    onLot();
    answer("GET /api/v1/me/signing", {
      can_sign: true,
      why_not: null,
      acknowledged: true,
      acknowledgment: "",
      provider: "Acme SSO",
      requires_second_factor: true,
      locked: false,
    });
    const { user } = await renderApp("/entities/LOT-000001/");
    const section = await screen.findByRole("region", { name: "Signatures" });
    await user.click(within(section).getByRole("button", { name: "Sign: QA approval" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Sign LOT-000001: QA approval" });
    expect(
      await within(dialog).findByText(/Iki requires a second factor for this signature\./),
    ).toHaveTextContent(
      "Next, Acme SSO asks you to sign in again. Iki requires a second factor for this " +
        "signature. That sign-in is your signature. It’s kept with your name, the date and " +
        "time, what it means and how you signed in, and can’t be changed or taken off the record.",
    );
  });
});
