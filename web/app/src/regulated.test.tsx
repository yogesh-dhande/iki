/**
 * Whether a project is regulated (ADR 0392), in its settings: then every correction to any
 * of its records needs a reason. Its Admins turn it on, and only an Org Admin turns it off,
 * each with a reason. Against a fake API.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { formatDateTime } from "./entities";
import { renderApp } from "./entity-fixtures";
import { answer, calls, page, problem, project, signedIn, type Sent } from "./test-server";

const CHANGED_AT = "2026-12-01T17:30:00Z";
const ROSALIND = { id: "00000000-0000-7000-8000-000000000001", name: "Rosalind Franklin" };

/** The project as Iki serves it, changing as its PATCH answers. */
function serve(atlas: Schemas["ProjectOut"]): void {
  let now = atlas;
  answer("GET /api/v1/projects", () => page([now]));
  answer(`PATCH /api/v1/projects/${atlas.id}`, ({ body }: Sent) => {
    const { regulated } = body as { regulated: boolean };
    now = {
      ...now,
      regulated,
      regulated_changed_by: ROSALIND,
      regulated_changed_at: CHANGED_AT,
      can: { ...now.can, change_regulated: !regulated },
    };
    return now;
  });
}

async function regulatedCard(): Promise<HTMLElement> {
  const heading = await screen.findByRole("heading", { name: "Regulated corrections" });
  const card = heading.closest("section");
  if (!card) throw new Error("no Regulated corrections card");
  return card;
}

