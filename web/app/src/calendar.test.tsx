/**
 * The calendar Iki judges dates by (DA-S-5), against a fake API: zones named with their
 * offsets, the one picker that chooses them, the deployment's zone for new projects, a
 * project's own zone, and the date the Stock page checked stock for.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { calendarText, zoneLabel } from "./calendar";
import { renderApp } from "./entity-fixtures";
import { answer, calls, ME, page, problem, project, signedIn } from "./test-server";

const WINTER = Date.UTC(2026, 11, 10, 12);
const SUMMER = Date.UTC(2026, 6, 10, 12);

describe("a time zone's name", () => {
  it("says its offset from UTC on the day, as the setup page does", () => {
    expect(zoneLabel("Asia/Tokyo", WINTER)).toBe("Asia/Tokyo (UTC+9)");
    expect(zoneLabel("Asia/Kolkata", WINTER)).toBe("Asia/Kolkata (UTC+5:30)");
    expect(zoneLabel("America/Los_Angeles", WINTER)).toBe("America/Los_Angeles (UTC-8)");
    expect(zoneLabel("America/Los_Angeles", SUMMER)).toBe("America/Los_Angeles (UTC-7)");
    expect(zoneLabel("Europe/London", WINTER)).toBe("Europe/London (UTC+0)");
    expect(zoneLabel("UTC", WINTER)).toBe("UTC");
  });

  it("says a project date with its zone's offset on that date", () => {
    expect(calendarText({ today: "2026-12-10", time_zone: "Asia/Tokyo" })).toBe(
      "10 Dec 2026 in Asia/Tokyo (UTC+9)",
    );
    expect(calendarText({ today: "2026-07-10", time_zone: "America/Los_Angeles" })).toBe(
      "10 Jul 2026 in America/Los_Angeles (UTC-7)",
    );
  });
});

const ORG_ADMIN = { ...ME.can, manage_org: true };

describe("the deployment's time zone", () => {
  it("is chosen from a searchable list and saved for new projects", async () => {
    signedIn({ can: ORG_ADMIN });
    answer("GET /api/v1/deployment/calendar", { time_zone: "UTC" });
    answer("PATCH /api/v1/deployment/calendar", { time_zone: "Asia/Tokyo" });
    const { user } = await renderApp("/admin/time-zone/");
    expect(
      await screen.findByRole("heading", { level: 1, name: "Deployment time zone" }),
    ).toBeVisible();
    expect(
      screen.getAllByText("This sets the default time zone for new projects.")[0],
    ).toBeInTheDocument();
    const picker = await screen.findByRole("combobox", { name: "Time zone for new projects" });
    expect(picker).toHaveValue("UTC");
    expect(screen.getByRole("button", { name: "Save" })).toHaveAttribute("aria-disabled", "true");

    await user.clear(picker);
    await user.type(picker, "tokyo");
    const listbox = await screen.findByRole("listbox");
    expect(
      within(listbox)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Asia/Tokyo (UTC+9)"]);
    await user.click(within(listbox).getByRole("option", { name: "Asia/Tokyo (UTC+9)" }));
    expect(picker).toHaveValue("Asia/Tokyo (UTC+9)");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("New projects start in Asia/Tokyo (UTC+9) now.")).toBeVisible();
    expect(calls("PATCH", "/api/v1/deployment/calendar")[0]?.body).toEqual({
      time_zone: "Asia/Tokyo",
    });
  });

  it("finds a zone by its city's words and says a zone Iki refuses at its field", async () => {
    signedIn({ can: ORG_ADMIN });
    answer("GET /api/v1/deployment/calendar", { time_zone: "UTC" });
    const refusal = "Choose an IANA time zone, such as Asia/Tokyo or America/Los_Angeles.";
    answer(
      "PATCH /api/v1/deployment/calendar",
      problem(422, "validation_failed", refusal, [{ pointer: "#/time_zone", detail: refusal }]),
    );
    const { user } = await renderApp("/admin/time-zone/");
    const picker = await screen.findByRole("combobox", { name: "Time zone for new projects" });
    await user.clear(picker);
    await user.type(picker, "new york");
    await user.click(await screen.findByRole("option", { name: /America\/New_York/ }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText(refusal)).toBeVisible();
    await waitFor(() => {
      expect(picker).toHaveAttribute("aria-invalid", "true");
    });
    expect(picker).toHaveFocus();
  });
});

describe("a project's time zone", () => {
  it("is set by its Admins in its settings", async () => {
    signedIn();
    const atlas = project();
    answer("GET /api/v1/projects", page([atlas]));
    answer(`PATCH /api/v1/projects/${atlas.id}`, project({ time_zone: "Europe/Berlin" }));
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const card = screen.getByRole("heading", { name: "Time zone" }).closest("section");
    if (!card) throw new Error("no Time zone card");
    const picker = await within(card).findByRole("combobox", { name: "Project time zone" });
    expect(picker).toHaveValue(zoneLabel("America/Los_Angeles"));
    expect(card).toHaveTextContent(
      "Iki uses this time zone for expiry, retest, and other date checks in this project.",
    );

    await user.clear(picker);
    await user.type(picker, "berlin");
    await user.click(await screen.findByRole("option", { name: /Europe\/Berlin/ }));
    await user.click(within(card).getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText(`Kinase Atlas judges dates in ${zoneLabel("Europe/Berlin")} now.`),
    ).toBeVisible();
    expect(calls("PATCH", `/api/v1/projects/${atlas.id}`)[0]?.body).toEqual({
      time_zone: "Europe/Berlin",
    });
  });

  it("is shown, not offered, to its other members", async () => {
    signedIn();
    const atlas = project({
      my_role: "editor",
      time_zone: "Asia/Tokyo",
      can: { ...project().can, manage: false },
    });
    answer("GET /api/v1/projects", page([atlas]));
    await renderApp("/projects/kinase-atlas/settings/");
    const card = screen.getByRole("heading", { name: "Time zone" }).closest("section");
    if (!card) throw new Error("no Time zone card");
    expect(card).toHaveTextContent(`Kinase Atlas is in ${zoneLabel("Asia/Tokyo")}.`);
    expect(card).toHaveTextContent("Only the project’s Admins can change it.");
    expect(within(card).queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("starts as the deployment's, unless another is chosen for a new project", async () => {
    signedIn();
    answer("GET /api/v1/teams", page([project().team]));
    answer("GET /api/v1/registries", page([]));
    answer("GET /api/v1/deployment/calendar", { time_zone: "Asia/Tokyo" });
    answer("POST /api/v1/projects", project({ time_zone: "Asia/Kolkata" }));
    const { user } = await renderApp("/projects/new/");
    const picker = await screen.findByRole("combobox", { name: "Time zone" });
    expect(picker).toHaveValue(zoneLabel("Asia/Tokyo"));
    expect(screen.getByText(/New projects start in the deployment’s, Asia\/Tokyo/)).toBeVisible();

    await user.type(screen.getByRole("textbox", { name: "Project name" }), "Kinase Atlas");
    await user.clear(picker);
    await user.type(picker, "kolkata");
    await user.click(await screen.findByRole("option", { name: /Asia\/Kolkata/ }));
    await user.click(screen.getByRole("button", { name: "Create project" }));

    await waitFor(() => {
      expect(calls("POST", "/api/v1/projects")).toHaveLength(1);
    });
    expect(calls("POST", "/api/v1/projects")[0]?.body).toMatchObject({
      name: "Kinase Atlas",
      time_zone: "Asia/Kolkata",
    });
  });

  it("is on a new project's form when it's first drawn, with every other field", async () => {
    signedIn();
    const team = project().team;
    answer("GET /api/v1/teams", page([team]));
    answer(
      "GET /api/v1/registries",
      page([registryOf("Main", 1, true), registryOf("Client X", 2, false)]),
    );
    await renderApp("/projects/new/");
    // Not a moment later: a field arriving above Create project would move it as it's
    // pressed.
    expect(screen.getByRole("combobox", { name: "Time zone" })).toHaveValue(
      zoneLabel("America/Los_Angeles"),
    );
    expect(screen.getByRole("combobox", { name: "Registry" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Create project" })).toBeVisible();
  });
});

function registryOf(name: string, n: number, isDefault: boolean): Schemas["RegistryOut"] {
  return {
    id: `00000000-0000-7000-8000-${String(n).padStart(12, "0")}`,
    name,
    slug: name.toLowerCase().replace(/\W+/g, "-"),
    description: "",
    default: isDefault,
    all_teams: true,
    teams: [],
    created_at: "2026-01-01T00:00:00Z",
    can: { manage: false, curate: false, curate_lists: false },
  };
}

describe("a project's stock", () => {
  it("says the project date and zone it was checked for", async () => {
    signedIn();
    const atlas = project({ time_zone: "Asia/Tokyo" });
    const base = `/api/v1/projects/${atlas.id}/stock`;
    const film: Schemas["StockSummary"] = {
      id: "00000000-0000-7000-8000-0000000c0001",
      hrid: "CSUP-000001",
      name: "Parafilm M",
      unit: "1",
      threshold: null,
      physical: "6",
      stored: "6",
      available: "6",
      low: false,
      outstanding_packs: 0,
      time_zone: "Asia/Tokyo",
      today: "2026-12-10",
      actions: null,
    };
    answer("GET /api/v1/projects", page([atlas]));
    answer(`GET /api/v1/projects/${atlas.id}/members`, page([]));
    answer("GET /api/v1/actions", page([]));
    answer(`GET ${base}/items`, page([film]));
    answer(`GET ${base}/orders`, page([]));
    await renderApp("/projects/kinase-atlas/stock/");
    await screen.findByRole("table", { name: "Catalogue stock" });
    expect(
      screen.getByText((_, node) =>
        Boolean(
          node?.classList.contains("calendar-note") &&
          node.textContent === "Stock checked for 10 Dec 2026, today in Asia/Tokyo (UTC+9).",
        ),
      ),
    ).toBeVisible();
  });
});
