/**
 * Admin → Moves (ADR 0380), against a fake API: a postdoc's personal Iki moving to the
 * institute's, each project in the order it's applied, the ELISA project waiting for the
 * plasmid preps it refers to, and the command to go on with.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderApp } from "./entity-fixtures";
import { grouped, toCheck, type IncomingMove, type IncomingProject } from "./moves";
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
    regulated_source: false,
    ...over,
  };
}

type Plan = NonNullable<Schemas["ImportOut"]["plan"]>;

/** A project's planned import, with what its plan says. */
function planned(slug: string, plan: Partial<Plan> = {}): Schemas["ImportOut"] {
  return {
    id: `0193a3f2-1111-7000-8000-${slug.length.toString().padStart(12, "0")}`,
    project: `p-${slug}`,
    state: "planned",
    error: "",
    requested_by: { id: ME.id, name: ME.name },
    name: `${slug}.iki-bundle.tar.gz`,
    sha256: "cd".repeat(32),
    size: 48_213,
    upload: "0193a3f2-2222-7000-8000-000000000001",
    source: null,
    trusted_as: "personal",
    plan: {
      counts: {
        entities: 4,
        new: 4,
        update: 0,
        skip: 0,
        conflict: 0,
        renumbered: 0,
        revisions: 4,
        people: 1,
        placeholders: 0,
        mapped: 1,
        suggested: 0,
        files: 2,
        runs: 0,
        runs_here: 0,
        runs_renumbered: 0,
      },
      types: [],
      files: { files: 2, here: 0, carried: 2, registered: 0 },
      outside: { count: 0, here: 0, arriving: 0, first: [] },
      signing_keys: [],
      problems: [],
      applicable: true,
      ...plan,
    },
    created_at: "2026-12-11T17:06:00Z",
    planned_at: "2026-12-11T17:07:00Z",
    applied_by: null,
    reason: "",
    applied_at: null,
    people_mapping: null,
    move: MOVE,
  };
}

const UNSCANNED =
  "files/gels/western-2026-12-03.tif is 6.2 GB, more than this deployment scans (5 GB): it's imported unscanned, as its oversize policy allows, and the audit log says so.";
const OLD_BUNDLE =
  "It was made before deployments had IDs, so Iki tells where it's from by its name alone, personal, which other deployments may have too (every personal install is personal).";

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

describe("toCheck", () => {
  it("lists each warning of the plans not applied yet, by project", () => {
    const gels = project({
      name: "Gels",
      bundle_import: planned("gels", { warnings: [UNSCANNED] }),
    });
    const blocked = project({
      name: "Assays",
      bundle_import: planned("assays", {
        warnings: [OLD_BUNDLE],
        problems: ["1 entity is in conflict: see each one’s reason."],
        applicable: false,
      }),
    });
    const older = project({ name: "Primers", bundle_import: planned("primers") });
    const done = project({
      name: "Cell lines",
      state: "applied",
      bundle_import: planned("cell-lines", { warnings: [OLD_BUNDLE] }),
    });
    const unsent = project({ name: "Plasmids" });
    expect(toCheck([gels, blocked, older, done, unsent])).toEqual([
      { project: gels, warning: UNSCANNED },
      { project: blocked, warning: OLD_BUNDLE },
    ]);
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

  it("says what each plan not applied yet says to check first, apart from what stopped", async () => {
    const projects = move().projects;
    answer(
      `GET /api/v1/move-imports/${MOVE}`,
      move({
        projects: [
          project({
            name: "Plasmid preps",
            state: "failed",
            why: "Its plan can't be applied: 1 entity is in conflict.",
            bundle_import: planned("plasmid-preps", {
              problems: ["1 entity is in conflict."],
              applicable: false,
              warnings: [OLD_BUNDLE],
            }),
          }),
          project({
            name: "IL-6 ELISA",
            group: 1,
            bundle_import: planned("il-6-elisa", { warnings: [UNSCANNED] }),
          }),
          ...projects.slice(2),
        ],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp(`/admin/moves/${MOVE}/`);
    const note = await screen.findByRole("note", { name: "Worth checking first" });
    expect(note).toHaveTextContent("These don't keep the move from being applied:");
    expect(
      within(note)
        .getAllByRole("listitem")
        .map((li) => li.textContent),
    ).toEqual([`Plasmid preps: ${OLD_BUNDLE}`, `IL-6 ELISA: ${UNSCANNED}`]);
    // What stopped is still said on its row, as it was.
    const table = screen.getByRole("table", { name: "Projects, in the order they're applied" });
    expect(
      within(table).getByText("Its plan can't be applied: 1 entity is in conflict."),
    ).toBeVisible();
  });

  it("says nothing to check when no plan has warnings", async () => {
    answer(
      `GET /api/v1/move-imports/${MOVE}`,
      move({
        state: "review",
        plan: PLAN,
        projects: [
          // A plan made before warnings, with no field for them, and one with none.
          project({ name: "Plasmid preps", bundle_import: planned("plasmid-preps") }),
          project({
            name: "IL-6 ELISA",
            group: 1,
            bundle_import: planned("il-6-elisa", { warnings: [] }),
          }),
        ],
      }),
    );
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp(`/admin/moves/${MOVE}/`);
    expect(await screen.findAllByRole("link", { name: "Review its plan" })).toHaveLength(2);
    expect(screen.queryByRole("note", { name: "Worth checking first" })).toBeNull();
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
