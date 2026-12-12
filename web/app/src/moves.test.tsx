/**
 * Admin → Moves (ADR 0380), against a fake API: a postdoc's personal Iki moving to the
 * institute's, each project in the order it's applied, the ELISA project waiting for the
 * plasmid preps it refers to, and the command to go on with.
 */

import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderApp } from "./entity-fixtures";
import { grouped, type IncomingMove, type IncomingProject } from "./moves";
import { answer, ME, signedIn } from "./test-server";

const MOVE = "0193a3f2-7c1e-7d42-9a51-3c6f0b2d8e41";
const PLAN = "ab".repeat(32);

function project(over: Partial<IncomingProject> & { name: string }): IncomingProject {
  const slug = over.name.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  return {
    source_project: `0193a3f2-0000-7000-8000-${String(over.group ?? 0).padStart(12, "0")}`,
    slug,
    group: 0,
    depends_on: [],
    project: { id: `p-${slug}`, name: over.name, slug },
    state: "pending",
    why: "",
    applied_at: null,
    bundle_import: null,
    ...over,
  };
}

function move(over: Partial<IncomingMove> = {}): IncomingMove {
  return {
    id: MOVE,
    state: "stopped",
    source: {
      deployment_id: "6f1c2b9e-4d0a-4e8b-9a77-2c5d1e3f4a10",
      deployment: "personal",
      label: "Alex Rivera's personal Iki (localhost:8000)",
      url: "http://localhost:8000",
      started_by: { name: "Alex Rivera", email: "alex@example.org" },
      reason: "Joining the Ramirez lab at the institute",
      created_at: "2026-12-11T17:00:00Z",
    },
    team: { id: "t", name: "Ramirez lab", slug: "ramirez-lab" },
    requested_by: { id: ME.id, name: ME.name },
    people_mapping: {
      name: "people.csv",
      by: "0193a1c2-7e00-7000-8000-0000000000a1",
      at: "2026-12-11T09:40:00Z",
      entries: [{ line: 2, source: "alex@home.example.org", target: "arivera@example.org" }],
    },
    plan: null,
    projects: [
      project({
        name: "Plasmid preps",
        group: 0,
        state: "failed",
        why: "1 entity is in conflict.",
      }),
      project({
        name: "IL-6 ELISA",
        group: 1,
        why: "Waits for Plasmid preps, which it refers to: apply that first.",
      }),
      project({ name: "Cell lines", group: 2, state: "applied" }),
    ],
    applied_by: { id: ME.id, name: ME.name },
    reason: "Alex joins the institute",
    created_at: "2026-12-11T17:05:00Z",
    completed_at: null,
    ...over,
  };
}

describe("grouped", () => {
  it("marks a project applied together with the one before it", () => {
    const a = project({ name: "Constructs", group: 0 });
    const b = project({ name: "Cell lines", group: 0 });
    const c = project({ name: "Assays", group: 1 });
    expect(grouped([a, b, c]).map((g) => g.together)).toEqual([false, true, false]);
  });
});

describe("Admin → Moves", () => {
  it("shows a move's projects in order, what stopped and what waits for it", async () => {
    answer(`GET /api/v1/move-imports/${MOVE}`, move());
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp(`/admin/moves/${MOVE}/`);
    expect(await screen.findByText(/Some projects didn't apply/)).toBeVisible();
    expect(document.title).toContain("Move from Alex Rivera's personal Iki (localhost:8000)");
    const table = screen.getByRole("table", { name: "Projects, in the order they're applied" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getAllByRole("cell")[2]?.textContent)).toEqual([
      "Stopped1 entity is in conflict.",
      "PendingWaits for Plasmid preps, which it refers to: apply that first.",
      "Applied",
    ]);
    expect(screen.getByText(`iki move retry ${MOVE} FOLDER`)).toBeVisible();
    // One mapping says who its people are, for all its projects, changed on the move.
    expect(screen.getByText(/people\.csv: 1 line, given/)).toBeVisible();
    expect(screen.getByText(`iki move people ${MOVE} --mapping FILE`)).toBeVisible();
  });

  it("gives the command to apply the plans once they're all planned", async () => {
    answer(`GET /api/v1/move-imports/${MOVE}`, move({ state: "review", plan: PLAN }));
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp(`/admin/moves/${MOVE}/`);
    expect(
      await screen.findByText(`iki move apply ${MOVE} --plan ${PLAN} --reason "…"`),
    ).toBeVisible();
  });

  it("lists moves here and out", async () => {
    answer("GET /api/v1/move-imports", { items: [move({ state: "complete" })], next_cursor: null });
    answer("GET /api/v1/moves", { items: [], next_cursor: null });
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp("/admin/moves/");
    expect(
      await screen.findByRole("link", {
        name: "From Alex Rivera's personal Iki (localhost:8000)",
      }),
    ).toHaveAttribute("href", `/admin/moves/${MOVE}/`);
    expect(screen.getByText("This deployment's work hasn't moved anywhere.")).toBeVisible();
  });
});
