/**
 * The app's pages against a fake API: what people see, and the calls each
 * action makes. The browser tests (server/tests/test_browser.py) run the real
 * thing end to end, with axe and the production CSP.
 */

import { act, cleanup, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Schemas } from "@ikisci/sdk";

import { queryClient } from "./api";
import { entity, PROTEIN, renderApp } from "./entity-fixtures";
import { useEventStream } from "./event-stream";
import { HELP } from "./help";
import {
  answer,
  calls,
  FakeEventSource,
  ME,
  notification,
  page,
  problem,
  project,
  respond,
  signedIn,
  TEAM,
  delivery,
  payloadVersion,
  webhook,
  WEBHOOK_EVENTS,
  WEBHOOK_PAYLOAD_VERSIONS,
  type Sent,
} from "./test-server";

const PROJECT = project();
const MEMBERS = `/api/v1/projects/${PROJECT.id}/members`;

/** The settings card with this heading. */
/** The page itself, below the bar across its top, whose breadcrumb is a list too. */
function pageBody() {
  const body = document.querySelector<HTMLElement>(".page-body");
  if (!body) throw new Error("expected a page");
  return within(body);
}

function card(heading: string): HTMLElement {
  const found = screen.getByRole("heading", { name: heading }).closest("section");
  if (!found) throw new Error(`no ${heading} card`);
  return found;
}

function exported(overrides: Partial<Schemas["ExportOut"]> = {}): Schemas["ExportOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000e1",
    project: PROJECT.id,
    state: "ready",
    requested_by: { id: ME.id, name: ME.name },
    reason: "For production",
    selection: "COL-000001 (Validated kinases), with its members",
    error: "",
    sha256: "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    size: 48_213,
    counts: { entities: 3, revisions: 5, files: 1, outside: 0, runs: 0 },
    file_name: "kinase-atlas-20261115-090000.iki-bundle.tar.gz",
    created_at: "2026-11-15T09:00:00Z",
    finished_at: "2026-11-15T09:00:04Z",
    expires_at: "2026-11-22T09:00:04Z",
    ...overrides,
  };
}

function planned(overrides: Partial<Schemas["ImportOut"]> = {}): Schemas["ImportOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000i1",
    project: PROJECT.id,
    state: "planned",
    error: "",
    requested_by: { id: ME.id, name: ME.name },
    name: "kinase-atlas-20261115-090000.iki-bundle.tar.gz",
    sha256: "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    size: 48_213,
    upload: "00000000-0000-7000-8000-0000000000u1",
    source: {
      deployment: "staging",
      deployment_id: "6f1c2b9e-4d0a-4e8b-9a77-2c5d1e3f4a10",
      label: "Acme Biologics (iki.staging.example.com)",
      url: "https://iki.staging.example.com",
      iki: "0.2.0",
      exported_at: "2026-11-15T09:00:00Z",
      exported_by: { name: "Ada Lovelace", email: "ada@example.com" },
      reason: "Validated primers, for production",
      project: { id: "p", team: "Structural Biology", name: "Kinase Atlas", slug: "kinase-atlas" },
      selection: "COL-000001 (Validated kinases), with its members",
    },
    trusted_as: "staging",
    plan: {
      counts: {
        entities: 3,
        new: 2,
        update: 0,
        skip: 0,
        conflict: 1,
        renumbered: 1,
        revisions: 2,
        people: 2,
        placeholders: 1,
        mapped: 0,
        suggested: 0,
        files: 0,
        runs: 1,
        runs_here: 0,
        runs_renumbered: 0,
      },
      types: [{ type: "iki/protein.Protein", plugin: "iki/protein", schema_version: 2, here: 2 }],
      files: { files: 0, here: 0, carried: 0, registered: 0 },
      outside: { count: 0, here: 0, arriving: 0, first: [] },
      signing_keys: [],
      problems: ["1 entity is in conflict: see each one’s reason."],
      applicable: false,
    },
    created_at: "2026-11-15T10:00:00Z",
    planned_at: "2026-11-15T10:00:05.123456+00:00",
    applied_by: null,
    reason: "",
    applied_at: null,
    people_mapping: null,
    move: null,
    ...overrides,
  };
}

function importer() {
  return onProjectPage({
    can: { ...project().can, import_bundles: true },
  });
}

function onProjectPage(overrides: Parameters<typeof project>[0] = {}) {
  const found = project(overrides);
  answer("GET /api/v1/projects", ({ query }: { query: URLSearchParams }) =>
    page(query.get("slug") === found.slug || !query.has("slug") ? [found] : []),
  );
  return found;
}

/** The deployment's identity provider provisions accounts over SCIM (ADR 0026). */
function provisionedOverScim() {
  const meta = document.createElement("meta");
  meta.name = "iki-provisioning";
  meta.content = "scim";
  document.head.append(meta);
}

describe("the frame", () => {
  it("shows the navigation each person may use", async () => {
    signedIn({
      can: {
        manage_quarantine: false,
        manage_org: true,
        read_audit: false,
        create_projects: true,
        manage_webhooks: false,
        read_costs: false,
        manage_compute: false,
      },
    });
    answer("GET /api/v1/projects", page([]));
    await renderApp("/projects/");
    const nav = screen.getByRole("navigation", { name: "Main" });
    const links = within(nav)
      .getAllByRole("link")
      .map((a) => a.textContent);
    // Entities is closed away from its own pages (sidebar.test.tsx).
    expect(links).toEqual([
      "My work",
      "Inbox",
      "Requests",
      "Runs",
      "Files",
      "Storage",
      "New project",
      "All projects",
      "Types",
      "People and teams",
      "Admin",
    ]);
    expect(within(nav).getByRole("link", { name: "All projects" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(document.title).toBe("Projects · Example Bio");
  });

  it("offers every section to someone who may open them all, as server pages do", async () => {
    signedIn({
      can: {
        manage_quarantine: false,
        manage_org: false,
        read_audit: true,
        create_projects: false,
        manage_webhooks: false,
        read_costs: true,
        manage_compute: true,
      },
    });
    answer("GET /api/v1/projects", page([]));
    await renderApp("/projects/");
    const nav = screen.getByRole("navigation", { name: "Main" });
    const links = within(nav).getAllByRole("link");
    expect(links.map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
      ["My work", "/work/"],
      ["Inbox", "/notifications/"],
      ["Requests", "/requests/"],
      ["Runs", "/runs/"],
      ["Files", "/files/"],
      ["Storage", "/storage/"],
      ["All projects", "/projects/"],
      ["Types", "/types/"],
      ["People and teams", "/teams/"],
      // The admin area, which has a sidebar of its own for the rest.
      ["Admin", "/admin/"],
    ]);
    expect(links.filter((a) => a.getAttribute("aria-current") === "page")).toEqual([
      within(nav).getByRole("link", { name: "All projects" }),
    ]);
  });

  it("links to the person's account and their inbox", async () => {
    signedIn();
    answer("GET /api/v1/notifications/summary", { unread: 3 });
    answer("GET /api/v1/projects", page([]));
    const { user } = await renderApp("/projects/");
    const inbox = await screen.findByRole("link", { name: "Inbox 3 unread" });
    expect(inbox).toHaveAttribute("href", "/notifications/");
    const account = screen.getByRole("button", { name: "Rosalind Franklin" });
    expect(account).toHaveAttribute("aria-expanded", "false");
    await user.click(account);
    expect(account).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("link", { name: "Notification preferences" })).toHaveAttribute(
      "href",
      "/account/notifications/",
    );
    expect(screen.getByRole("link", { name: "Authorized apps" })).toHaveAttribute(
      "href",
      "/account/apps/",
    );
  });

  it("offers Help, the guide to recording an experiment, in a new tab before Sign out", async () => {
    signedIn();
    answer("GET /api/v1/projects", page([]));
    const { user } = await renderApp("/projects/");
    await user.click(screen.getByRole("button", { name: "Rosalind Franklin" }));
    const help = screen.getByRole("link", { name: "Help (opens in a new tab)" });
    expect(help).toHaveAttribute("href", HELP.href);
    expect(help).toHaveAttribute("target", "_blank");
    expect(HELP.href).toMatch(/\/docs\/guides\/record-an-experiment\.md$/);
    const menu = help.closest(".account-menu");
    const items = [...(menu?.querySelectorAll(".account-item") ?? [])].map((i) => i.textContent);
    expect(items.slice(-2)).toEqual(["Help (opens in a new tab)", "Sign out"]);
  });

  it("signs out with a form post carrying the CSRF token", async () => {
    signedIn();
    answer("GET /api/v1/projects", page([]));
    const { user } = await renderApp("/projects/");
    await user.click(screen.getByRole("button", { name: "Rosalind Franklin" }));
    const button = screen.getByRole("button", { name: "Sign out" });
    const form = button.closest("form");
    expect(form).toHaveAttribute("action", "/logout/");
    expect(form).toHaveAttribute("method", "post");
    expect(form?.querySelector('input[name="csrfmiddlewaretoken"]')).toHaveValue("test-csrf-token");
  });

  it("says when there's no such page", async () => {
    signedIn();
    answer("GET /api/v1/projects", page([]));
    await renderApp("/projects/nope/");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Not found");
  });
});

describe("the project list", () => {
  it("shows the first page at once, and the next when asked", async () => {
    signedIn();
    const second = project({ id: "p2", name: "Variant Calls", slug: "variant-calls" });
    answer("GET /api/v1/projects", ({ query }: { query: URLSearchParams }) =>
      query.get("cursor") === "next" ? page([second]) : { items: [PROJECT], next_cursor: "next" },
    );
    const { user } = await renderApp("/projects/");
    expect(await pageBody().findAllByRole("listitem")).toHaveLength(1);
    // The list's own: the sidebar asks for the projects they're in.
    const listed = calls("GET", "/api/v1/projects").filter((c) => !c.query.has("member"));
    expect(listed).toHaveLength(1);
    expect(listed[0]?.query.get("sort")).toBe("name");
    await user.click(screen.getByRole("button", { name: "Show more" }));
    await waitFor(() => {
      expect(pageBody().getAllByRole("listitem")).toHaveLength(2);
    });
    expect(pageBody().getAllByRole("listitem")[1]).toHaveTextContent("Variant Calls");
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });
});

describe("home", () => {
  it("welcomes people and lists their active projects", async () => {
    signedIn({
      can: {
        manage_quarantine: false,
        manage_org: true,
        read_audit: false,
        create_projects: true,
        manage_webhooks: false,
        read_costs: false,
        manage_compute: false,
      },
    });
    answer("GET /api/v1/projects", ({ query }: { query: URLSearchParams }) =>
      page(
        query.get("member") === "true"
          ? [PROJECT]
          : [project({ id: "p3", name: "Imaging", slug: "imaging", my_role: null })],
      ),
    );
    await renderApp("/");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Welcome, Rosalind");
    const rows = await pageBody().findAllByRole("listitem");
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("Kinase Atlas");
    expect(rows[0]).toHaveTextContent("Structural Biology");
    expect(rows[0]).toHaveTextContent("Admin");
    expect(await screen.findByText(/can also see projects you’re not a member of/)).toBeVisible();
    // The server finds the active projects they're in, in order: not every project there is.
    const [mine, others] = ["true", "false"].map((member) =>
      calls("GET", "/api/v1/projects").find((c) => c.query.get("member") === member),
    );
    expect(Object.fromEntries(mine?.query ?? [])).toEqual({
      sort: "name",
      limit: "50",
      member: "true",
      archived: "false",
    });
    expect(Object.fromEntries(others?.query ?? [])).toEqual({
      member: "false",
      archived: "false",
      limit: "1",
    });
    expect(
      within(screen.getByRole("main")).getByRole("link", { name: "New project" }),
    ).toHaveAttribute("href", "/projects/new/");
  });

  it("opens Home without the installed types while nothing on it needs them", async () => {
    signedIn();
    answer("GET /api/v1/projects", page([PROJECT]));
    answer("GET /api/v1/me/work-items", page([]));
    await renderApp("/");
    expect(await pageBody().findByText("Kinase Atlas")).toBeVisible();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(calls("GET", "/api/v1/me/work-items")).toHaveLength(1);
    expect(calls("GET", "/api/v1/entity-types")).toHaveLength(0);
  });

  it("opens a project named Others from an Org Admin's home page", async () => {
    // Whether there are others to see is cached beside each project: a project whose slug
    // is "others" is a project, not that answer.
    signedIn({ can: { ...ME.can, manage_org: true } });
    const others = project({ id: "p4", name: "Others", slug: "others", my_role: null });
    answer("GET /api/v1/projects", ({ query }: { query: URLSearchParams }) =>
      page(query.get("member") === "true" ? [] : [others]),
    );
    const { user } = await renderApp("/");
    await user.click(await screen.findByRole("link", { name: "See all projects" }));
    await user.click(await screen.findByRole("link", { name: "Others" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Others" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Overview" })).toBeVisible();
  });

  it("points Org Admins without a team at teams", async () => {
    signedIn({
      can: {
        manage_quarantine: false,
        manage_org: true,
        read_audit: true,
        create_projects: false,
        manage_webhooks: false,
        read_costs: false,
        manage_compute: false,
      },
    });
    answer("GET /api/v1/projects", page([]));
    await renderApp("/");
    expect(await screen.findByText("Start by creating a team")).toBeVisible();
    expect(screen.getByText(/add people once they’ve signed in/)).toBeVisible();
    expect(screen.queryByRole("link", { name: "New project" })).toBeNull();
  });

  it("tells Org Admins that the identity provider provisions people, when it does", async () => {
    provisionedOverScim();
    signedIn({
      can: {
        manage_quarantine: false,
        manage_org: true,
        read_audit: true,
        create_projects: false,
        manage_webhooks: false,
        read_costs: false,
        manage_compute: false,
      },
    });
    answer("GET /api/v1/projects", page([]));
    await renderApp("/");
    expect(await screen.findByText("Start by creating a team")).toBeVisible();
    expect(
      screen.getByText(/add people once your identity provider provisions them/),
    ).toBeVisible();
    expect(screen.queryByText(/signed in/)).toBeNull();
  });

  it("tells everyone else whom to ask", async () => {
    signedIn({
      can: {
        manage_quarantine: false,
        manage_org: false,
        read_audit: false,
        create_projects: false,
        manage_webhooks: false,
        read_costs: false,
        manage_compute: false,
      },
    });
    answer("GET /api/v1/projects", page([]));
    await renderApp("/");
    expect(await screen.findByText("You’re not in any projects yet")).toBeVisible();
  });
});

describe("a new project", () => {
  it("checks the name before sending, and focuses it", async () => {
    signedIn();
    answer("GET /api/v1/teams", page([TEAM]));
    const { user } = await renderApp("/projects/new/");
    await user.click(screen.getByRole("button", { name: "Create project" }));
    const name = screen.getByRole("textbox", { name: "Project name" });
    expect(name).toHaveAttribute("aria-invalid", "true");
    expect(name).toHaveAccessibleDescription("Enter a name for the project.");
    expect(name).toHaveFocus();
    expect(screen.getByRole("alert")).toHaveTextContent("Check the highlighted fields.");
    expect(calls("POST")).toEqual([]);
  });

  it("creates it in the chosen team and opens it", async () => {
    signedIn();
    const other = { id: "t2", name: "Chemistry", slug: "chemistry" };
    answer("GET /api/v1/teams", page([TEAM, other]));
    const created = project({ name: "Variant Calls", slug: "variant-calls" });
    answer("POST /api/v1/projects", respond(201, created));
    onProjectPage({ name: "Variant Calls", slug: "variant-calls" });
    const { router, user } = await renderApp("/projects/new/?team=chemistry");

    expect(screen.getByRole("combobox", { name: "Team" })).toHaveValue("t2");
    await user.type(screen.getByRole("textbox", { name: "Project name" }), "  Variant Calls ");
    await user.click(screen.getByRole("button", { name: "Create project" }));

    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/projects/variant-calls/");
    });
    const [post] = calls("POST", "/api/v1/projects");
    expect(post?.body).toEqual({ team: "t2", name: "Variant Calls", description: "" });
    expect(post?.headers.get("X-CSRFToken")).toBe("test-csrf-token");
    expect(await screen.findByText("Created Variant Calls. You’re its Admin.")).toBeVisible();
  });

  it("shows a refusal next to the field it's about", async () => {
    signedIn();
    answer("GET /api/v1/teams", page([TEAM]));
    const message = "Structural Biology already has a project called “Kinase Atlas”.";
    answer(
      "POST /api/v1/projects",
      problem(409, "refused", message, [{ pointer: "#/name", detail: message }]),
    );
    const { user } = await renderApp("/projects/new/");
    await user.type(screen.getByRole("textbox", { name: "Project name" }), "Kinase Atlas");
    await user.click(screen.getByRole("button", { name: "Create project" }));
    const name = screen.getByRole("textbox", { name: "Project name" });
    await waitFor(() => {
      expect(name).toHaveAccessibleDescription(message);
    });
    expect(name).toHaveFocus();
  });

  it("explains how to get a team", async () => {
    signedIn({
      can: {
        manage_quarantine: false,
        manage_org: false,
        read_audit: false,
        create_projects: false,
        manage_webhooks: false,
        read_costs: false,
        manage_compute: false,
      },
    });
    answer("GET /api/v1/teams", page([]));
    await renderApp("/projects/new/");
    expect(
      screen.getByText("Projects belong to teams, and you’re not in a team yet."),
    ).toBeVisible();
    expect(screen.getByText("Ask an Org Admin to add you to a team.")).toBeVisible();
  });
});

