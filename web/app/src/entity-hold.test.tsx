/**
 * A record's hold (ADR 0321) on its page, against a fake API: the banner saying why it's
 * held, by whom, as which role and who lifts it, apart from a rule's holds; putting it on
 * hold, as the role chosen; lifting it; and the API's refusals said in the dialog.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  entity,
  field,
  moreAction,
  moreActions,
  PROTEIN,
  renderApp,
  revision,
  withTypes,
} from "./entity-fixtures";
import { answer, calls, page, problem, stale } from "./test-server";

const VIAL_ID = "00000000-0000-7000-8000-00000000d301";
const HOLD = `POST /api/v1/entities/${VIAL_ID}/hold`;
const LIFT = `POST /api/v1/entities/${VIAL_ID}/hold/lift`;
const QA = { name: "iki/lab_roles.qa", label: "QA" };
const COORDINATOR = { name: "iki/lab_roles.coordinator", label: "Coordinator" };
const ANALYST = { name: "iki/lab_roles.analyst", label: "Analyst" };
const DANA = {
  id: "00000000-0000-7000-8000-00000000a201",
  email: "dana.okafor@example.org",
  name: "Dana Okafor",
  active: true,
  kind: "person" as const,
  imported_from: "",
};
const EXCURSION = "Fridge FR-04 (2–8 °C) alarmed at 14 °C for 3 h overnight; DEV-2026-041 opened.";

function made(name: string, label: string, type: string) {
  return field({ name, label, type, plugin: "iki/inventory", computed: true, made_by: "holds" });
}

const TUBE: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "iki/inventory.Tube",
  plugin: "iki/inventory",
  label: "Tube",
  label_plural: "Tubes",
  description: null,
  hrid_prefix: "TUB",
  identity: [],
  fields: [
    field({ name: "name", label: "Name", type: "string", plugin: "iki/inventory" }),
    made("on_hold", "On hold", "bool"),
    made("hold_reason", "Hold reason", "text"),
    made("held_as", "Held as", "string"),
  ],
};

function hold(more: Partial<Schemas["OnHoldOut"]> = {}): Schemas["OnHoldOut"] {
  return {
    reason: EXCURSION,
    held_as: QA.name,
    held_as_label: QA.label,
    held_by: DANA,
    agent: null,
    via: "web",
    held_at: "2026-11-27T07:40:00Z",
    revision: 3,
    lifted_by: [QA],
    blocks: ["draw", "transfer", "split"],
    ...more,
  };
}

function can(more: Partial<Schemas["HoldCan"]> = {}): Schemas["HoldCan"] {
  return {
    set: false,
    set_as: [],
    set_why_not: null,
    lift: false,
    lift_why_not: null,
    ...more,
  };
}

function vial(
  held: Schemas["OnHoldOut"] | null,
  holding: Schemas["HoldCan"],
  more: Partial<Schemas["EntityOut"]> = {},
): Schemas["EntityOut"] {
  return entity({
    id: VIAL_ID,
    hrid: "TUB-000123",
    type: TUBE.name,
    revision: held ? 3 : 2,
    values: {
      name: "mAb-17 2 mg/mL, 0.5 mL",
      on_hold: held !== null,
      hold_reason: held?.reason ?? null,
      held_as: held?.held_as ?? null,
    },
    hold: held,
    can: {
      edit: true,
      correct: false,
      edit_amount: false,
      draw: false,
      states: {},
      sign: [],
      hold: holding,
    },
    ...more,
  });
}

function onVial(found: Schemas["EntityOut"]): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, TUBE]));
  answer("GET /api/v1/entities/TUB-000123", found);
  answer("GET /api/v1/entities/TUB-000123/provenance", {});
  answer("GET /api/v1/entities/TUB-000123/projects", page([]));
}

describe("a record's hold", () => {
  it("says why it's held, by whom, as which role and who lifts it, apart from a rule's holds", async () => {
    // A coordinator reads QA's hold: only QA lifts it, so there's no Lift for them.
    onVial(
      vial(
        hold(),
        can({
          set_why_not: "It's on hold already: its hold is lifted before another is set.",
          lift_why_not: "It needs someone with the QA role in Kinase Atlas.",
        }),
      ),
    );
    await renderApp("/entities/TUB-000123/");
    const banner = await screen.findByRole("region", { name: "On hold" });
    expect(banner).toHaveTextContent(`“${EXCURSION}”`);
    expect(banner).toHaveTextContent("Put on hold by Dana Okafor, as QA, in the web app,");
    expect(banner).toHaveTextContent("(revision 3)");
    expect(banner).toHaveTextContent(
      "It can’t be drawn from, transferred or split until its hold is lifted.",
    );
    expect(banner).toHaveTextContent("Lifted by QA.");
    expect(banner).toHaveTextContent(
      "You can’t lift it: It needs someone with the QA role in Kinase Atlas.",
    );
    expect(within(banner).queryByRole("button", { name: "Lift hold" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Needs review" })).not.toBeInTheDocument();
    expect(screen.getByText("On hold", { selector: ".badge" })).toBeInTheDocument();
  });

  it("says a regulated record's hold is lifted by a person in Iki", async () => {
    onVial(
      vial(
        hold(),
        can({
          lift_why_not: "A person must lift this hold in Iki because the record is regulated.",
        }),
      ),
    );
    await renderApp("/entities/TUB-000123/");
    const banner = await screen.findByRole("region", { name: "On hold" });
    expect(banner).toHaveTextContent("Lifted by QA.");
    expect(within(banner).getByText(/^You can’t lift it/)).toHaveTextContent(
      "You can’t lift it: A person must lift this hold in Iki because the record is regulated.",
    );
    expect(within(banner).queryByRole("button", { name: "Lift hold" })).not.toBeInTheDocument();
  });

  it("says a run held it, and that an instrument can't be booked", async () => {
    onVial(
      vial(
        hold({
          via: "run",
          held_as: ANALYST.name,
          held_as_label: ANALYST.label,
          reason: "HPLC-02 failed system suitability: resolution 1.2, under 2.0.",
          lifted_by: [{ name: "iki/lab_roles.engineer", label: "Engineer" }, QA],
          blocks: ["book"],
        }),
        can(),
      ),
    );
    await renderApp("/entities/TUB-000123/");
    const banner = await screen.findByRole("region", { name: "On hold" });
    expect(banner).toHaveTextContent("Put on hold by Dana Okafor, as Analyst, by a run,");
    expect(banner).toHaveTextContent("It can’t be booked until its hold is lifted.");
    expect(banner).toHaveTextContent("Lifted by Engineer or QA.");
  });

  it("says a derived hold is held because its source is, and who held that", async () => {
    const MIA = { ...DANA, id: "00000000-0000-7000-8000-00000000a202", name: "Mia Hartmann" };
    onVial(
      vial(
        hold({
          via: "run",
          held_as: COORDINATOR.name,
          held_as_label: COORDINATOR.label,
          held_by: MIA,
          reason: `Held because TUB-000101 is on hold (QA: ${EXCURSION})`,
          because: {
            id: "00000000-0000-7000-8000-00000000d300",
            hrid: "TUB-000101",
            revision: 5,
            reason: EXCURSION,
            held_as: QA.name,
            held_as_label: QA.label,
            held_by: DANA,
            held_at: "2026-11-27T07:30:00Z",
          },
        }),
        can({ lift_why_not: "This hold extends one set as QA, so it's lifted by QA." }),
      ),
    );
    await renderApp("/entities/TUB-000123/");
    const banner = await screen.findByRole("region", { name: "On hold" });
    expect(banner).toHaveTextContent(
      `Held because TUB-000101 is on hold (QA: “${EXCURSION}”), put on hold by Dana Okafor.`,
    );
    expect(within(banner).getByRole("link", { name: "TUB-000101" })).toHaveAttribute(
      "href",
      "/entities/00000000-0000-7000-8000-00000000d300/",
    );
    // Whoever extended it is named as themselves: no claim to QA's role.
    expect(banner).toHaveTextContent("Extended to it by Mia Hartmann, as Coordinator, by a run,");
    expect(banner).not.toHaveTextContent("Mia Hartmann, as QA");
    expect(banner).toHaveTextContent("Lifted by QA.");
  });

  it("says when the hold a derived hold extends was lifted, and that this one stays", async () => {
    const SAM = { ...DANA, id: "00000000-0000-7000-8000-00000000a203", name: "Sam Achebe" };
    onVial(
      vial(
        hold({
          via: "run",
          reason: `Held because TUB-000101 is on hold (QA: ${EXCURSION})`,
          because: {
            id: "00000000-0000-7000-8000-00000000d300",
            hrid: "TUB-000101",
            revision: 5,
            reason: EXCURSION,
            held_as: QA.name,
            held_as_label: QA.label,
            held_by: DANA,
            held_at: "2026-11-27T07:30:00Z",
            lifted: { revision: 7, lifted_by: SAM, lifted_at: "2026-11-28T09:00:00Z" },
          },
        }),
        can(),
      ),
    );
    await renderApp("/entities/TUB-000123/");
    const banner = await screen.findByRole("region", { name: "On hold" });
    expect(banner).toHaveTextContent(
      `Held because TUB-000101 was on hold (QA: “${EXCURSION}”), put on hold by Dana Okafor. That hold was lifted by Sam Achebe,`,
    );
    expect(banner).toHaveTextContent("(revision 7); this one stays until it’s lifted too.");
    expect(banner).not.toHaveTextContent("is on hold");
  });

  it("is lifted by QA with a reason, from the revision they read", async () => {
    onVial(vial(hold(), can({ lift: true, set_why_not: "It's on hold already." })));
    answer(LIFT, vial(null, can({ set: true, set_as: [QA] }), { revision: 4 }));
    const { user } = await renderApp("/entities/TUB-000123/");
    const banner = await screen.findByRole("region", { name: "On hold" });
    await user.click(within(banner).getByRole("button", { name: "Lift hold" }));
    const dialog = await screen.findByRole("dialog", { name: "Lift the hold on TUB-000123" });
    expect(dialog).toHaveTextContent("Held by Dana Okafor, as QA, in the web app");
    expect(dialog).toHaveTextContent("Lifting it changes nothing else.");
    await user.click(within(dialog).getByRole("button", { name: "Lift hold" }));
    expect(await within(dialog).findByText("Say why its hold is lifted.")).toBeInTheDocument();
    expect(calls("POST", `/api/v1/entities/${VIAL_ID}/hold/lift`)).toHaveLength(0);
    // Said at the top of the dialog, and focus goes to the field that needs it.
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Check the highlighted fields.",
    );
    await waitFor(() => {
      expect(within(dialog).getByRole("textbox", { name: /^Reason/ })).toHaveFocus();
    });

    await user.type(
      within(dialog).getByRole("textbox", { name: /^Reason/ }),
      "Stability data cover 14 °C for 3 h; DEV-2026-041 closed, no impact.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Lift hold" }));
    expect(await screen.findByText("The hold on TUB-000123 is lifted.")).toBeInTheDocument();
    const sent = calls("POST", `/api/v1/entities/${VIAL_ID}/hold/lift`)[0];
    expect(sent?.body).toEqual({
      reason: "Stability data cover 14 °C for 3 h; DEV-2026-041 closed, no impact.",
    });
    expect(sent?.headers.get("If-Match")).toBe('"3"');
  });

  it("is put on hold as the role chosen, when the person holds several", async () => {
    onVial(vial(null, can({ set: true, set_as: [COORDINATOR, QA] })));
    answer(HOLD, vial(hold(), can({ lift: true })));
    const { user } = await renderApp("/entities/TUB-000123/");
    await screen.findByRole("heading", { name: /TUB-000123|mAb-17/ });
    await moreAction(user, "TUB-000123", "Put on hold…");
    const dialog = await screen.findByRole("alertdialog", { name: "Put TUB-000123 on hold" });
    const roles = within(dialog).getByRole("group", { name: /^Hold it as/ });
    expect(
      within(roles)
        .getAllByRole("radio")
        .map((r) => r.getAttribute("value")),
    ).toEqual([COORDINATOR.name, QA.name]);
    // Never guessed: the role decides who lifts it.
    expect(within(roles).getByRole("radio", { name: "QA" })).not.toBeChecked();
    await user.type(within(dialog).getByRole("textbox", { name: /^Reason/ }), EXCURSION);
    await user.click(within(dialog).getByRole("button", { name: "Put on hold" }));
    expect(await within(dialog).findByText("Choose the role you hold it as.")).toBeInTheDocument();
    expect(calls("POST", `/api/v1/entities/${VIAL_ID}/hold`)).toHaveLength(0);
    await waitFor(() => {
      expect(within(roles).getByRole("radio", { name: "Coordinator" })).toHaveFocus();
    });

    await user.click(within(roles).getByRole("radio", { name: "QA" }));
    await user.click(within(dialog).getByRole("button", { name: "Put on hold" }));
    expect(await screen.findByText("TUB-000123 is on hold now.")).toBeInTheDocument();
    const sent = calls("POST", `/api/v1/entities/${VIAL_ID}/hold`)[0];
    expect(sent?.body).toEqual({ reason: EXCURSION, role: QA.name });
    expect(sent?.headers.get("If-Match")).toBe('"2"');
  });

  it("is put on hold as the person's one role without asking", async () => {
    onVial(vial(null, can({ set: true, set_as: [ANALYST] })));
    answer(HOLD, vial(hold({ held_as: ANALYST.name, held_as_label: ANALYST.label }), can()));
    const { user } = await renderApp("/entities/TUB-000123/");
    await screen.findByRole("heading", { name: /TUB-000123|mAb-17/ });
    await moreAction(user, "TUB-000123", "Put on hold…");
    const dialog = await screen.findByRole("alertdialog", { name: "Put TUB-000123 on hold" });
    expect(dialog).toHaveTextContent("You hold it as Analyst, which decides who lifts the hold.");
    expect(within(dialog).queryByRole("group", { name: /^Hold it as/ })).not.toBeInTheDocument();
    await user.type(
      within(dialog).getByRole("textbox", { name: /^Reason/ }),
      "Cap cracked on receipt.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Put on hold" }));
    expect(await screen.findByText("TUB-000123 is on hold now.")).toBeInTheDocument();
    expect(calls("POST", `/api/v1/entities/${VIAL_ID}/hold`)[0]?.body).toEqual({
      reason: "Cap cracked on receipt.",
    });
  });

  it("isn't offered to someone without a role that holds it", async () => {
    onVial(
      vial(
        null,
        can({ set_why_not: "It needs someone with the Analyst, Coordinator or QA role." }),
      ),
    );
    const { user } = await renderApp("/entities/TUB-000123/");
    await screen.findByRole("heading", { name: /TUB-000123|mAb-17/ });
    expect(await moreActions(user, "TUB-000123")).not.toContain("Put on hold…");
    expect(screen.queryByRole("region", { name: "On hold" })).not.toBeInTheDocument();
  });

  it("says in the dialog why Iki refused it", async () => {
    onVial(vial(null, can({ set: true, set_as: [COORDINATOR, QA] })));
    answer(HOLD, () =>
      problem(422, "hold_role_required", "Say which role you're holding it as.", [
        { pointer: "#/role", detail: "`iki/lab_roles.coordinator` doesn't put it on hold." },
      ]),
    );
    const { user } = await renderApp("/entities/TUB-000123/");
    await screen.findByRole("heading", { name: /TUB-000123|mAb-17/ });
    await moreAction(user, "TUB-000123", "Put on hold…");
    const dialog = await screen.findByRole("alertdialog", { name: "Put TUB-000123 on hold" });
    await user.click(within(dialog).getByRole("radio", { name: "Coordinator" }));
    await user.type(within(dialog).getByRole("textbox", { name: /^Reason/ }), EXCURSION);
    await user.click(within(dialog).getByRole("button", { name: "Put on hold" }));
    expect(
      await within(dialog).findByText("`iki/lab_roles.coordinator` doesn't put it on hold."),
    ).toBeInTheDocument();

    answer(HOLD, () =>
      problem(
        409,
        "already_on_hold",
        "TUB-000123 is on hold already: its hold is lifted before another is set.",
      ),
    );
    await user.click(within(dialog).getByRole("button", { name: "Put on hold" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "TUB-000123 is on hold already",
    );
  });

  it("says when someone changed it first", async () => {
    onVial(vial(null, can({ set: true, set_as: [QA] })));
    answer(HOLD, () => {
      answer(
        "GET /api/v1/entities/TUB-000123",
        vial(null, can({ set: true, set_as: [QA] }), {
          revision: 3,
          values: { name: "mAb-17 2 mg/mL, 0.45 mL", on_hold: false },
        }),
      );
      return stale(3);
    });
    const { user } = await renderApp("/entities/TUB-000123/");
    await screen.findByRole("heading", { name: /TUB-000123|mAb-17/ });
    await moreAction(user, "TUB-000123", "Put on hold…");
    const dialog = await screen.findByRole("alertdialog", { name: "Put TUB-000123 on hold" });
    await user.type(within(dialog).getByRole("textbox", { name: /^Reason/ }), EXCURSION);
    await user.click(within(dialog).getByRole("button", { name: "Put on hold" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Someone changed it while this was open.",
    );
  });

  it("names its revisions in the audit trail", async () => {
    onVial(vial(null, can()));
    answer(
      "GET /api/v1/entities/TUB-000123/revisions",
      page([
        revision({
          number: 4,
          kind: "hold_lifted" as never,
          changed_fields: ["on_hold", "hold_reason", "held_as"],
          reason: "DEV-2026-041 closed, no impact.",
        }),
        revision({
          number: 3,
          kind: "held" as never,
          changed_fields: ["on_hold", "hold_reason", "held_as"],
          reason: EXCURSION,
        }),
        revision({ number: 1, changed_fields: ["name"] }),
      ]),
    );
    await renderApp("/entities/TUB-000123/audit/");
    expect(await screen.findByText(/^Revision 4: Hold lifted/)).toBeInTheDocument();
    expect(screen.getByText(/^Revision 3: Put on hold/)).toBeInTheDocument();
    expect(screen.getByText(`“${EXCURSION}”`)).toBeInTheDocument();
  });
});