describe("a project's regulated corrections", () => {
  it("are turned on by its Admins, with a reason", async () => {
    signedIn();
    const atlas = project({ can: { ...project().can, change_regulated: true } });
    serve(atlas);
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const card = await regulatedCard();
    expect(card).toHaveTextContent(
      "Kinase Atlas isn’t regulated. A correction needs a reason only where the record’s review flow asks for one, such as Regulated QC.",
    );

    await user.click(within(card).getByRole("button", { name: "Turn on regulated corrections" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Make Kinase Atlas regulated?" });
    expect(dialog).toHaveTextContent(
      "From now on, every correction to its records needs a reason: changing or clearing a saved value, whatever the record’s review flow, and archiving or restoring one. Nothing already recorded changes.",
    );
    expect(dialog).toHaveTextContent("Only an Org Admin can turn it off again.");
    await user.click(within(dialog).getByRole("button", { name: "Make it regulated" }));
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAccessibleDescription(
      "Give a reason for turning it on. It’s kept in the project’s history, with your name.",
    );
    expect(calls("PATCH")).toHaveLength(0);

    await user.type(reason, "  GLP study KA-2027-01 starts here.  ");
    await user.click(within(dialog).getByRole("button", { name: "Make it regulated" }));
    expect(
      await screen.findByText("Kinase Atlas is regulated now. Every correction needs a reason."),
    ).toBeInTheDocument();
    // Only the switch and its reason are sent.
    expect(calls("PATCH").map((c) => c.body)).toEqual([
      { regulated: true, reason: "GLP study KA-2027-01 starts here." },
    ]);
    await waitFor(() => {
      expect(card).toHaveTextContent("Kinase Atlas is regulated. Every correction needs a reason.");
    });
    expect(card).toHaveTextContent(
      `Turned on by Rosalind Franklin, ${formatDateTime(CHANGED_AT)}.`,
    );
    expect(card).toHaveTextContent("Choosing a Research flow in a starter doesn’t turn this off.");
  });

  it("are turned off only by an Org Admin, who's told what that does and doesn't do", async () => {
    signedIn();
    const atlas = project({
      regulated: true,
      regulated_changed_by: { id: "00000000-0000-7000-8000-000000000002", name: "Dana Okafor" },
      regulated_changed_at: "2026-11-02T09:00:00Z",
      can: { ...project().can, change_regulated: true },
    });
    serve(atlas);
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const card = await regulatedCard();
    expect(card).toHaveTextContent(
      "Kinase Atlas is regulated. Every correction needs a reason. That’s changing or clearing a saved value on any of its records, whatever their review flow, and archiving or restoring one. Filling in an empty field doesn’t need one.",
    );
    expect(card).toHaveTextContent(
      `Turned on by Dana Okafor, ${formatDateTime("2026-11-02T09:00:00Z")}.`,
    );

    await user.click(within(card).getByRole("button", { name: "Turn off regulated corrections" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Turn off regulated corrections in Kinase Atlas?",
    });
    expect(dialog).toHaveTextContent(
      "Corrections from now on won’t need a reason unless the record’s review flow asks for one.",
    );
    expect(dialog).toHaveTextContent(
      "It doesn’t change its history: every revision and reason already recorded stays as it is.",
    );
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await user.type(reason, "Study KA-2027-01 closed; discovery work only from now.");

    // Iki refuses a reason it can't keep, at the reason.
    const refused = "Give a reason for this change in 2,000 characters or fewer.";
    answer(
      `PATCH /api/v1/projects/${atlas.id}`,
      problem(409, "refused", refused, [{ pointer: "#/reason", detail: refused }]),
    );
    await user.click(within(dialog).getByRole("button", { name: "Turn it off" }));
    await waitFor(() => {
      expect(reason).toHaveAttribute("aria-invalid", "true");
    });
    expect(reason).toHaveAccessibleDescription(new RegExp(`^${refused}`));
    expect(reason).toHaveFocus();

    serve(atlas);
    await user.click(within(dialog).getByRole("button", { name: "Turn it off" }));
    expect(await screen.findByText("Kinase Atlas isn’t regulated now.")).toBeInTheDocument();
    expect(calls("PATCH").map((c) => c.body)).toEqual([
      { regulated: false, reason: "Study KA-2027-01 closed; discovery work only from now." },
      { regulated: false, reason: "Study KA-2027-01 closed; discovery work only from now." },
    ]);
    await waitFor(() => {
      expect(card).toHaveTextContent(
        `Turned off by Rosalind Franklin, ${formatDateTime(CHANGED_AT)}.`,
      );
    });
  });

  it("say who can change them, to an Admin who can't", async () => {
    signedIn();
    serve(project({ regulated: true }));
    await renderApp("/projects/kinase-atlas/settings/");
    const card = await regulatedCard();
    expect(card).toHaveTextContent("Only an Org Admin can turn it off.");
    expect(within(card).queryByRole("button")).not.toBeInTheDocument();
  });

  it("are shown to every member, with who can turn them on", async () => {
    signedIn();
    const atlas = project({
      my_role: "viewer",
      can: { ...project().can, manage: false, edit: false },
    });
    serve(atlas);
    await renderApp("/projects/kinase-atlas/settings/");
    const card = await regulatedCard();
    expect(card).toHaveTextContent("Kinase Atlas isn’t regulated.");
    expect(card).toHaveTextContent(
      "The project’s Admins can turn it on. Only an Org Admin can turn it off again.",
    );
    expect(within(card).queryByRole("button")).not.toBeInTheDocument();
  });

  it("can be turned off by an Org Admin without a role in the project", async () => {
    signedIn();
    serve(
      project({
        regulated: true,
        my_role: null,
        can: { ...project().can, manage: false, edit: false, change_regulated: true },
      }),
    );
    await renderApp("/projects/kinase-atlas/settings/");
    expect(
      await screen.findByText("Only the project’s Admins can change its other settings."),
    ).toBeInTheDocument();
    const card = await regulatedCard();
    expect(
      within(card).getByRole("button", { name: "Turn off regulated corrections" }),
    ).toBeInTheDocument();
  });

  it("can't change while the project is archived", async () => {
    signedIn();
    serve(project({ archived: true, can: { ...project().can, change_regulated: false } }));
    await renderApp("/projects/kinase-atlas/settings/");
    const card = await regulatedCard();
    expect(card).toHaveTextContent("Restore the project to change it.");
  });
});