describe("a project", () => {
  it("shows your role and the project's tabs", async () => {
    signedIn();
    onProjectPage({ description: "Kinases\nand their inhibitors" });
    await renderApp("/projects/kinase-atlas/");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Kinase Atlas");
    const tabs = await screen.findByRole("navigation", { name: "Project" });
    expect(within(tabs).getByRole("link", { name: "Overview" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(within(tabs).getByRole("link", { name: "Settings" })).toBeVisible();
    expect(await screen.findByText(/Also manages members and settings/)).toBeVisible();
    expect(screen.getByText("14 Mar 2026")).toBeVisible();
  });

  it("chooses how you're told of its records' notifications", async () => {
    signedIn();
    const found = onProjectPage();
    const kind = (overrides: Partial<Schemas["KindOut"]>): Schemas["KindOut"] => ({
      kind: "acme/lims.Sample.in_review",
      label: "Submitted for review",
      description: "QA hears when a sample is submitted.",
      group: "Samples (LIMS)",
      type: "acme/lims.Sample",
      required: false,
      can_turn_off: true,
      per_project: true,
      default: "email",
      delivery: "email",
      ...overrides,
    });
    const settings = {
      email_available: true,
      address: ME.email,
      kinds: [
        kind({ kind: "project.added", group: "Projects", type: null, per_project: false }),
        kind({}),
        kind({
          kind: "acme/lims.Sample.rejected",
          label: "Rejected",
          required: true,
          can_turn_off: false,
          delivery: "in_app",
        }),
      ],
      projects: [],
    };
    answer("GET /api/v1/me/notification-settings", settings);
    answer("PATCH /api/v1/me/notification-settings", {
      ...settings,
      projects: [
        {
          project: { id: found.id, name: found.name, slug: found.slug },
          kind: "acme/lims.Sample.in_review",
          delivery: "off",
        },
      ],
    });
    const { user } = await renderApp("/projects/kinase-atlas/");
    await user.click(await screen.findByRole("button", { name: "Watch Kinase Atlas" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Notifications in Kinase Atlas",
    });
    // Only types' notifications: Iki's own are chosen everywhere.
    expect(within(dialog).queryByRole("combobox", { name: /Projects/ })).toBeNull();
    const rejected = within(dialog).getByRole("combobox", { name: "Samples (LIMS): Rejected" });
    expect(within(rejected).queryByRole("option", { name: "Off" })).toBeNull();
    expect(within(rejected).getByRole("option", { selected: true })).toHaveTextContent(
      "As everywhere: In Iki only",
    );
    await user.selectOptions(
      within(dialog).getByRole("combobox", { name: "Samples (LIMS): Submitted for review" }),
      "off",
    );
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved how you’re told in Kinase Atlas.")).toBeVisible();
    expect(calls("PATCH", "/api/v1/me/notification-settings")[0]?.body).toEqual({
      projects: [{ project: found.id, kind: "acme/lims.Sample.in_review", delivery: "off" }],
    });
  });

  it("lets an Org Admin who isn't a member add themselves", async () => {
    signedIn({
      can: {
        manage_quarantine: false,
        manage_org: true,
        read_audit: false,
        create_projects: false,
        manage_webhooks: false,
        read_costs: false,
        manage_compute: false,
      },
    });
    onProjectPage({
      my_role: null,
      can: {
        read: false,
        edit: false,
        manage: false,
        manage_members: true,
        manage_webhooks: false,
        export: false,
        import_bundles: false,
        change_registry: false,
        change_regulated: false,
        run: [],
      },
    });
    answer(`GET ${MEMBERS}`, page([]));
    answer(`PUT ${MEMBERS}/users/${ME.id}`, {});
    const { user } = await renderApp("/projects/kinase-atlas/");
    expect(screen.getByText("You’re not a member of this project")).toBeVisible();
    expect(await screen.findByText("This project has no Admins.")).toBeVisible();
    const tabs = await screen.findByRole("navigation", { name: "Project" });
    expect(within(tabs).queryByRole("link", { name: "Settings" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Add me as Admin" }));
    await waitFor(() => {
      expect(calls("PUT")).toHaveLength(1);
    });
    expect(calls("PUT")[0]?.body).toEqual({ role: "admin" });
    expect(await screen.findByText("You’re now an Admin of Kinase Atlas.")).toBeVisible();
  });
});

describe("members", () => {
  const ADA = {
    id: "u2",
    email: "ada@example.com",
    name: "Ada Lovelace",
    kind: "person" as const,
    active: true,
  };
  const people = [
    {
      id: "m1",
      role: "admin" as const,
      user: { ...ME, org_roles: undefined, can: undefined },
      team: null,
      team_size: null,
      added_at: "2026-03-14T09:00:00Z",
      lab_roles: [],
    },
    {
      id: "m2",
      role: "viewer" as const,
      user: ADA,
      team: null,
      team_size: null,
      added_at: "2026-03-14T09:00:00Z",
      lab_roles: [],
    },
    {
      id: "m3",
      role: "editor" as const,
      user: null,
      team: { id: "t2", name: "Chemistry", slug: "chemistry" },
      team_size: 1,
      added_at: "2026-03-14T09:00:00Z",
      lab_roles: [],
    },
  ];
  const QA = {
    name: "iki/lab_roles.qa",
    label: "QA",
    description: "Releases reviewed deliverables.",
    plugin: "iki/lab_roles",
    uses: [
      {
        kind: "approval",
        owner: "acme/qms.release",
        name: "release",
        description: "approve “Release” in Release a batch",
      },
    ],
  };
  const REVIEWER = {
    name: "iki/lab_roles.reviewer",
    label: "Reviewer",
    description: "Checks another analyst’s results.",
    plugin: "iki/lab_roles",
    uses: [],
  };
  const granted = (role: { name: string; label: string }, declared = true) => ({
    role: role.name,
    label: role.label,
    declared,
    granted_by: { id: ME.id, name: ME.name },
    granted_at: "2026-03-14T09:00:00Z",
  });

  it("shows people and teams, read-only to members", async () => {
    signedIn();
    onProjectPage({
      my_role: "viewer",
      can: {
        read: true,
        edit: false,
        manage: false,
        manage_members: false,
        manage_webhooks: false,
        export: false,
        import_bundles: false,
        change_registry: false,
        change_regulated: false,
        run: [],
      },
    });
    answer(`GET ${MEMBERS}`, page(people));
    await renderApp("/projects/kinase-atlas/members/");
    const list = await screen.findByRole("list", { name: "Members" });
    expect(within(list).getByText("(you)")).toBeVisible();
    expect(within(list).getByText(/Everyone in the team · 1 member$/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
    expect(screen.getByText("What each role can do")).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Lab roles" })).toBeNull();
  });

  it("shows lab roles beside roles, and what each is for", async () => {
    signedIn();
    answer("GET /api/v1/lab-roles", page([QA, REVIEWER]));
    onProjectPage({
      my_role: "viewer",
      can: { ...project().can, manage: false, manage_members: false },
    });
    const ada = {
      ...people[1],
      lab_roles: [granted(QA), granted({ name: "x.y", label: "y" }, false)],
    };
    answer(`GET ${MEMBERS}`, page([people[0], ada, people[2]]));
    const { user } = await renderApp("/projects/kinase-atlas/members/");
    const row = (await screen.findByText("Ada Lovelace")).closest("li");
    if (!row) throw new Error("no row");
    expect(within(row).getByText("Lab roles: QA, y (no longer declared)")).toBeVisible();
    await user.click(screen.getByText("What each role can do"));
    expect(screen.getByRole("heading", { name: "Lab roles" })).toBeVisible();
    expect(
      screen.getByText(
        "Releases reviewed deliverables. Needed to approve “Release” in Release a batch.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Lab roles/ })).toBeNull();
  });

  it("gives a member lab roles", async () => {
    signedIn();
    answer("GET /api/v1/lab-roles", page([QA, REVIEWER]));
    onProjectPage();
    const ada = { ...people[1], lab_roles: [granted(REVIEWER)] };
    answer(`GET ${MEMBERS}`, page([people[0], ada, people[2]]));
    answer(`GET /api/v1/projects/${PROJECT.id}/grantable-teams`, page([]));
    answer(`PUT ${MEMBERS}/m2/lab-roles`, { ...ada, lab_roles: [granted(QA), granted(REVIEWER)] });
    const { user } = await renderApp("/projects/kinase-atlas/members/");
    await user.click(await screen.findByRole("button", { name: "Lab roles for Ada Lovelace" }));
    const dialog = screen.getByRole("dialog", { name: "Lab roles for Ada Lovelace" });
    const qa = within(dialog).getByRole("checkbox", { name: "QA" });
    expect(qa).not.toBeChecked();
    expect(qa).toHaveAccessibleDescription(/Needed to approve “Release” in Release a batch/);
    expect(within(dialog).getByRole("checkbox", { name: "Reviewer" })).toBeChecked();
    await user.click(qa);
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Ada Lovelace’s lab roles are now QA, Reviewer.")).toBeVisible();
    expect(calls("PUT")[0]?.body).toEqual({
      roles: ["iki/lab_roles.qa", "iki/lab_roles.reviewer"],
    });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("adds a team only once one is chosen, never one picked for the person", async () => {
    signedIn();
    answer("GET /api/v1/lab-roles", page([]));
    onProjectPage();
    answer(`GET ${MEMBERS}`, page(people));
    const BIOCHEM = {
      id: "00000000-0000-7000-8000-0000000000e1",
      name: "Protein Biochemistry",
      slug: "protein-biochemistry",
    };
    const SCREENING = {
      id: "00000000-0000-7000-8000-0000000000e2",
      name: "Screening core",
      slug: "screening-core",
    };
    answer(`GET /api/v1/projects/${PROJECT.id}/grantable-teams`, page([BIOCHEM, SCREENING]));
    const put = `PUT /api/v1/projects/${PROJECT.id}/members/teams/${SCREENING.id}`;
    answer(put, {});
    const { user } = await renderApp("/projects/kinase-atlas/members/");
    const team = await screen.findByRole("combobox", { name: "Team" });
    expect(team).toHaveDisplayValue("Choose a team");
    await user.click(screen.getByRole("button", { name: "Add team" }));
    expect(await screen.findByText("Choose a team.")).toBeVisible();
    expect(calls("PUT")).toEqual([]);
    await user.selectOptions(team, SCREENING.name);
    await user.click(screen.getByRole("button", { name: "Add team" }));
    expect(await screen.findByText("Everyone in Screening core is now a Viewer.")).toBeVisible();
    expect(calls("PUT").map((c) => c.path)).toEqual([put.slice(4)]);
  });

  it("shows why lab roles weren't given, in the dialog", async () => {
    signedIn();
    answer("GET /api/v1/lab-roles", page([QA]));
    onProjectPage();
    answer(`GET ${MEMBERS}`, page(people));
    answer(`GET /api/v1/projects/${PROJECT.id}/grantable-teams`, page([]));
    const refusal = "That person’s account is deactivated.";
    answer(`PUT ${MEMBERS}/m2/lab-roles`, problem(409, "refused", refusal));
    const { user } = await renderApp("/projects/kinase-atlas/members/");
    await user.click(await screen.findByRole("button", { name: "Lab roles for Ada Lovelace" }));
    const dialog = screen.getByRole("dialog", { name: "Lab roles for Ada Lovelace" });
    await user.click(within(dialog).getByRole("checkbox", { name: "QA" }));
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(refusal);
  });

  it("offers no lab roles when no plugin declares any", async () => {
    signedIn();
    onProjectPage();
    answer(`GET ${MEMBERS}`, page(people));
    answer(`GET /api/v1/projects/${PROJECT.id}/grantable-teams`, page([]));
    await renderApp("/projects/kinase-atlas/members/");
    await screen.findByText("Ada Lovelace");
    expect(screen.queryByRole("button", { name: /^Lab roles/ })).toBeNull();
  });

  it("says why someone can't be added, without calling the API to add them", async () => {
    signedIn();
    onProjectPage();
    answer(`GET ${MEMBERS}`, page(people));
    answer(`GET /api/v1/projects/${PROJECT.id}/grantable-teams`, page([]));
    answer("GET /api/v1/users", page([]));
    const { user } = await renderApp("/projects/kinase-atlas/members/");
    await user.type(screen.getByRole("textbox", { name: "Email address" }), "new@example.com");
    await user.click(screen.getByRole("button", { name: "Add person" }));
    const email = screen.getByRole("textbox", { name: "Email address" });
    await waitFor(() => {
      expect(email).toHaveAccessibleDescription(
        /No one with that email address has signed in to Iki yet\./,
      );
    });
    expect(calls("PUT")).toEqual([]);
  });

  it("says the identity provider provisions people, when it does", async () => {
    provisionedOverScim();
    signedIn();
    onProjectPage();
    answer(`GET ${MEMBERS}`, page(people));
    answer(`GET /api/v1/projects/${PROJECT.id}/grantable-teams`, page([]));
    answer("GET /api/v1/users", page([]));
    const { user } = await renderApp("/projects/kinase-atlas/members/");
    const email = screen.getByRole("textbox", { name: "Email address" });
    expect(email).toHaveAccessibleDescription(
      /People can be added once your identity provider provisions them\./,
    );
    await user.type(email, "new@example.com");
    await user.click(screen.getByRole("button", { name: "Add person" }));
    await waitFor(() => {
      expect(email).toHaveAccessibleDescription(
        /No one with that email address has an Iki account\. Your identity provider provisions them: assign Iki to them there, then add them once it has\./,
      );
    });
    expect(email).not.toHaveAccessibleDescription(/signed in/);
    expect(calls("PUT")).toEqual([]);
  });

  it("adds a person with the chosen role", async () => {
    signedIn();
    onProjectPage();
    answer(`GET ${MEMBERS}`, page(people));
    answer(`GET /api/v1/projects/${PROJECT.id}/grantable-teams`, page([]));
    answer("GET /api/v1/users", page([{ ...ADA, id: "u9", name: "Grace Hopper" }]));
    answer(`PUT ${MEMBERS}/users/u9`, {});
    const { user } = await renderApp("/projects/kinase-atlas/members/");
    await user.type(screen.getByRole("textbox", { name: "Email address" }), "grace@example.com");
    await user.click(screen.getByRole("radio", { name: /^Runner/ }));
    await user.click(screen.getByRole("button", { name: "Add person" }));
    expect(await screen.findByText("Grace Hopper is now a Runner.")).toBeVisible();
    expect(calls("PUT")[0]?.body).toEqual({ role: "runner" });
  });

  it("asks before removing someone", async () => {
    signedIn();
    onProjectPage();
    answer(`GET ${MEMBERS}`, page(people));
    answer(`GET /api/v1/projects/${PROJECT.id}/grantable-teams`, page([]));
    answer(`DELETE ${MEMBERS}/m2`, respond(204));
    const { user } = await renderApp("/projects/kinase-atlas/members/");
    const ada = (await screen.findByText("Ada Lovelace")).closest("li");
    if (!ada) throw new Error("no row");
    await user.click(within(ada).getByRole("button", { name: "Remove" }));
    const dialog = screen.getByRole("alertdialog", { name: "Remove Ada Lovelace?" });
    expect(calls("DELETE")).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));
    expect(await screen.findByText("Removed Ada Lovelace from Kinase Atlas.")).toBeVisible();
    expect(calls("DELETE")).toHaveLength(1);
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("shows a refused change on its row", async () => {
    signedIn();
    onProjectPage();
    answer(`GET ${MEMBERS}`, page(people));
    answer(`GET /api/v1/projects/${PROJECT.id}/grantable-teams`, page([]));
    const refusal = "A project needs at least one Admin. Make someone else Admin first.";
    answer(`PUT ${MEMBERS}/users/${ME.id}`, problem(409, "refused", refusal));
    const { user } = await renderApp("/projects/kinase-atlas/members/");
    await user.selectOptions(
      await screen.findByRole("combobox", { name: "Role for Rosalind Franklin" }),
      "viewer",
    );
    const mine = screen.getByText("(you)").closest("li");
    if (!mine) throw new Error("no row");
    await user.click(within(mine).getByRole("button", { name: "Change" }));
    expect(await within(mine).findByRole("alert")).toHaveTextContent(refusal);
  });
});

describe("settings", () => {
  const POLICY = `/api/v1/projects/${PROJECT.id}/notification-policy`;
  const RULE = {
    kind: "iki/protein.Protein.acme/qa.needs_review",
    label: "Needs review",
    description: null,
    declared_by: "iki/protein.Protein",
    extension_plugin: "acme/qa",
    when: "When its Status changes to In review",
    only_some: false,
    tells: ["Everyone with the Reviewer role in its project", "Its creator"],
    required: true,
    enabled: false,
  } satisfies Schemas["ProjectNotificationRuleOut"];

  it("turns on a notification a plugin adds to another plugin's type", async () => {
    signedIn();
    onProjectPage();
    answer("GET /api/v1/entity-types", page([PROTEIN]));
    answer(`GET ${POLICY}`, ({ query }: Sent) =>
      query.get("cursor") === "next"
        ? page([RULE])
        : {
            items: [{ ...RULE, kind: "iki/protein.Protein.acme/qa.closed", label: "Closed" }],
            next_cursor: "next",
          },
    );
    answer(`PATCH ${POLICY}`, { kind: RULE.kind, enabled: true });

    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const setting = await screen.findByRole("region", { name: "Notifications from plugins" });
    const needsReview = await within(setting).findByRole("checkbox", { name: "Needs review" });
    expect(within(setting).getByRole("checkbox", { name: "Closed" })).toBeVisible();
    expect(needsReview).not.toBeChecked();
    expect(needsReview).toHaveAccessibleDescription(
      "When its Status changes to In review. Tells everyone with the Reviewer role in its " +
        "project and its creator. The acme/qa plugin adds it to proteins. Its plugin requires " +
        "it, so once it’s on, it’s always shown in Iki.",
    );
    await user.click(needsReview);
    expect(await screen.findByText("Turned on “Needs review” in Kinase Atlas.")).toBeVisible();
    expect(needsReview).toBeChecked();
    expect(needsReview).toHaveFocus();
    expect(calls("PATCH")).toEqual([
      expect.objectContaining({ body: { kind: RULE.kind, enabled: true } }),
    ]);
  });

  it("shows why a notification didn't turn on, and leaves it off", async () => {
    signedIn();
    onProjectPage();
    answer(`GET ${POLICY}`, page([RULE]));
    answer(
      `PATCH ${POLICY}`,
      problem(409, "refused", "Restore the project to change which notifications it sends."),
    );
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const needsReview = await screen.findByRole("checkbox", { name: "Needs review" });
    await user.click(needsReview);
    const refusal = "Restore the project to change which notifications it sends.";
    expect(
      (await screen.findAllByRole("alert")).find((alert) => alert.textContent === refusal),
    ).toBeVisible();
    expect(needsReview).toHaveAccessibleDescription(new RegExp(`^${refusal}`));
    expect(needsReview).not.toBeChecked();
  });

  it("shows an archived project's plugin notifications without changing them", async () => {
    signedIn();
    onProjectPage({ archived: true });
    answer(
      `GET ${POLICY}`,
      page([RULE, { ...RULE, kind: `${RULE.kind}_2`, label: "Closed", enabled: true }]),
    );
    await renderApp("/projects/kinase-atlas/settings/");
    const setting = await screen.findByRole("region", { name: "Notifications from plugins" });
    expect(within(setting).queryByRole("checkbox")).toBeNull();
    const rows = within(setting).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent(/Needs review.*Off/);
    expect(rows[1]).toHaveTextContent(/Closed.*On/);
    expect(setting).toHaveTextContent("Restore the project to change them.");
  });

  it("shows no plugin notifications card when no plugin adds one", async () => {
    signedIn();
    onProjectPage();
    await renderApp("/projects/kinase-atlas/settings/");
    expect(await screen.findByRole("heading", { name: "Sharing" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Notifications from plugins" })).toBeNull();
  });

  it("asks before archiving, then shows the project archived", async () => {
    signedIn();
    onProjectPage();
    answer(`PATCH /api/v1/projects/${PROJECT.id}`, project({ archived: true }));
    const { router, user } = await renderApp("/projects/kinase-atlas/settings/");
    await user.click(screen.getByRole("button", { name: "Archive project" }));
    const dialog = screen.getByRole("alertdialog", { name: "Archive Kinase Atlas?" });
    onProjectPage({ archived: true });
    await user.click(within(dialog).getByRole("button", { name: "Archive project" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/projects/kinase-atlas/");
    });
    expect(calls("PATCH")[0]?.body).toEqual({ archived: true });
    expect(await screen.findByText("Archived Kinase Atlas.")).toBeVisible();
    expect(await screen.findByText(/archived and read-only/)).toBeVisible();
  });

  it("restricts sharing without asking, and shows it's restricted", async () => {
    signedIn();
    onProjectPage();
    answer(`PATCH /api/v1/projects/${PROJECT.id}`, project({ allow_sharing: false }));
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const sharing = screen.getByRole("checkbox", {
      name: "Allow sharing this project’s entities with other projects",
    });
    expect(sharing).toBeChecked();
    expect(sharing).toHaveAccessibleDescription(/Use this for partner or CRO data/);
    await user.click(sharing);
    onProjectPage({ allow_sharing: false });
    await user.click(within(card("Sharing")).getByRole("button", { name: "Save" }));
    expect(
      await screen.findByText("Kinase Atlas’s entities can’t be shared outside it now."),
    ).toBeVisible();
    expect(calls("PATCH")[0]?.body).toEqual({ allow_sharing: false });
    expect(await screen.findByText("Not shared outside this project")).toBeVisible();
  });

  it("asks before allowing sharing again", async () => {
    signedIn();
    onProjectPage({ allow_sharing: false });
    answer(`PATCH /api/v1/projects/${PROJECT.id}`, project());
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    expect(screen.getByText("Not shared outside this project")).toBeVisible();
    await user.click(screen.getByRole("checkbox", { name: /Allow sharing/ }));
    await user.click(within(card("Sharing")).getByRole("button", { name: "Save" }));
    const dialog = screen.getByRole("alertdialog", {
      name: "Allow sharing Kinase Atlas’s entities?",
    });
    expect(calls("PATCH")).toEqual([]);
    onProjectPage();
    await user.click(within(dialog).getByRole("button", { name: "Allow sharing" }));
    expect(
      await screen.findByText("Kinase Atlas’s entities can be shared with other projects."),
    ).toBeVisible();
    expect(calls("PATCH")[0]?.body).toEqual({ allow_sharing: true });
  });

  it("exports a collection with a reason, and lists it until it's downloaded", async () => {
    signedIn();
    onProjectPage();
    const collection = entity({
      id: "00000000-0000-7000-8000-0000000000c1",
      hrid: "COL-000001",
      type: "iki/core.Collection",
      title: "Validated kinases",
    });
    answer("POST /api/v1/entities/search", page([collection]));
    answer(`GET /api/v1/projects/${PROJECT.id}/bundles`, page([]));
    const queued = exported({ state: "queued", sha256: "", size: null, counts: null });
    answer(`POST /api/v1/projects/${PROJECT.id}/bundles`, respond(202, queued));
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const exporting = card("Export");
    const picker = await within(exporting).findByRole("combobox", { name: "Collection" });
    await user.click(within(exporting).getByRole("button", { name: "Export" }));
    expect(picker).toHaveFocus();
    expect(picker).toHaveAccessibleDescription(/Choose the collection to export/);
    // Its list opened as it took focus: closed, the rest of the form is there again.
    await user.keyboard("{Escape}");
    expect(within(exporting).getByRole("textbox", { name: "Why" })).toHaveAccessibleDescription(
      /Say why you’re exporting it/,
    );
    expect(calls("POST", `/api/v1/projects/${PROJECT.id}/bundles`)).toEqual([]);
    await user.type(picker, "kin");
    await user.click(await screen.findByRole("option", { name: /Validated kinases/ }));
    expect(picker).toHaveValue("Validated kinases (COL-000001)");
    await user.type(within(exporting).getByRole("textbox", { name: "Why" }), "For production");
    answer(`GET /api/v1/projects/${PROJECT.id}/bundles`, page([exported()]));
    await user.click(within(exporting).getByRole("button", { name: "Export" }));
    expect(
      await screen.findByText(
        "Exporting COL-000001 (Validated kinases), with its members. It’s listed below once it’s written.",
      ),
    ).toBeVisible();
    expect(calls("POST", `/api/v1/projects/${PROJECT.id}/bundles`)[0]?.body).toEqual({
      collection: collection.id,
      reason: "For production",
      whole_project: false,
    });
    const download = await within(exporting).findByRole("link", { name: /^Download/ });
    expect(download).toHaveAccessibleName(
      "Download kinase-atlas-20261115-090000.iki-bundle.tar.gz",
    );
    expect(download).toHaveAttribute("href", `/api/v1/bundles/${queued.id}/content`);
    expect(within(exporting).getByText(/3 entities, 5 revisions, 1 file/)).toBeVisible();
  });

  it("finds any of a project's collections to export, past the first page", async () => {
    signedIn();
    onProjectPage();
    // 120 collections, the latest changed first: the oldest is far past one page.
    const every = Array.from({ length: 120 }, (_, i) => {
      const n = 120 - i;
      return entity({
        id: `00000000-0000-7000-8000-${String(n).padStart(12, "0")}`,
        hrid: `COL-${String(n).padStart(6, "0")}`,
        type: "iki/core.Collection",
        title: n === 1 ? "Validated kinases" : `Screen plate ${String(n)}`,
      });
    });
    answer("POST /api/v1/entities/search", ({ body }: Sent) => {
      const search = body as { q?: string; limit: number; cursor?: string };
      const q = (search.q ?? "").toLowerCase();
      const found = every.filter(
        (c) => !q || c.hrid.toLowerCase().includes(q) || c.title.toLowerCase().includes(q),
      );
      const from = Number(search.cursor ?? "0");
      const next = from + search.limit < found.length ? String(from + search.limit) : null;
      return { items: found.slice(from, from + search.limit), next_cursor: next };
    });
    answer(`GET /api/v1/projects/${PROJECT.id}/bundles`, page([]));
    answer(`POST /api/v1/projects/${PROJECT.id}/bundles`, respond(202, exported()));
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const exporting = card("Export");
    const picker = await within(exporting).findByRole("combobox", { name: "Collection" });
    expect(picker).toHaveAccessibleDescription(/Type its ID or name to find it/);
    await user.click(picker);
    // The latest changed first, and that there are more to find.
    const listed = await screen.findAllByRole("option");
    expect(listed).toHaveLength(20);
    expect(listed[0]).toHaveTextContent("Screen plate 120");
    expect(screen.getByRole("status")).toHaveTextContent(
      "Showing the first 20. Type to narrow them.",
    );
    await user.type(picker, "kinases");
    await user.click(await screen.findByRole("option", { name: /Validated kinases/ }));
    expect(picker).toHaveValue("Validated kinases (COL-000001)");
    const searches = calls("POST", "/api/v1/entities/search").map(
      (c) => c.body as { project: string; type: string; archived: boolean; q?: string },
    );
    // The server finds them, in this project, of any collection type, the archived left out.
    expect(searches.at(-1)).toMatchObject({
      project: PROJECT.id,
      type: "iki/core.Collection",
      exact_type: false,
      archived: false,
      q: "kinases",
    });
    await user.type(within(exporting).getByRole("textbox", { name: "Why" }), "For production");
    await user.click(within(exporting).getByRole("button", { name: "Export" }));
    await screen.findByText(/It’s listed below once it’s written/);
    expect(calls("POST", `/api/v1/projects/${PROJECT.id}/bundles`)[0]?.body).toEqual({
      collection: "00000000-0000-7000-8000-000000000001",
      reason: "For production",
      whole_project: false,
    });
  });

  it("asks for a longer word when the collection search is too broad", async () => {
    signedIn();
    onProjectPage();
    const collection = entity({
      id: "00000000-0000-7000-8000-0000000000c1",
      hrid: "COL-000001",
      type: "iki/core.Collection",
      title: "Validated kinases",
    });
    answer("POST /api/v1/entities/search", ({ body }: Sent) =>
      (body as { q?: string }).q === "ki"
        ? problem(422, "search_too_broad", "Unprocessable Content", undefined, {
            narrow_by: "term",
          })
        : page([collection]),
    );
    answer(`GET /api/v1/projects/${PROJECT.id}/bundles`, page([]));
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const picker = await within(card("Export")).findByRole("combobox", { name: "Collection" });
    await user.click(picker);
    await screen.findByRole("option", { name: /Validated kinases/ });
    await user.type(picker, "ki");
    expect(await screen.findByRole("status")).toHaveTextContent(
      "This search is too broad. Enter a longer or more specific word.",
    );
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    expect(picker).toHaveValue("ki");
    await user.type(picker, "n");
    expect(await screen.findByRole("option", { name: /Validated kinases/ })).toBeVisible();
    expect(screen.queryByText(/too broad/)).not.toBeInTheDocument();
  });

  it("says why an export failed", async () => {
    signedIn();
    onProjectPage();
    answer("POST /api/v1/entities/search", page([]));
    answer(
      `GET /api/v1/projects/${PROJECT.id}/bundles`,
      page([exported({ state: "failed", error: "This deployment has no bundle signing key." })]),
    );
    await renderApp("/projects/kinase-atlas/settings/");
    const exporting = card("Export");
    expect(await within(exporting).findByText("Failed")).toBeVisible();
    expect(within(exporting).getByText("This deployment has no bundle signing key.")).toBeVisible();
    expect(within(exporting).getByText(/Make a collection of what you want to send/)).toBeVisible();
    expect(within(exporting).queryByRole("link", { name: /Download/ })).toBeNull();
  });

  it("lists imports for an Org Admin who is the project's Admin, linking to each", async () => {
    signedIn();
    importer();
    answer("POST /api/v1/entities/search", page([]));
    answer(`GET /api/v1/projects/${PROJECT.id}/bundles`, page([]));
    answer(`GET /api/v1/projects/${PROJECT.id}/imports`, page([planned()]));
    await renderApp("/projects/kinase-atlas/settings/");
    const importing = card("Import");
    expect(within(importing).getByLabelText("Bundle")).toHaveAccessibleDescription(
      /from another deployment’s Export card/,
    );
    // Larger ones than the deployment scans are refused, as files are.
    await waitFor(() => {
      expect(within(importing).getByLabelText("Bundle")).toHaveAccessibleDescription(
        /Export card\. You can upload bundles up to 100 MiB\.$/,
      );
    });
    const link = await within(importing).findByRole("link", { name: planned().name });
    expect(link).toHaveAttribute("href", `/projects/kinase-atlas/imports/${planned().id}/`);
    expect(within(importing).getByText("staging")).toBeVisible();
  });

  it("refuses a bundle larger than the deployment scans before reading it", async () => {
    signedIn();
    importer();
    answer("POST /api/v1/entities/search", page([]));
    answer(`GET /api/v1/projects/${PROJECT.id}/bundles`, page([]));
    answer(`GET /api/v1/projects/${PROJECT.id}/imports`, page([]));
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const importing = card("Import");
    const bundle = new File([], "staging-2026-11.iki-bundle.tar.gz", { type: "application/gzip" });
    Object.defineProperty(bundle, "size", { value: 150 * 1024 * 1024 });
    await user.upload(within(importing).getByLabelText("Bundle"), bundle);
    expect(
      await within(importing).findByText(
        "staging-2026-11.iki-bundle.tar.gz is 150 MiB, larger than the 100 MiB upload limit.",
      ),
    ).toBeVisible();
    expect(calls("POST", `/api/v1/projects/${PROJECT.id}/imports`)).toEqual([]);
  });

  it("lists every import and export, the older ones a page at a time", async () => {
    signedIn();
    importer();
    answer("POST /api/v1/entities/search", page([]));
    const older = planned({
      id: "00000000-0000-7000-8000-0000000000i0",
      name: "march.iki-bundle.tar.gz",
    });
    answer(`GET /api/v1/projects/${PROJECT.id}/imports`, (call: Sent) =>
      call.query.get("cursor") === "page-2"
        ? { items: [older], next_cursor: null }
        : { items: [planned()], next_cursor: "page-2" },
    );
    const oldExport = exported({
      id: "00000000-0000-7000-8000-0000000000e0",
      selection: "Collection COL-000002, March screen",
    });
    answer(`GET /api/v1/projects/${PROJECT.id}/bundles`, (call: Sent) =>
      call.query.get("cursor") === "page-2"
        ? { items: [oldExport], next_cursor: null }
        : { items: [exported()], next_cursor: "page-2" },
    );
    const { user } = await renderApp("/projects/kinase-atlas/settings/");
    const importing = card("Import");
    await within(importing).findByRole("link", { name: planned().name });
    expect(within(importing).queryByRole("link", { name: older.name })).not.toBeInTheDocument();
    await user.click(within(importing).getByRole("button", { name: "Show older imports" }));
    expect(await within(importing).findByRole("link", { name: older.name })).toBeVisible();
    expect(within(importing).queryByRole("button", { name: /Show older/ })).not.toBeInTheDocument();
    const exporting = card("Export");
    await user.click(await within(exporting).findByRole("button", { name: "Show older exports" }));
    expect(await within(exporting).findByText("Collection COL-000002, March screen")).toBeVisible();
  });

  it("is for Admins only", async () => {
    signedIn();
    onProjectPage({
      my_role: "editor",
      can: {
        read: true,
        edit: false,
        manage: false,
        manage_members: false,
        manage_webhooks: false,
        export: false,
        import_bundles: false,
        change_registry: false,
        change_regulated: false,
        run: [],
      },
    });
    await renderApp("/projects/kinase-atlas/settings/");
    expect(screen.getByText("Only the project’s Admins can change its settings.")).toBeVisible();
  });
});

describe("an import", () => {
  const PATH = `/projects/kinase-atlas/imports/${planned().id}/`;

  function onImport(made = planned()) {
    signedIn();
    importer();
    answer(`GET /api/v1/imports/${made.id}`, made);
    answer(`GET /api/v1/imports/${made.id}/entities`, ({ query }: { query: URLSearchParams }) =>
      page(
        [
          {
            id: "00000000-0000-7000-8000-0000000000a1",
            type: "iki/protein.Protein",
            hrid: "PRT-000012",
            hrid_here: "",
            title: "ABL1",
            action: "new" as const,
            revisions: 1,
            adds: 1,
            why: "PRT-000012 is another entity’s HRID here.",
          },
          {
            id: "00000000-0000-7000-8000-0000000000a2",
            type: "iki/protein.Protein",
            hrid: "PRT-000013",
            hrid_here: "PRT-000013",
            title: "SRC",
            action: "conflict" as const,
            revisions: 1,
            adds: 0,
            why: "It’s the same as PRT-000099 here (their identity fields match).",
          },
        ].filter((r) => !query.get("action") || r.action === query.get("action")),
      ),
    );
    answer(
      `GET /api/v1/imports/${made.id}/people`,
      page([
        {
          id: "00000000-0000-7000-8000-0000000000b1",
          kind: "person" as const,
          name: "Ada Lovelace",
          email: "ada@example.com",
          email_verified: true,
          email_typed: false,
          user: { id: ME.id, name: ME.name },
          placeholder: false,
          matched_by: "external_id" as const,
          why: "login.example.com gave them the same ID there as Ada Lovelace here.",
          suggested: null,
          claimable_by: "",
        },
        {
          id: "00000000-0000-7000-8000-0000000000b2",
          kind: "person" as const,
          name: "Priya Sharma",
          email: "priya.sharma@gmail.example.com",
          email_verified: false,
          email_typed: true,
          user: null,
          placeholder: true,
          matched_by: null,
          why: "Nobody here is them, and priya.sharma@gmail.example.com was typed on a personal install and never verified, so it claims nothing: a placeholder stands for them. Name them in the mapping to say which address can claim it.",
          suggested: null,
          claimable_by: "",
        },
      ]),
    );
    return made;
  }

  it("shows where the bundle is from, the plan, and what keeps it from being applied", async () => {
    const made = onImport();
    await renderApp(PATH);
    expect(
      await screen.findByRole("heading", { name: /Import of kinase-atlas-20261115/ }),
    ).toBeVisible();
    expect(screen.getByText(/staging, a trusted deployment/)).toBeVisible();
    expect(screen.getByText("Validated primers, for production")).toBeVisible();
    expect(screen.getByText("1 entity is in conflict: see each one’s reason.")).toBeVisible();
    expect(screen.getByText("2 new entities, 1 of them gets a new HRID")).toBeVisible();
    expect(
      screen.getByText(
        "2 people named: 1 new placeholder, for someone with no confirmed account here",
      ),
    ).toBeVisible();
    expect(screen.getByText("1 run that made or changed them, with their logs")).toBeVisible();
    const entities = card("Entities");
    expect(await within(entities).findByText("A new HRID")).toBeVisible();
    expect(
      within(entities).getByText("It’s the same as PRT-000099 here (their identity fields match)."),
    ).toBeVisible();
    const people = card("People");
    expect(await within(people).findByText("A placeholder")).toBeVisible();
    expect(within(people).getByText(ME.name)).toBeVisible();
    for (const kind of ["entities", "people"]) {
      expect(
        calls("GET", `/api/v1/imports/${made.id}/${kind}`).at(-1)?.query.get("planned_at"),
      ).toBe(made.planned_at);
    }
  });

  it("shows each signing key it brings before it's trusted, and whose it is", async () => {
    const plan = planned().plan;
    if (!plan) throw new Error("planned() has a plan");
    onImport(
      planned({
        plan: {
          ...plan,
          signing_keys: [
            { key: "ed25519:staging-own", deployment: "staging", source: true },
            { key: "ed25519:partner-lab", deployment: "partner-lab", source: false },
          ],
        },
      }),
    );
    await renderApp(PATH);
    const keys = await screen.findByRole("heading", { name: "Signing keys it brings" });
    const section = keys.closest("section");
    if (!section) throw new Error("the keys are a section");
    expect(within(section).getByText(/doesn’t trust yet/)).toBeVisible();
    expect(within(section).getByText("ed25519:staging-own").closest("li")).toHaveTextContent(
      "ed25519:staging-own: staging’s own",
    );
    expect(within(section).getByText("ed25519:partner-lab").closest("li")).toHaveTextContent(
      "ed25519:partner-lab: partner-lab’s, vouched for by staging",
    );
  });

  it("brings no keys section when it brings no new keys", async () => {
    onImport();
    await renderApp(PATH);
    await screen.findByRole("heading", { name: "Entities" });
    expect(screen.queryByRole("heading", { name: "Signing keys it brings" })).toBeNull();
  });

  describe("what its plan says to check first", () => {
    const OLD_BUNDLE =
      "It was made before deployments had IDs, so Iki tells where it's from by its name alone, staging, which other deployments may have too (every personal install is personal).";
    const UNSCANNED =
      "files/sequencing/run-0412.fastq.gz is 6.2 GB, more than this deployment scans (5 GB): it's imported unscanned, as its oversize policy allows, and the audit log says so.";

    type Plan = NonNullable<Schemas["ImportOut"]["plan"]>;

    /** planned()'s plan, changed; one that can be applied has no conflict. */
    function planWith(change: Partial<Plan>): Schemas["ImportOut"] {
      const plan = planned().plan;
      if (!plan) throw new Error("planned() has a plan");
      const counts = change.applicable ? { ...plan.counts, conflict: 0 } : plan.counts;
      return planned({ plan: { ...plan, counts, ...change } });
    }

    function noted() {
      return screen.queryByRole("note", { name: "Worth checking first" });
    }

    it("lists its warnings, and it can still be imported", async () => {
      onImport(planWith({ problems: [], applicable: true, warnings: [OLD_BUNDLE, UNSCANNED] }));
      await renderApp(PATH);
      const note = await screen.findByRole("note", { name: "Worth checking first" });
      expect(note).toHaveTextContent("These don’t keep it from being imported:");
      expect(
        within(note)
          .getAllByRole("listitem")
          .map((li) => li.textContent),
      ).toEqual([OLD_BUNDLE, UNSCANNED]);
      expect(within(card("The plan")).getByText(/it can be imported as planned/)).toBeVisible();
      expect(await screen.findByRole("button", { name: "Import" })).toBeEnabled();
    });

    it("lists its warnings apart from what keeps it from being applied", async () => {
      onImport(planWith({ warnings: [UNSCANNED] }));
      await renderApp(PATH);
      const note = await screen.findByRole("note", { name: "Worth checking first" });
      expect(within(note).getByRole("listitem")).toHaveTextContent(UNSCANNED);
      const blocking = screen.getByText("It can’t be imported as it is:").closest("div");
      if (!blocking) throw new Error("the problems are a notice");
      expect(within(blocking).getByRole("listitem")).toHaveTextContent(
        "1 entity is in conflict: see each one’s reason.",
      );
      expect(within(blocking).queryByText(UNSCANNED)).toBeNull();
      expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
    });

    it("says nothing to check when its plan has no warnings field", async () => {
      // planned()'s plan has problems and no warnings field, as a plan made before them.
      expect(planned().plan).not.toHaveProperty("warnings");
      onImport();
      await renderApp(PATH);
      expect(
        await screen.findByText("1 entity is in conflict: see each one’s reason."),
      ).toBeVisible();
      expect(noted()).toBeNull();
    });

    it("says nothing to check for an empty list", async () => {
      onImport(planWith({ problems: [], applicable: true, warnings: [] }));
      await renderApp(PATH);
      expect(await screen.findByText(/it can be imported as planned/)).toBeVisible();
      expect(noted()).toBeNull();
    });

    it("leaves them out once it's imported", async () => {
      const made = planWith({ problems: [], applicable: true, warnings: [UNSCANNED] });
      onImport({
        ...made,
        state: "applied",
        applied_by: { id: ME.id, name: ME.name },
        reason: "Moving the kinase work",
        applied_at: "2026-11-15T11:00:00Z",
      });
      await renderApp(PATH);
      await screen.findByRole("heading", { name: "What it imported" });
      expect(noted()).toBeNull();
    });
  });

  it("shows only the entities of one kind when asked", async () => {
    onImport();
    const { user } = await renderApp(PATH);
    await screen.findByRole("heading", { name: "Entities" });
    const entities = card("Entities");
    await within(entities).findByText("ABL1");
    await user.selectOptions(within(entities).getByRole("combobox", { name: "Show" }), "conflict");
    await waitFor(() => {
      expect(within(entities).queryByText("ABL1")).toBeNull();
    });
    expect(within(entities).getByText("SRC")).toBeVisible();
    expect(
      calls("GET", `/api/v1/imports/${planned().id}/entities`).at(-1)?.query.get("action"),
    ).toBe("conflict");
  });

  it("reloads the summary and member rows when a page belongs to a newer plan", async () => {
    const made = onImport();
    if (!made.plan) throw new Error("planned() has a plan");
    const replacement = planned({
      planned_at: "2026-11-15T10:01:00Z",
      plan: { ...made.plan, problems: ["This sample has been revised here."] },
    });
    const path = `/api/v1/imports/${made.id}`;
    let current = made;
    answer(`GET ${path}`, () => current);
    answer(`GET ${path}/entities`, ({ query }: { query: URLSearchParams }) => {
      if (query.get("planned_at") === made.planned_at) {
        current = replacement;
        return problem(409, "stale_plan", "The plan changed. Review the current plan.");
      }
      return page([
        {
          id: "00000000-0000-7000-8000-0000000000a1",
          type: "iki/protein.Protein",
          hrid: "PRT-000012",
          hrid_here: "PRT-000012",
          title: "Revised kinase",
          action: "conflict",
          revisions: 1,
          adds: 0,
          why: "",
        },
      ]);
    });
    await renderApp(PATH);
    expect(await screen.findByText("This sample has been revised here.")).toBeVisible();
    expect(await within(card("Entities")).findByText("Revised kinase")).toBeVisible();
    expect(calls("GET", `${path}/entities`).at(-1)?.query.get("planned_at")).toBe(
      replacement.planned_at,
    );
  });

  it("reads the import again, with no error, when a page answers for a replaced plan", async () => {
    const made = onImport();
    const replacement = planned({ planned_at: "2026-11-15T10:01:00Z" });
    const path = `/api/v1/imports/${made.id}`;
    let current = made;
    let rereading = false;
    let release: (() => void) | undefined;
    const reread = new Promise<void>((resolve) => {
      release = resolve;
    });
    answer(`GET ${path}`, async () => {
      if (current === replacement) {
        rereading = true;
        await reread;
      }
      return current;
    });
    answer(`GET ${path}/people`, ({ query }: { query: URLSearchParams }) => {
      if (query.get("planned_at") === made.planned_at) {
        current = replacement;
        return problem(409, "stale_plan", "The plan changed. Review the current plan.");
      }
      return page([
        {
          id: "00000000-0000-7000-8000-0000000000b3",
          kind: "person" as const,
          name: "Rosalind Franklin",
          email: "rosalind@example.com",
          user: null,
          placeholder: true,
        },
      ]);
    });
    await renderApp(PATH);
    await screen.findByRole("heading", { name: "People" });
    const people = card("People");
    // The page answered for the plan that was replaced: while the import is read again,
    // the list waits for it, and says nothing went wrong.
    await waitFor(() => {
      expect(rereading).toBe(true);
    });
    await expect(within(people).findByRole("alert", {}, { timeout: 300 })).rejects.toThrow();
    release?.();
    expect(await within(card("People")).findByText("Rosalind Franklin")).toBeVisible();
    expect(within(card("People")).queryByRole("alert")).toBeNull();
    expect(calls("GET", `${path}/people`).at(-1)?.query.get("planned_at")).toBe(
      replacement.planned_at,
    );
  });

  it("says how each person was matched, and plans again with an uploaded email mapping", async () => {
    const made = onImport();
    answer(
      `PUT /api/v1/imports/${made.id}/people-mapping`,
      respond(202, { ...made, state: "planning" }),
    );
    const { user } = await renderApp(PATH);
    await screen.findByRole("heading", { name: "People" });
    const section = card("People");
    expect(await within(section).findByText("Priya Sharma")).toBeVisible();
    expect(within(section).getByText("Typed on a personal install, not verified")).toBeVisible();
    expect(within(section).getByText("Their ID at their identity provider")).toBeVisible();
    expect(
      within(section).getByText(/was typed on a personal install and never verified/),
    ).toBeVisible();
    const csv = "source,target\npriya.sharma@gmail.example.com,p.sharma@institute.example.org\n";
    await user.upload(
      within(section).getByLabelText("Upload a mapping"),
      new File([csv], "people.csv", { type: "text/csv" }),
    );
    expect(await screen.findByText("Planning the import again with people.csv.")).toBeVisible();
    expect(calls("PUT", `/api/v1/imports/${made.id}/people-mapping`).at(-1)?.body).toEqual({
      csv,
      name: "people.csv",
    });
  });

  it("shows no outdated plan while it's planned again, and the new plan once it's planned", async () => {
    const made = onImport();
    if (!made.plan) throw new Error("planned() has a plan");
    // Planning again, the import still carries the plan it had, and when that was planned.
    const planning = { ...made, state: "planning" as const };
    answer(`PUT /api/v1/imports/${made.id}/people-mapping`, respond(202, planning));
    const { user } = await renderApp(PATH);
    await screen.findByRole("heading", { name: "People" });
    await within(card("People")).findByText("Priya Sharma");
    await within(card("Entities")).findByText("ABL1");
    // When each page of the plan was asked for, since the mapping was uploaded.
    const kinds = ["entities", "people"];
    const before = kinds.map((kind) => calls("GET", `/api/v1/imports/${made.id}/${kind}`).length);
    const since = () =>
      kinds.map((kind, i) =>
        calls("GET", `/api/v1/imports/${made.id}/${kind}`)
          .slice(before[i])
          .map((call) => call.query.get("planned_at")),
      );
    answer(`GET /api/v1/imports/${made.id}`, planning);
    await user.upload(
      within(card("People")).getByLabelText("Upload a mapping"),
      new File(["source,target\n"], "people.csv", { type: "text/csv" }),
    );
    expect(await screen.findByText("Planning the import again with people.csv.")).toBeVisible();
    expect(screen.getByText("Iki is checking the bundle and planning the import…")).toBeVisible();
    for (const heading of ["The plan", "Entities", "People", "Types"]) {
      expect(screen.queryByRole("heading", { name: heading })).toBeNull();
    }
    expect(screen.queryByText("1 entity is in conflict: see each one’s reason.")).toBeNull();
    expect(screen.queryByText("ABL1")).toBeNull();
    expect(since()).toEqual([[], []]);

    const replacement = planned({
      planned_at: "2026-11-15T10:01:00Z",
      plan: { ...made.plan, problems: ["This sample has been revised here."] },
    });
    answer(`GET /api/v1/imports/${made.id}`, replacement);
    await act(() => queryClient.invalidateQueries({ queryKey: ["imports", made.id], exact: true }));
    expect(await screen.findByText("This sample has been revised here.")).toBeVisible();
    expect(await within(card("Entities")).findByText("ABL1")).toBeVisible();
    expect(await within(card("People")).findByText("Priya Sharma")).toBeVisible();
    expect(screen.queryByText("Iki is checking the bundle and planning the import…")).toBeNull();
    expect(since()).toEqual([[replacement.planned_at], [replacement.planned_at]]);
  });

  it("says what the mapping did for each person, and which address can claim a placeholder", async () => {
    const made = onImport();
    const named = {
      kind: "person" as const,
      email_verified: false,
      email_typed: true,
      user: null,
      placeholder: true,
      matched_by: "mapping" as const,
      suggested: null,
    };
    answer(
      `GET /api/v1/imports/${made.id}/people`,
      page([
        {
          ...named,
          id: "00000000-0000-7000-8000-0000000000b1",
          name: "Ada Lovelace",
          email: "ada@example.com",
          user: { id: ME.id, name: ME.name },
          placeholder: false,
          why: "The mapping confirms their address here, ada@example.com.",
          claimable_by: "",
        },
        {
          ...named,
          id: "00000000-0000-7000-8000-0000000000b2",
          name: "Priya Sharma",
          email: "priya.sharma@gmail.example.com",
          why: "The mapping says they're p.sharma@institute.example.org, who isn't here yet.",
          claimable_by: "p.sharma@institute.example.org",
        },
        {
          ...named,
          id: "00000000-0000-7000-8000-0000000000b3",
          name: "Jonas Berg",
          email: "jonas@home.example.net",
          why: "j.berg@institute.example.org already has an account here, but the bundle gives their address as jonas@home.example.net.",
          claimable_by: "j.berg@institute.example.org",
        },
        {
          ...named,
          id: "00000000-0000-7000-8000-0000000000b4",
          name: "Mira Okafor",
          email: "mira@home.example.net",
          matched_by: null,
          why: "Nobody here is them, so it claims nothing.",
          claimable_by: "",
        },
      ]),
    );
    await renderApp(PATH);
    await screen.findByRole("heading", { name: "People" });
    const section = card("People");
    await within(section).findByText("Priya Sharma");
    const here = (name: string) => {
      const cell = within(section)
        .getByRole("row", { name: new RegExp(`^${name}`) })
        .querySelector<HTMLElement>("td:last-child");
      if (!cell) throw new Error(`${name} has no cell saying who they are here.`);
      return cell;
    };
    expect(here("Ada Lovelace")).toHaveTextContent(
      `${ME.name} Confirmed by the mappingThe mapping confirms their address here`,
    );
    expect(here("Priya Sharma")).toHaveTextContent(
      "A placeholder Named in the mappingReserved for p.sharma@institute.example.orgThe mapping says",
    );
    expect(here("Jonas Berg")).toHaveTextContent(
      "A placeholder Named in the mappingReserved for j.berg@institute.example.orgj.berg@institute.example.org already has an account here",
    );
    expect(here("Mira Okafor")).toHaveTextContent("A placeholder Nobody here is them");
    expect(here("Mira Okafor")).not.toHaveTextContent(/mapping|Reserved for/);
    expect(
      within(section).getByText(
        /The mapping can confirm a matching address, or say which address can claim a placeholder\.$/,
      ),
    ).toBeVisible();
    expect(within(section).getByLabelText("Upload a mapping")).toHaveAccessibleDescription(
      "A CSV file whose first line is source,target: each source is an email address or person ID from the bundle, and each target their email address here. If the two addresses match and that address has an account here, the mapping confirms that the account is theirs. Otherwise their records stay under a placeholder, and the target is the address that can claim it. Iki plans the import again with it.",
    );
  });

  it("says once applied that someone claimed the placeholder the mapping named", async () => {
    const { plan } = planned();
    if (!plan) throw new Error("planned() has a plan");
    const made = onImport(
      planned({
        state: "applied",
        plan: { ...plan, counts: { ...plan.counts, people: 3, placeholders: 2, mapped: 3 } },
      }),
    );
    const row = {
      kind: "person" as const,
      email_verified: false,
      email_typed: true,
      user: { id: ME.id, name: ME.name },
      placeholder: false,
      matched_by: "mapping" as const,
      why: "As the plan said.",
      suggested: null,
      claimable_by: "",
    };
    answer(
      `GET /api/v1/imports/${made.id}/people`,
      page([
        { ...row, id: "00000000-0000-7000-8000-0000000000b1", name: "Ada", email: "a@example.com" },
        {
          ...row,
          id: "00000000-0000-7000-8000-0000000000b2",
          name: "Priya",
          email: "p@home.example.net",
          claimable_by: "priya@example.org",
        },
        {
          ...row,
          id: "00000000-0000-7000-8000-0000000000b3",
          name: "Jonas",
          email: "j@home.example.net",
          placeholder: true,
          claimable_by: "jonas@example.org",
        },
        // The mapping didn't name her: she has claimed her placeholder by her provider's ID.
        {
          ...row,
          id: "00000000-0000-7000-8000-0000000000b4",
          name: "Mira",
          email: "m@home.example.net",
          matched_by: null,
        },
      ]),
    );
    await renderApp(PATH);
    await screen.findByRole("heading", { name: "People" });
    const people = card("People");
    await within(people).findByText("Priya");
    const here = (name: string) =>
      within(people)
        .getByRole("row", { name: new RegExp(`^${name}`) })
        .querySelector("td:last-child")?.textContent;
    expect(here("Ada")).toBe(`${ME.name} Confirmed by the mappingAs the plan said.`);
    expect(here("Priya")).toBe(
      `${ME.name} Named in the mapping, claimed sinceWhen planned: As the plan said.`,
    );
    expect(here("Jonas")).toBe(
      "Their placeholder Named in the mappingReserved for jonas@example.orgAs the plan said.",
    );
    expect(here("Mira")).toBe(`${ME.name} When planned: As the plan said.`);
    expect(
      within(card("What it imported")).getByText(
        /^3 people named: 2 new placeholders, for people who had no confirmed account here;/,
      ),
    ).toBeVisible();
  });

  it.each([
    [1, "1 person named, who has an account or an earlier placeholder here"],
    [2, "2 people named: each has an account or an earlier placeholder here"],
  ])("says when none of %i people needs a new placeholder", async (people, said) => {
    const { plan } = planned();
    if (!plan) throw new Error("planned() has a plan");
    onImport(planned({ plan: { ...plan, counts: { ...plan.counts, people, placeholders: 0 } } }));
    await renderApp(PATH);
    expect(await screen.findByText(said)).toBeVisible();
  });

  it("shows a move's mapping, changed on the move, not on one of its projects", async () => {
    const move = "0193a1c2-7e00-7000-8000-00000000e0e0";
    onImport(
      planned({
        move,
        people_mapping: {
          name: "people.csv",
          by: ME.id,
          at: "2026-11-15T10:00:00Z",
          entries: [
            {
              line: 2,
              source: "priya.sharma@gmail.example.com",
              target: "p.sharma@institute.example.org",
            },
          ],
        },
      }),
    );
    await renderApp(PATH);
    await screen.findByRole("heading", { name: "People" });
    const section = card("People");
    expect(await within(section).findByText(/people\.csv: 1 line, given/)).toBeVisible();
    expect(within(section).queryByLabelText("Replace the mapping")).toBeNull();
    expect(within(section).getByRole("link", { name: "move" })).toHaveAttribute(
      "href",
      `/admin/moves/${move}/`,
    );
  });

  it("asks before discarding it", async () => {
    const made = onImport();
    answer(`DELETE /api/v1/imports/${made.id}`, respond(204));
    const { user } = await renderApp(PATH);
    const discard = await screen.findByRole("button", { name: "Discard import" });
    expect(
      screen.getByText(
        "Discards the plan and imports nothing. The uploaded bundle is removed under this project’s retention rules. The record of this import stays.",
      ),
    ).toBeVisible();
    await user.click(discard);
    const dialog = screen.getByRole("alertdialog", { name: `Discard ${made.name}?` });
    expect(calls("DELETE")).toEqual([]);
    answer(`GET /api/v1/imports/${made.id}`, planned({ state: "discarded" }));
    await user.click(within(dialog).getByRole("button", { name: "Discard import" }));
    expect(
      await screen.findByText(`Discarded the import of ${made.name} into Kinase Atlas.`),
    ).toBeVisible();
    expect(calls("DELETE")).toHaveLength(1);
  });

  it("asks why, then confirms, before applying it", async () => {
    const plan = planned().plan;
    if (!plan) throw new Error("planned() has a plan");
    const made = onImport(
      planned({
        plan: { ...plan, problems: [], applicable: true, counts: { ...plan.counts, conflict: 0 } },
      }),
    );
    answer(`POST /api/v1/imports/${made.id}/apply`, respond(202, { ...made, state: "applying" }));
    const { user } = await renderApp(PATH);
    const apply = await screen.findByRole("button", { name: "Import" });
    await user.click(apply);
    expect(await screen.findByText("Say why you’re importing it.")).toBeVisible();
    await user.type(screen.getByRole("textbox", { name: "Why" }), "Moving the kinase work");
    await user.click(apply);
    const dialog = screen.getByRole("dialog", { name: "Import into Kinase Atlas?" });
    expect(dialog).toHaveTextContent("2 new entities and 0 entities with newer revisions");
    expect(dialog).toHaveTextContent(
      "1 placeholder is added for people with no confirmed account here.",
    );
    expect(calls("POST", `/api/v1/imports/${made.id}/apply`)).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Import" }));
    expect(await screen.findByText(`Importing ${made.name} into Kinase Atlas.`)).toBeVisible();
    expect(calls("POST", `/api/v1/imports/${made.id}/apply`).at(-1)?.body).toEqual({
      reason: "Moving the kinase work",
      planned_at: made.planned_at,
    });
  });

  it("closes an open confirmation when another plan replaces the one on screen", async () => {
    const plan = planned().plan;
    if (!plan) throw new Error("planned() has a plan");
    const made = onImport(planned({ plan: { ...plan, problems: [], applicable: true } }));
    const { user } = await renderApp(PATH);
    await user.type(await screen.findByRole("textbox", { name: "Why" }), "Moving kinase records");
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(screen.getByRole("dialog")).toBeVisible();

    const replacement = { ...made, planned_at: "2026-11-15T10:01:00.456789+00:00" };
    answer(`GET /api/v1/imports/${made.id}`, replacement);
    await act(() => queryClient.invalidateQueries({ queryKey: ["imports", made.id], exact: true }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(calls("POST")).toHaveLength(0);
    for (const kind of ["entities", "people"]) {
      await waitFor(() => {
        expect(
          calls("GET", `/api/v1/imports/${made.id}/${kind}`).at(-1)?.query.get("planned_at"),
        ).toBe(replacement.planned_at);
      });
    }
  });

  it("refreshes the plan after a stale confirmation and waits for another review", async () => {
    const plan = planned().plan;
    if (!plan) throw new Error("planned() has a plan");
    const made = onImport(planned({ plan: { ...plan, problems: [], applicable: true } }));
    const { user } = await renderApp(PATH);
    await user.type(await screen.findByRole("textbox", { name: "Why" }), "Bring the records here");
    await user.click(screen.getByRole("button", { name: "Import" }));
    const dialog = screen.getByRole("dialog");
    answer(`GET /api/v1/imports/${made.id}`, planned({ planned_at: "2026-11-15T10:02:00Z" }));
    const path = `/api/v1/imports/${made.id}/apply`;
    answer(
      `POST ${path}`,
      problem(409, "stale_plan", "The plan changed. Review the current plan."),
    );
    await user.click(within(dialog).getByRole("button", { name: "Import" }));
    expect(
      await screen.findByText("1 entity is in conflict: see each one’s reason."),
    ).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(calls("POST", path).map((call) => call.body)).toEqual([
      { reason: "Bring the records here", planned_at: made.planned_at },
    ]);
  });

  it("offers no import while something keeps it from being applied", async () => {
    onImport();
    await renderApp(PATH);
    await screen.findByText("1 entity is in conflict: see each one’s reason.");
    expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
  });

  it("lists what waits for another project, which doesn't stop the import", async () => {
    const { plan } = planned();
    if (!plan) throw new Error("no plan");
    onImport(
      planned({
        plan: {
          ...plan,
          problems: [],
          applicable: true,
          waiting: {
            count: 2,
            completed: 0,
            first: [
              {
                member: "requests",
                label: "ARQ-000004, sent to Bioanalytical Core",
                project: { id: "c", slug: "bioanalytical-core", name: "Bioanalytical Core" },
                entities: [],
                state: "waiting",
                why: "",
              },
            ],
          },
        },
      }),
    );
    await renderApp(PATH);
    const waiting = await screen.findByRole("heading", { name: "Waiting for other projects" });
    const section = card("Waiting for other projects");
    expect(waiting).toBeVisible();
    expect(
      within(section).getByText(/ARQ-000004, sent to Bioanalytical Core: waits for/),
    ).toBeVisible();
    expect(within(section).getByText("bioanalytical-core")).toBeVisible();
    expect(within(section).getByText("And 1 more.")).toBeVisible();
    expect(screen.getByText(/it can be imported as planned/)).toBeVisible();
  });

  it("says which rows it left waiting were added since, and why one still waits", async () => {
    const { plan } = planned();
    if (!plan) throw new Error("no plan");
    onImport(
      planned({
        state: "applied",
        applied_by: { id: ME.id, name: ME.name },
        reason: "Moving the PK study",
        applied_at: "2026-12-11T09:30:00Z",
        plan: {
          ...plan,
          problems: [],
          applicable: true,
          waiting: {
            count: 2,
            completed: 1,
            first: [
              {
                member: "storage",
                label: "Where PK7-D7-M01-PL is kept, and how it moved",
                project: null,
                entities: ["BOX-000012"],
                state: "waiting",
                why: "PK7-D7-M01-PL has moved here since, and Iki won’t merge two storage ledgers.",
              },
              {
                member: "storage",
                label: "Where PK7-D7-M02-PL is kept, and how it moved",
                project: null,
                entities: ["BOX-000012"],
                state: "completed",
                why: "",
                ended_at: "2026-12-11T10:15:00Z",
              },
            ],
          },
        },
      }),
    );
    await renderApp(PATH);
    await screen.findByRole("heading", { name: "Waiting for other projects" });
    const section = card("Waiting for other projects");
    expect(within(section).getByText(/1 was added since/)).toBeVisible();
    expect(
      within(section).getByText(
        /Where PK7-D7-M01-PL is kept, and how it moved: waits for BOX-000012/,
      ),
    ).toBeVisible();
    expect(within(section).getByText(/has moved here since/)).toBeVisible();
    expect(
      within(section).getByText(/Where PK7-D7-M02-PL is kept, and how it moved: added/),
    ).toBeVisible();
  });

  it("lists what earlier imports left waiting that it completes, and what would wait on", async () => {
    const { plan } = planned();
    if (!plan) throw new Error("no plan");
    onImport(
      planned({
        plan: {
          ...plan,
          problems: [],
          applicable: true,
          completes: {
            count: 1,
            conflicts: 1,
            first: [
              {
                member: "triggers",
                label: "acme/protein.rank_received_requests's firing of 2026-11-03",
                import_id: "01a264c6-060b-7556-820d-62b417056330",
                completes: true,
                why: "",
              },
              {
                member: "storage",
                label: "Where PK7-D7-M01-PL is kept, and how it moved",
                import_id: "01a264c6-060b-7556-820d-62b417056330",
                completes: false,
                why: "PK7-D7-M01-PL has moved here since, and Iki won’t merge two storage ledgers.",
              },
            ],
          },
        },
      }),
    );
    await renderApp(PATH);
    await screen.findByRole("heading", { name: "What earlier imports left waiting" });
    const section = card("What earlier imports left waiting");
    expect(within(section).getByText(/Importing it adds 1 row/)).toBeVisible();
    expect(within(section).getByText(/1 row would still wait/)).toBeVisible();
    expect(within(section).getByText(/has moved here since/)).toBeVisible();
    expect(screen.getByText(/it can be imported as planned/)).toBeVisible();
  });

  it("says who applied it and why", async () => {
    onImport(
      planned({
        state: "applied",
        applied_by: { id: ME.id, name: ME.name },
        reason: "Moving the kinase work",
        applied_at: "2026-11-15T11:00:00Z",
      }),
    );
    await renderApp(PATH);
    await screen.findByRole("heading", { name: "Imported" });
    const done = card("Imported");
    expect(await within(done).findByText("Moving the kinase work")).toBeVisible();
    expect(within(done).getByText(new RegExp(ME.name))).toBeVisible();
    expect(screen.queryByRole("button", { name: "Discard import" })).toBeNull();
    expect(await within(card("People")).findByText("Their placeholder")).toBeVisible();
    // What was the plan now says what it did.
    expect(screen.queryByRole("heading", { name: "The plan" })).toBeNull();
    const imported = card("What it imported");
    expect(within(imported).getByText("2 new entities, 1 of them got a new HRID")).toBeVisible();
    expect(within(imported).queryByText(/can be imported as planned/)).toBeNull();
    expect(within(imported).queryByText(/conflicts?$/)).toBeNull();
    expect(
      await within(card("Entities")).findByRole("columnheader", { name: "What happened" }),
    ).toBeVisible();
  });

  it("says why a bundle was refused", async () => {
    onImport(
      planned({
        state: "refused",
        error: "It’s signed with staging’s key ed25519:abc, which this deployment doesn’t trust.",
        plan: null,
      }),
    );
    await renderApp(PATH);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /which this deployment doesn’t trust/,
    );
    expect(screen.queryByRole("heading", { name: "The plan" })).toBeNull();
  });
});

describe("notifications", () => {
  beforeEach(() => {
    FakeEventSource.opened = [];
    vi.stubGlobal("EventSource", FakeEventSource);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  const UNREAD = notification();
  const READ = notification({
    id: "00000000-0000-7000-8000-0000000000n2",
    kind: "team.added",
    title: "You were added to Structural Biology",
    path: "/teams/structural-biology/",
    project: null,
    actor: null,
    created_at: new Date(Date.now() - 2 * 86_400_000).toISOString(),
    read_at: new Date().toISOString(),
  });

  it("lists them newest first, unread ones marked", async () => {
    signedIn();
    answer("GET /api/v1/notifications", page([UNREAD, READ]));
    await renderApp("/notifications/");
    const rows = await pageBody().findAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("Unread: Maurice Wilkins added you to Kinase Atlas");
    expect(rows[0]).toHaveTextContent("Kinase Atlas · by Maurice Wilkins · 5 minutes ago");
    expect(rows[1]).not.toHaveTextContent("Unread");
    expect(rows[1]).toHaveTextContent("2 days ago");
    const older = rows[1];
    if (!older) throw new Error("expected two notifications");
    expect(within(older).getByRole("link")).toHaveAttribute("href", "/teams/structural-biology/");
    expect(screen.getByRole("link", { name: "Notification settings" })).toHaveAttribute(
      "href",
      "/account/notifications/",
    );
    expect(calls("GET", "/api/v1/notifications")[0]?.query.has("unread")).toBe(false);
  });

  it("lists the records one tells of together, and the agent that acted", async () => {
    signedIn();
    answer(
      "GET /api/v1/notifications",
      page([
        notification({
          kind: "acme/lims.Sample.in_review",
          kind_label: "Submitted for review",
          title: "3 Samples: Submitted for review",
          path: "/projects/kinase-atlas/entities?type=acme/lims.Sample",
          agent: { client_id: "c-81f3", name: "Claude Code" },
          count: 3,
          entities: [
            {
              id: "00000000-0000-7000-8000-00000000s001",
              hrid: "SAM-000001",
              type: "acme/lims.Sample",
            },
            {
              id: "00000000-0000-7000-8000-00000000s002",
              hrid: "SAM-000002",
              type: "acme/lims.Sample",
            },
          ],
        }),
      ]),
    );
    await renderApp("/notifications/");
    const row = (await pageBody().findAllByRole("listitem"))[0];
    if (!row) throw new Error("expected a notification");
    expect(row).toHaveTextContent("Kinase Atlas · by Maurice Wilkins, through Claude Code");
    const records = within(row).getByRole("list", {
      name: "Records in: 3 Samples: Submitted for review",
    });
    expect(within(records).getByRole("link", { name: "SAM-000001" })).toHaveAttribute(
      "href",
      "/entities/00000000-0000-7000-8000-00000000s001/",
    );
    // One the person can no longer read isn't listed, only counted.
    expect(records).toHaveTextContent("and 1 more");
  });

  it("shows only unread ones when asked", async () => {
    signedIn();
    answer("GET /api/v1/notifications", page([]));
    await renderApp("/notifications/?show=unread");
    expect(await screen.findByText("You’re all caught up.")).toBeVisible();
    expect(calls("GET", "/api/v1/notifications")[0]?.query.get("unread")).toBe("true");
    expect(screen.getByRole("link", { name: "Unread" })).toHaveAttribute("aria-current", "page");
  });

  it("marks one read before opening it", async () => {
    signedIn();
    answer("GET /api/v1/notifications", page([UNREAD]));
    answer(`PATCH /api/v1/notifications/${UNREAD.id}`, { ...UNREAD, read_at: "now" });
    onProjectPage();
    const { router, user } = await renderApp("/notifications/");
    await user.click(await screen.findByRole("link", { name: UNREAD.title }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/projects/kinase-atlas/");
    });
    expect(calls("PATCH")[0]?.body).toEqual({ read: true });
  });

  it("marks read only what the person has seen", async () => {
    signedIn();
    answer("GET /api/v1/notifications", page([UNREAD, READ]));
    answer("POST /api/v1/notifications/read", { marked: 1, unread: 0 });
    const { user } = await renderApp("/notifications/");
    await user.click(await screen.findByRole("button", { name: "Mark all as read" }));
    expect(await screen.findByText("Marked 1 notification as read.")).toBeVisible();
    expect(calls("POST", "/api/v1/notifications/read")[0]?.body).toEqual({
      up_to: UNREAD.created_at,
    });
  });

  it("toggles one read and unread", async () => {
    signedIn();
    answer("GET /api/v1/notifications", page([READ]));
    answer(`PATCH /api/v1/notifications/${READ.id}`, { ...READ, read_at: null });
    const { user } = await renderApp("/notifications/");
    await user.click(await screen.findByRole("button", { name: `Mark unread: ${READ.title}` }));
    await waitFor(() => {
      expect(calls("PATCH")[0]?.body).toEqual({ read: false });
    });
  });

  it("updates the bell and the list as they arrive", async () => {
    signedIn();
    let inbox = [READ];
    answer("GET /api/v1/notifications", () => page(inbox));
    await renderApp("/notifications/");
    await pageBody().findAllByRole("listitem");
    const stream = FakeEventSource.current();
    expect(stream?.url).toBe("/api/v1/events");
    expect(stream?.init).toEqual({ withCredentials: true });

    inbox = [UNREAD, READ];
    act(() => {
      stream?.send("notification", { id: UNREAD.id, unread: 1 });
    });
    expect(await screen.findByRole("link", { name: "Inbox 1 unread" })).toBeVisible();
    expect(await pageBody().findAllByRole("listitem")).toHaveLength(2);

    act(() => {
      stream?.send("notifications_read", { unread: 0 });
    });
    expect(await screen.findByRole("link", { name: "Inbox" })).toBeVisible();
  });

  it("shows one that came while its stream was opening", async () => {
    signedIn();
    let inbox = [READ];
    answer("GET /api/v1/notifications", () => page(inbox));
    await renderApp("/notifications/");
    await pageBody().findAllByRole("listitem");
    const stream = FakeEventSource.current();

    // Sent after the inbox was read, before the stream listened: no event brings it,
    // but the stream's first count includes it.
    inbox = [UNREAD, READ];
    act(() => {
      stream?.send("ready", { unread: 1 });
    });
    expect(await screen.findByRole("link", { name: "Inbox 1 unread" })).toBeVisible();
    expect(await pageBody().findAllByRole("listitem")).toHaveLength(2);
  });

  it("says when the stream finds the session ended, without leaving the page", async () => {
    signedIn();
    answer("GET /api/v1/projects", page([]));
    const assign = vi.fn();
    vi.stubGlobal("location", {
      origin: window.location.origin,
      assign,
      pathname: "/projects/",
      search: "",
    });
    await renderApp("/projects/");
    act(() => {
      FakeEventSource.current()?.send("signed_out", {});
    });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("You’ve been signed out.");
    expect(within(alert).getByRole("link", { name: "Sign in again" })).toHaveAttribute(
      "href",
      "/login/?next=%2Fprojects%2F",
    );
    expect(assign).not.toHaveBeenCalled();
    expect(FakeEventSource.current()).toBeUndefined();
  });

  it("checks who's signed in when the server refuses the stream", async () => {
    signedIn();
    answer("GET /api/v1/projects", page([]));
    await renderApp("/projects/");
    answer("GET /api/v1/me", problem(401, "not_authenticated", "Sign in."));
    act(() => {
      FakeEventSource.current()?.fail();
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("You’ve been signed out.");
  });

  it("tries again later when the server refuses the stream", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    signedIn();
    answer("GET /api/v1/projects", page([]));
    await renderApp("/projects/");
    act(() => {
      FakeEventSource.current()?.fail();
    });
    expect(FakeEventSource.current()).toBeUndefined();
    await act(() => vi.advanceTimersByTimeAsync(46_000));
    expect(FakeEventSource.current()).toBeDefined();
    expect(FakeEventSource.opened).toHaveLength(2);
  });

  it("doesn't reopen a stream if its session check finishes after unmount", async () => {
    vi.useFakeTimers();
    const checkSession = () => new Promise<void>((resolve) => setTimeout(resolve, 1000));
    const { unmount } = renderHook(() => {
      useEventStream("/api/v1/events", true, { ready: vi.fn() }, checkSession);
    });
    expect(FakeEventSource.opened).toHaveLength(1);
    act(() => FakeEventSource.current()?.fail());
    unmount();
    await act(() => vi.advanceTimersByTimeAsync(46_000));
    expect(FakeEventSource.opened).toHaveLength(1);
  });

  it("closes the stream in a tab hidden for a while, and reopens it when shown", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    signedIn();
    answer("GET /api/v1/projects", page([]));
    await renderApp("/projects/");
    const visibility = vi.spyOn(document, "visibilityState", "get");
    visibility.mockReturnValue("hidden");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await act(() => vi.advanceTimersByTimeAsync(5 * 60_000 + 1));
    expect(FakeEventSource.current()).toBeUndefined();
    visibility.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(FakeEventSource.current()).toBeDefined();
    visibility.mockRestore();
  });

  it("closes the stream when the page is left, and opens it again when the page is back", async () => {
    signedIn();
    answer("GET /api/v1/projects", page([]));
    await renderApp("/projects/");
    const stream = FakeEventSource.current();
    act(() => {
      window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true }));
    });
    expect(stream?.readyState).toBe(EventSource.CLOSED);
    expect(FakeEventSource.current()).toBeUndefined();
    act(() => {
      window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
    });
    expect(FakeEventSource.current()).toBeDefined();
    expect(FakeEventSource.opened).toHaveLength(2);
  });

  it("closes the stream as a navigation away begins, before the browser cuts it off", async () => {
    signedIn();
    answer("GET /api/v1/projects", page([]));
    await renderApp("/projects/");
    const stream = FakeEventSource.current();
    act(() => {
      window.dispatchEvent(new Event("beforeunload"));
    });
    expect(stream?.readyState).toBe(EventSource.CLOSED);
    expect(FakeEventSource.current()).toBeUndefined();
    // Shown again while it leaves (another tab closed over it): still nothing opens.
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(FakeEventSource.current()).toBeUndefined();
    // The navigation didn't happen (a download, say): the next thing done on the page
    // opens it again.
    act(() => {
      // Shift: a key react-aria, which also listens, doesn't take as keyboard use.
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Shift" }));
    });
    expect(FakeEventSource.current()).toBeDefined();
    expect(FakeEventSource.opened).toHaveLength(2);
  });
});

describe("webhooks", () => {
  const HOOK = webhook();
  const HOOKS = `/api/v1/projects/${PROJECT.id}/webhooks`;
  const ORG_ADMIN = {
    can: {
      manage_quarantine: false,
      manage_org: true,
      read_audit: true,
      create_projects: true,
      manage_webhooks: true,
      read_costs: false,
      manage_compute: false,
    },
  };

  /** Versions 1 to 3: version 2 is deprecated and has a sunset date. */
  const THREE_VERSIONS = [
    payloadVersion(),
    payloadVersion({
      payload_version: 2,
      introduced_in: "0.2.0",
      summary: "Record events name the record's type.",
      changes: [
        "Record events carry the record's type as type_key.",
        "project.updated lists the changed fields in changed.",
      ],
      docs_url: "https://docs.example.com/webhooks/payload-versions/2",
      deprecated_on: "2027-01-04",
      sunset_on: "2027-06-30",
    }),
    payloadVersion({
      payload_version: 3,
      introduced_in: "0.3.0",
      summary: "Membership events name the role given.",
      changes: ["project.member_added carries the role as role."],
    }),
  ];

  function onWebhooks(hooks = [HOOK], versions = WEBHOOK_PAYLOAD_VERSIONS) {
    onProjectPage();
    answer(`GET ${HOOKS}`, page(hooks));
    answer("GET /api/v1/webhook-events", page(WEBHOOK_EVENTS));
    answer("GET /api/v1/webhook-payload-versions", page(versions));
    answer("GET /api/v1/webhook-policy", { project_webhooks: true });
  }

  function onWebhook(found = HOOK, deliveries = [delivery()], versions = WEBHOOK_PAYLOAD_VERSIONS) {
    onProjectPage();
    answer(`GET /api/v1/webhooks/${found.id}`, found);
    answer("GET /api/v1/webhook-events", page(WEBHOOK_EVENTS));
    answer("GET /api/v1/webhook-payload-versions", page(versions));
    answer(`GET /api/v1/webhooks/${found.id}/deliveries`, page(deliveries));
  }

  it("are a project tab for its Admins only", async () => {
    signedIn();
    onWebhooks();
    await renderApp("/projects/kinase-atlas/automation/webhooks/");
    // One of Automation's three (ADR 0176): the tab is current, and its row says which.
    const tabs = await screen.findByRole("navigation", { name: "Project" });
    expect(within(tabs).getByRole("link", { name: "Automation" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    const automation = screen.getByRole("navigation", { name: "Automation" });
    expect(within(automation).getByRole("link", { name: "Webhooks" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    const row = (await screen.findByRole("link", { name: "eln.example.com" })).closest("li");
    expect(row).toHaveTextContent("Our ELN · 2 events");
    expect(within(row as HTMLElement).getByText("On")).toBeVisible();
    expect(document.title).toBe("Webhooks · Kinase Atlas · Example Bio");

    cleanup();
    queryClient.clear();
    onProjectPage({
      my_role: "editor",
      can: {
        read: true,
        edit: false,
        manage: false,
        manage_members: false,
        manage_webhooks: false,
        export: false,
        import_bundles: false,
        change_registry: false,
        change_regulated: false,
        run: [],
      },
    });
    await renderApp("/projects/kinase-atlas/automation/webhooks/");
    expect(
      within(screen.getByRole("navigation", { name: "Automation" })).queryByRole("link", {
        name: "Webhooks",
      }),
    ).toBeNull();
    expect(screen.getByText("Only the project’s Admins can manage its webhooks.")).toBeVisible();
  });

  it("checks the address and events before adding one", async () => {
    signedIn();
    onWebhooks([]);
    const { user } = await renderApp("/projects/kinase-atlas/automation/webhooks/");
    await user.click(await screen.findByRole("button", { name: "Add webhook" }));
    expect(screen.getByText("Enter the address to send events to.")).toBeVisible();
    expect(screen.getByText("Choose at least one event.")).toBeVisible();
    expect(screen.getByRole("textbox", { name: /Address/ })).toHaveFocus();
    expect(calls("POST")).toEqual([]);
  });

  it("adds one and shows its secret once", async () => {
    signedIn();
    onWebhooks([]);
    const secret = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw";
    answer(`POST ${HOOKS}`, (call: { body: unknown }) => {
      answer(`GET ${HOOKS}`, page([HOOK]));
      return respond(201, { ...HOOK, ...(call.body as object), secret });
    });
    const { user } = await renderApp("/projects/kinase-atlas/automation/webhooks/");
    await user.type(
      await screen.findByRole("textbox", { name: /Address/ }),
      " https://eln.example.com/hooks/iki ",
    );
    await user.click(screen.getByRole("checkbox", { name: /project\.updated/ }));
    await user.click(screen.getByRole("button", { name: "Add webhook" }));
    expect(await screen.findByText("Copy the signing secret now.")).toBeVisible();
    expect(calls("POST", HOOKS)[0]?.body).toEqual({
      url: "https://eln.example.com/hooks/iki",
      description: "",
      events: ["project.updated"],
    });
    expect(screen.getByText(secret)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Copy signing secret" }));
    expect(await navigator.clipboard.readText()).toBe(secret);
    expect(screen.getByRole("button", { name: "Copied" })).toBeVisible();
    expect(
      screen.getByText("Added a webhook to eln.example.com, and sent it a test message."),
    ).toBeVisible();
    // Gone once dismissed: it's never shown again.
    await user.click(screen.getByRole("button", { name: "Add another" }));
    expect(screen.queryByText(secret)).toBeNull();
  });

  it("shows a refused address next to the field", async () => {
    signedIn();
    onWebhooks([]);
    answer(
      `POST ${HOOKS}`,
      problem(409, "refused", "Iki doesn’t send to private addresses.", [
        { pointer: "#/url", detail: "Iki doesn’t send to private addresses." },
      ]),
    );
    const { user } = await renderApp("/projects/kinase-atlas/automation/webhooks/");
    await user.type(await screen.findByRole("textbox", { name: /Address/ }), "https://10.0.0.1/");
    await user.click(screen.getByRole("checkbox", { name: /project\.updated/ }));
    await user.click(screen.getByRole("button", { name: "Add webhook" }));
    expect(await screen.findByText("Iki doesn’t send to private addresses.")).toBeVisible();
    expect(screen.getByRole("textbox", { name: /Address/ })).toHaveAttribute(
      "aria-invalid",
      "true",
    );
  });

  it("says when the Org Admins have turned project webhooks off", async () => {
    signedIn();
    onWebhooks();
    answer("GET /api/v1/webhook-policy", { project_webhooks: false });
    await renderApp("/projects/kinase-atlas/automation/webhooks/");
    expect(await screen.findByText(/so these don’t send/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Add webhook" })).toBeNull();
  });

  it("sends a test message and turns off", async () => {
    signedIn();
    onWebhook();
    answer(`POST /api/v1/webhooks/${HOOK.id}/ping`, respond(202, delivery({ event: "ping" })));
    answer(`PATCH /api/v1/webhooks/${HOOK.id}`, () => {
      answer(`GET /api/v1/webhooks/${HOOK.id}`, { ...HOOK, active: false });
      return { ...HOOK, active: false };
    });
    const { user } = await renderApp(`/projects/kinase-atlas/automation/webhooks/${HOOK.id}/`);
    expect(
      await screen.findByRole("heading", { name: /Webhook to eln\.example\.com/ }),
    ).toBeVisible();
    expect(document.title).toBe("Webhook to eln.example.com · Kinase Atlas · Example Bio");
    await user.click(screen.getByRole("button", { name: "Send a test message" }));
    expect(await screen.findByText(/Sent a test message/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Turn off" }));
    expect(await screen.findByRole("button", { name: "Turn on" })).toBeVisible();
    expect(calls("PATCH")[0]?.body).toEqual({ active: false });
  });

  it("says why it's off, and leaves an Org Admin's switch to them", async () => {
    signedIn();
    onWebhook({ ...HOOK, active: false, disabled_reason: "org_admin" });
    await renderApp(`/projects/kinase-atlas/automation/webhooks/${HOOK.id}/`);
    expect(await screen.findByText(/Only an Org Admin can turn it back on/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Turn on" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Send a test message" })).toBeNull();
  });

  it("explains a webhook Iki turned off for failing", async () => {
    signedIn();
    onWebhook({
      ...HOOK,
      active: false,
      disabled_reason: "failing",
      failing_since: "2026-03-09T09:00:00Z",
    });
    await renderApp(`/projects/kinase-atlas/automation/webhooks/${HOOK.id}/`);
    const alert = await screen.findByText(/so Iki turned this webhook off/);
    expect(alert).toHaveTextContent("since 9 Mar 2026");
    expect(screen.getByRole("button", { name: "Turn on" })).toBeVisible();
  });

  it("asks before rotating the secret, then shows the new one once", async () => {
    signedIn();
    onWebhook();
    answer(`POST /api/v1/webhooks/${HOOK.id}/rotate-secret`, {
      secret: "whsec_new",
      previous_secret_expires_at: "2026-03-15T09:00:00Z",
    });
    const { user } = await renderApp(`/projects/kinase-atlas/automation/webhooks/${HOOK.id}/`);
    await user.click(await screen.findByRole("button", { name: "Rotate secret" }));
    const dialog = screen.getByRole("alertdialog", { name: "Rotate the signing secret?" });
    expect(calls("POST")).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Rotate secret" }));
    expect(await screen.findByText("whsec_new")).toBeVisible();
    expect(screen.getByText(/Copy the new secret now/).closest("p")).toHaveTextContent(
      "Until 15 Mar 2026",
    );
  });

  it("asks before deleting, then goes back to the list", async () => {
    signedIn();
    onWebhook();
    answer(`GET ${HOOKS}`, page([]));
    answer("GET /api/v1/webhook-policy", { project_webhooks: true });
    answer(`DELETE /api/v1/webhooks/${HOOK.id}`, respond(204));
    const { router, user } = await renderApp(
      `/projects/kinase-atlas/automation/webhooks/${HOOK.id}/`,
    );
    await user.click(await screen.findByRole("button", { name: "Delete webhook" }));
    const dialog = screen.getByRole("alertdialog", {
      name: "Delete the webhook to eln.example.com?",
    });
    await user.click(within(dialog).getByRole("button", { name: "Delete webhook" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/projects/kinase-atlas/automation/webhooks/");
    });
    expect(await screen.findByText("Deleted the webhook to eln.example.com.")).toBeVisible();
  });

  it("shows what each delivery sent and how it went, and sends it again", async () => {
    signedIn();
    const sent = delivery();
    onWebhook(HOOK, [sent]);
    answer(`GET /api/v1/webhooks/${HOOK.id}/deliveries/${sent.id}`, sent);
    answer(
      `POST /api/v1/webhooks/${HOOK.id}/deliveries/${sent.id}/redeliver`,
      respond(202, { ...sent, status: "pending" }),
    );
    const { user } = await renderApp(`/projects/kinase-atlas/automation/webhooks/${HOOK.id}/`);
    const row = (await screen.findByText("Failed")).closest("li") as HTMLElement;
    expect(row).toHaveTextContent("2 attempts · Timed out after 15 seconds.");
    const details = within(row).getByRole("button", { name: "Details of project.updated" });
    expect(details).toHaveAttribute("aria-expanded", "false");
    await user.click(details);
    expect(details).toHaveAttribute("aria-expanded", "true");
    expect(await within(row).findByText("msg_2dQ8Zx")).toBeVisible();
    expect(within(row).getByText(/"name": "Kinase Atlas"/)).toBeVisible();
    expect(within(row).getByText(/503 · 41 ms/)).toBeVisible();
    await user.click(within(row).getByRole("button", { name: "Send again" }));
    expect(await screen.findByText("Sent the project.updated message again.")).toBeVisible();
  });

  it("says which payload version each webhook receives, and that it's the latest", async () => {
    signedIn();
    onWebhooks();
    const { user } = await renderApp("/projects/kinase-atlas/automation/webhooks/");
    const row = (await screen.findByRole("link", { name: "eln.example.com" })).closest("li");
    expect(row).toHaveTextContent("Our ELN · 2 events · Payload version 1");
    expect(row).not.toHaveTextContent("available");

    onWebhook();
    await user.click(screen.getByRole("link", { name: "eln.example.com" }));
    const card = (await screen.findByRole("heading", { name: "Payload version 1" })).closest(
      "section",
    );
    if (!card) throw new Error("no Payload version 1 card");
    expect(within(card).getByText("This is the latest version.")).toBeVisible();
    expect(within(card).queryByText(/is available/)).toBeNull();
    expect(within(card).queryByRole("button")).toBeNull();
  });

  it("moves a webhook to a newer payload version once confirmed", async () => {
    signedIn();
    const older = webhook({ latest_payload_version: 2 });
    const two = THREE_VERSIONS.slice(0, 2);
    onWebhooks([older], two);
    answer(`PATCH /api/v1/webhooks/${older.id}`, () => {
      const moved = { ...older, payload_version: 2 };
      answer(`GET /api/v1/webhooks/${older.id}`, moved);
      return moved;
    });
    const { user } = await renderApp("/projects/kinase-atlas/automation/webhooks/");
    const row = (await screen.findByRole("link", { name: "eln.example.com" })).closest("li");
    expect(row).toHaveTextContent("Payload version 1 · Version 2 available");

    onWebhook(older, [delivery()], two);
    await user.click(screen.getByRole("link", { name: "eln.example.com" }));
    const card = (await screen.findByRole("heading", { name: "Payload version 1" })).closest(
      "section",
    );
    if (!card) throw new Error("no Payload version 1 card");
    expect(within(card).getByText(WEBHOOK_PAYLOAD_VERSIONS[0]?.summary ?? "")).toBeVisible();
    // Only one is newer: no choice to make.
    expect(within(card).queryByRole("radio")).toBeNull();
    expect(
      within(card).getByText(
        "Version 2 is available. Messages keep version 1 until you move this webhook.",
      ),
    ).toHaveClass("muted");
    await user.click(within(card).getByRole("button", { name: "Move to version 2" }));
    const dialog = screen.getByRole("dialog", { name: "Move to payload version 2?" });
    expect(dialog).toHaveTextContent(
      "Messages from now on use version 2. Messages already sent or queued keep version 1, " +
        "and sending one again resends it as it was.",
    );
    expect(dialog).toHaveTextContent("Make sure your receiver accepts version 2 before you move.");
    const changes = within(dialog).getByRole("heading", { name: "Version 2" }).closest("section");
    if (!changes) throw new Error("no version 2 changes");
    expect(
      within(changes)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(THREE_VERSIONS[1]?.changes);
    expect(within(changes).getByRole("link", { name: "Version 2 in the docs" })).toHaveAttribute(
      "href",
      "https://docs.example.com/webhooks/payload-versions/2",
    );
    expect(calls("PATCH")).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Move to version 2" }));
    expect(await screen.findByText("Moved the webhook to payload version 2.")).toBeVisible();
    expect(calls("PATCH", `/api/v1/webhooks/${older.id}`)[0]?.body).toEqual({
      payload_version: 2,
    });
    expect(await screen.findByRole("heading", { name: "Payload version 2" })).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: /Move to version/ })).toBeNull();
  });

  it("shows why a move to a newer payload version was refused", async () => {
    signedIn();
    const older = webhook({ latest_payload_version: 2 });
    onWebhook(older, [delivery()], THREE_VERSIONS.slice(0, 2));
    const refusal = "Payload version 2 is no longer supported. Choose a listed version.";
    answer(
      `PATCH /api/v1/webhooks/${older.id}`,
      problem(409, "refused", refusal, [{ pointer: "#/payload_version", detail: refusal }]),
    );
    const { user } = await renderApp(`/projects/kinase-atlas/automation/webhooks/${older.id}/`);
    await user.click(await screen.findByRole("button", { name: "Move to version 2" }));
    const dialog = screen.getByRole("dialog", { name: "Move to payload version 2?" });
    await user.click(within(dialog).getByRole("button", { name: "Move to version 2" }));
    expect(await within(dialog).findByText(refusal)).toBeVisible();
    expect(within(dialog).queryByText("Check the highlighted fields.")).toBeNull();
    expect(calls("PATCH")[0]?.body).toEqual({ payload_version: 2 });
  });

  it("offers the move only to those who can manage the webhook", async () => {
    signedIn();
    const older = webhook({ latest_payload_version: 2 });
    onWebhook(older, [delivery()], THREE_VERSIONS.slice(0, 2));
    // An archived project's webhooks can't be changed: the version shows, the move doesn't.
    onProjectPage({ archived: true });
    await renderApp(`/projects/kinase-atlas/automation/webhooks/${older.id}/`);
    expect(await screen.findByRole("heading", { name: "Payload version 1" })).toBeVisible();
    expect(await screen.findByText(/Version 2 is available/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Move to version 2" })).toBeNull();

    cleanup();
    queryClient.clear();
    onWebhook(older, [delivery()], THREE_VERSIONS.slice(0, 2));
    onProjectPage({
      my_role: "editor",
      can: {
        read: true,
        edit: true,
        manage: false,
        manage_members: false,
        manage_webhooks: false,
        export: false,
        import_bundles: false,
        change_registry: false,
        change_regulated: false,
        run: [],
      },
    });
    await renderApp(`/projects/kinase-atlas/automation/webhooks/${older.id}/`);
    expect(
      await screen.findByText("Only the project’s Admins can manage its webhooks."),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Move to version 2" })).toBeNull();
  });

  it("shows the payload version each delivery was sent with", async () => {
    signedIn();
    const before = delivery({ id: "00000000-0000-7000-8000-0000000000d0", payload_version: 1 });
    const after = delivery({
      payload_version: 2,
      payload: { type: "project.updated", payload_version: 2, data: {} },
    });
    onWebhook(webhook({ payload_version: 2, latest_payload_version: 2 }), [after, before]);
    answer(`GET /api/v1/webhooks/${HOOK.id}/deliveries/${after.id}`, after);
    const { user } = await renderApp(`/projects/kinase-atlas/automation/webhooks/${HOOK.id}/`);
    const deliveries = (await screen.findByRole("heading", { name: "Deliveries" })).closest(
      "section",
    );
    if (!deliveries) throw new Error("no Deliveries card");
    const [newest, oldest] = await within(deliveries).findAllByRole("listitem");
    if (!newest || !oldest) throw new Error("not both deliveries");
    expect(newest).toHaveTextContent("Payload version 2 · 2 attempts");
    expect(oldest).toHaveTextContent("Payload version 1 · 2 attempts");
    await user.click(within(newest).getByRole("button", { name: "Details of project.updated" }));
    const version = await within(newest).findByText("Payload version", {
      selector: "dt",
    });
    expect(version.nextElementSibling).toHaveTextContent(/^2$/);
  });

  it("shows each event's payload version and schema, and what a new webhook receives", async () => {
    signedIn();
    // The latest version comes from the versions Iki sends, not the events.
    onWebhooks([], THREE_VERSIONS);
    await renderApp("/projects/kinase-atlas/automation/webhooks/");
    const updated = await screen.findByRole("checkbox", { name: "project.updated" });
    expect(updated).toHaveAccessibleDescription(
      "Someone renames or redescribes the project. " +
        "Payload version 1, schema #/components/schemas/HookProjectEdit.",
    );
    expect(screen.getByRole("group", { name: "Events" })).toHaveAccessibleDescription(
      /Each event’s schema is in the API’s OpenAPI document, at \/api\/v1\/openapi\.json\./,
    );
    expect(
      await screen.findByText("New webhooks receive the latest payload version, 3."),
    ).toBeVisible();
    // The add form lists the latest version's events.
    expect(calls("GET", "/api/v1/webhook-events")[0]?.query.has("payload_version")).toBe(false);
  });

  it("lists the changes on the way when a webhook moves past several versions", async () => {
    signedIn();
    const oldest = webhook({ latest_payload_version: 3 });
    onWebhook(oldest, [delivery()], THREE_VERSIONS);
    answer(`PATCH /api/v1/webhooks/${oldest.id}`, () => {
      const moved = { ...oldest, payload_version: 3 };
      answer(`GET /api/v1/webhooks/${oldest.id}`, moved);
      return moved;
    });
    const { user } = await renderApp(`/projects/kinase-atlas/automation/webhooks/${oldest.id}/`);
    const card = (await screen.findByRole("heading", { name: "Payload version 1" })).closest(
      "section",
    );
    if (!card) throw new Error("no Payload version 1 card");
    expect(
      await within(card).findByText(
        "Versions 2 and 3 are available. Messages keep version 1 until you move this webhook.",
      ),
    ).toBeVisible();
    const choice = within(card).getByRole("group", { name: "Move to" });
    // The latest is chosen to begin with.
    expect(within(choice).getByRole("radio", { name: /^Version 3/ })).toBeChecked();
    expect(within(choice).getByRole("radio", { name: /^Version 2/ })).not.toBeChecked();
    await user.click(within(card).getByRole("button", { name: "Move to version 3" }));
    const dialog = screen.getByRole("dialog", { name: "Move to payload version 3?" });
    // Both versions' changes, each under its own version.
    const two = within(dialog).getByRole("heading", { name: "Version 2" }).closest("section");
    const three = within(dialog).getByRole("heading", { name: "Version 3" }).closest("section");
    if (!two || !three) throw new Error("not both versions' changes");
    expect(
      within(two)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(THREE_VERSIONS[1]?.changes);
    expect(within(two).getByRole("link", { name: "Version 2 in the docs" })).toBeVisible();
    expect(
      within(three)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(THREE_VERSIONS[2]?.changes);
    // Version 3 has no docs address, so no link.
    expect(within(three).queryByRole("link")).toBeNull();
    await user.click(within(dialog).getByRole("button", { name: "Move to version 3" }));
    expect(await screen.findByText("Moved the webhook to payload version 3.")).toBeVisible();
    expect(calls("PATCH", `/api/v1/webhooks/${oldest.id}`)[0]?.body).toEqual({
      payload_version: 3,
    });
    expect(await screen.findByRole("heading", { name: "Payload version 3" })).toBeVisible();
  });

  it("lists only the chosen version's changes when a webhook moves to the next one", async () => {
    signedIn();
    const oldest = webhook({ latest_payload_version: 3 });
    onWebhook(oldest, [delivery()], THREE_VERSIONS);
    const { user } = await renderApp(`/projects/kinase-atlas/automation/webhooks/${oldest.id}/`);
    await user.click(await screen.findByRole("radio", { name: /^Version 2/ }));
    await user.click(screen.getByRole("button", { name: "Move to version 2" }));
    const dialog = screen.getByRole("dialog", { name: "Move to payload version 2?" });
    expect(within(dialog).getByRole("heading", { name: "Version 2" })).toBeVisible();
    expect(within(dialog).queryByRole("heading", { name: "Version 3" })).toBeNull();
  });

  it("says nothing extra when the versions on the way list no changes", async () => {
    signedIn();
    const oldest = webhook({ latest_payload_version: 2 });
    onWebhook(oldest, [delivery()], [payloadVersion(), payloadVersion({ payload_version: 2 })]);
    const { user } = await renderApp(`/projects/kinase-atlas/automation/webhooks/${oldest.id}/`);
    await user.click(await screen.findByRole("button", { name: "Move to version 2" }));
    const dialog = screen.getByRole("dialog", { name: "Move to payload version 2?" });
    expect(within(dialog).queryByRole("heading", { name: "Version 2" })).toBeNull();
    expect(within(dialog).queryByRole("list")).toBeNull();
  });

  it("warns when a webhook's version is deprecated, and when it stops being sent", async () => {
    signedIn();
    const deprecated = webhook({ payload_version: 2, latest_payload_version: 3 });
    onWebhook(deprecated, [delivery()], THREE_VERSIONS);
    await renderApp(`/projects/kinase-atlas/automation/webhooks/${deprecated.id}/`);
    const card = (await screen.findByRole("heading", { name: "Payload version 2" })).closest(
      "section",
    );
    if (!card) throw new Error("no Payload version 2 card");
    expect(await within(card).findByText("Record events name the record's type.")).toBeVisible();
    const warning = within(card).getByText(/stops being sent/);
    expect(warning).toHaveClass("muted");
    expect(warning).toHaveTextContent(
      "Version 2 was deprecated on 4 Jan 2027. It stops being sent on 30 Jun 2027. " +
        "Move this webhook before then.",
    );
    expect(within(warning).getByText("30 Jun 2027")).toHaveAttribute("datetime", "2027-06-30");
    // Only version 3 is newer: the move needs no choice.
    expect(within(card).queryByRole("radio")).toBeNull();
    expect(within(card).getByRole("button", { name: "Move to version 3" })).toBeVisible();
  });

  it("lists a webhook's events as its own payload version describes them", async () => {
    signedIn();
    const oldest = webhook({ latest_payload_version: 3 });
    onWebhook(oldest, [delivery()], THREE_VERSIONS);
    answer("GET /api/v1/webhook-events", ({ query }: { query: URLSearchParams }) =>
      page(
        WEBHOOK_EVENTS.map((e) => ({
          ...e,
          payload_version: Number(query.get("payload_version") ?? 3),
          schema_ref: `${e.schema_ref}V${query.get("payload_version") ?? "3"}`,
        })),
      ),
    );
    await renderApp(`/projects/kinase-atlas/automation/webhooks/${oldest.id}/`);
    const updated = await screen.findByRole("checkbox", { name: "project.updated" });
    expect(updated).toHaveAccessibleDescription(
      "Someone renames or redescribes the project. " +
        "Payload version 1, schema #/components/schemas/HookProjectEditV1.",
    );
    const asked = calls("GET", "/api/v1/webhook-events").map((c) => c.query.get("payload_version"));
    expect(asked).toEqual(["1"]);
  });

  it("are Org Admins' to manage in settings", async () => {
    signedIn();
    answer("GET /api/v1/projects", page([]));
    await renderApp("/admin/webhooks/");
    expect(
      screen.getByText("Only Org Admins can manage the organization’s webhooks."),
    ).toBeVisible();
  });

  it("let Org Admins see where project webhooks send, and turn them off", async () => {
    signedIn(ORG_ADMIN);
    answer("GET /api/v1/webhooks", page([webhook({ scope: "org", project: null })]));
    answer("GET /api/v1/webhook-events", page(WEBHOOK_EVENTS));
    answer("GET /api/v1/webhook-payload-versions", page(WEBHOOK_PAYLOAD_VERSIONS));
    answer("GET /api/v1/webhook-policy", { project_webhooks: true });
    const listed = {
      id: HOOK.id,
      project: HOOK.project,
      host: "lims.example.com",
      events: ["project.updated"],
      active: true,
      disabled_reason: "",
      created_by: HOOK.created_by,
      created_at: HOOK.created_at,
    };
    answer("GET /api/v1/project-webhooks", page([listed]));
    answer(`PATCH /api/v1/webhooks/${HOOK.id}`, () => {
      answer(
        "GET /api/v1/project-webhooks",
        page([{ ...listed, active: false, disabled_reason: "org_admin" }]),
      );
      return { ...HOOK, active: false, disabled_reason: "org_admin" };
    });
    const { user } = await renderApp("/admin/webhooks/");
    const nav = screen.getByRole("navigation", { name: "Admin" });
    expect(within(nav).getByRole("link", { name: "Webhooks" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(await screen.findByRole("link", { name: "eln.example.com" })).toHaveAttribute(
      "href",
      `/admin/webhooks/${HOOK.id}/`,
    );
    const row = (await screen.findByText("lims.example.com")).closest("li") as HTMLElement;
    expect(within(row).getByRole("link", { name: "Kinase Atlas" })).toBeVisible();
    await user.click(
      within(row).getByRole("button", {
        name: "Turn off the webhook to lims.example.com in Kinase Atlas",
      }),
    );
    expect(await within(row).findByText("Off: turned off by an Org Admin")).toBeVisible();
    expect(calls("PATCH")[0]?.body).toEqual({ active: false });
    expect(
      within(row).getByRole("button", { name: /Turn on the webhook to lims\.example\.com/ }),
    ).toBeVisible();
  });

  it("let Org Admins choose who may add project webhooks", async () => {
    signedIn(ORG_ADMIN);
    answer("GET /api/v1/webhooks", page([]));
    answer("GET /api/v1/webhook-events", page(WEBHOOK_EVENTS));
    answer("GET /api/v1/webhook-payload-versions", page(WEBHOOK_PAYLOAD_VERSIONS));
    answer("GET /api/v1/webhook-policy", { project_webhooks: true });
    answer("GET /api/v1/project-webhooks", page([]));
    answer("PATCH /api/v1/webhook-policy", { project_webhooks: false });
    const { user } = await renderApp("/admin/webhooks/");
    await user.click(await screen.findByRole("radio", { name: /No one/ }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeVisible();
    expect(calls("PATCH", "/api/v1/webhook-policy")[0]?.body).toEqual({ project_webhooks: false });
  });
});
