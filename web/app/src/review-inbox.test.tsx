/**
 * My work's reviews (ADR 0340), against a fake API: the reviews you're named for, soonest
 * due first, each opening where it's reviewed; and for a project's Admins, those whose
 * reviewer can't review them any more.
 */

import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { nth, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import { dueAt, type ReviewAssignment } from "./review-assignments";
import { answer, calls, page, project } from "./test-server";

const KINASE = project();
const ANA = { id: "00000000-0000-7000-8000-0000000000a1", name: "Ana Ruiz" };
const ED = { id: "00000000-0000-7000-8000-0000000000a3", name: "Ed Okafor" };

function review(overrides: Partial<ReviewAssignment> = {}): ReviewAssignment {
  return {
    id: "00000000-0000-7000-8000-0000000000b1",
    entity: "00000000-0000-7000-8000-00000000a701",
    hrid: "PUR-000007",
    title: "ABL1 purity",
    entity_type: PROTEIN.name,
    project: KINASE.id,
    stage: "reviewed",
    stage_label: "Independently reviewed",
    assignee: ANA,
    assigned_by: ED,
    due_at: dueAt("2020-01-15") ?? "",
    version: 1,
    status: "pending",
    invalid_reason: null,
    completed_revision: null,
    ...overrides,
  };
}

describe("My work's reviews", () => {
  it("lists the reviews you're named for, each opening where it's reviewed", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer(
      "GET /api/v1/me/review-assignments",
      page([
        review(),
        review({
          id: "00000000-0000-7000-8000-0000000000b2",
          hrid: "PUR-000008",
          title: "PUR-000008",
          due_at: dueAt("2999-03-01") ?? "",
        }),
      ]),
    );
    await renderApp("/work/reviews/");
    const list = await screen.findByRole("list", { name: "Your reviews" });
    const rows = within(list).getAllByRole("listitem");
    expect(nth(rows, 0)).toHaveTextContent(
      "ABL1 purity (PUR-000007) Independently reviewed Overdue",
    );
    expect(nth(rows, 0)).toHaveTextContent(
      "Protein · Kinase Atlas · Was due 15 Jan 2020 · Named by Ed Okafor",
    );
    expect(within(nth(rows, 0)).getByRole("link")).toHaveAttribute(
      "href",
      "/entities/PUR-000007/?project=kinase-atlas#signatures",
    );
    expect(nth(rows, 1)).toHaveTextContent("PUR-000008 Independently reviewed");
    expect(within(nth(rows, 1)).queryByText("Overdue")).not.toBeInTheDocument();
    expect(nth(rows, 1)).toHaveTextContent("Due 1 Mar 2999");
    const tabs = screen.getByRole("navigation", { name: "Show" });
    expect(within(tabs).getByRole("link", { name: "Reviews" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(within(tabs).getByRole("link", { name: "Assigned to me" })).not.toHaveAttribute(
      "aria-current",
    );
  });

  it("filters by project, and says when there's nothing", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/me/review-assignments", page([]));
    const { router, user } = await renderApp("/work/reviews/");
    expect(await screen.findByRole("heading", { name: "No reviews for you" })).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Project" }), "Kinase Atlas");
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ project: KINASE.id });
    });
    expect(
      await screen.findByRole("heading", { name: "No reviews for you here" }),
    ).toBeInTheDocument();
    expect(calls("GET", "/api/v1/me/review-assignments").at(-1)?.query.get("project")).toBe(
      KINASE.id,
    );
  });

  it("shows a project's Admins the reviews that need someone else, and why", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer("GET /api/v1/me/work-items", page([]));
    const reason = "The assigned reviewer edited the record, so they can't review it.";
    answer(
      "GET /api/v1/review-assignments",
      page([review({ status: "needs_reassignment", invalid_reason: reason })]),
    );
    const { user } = await renderApp("/work/");
    const tabs = await screen.findByRole("navigation", { name: "Show" });
    await user.click(await within(tabs).findByRole("link", { name: "Need someone else" }));
    const list = await screen.findByRole("list", { name: "Reviews that need someone else" });
    const row = nth(within(list).getAllByRole("listitem"), 0);
    expect(row).toHaveTextContent("Ana Ruiz, named by Ed Okafor");
    expect(row).toHaveTextContent(reason);
    expect(within(row).getByRole("link")).toHaveAttribute(
      "href",
      "/entities/PUR-000007/?project=kinase-atlas#reviewers",
    );
    expect(calls("GET", "/api/v1/review-assignments").at(-1)?.query.getAll("status")).toEqual([
      "needs_reassignment",
    ]);
  });

  it("isn't offered to those who aren't a project's Admin", async () => {
    withTypes();
    answer(
      "GET /api/v1/projects",
      page([project({ my_role: "editor", can: { ...KINASE.can, manage: false } })]),
    );
    answer("GET /api/v1/me/work-items", page([]));
    await renderApp("/work/");
    const tabs = await screen.findByRole("navigation", { name: "Show" });
    await within(tabs).findByRole("link", { name: "Reviews" });
    await waitFor(() => {
      expect(calls("GET", "/api/v1/projects")).not.toHaveLength(0);
    });
    expect(within(tabs).queryByRole("link", { name: "Need someone else" })).not.toBeInTheDocument();
  });
});
