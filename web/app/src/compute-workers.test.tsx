/**
 * Compute → Workers, against a fake API: the workers and their state, approving a new
 * machine once its fingerprint is compared, rejecting, releasing and revoking one with a
 * reason, the cap on self-hosted workers, changing a self-hosted one's teams and labels,
 * making self-hosted registration tokens and revoking any, and a second Compute admin
 * approving each machine from a token someone made.
 */

import type { Schemas } from "@ikisci/sdk";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderApp } from "./entity-fixtures";
import { capacityText, parseLabels } from "./compute";
import { fingerprintGroups, fleetText } from "./pages/compute-workers";
import { capError, emptyText, lowerCapText, scopeText } from "./pages/compute-workers";
import { answer, calls, ME, page, problem, signedIn } from "./test-server";

const COMPUTE_ADMIN = { ...ME.can, manage_compute: true };
const GI = 1024 ** 3;
const NOW = new Date().toISOString();
/** Another Compute admin, who made the tokens the fixtures' machines register with. */
const GRACE = { id: "00000000-0000-7000-8000-00000000a0b2", name: "Grace Hopper" };

function worker(overrides: Partial<Schemas["WorkerOut"]> = {}): Schemas["WorkerOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000w1",
    name: "gpu-pool-7f9c",
    tier: "backend",
    collection_only: false,
    enrollment: "machine_key",
    key_created_at: NOW,
    key_fingerprint: "test-key-fingerprint",
    hostname: "test-worker",
    operating_system: "linux",
    source_ip: null,
    duplicate_key_at: null,
    version: "0.4.0",
    capacity: { cpu: 8, memory: 32 * GI, gpu_count: 1, gpu_memory: 80 * GI },
    plugins: [],
    registration: "00000000-0000-7000-8000-0000000000t1",
    registration_label: "GPU pool (us-east-1)",
    made_by: [],
    teams: [],
    projects: [],
    labels: [],
    slurm_cluster: "",
    running: [],
    registered_at: NOW,
    last_seen_at: NOW,
    revoked_at: null,
    status: "online",
    jobs: 2,
    ...overrides,
  };
}

function token(
  overrides: Partial<Schemas["WorkerRegistrationOut"]> = {},
): Schemas["WorkerRegistrationOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000t1",
    label: "GPU pool (us-east-1)",
    tier: "backend",
    collection_only: false,
    hint: "k3Pz",
    auto_approve: false,
    created_by: GRACE,
    created_at: NOW,
    expires_at: null,
    last_used_at: NOW,
    revoked_at: null,
    workers: 3,
    teams: [],
    projects: [],
    labels: [],
    slurm_cluster: "",
    ...overrides,
  };
}

/** Where each listed status stands, as the API's `admission` filter takes it. */
const ADMISSION: Record<Schemas["WorkerOut"]["status"], string> = {
  online: "approved",
  offline: "approved",
  revoked: "approved",
  pending: "pending",
  rejected: "rejected",
  quarantined: "quarantined",
};

function onWorkers(
  workers: Schemas["WorkerOut"][],
  tokens: Schemas["WorkerRegistrationOut"][],
  {
    can = COMPUTE_ADMIN,
    fleet = { approved_self_hosted: 0, max_self_hosted: null },
  }: { can?: Schemas["MeOut"]["can"]; fleet?: Schemas["WorkerFleetOut"] } = {},
) {
  signedIn({ can });
  answer("GET /api/v1/compute/workers", (r: { query: URLSearchParams }) => {
    const admission = r.query.get("admission");
    return page(admission ? workers.filter((w) => ADMISSION[w.status] === admission) : workers);
  });
  answer("GET /api/v1/compute/registration-tokens", () => page(tokens));
  answer("GET /api/v1/compute/worker-fleet", () => fleet);
  answer("GET /api/v1/compute/collection-rules", page([]));
}

/** The list's reads, not those of the machines waiting for approval. */
function listReads() {
  return calls("GET", "/api/v1/compute/workers").filter(
    (c) => c.query.get("admission") !== "pending" || c.query.get("limit") !== "100",
  );
}

function section(name: string) {
  return within(screen.getByRole("region", { name }));
}

describe("what one job may use", () => {
  it("reads as CPUs, memory and GPUs", () => {
    expect(capacityText({ cpu: 8, memory: 32 * GI, gpu_count: 1, gpu_memory: 80 * GI })).toBe(
      "8 CPUs, 32 GiB, 1 GPU (80 GiB)",
    );
    expect(capacityText({ cpu: 1 })).toBe("1 CPU");
    expect(capacityText({})).toBe("—");
  });
});

const BIO = { id: "00000000-0000-7000-8000-0000000000a1", name: "Structural Biology" };
const CHEM = { id: "00000000-0000-7000-8000-0000000000a2", name: "Chemistry" };
const ASSAYS = { id: "00000000-0000-7000-8000-0000000000p1", name: "Assays", team: CHEM };

describe("what a self-hosted worker is for", () => {
  it("names each team, narrowed to its projects or whole", () => {
    expect(scopeText([BIO, CHEM], [ASSAYS])).toBe("Structural Biology; Chemistry: Assays");
    expect(scopeText([BIO], [])).toBe("Structural Biology");
  });

  it("takes labels separated by commas or spaces", () => {
    expect(parseLabels(" Chromeleon, lab-3  gpu,,")).toEqual(["chromeleon", "lab-3", "gpu"]);
    expect(parseLabels("")).toEqual([]);
  });
});

function selfHosted(overrides: Partial<Schemas["WorkerOut"]> = {}): Schemas["WorkerOut"] {
  return worker({
    id: "00000000-0000-7000-8000-0000000000w2",
    name: "hplc-pc-1",
    tier: "self_hosted",
    teams: [BIO, CHEM],
    projects: [ASSAYS],
    labels: ["chromeleon", "lab-3"],
    jobs: 1,
    running: [
      {
        id: "00000000-0000-7000-8000-0000000000r1",
        hrid: "RUN-000042",
        action: "chem.hplc-purity",
        project: { id: ASSAYS.id, name: ASSAYS.name },
      },
    ],
    ...overrides,
  });
}

function onScopes() {
  answer("GET /api/v1/compute/quota-scopes", (r: { query: URLSearchParams }) =>
    page<Schemas["QuotaScopeOut"]>(
      r.query.get("kind") === "team"
        ? [BIO, CHEM].map((t) => ({ ...t, team: null, team_id: null }))
        : r.query.getAll("team").includes(CHEM.id)
          ? [{ ...ASSAYS, team: CHEM.name, team_id: CHEM.id }]
          : [],
    ),
  );
}

describe("Compute → Workers", () => {
  it("lists every registration token, the older ones a page at a time", async () => {
    onWorkers([], []);
    const older = token({ id: "00000000-0000-7000-8000-0000000000t2", label: "Rotated in March" });
    answer("GET /api/v1/compute/registration-tokens", (call: { query: URLSearchParams }) =>
      call.query.get("cursor") === "page-2"
        ? { items: [older], next_cursor: null }
        : { items: [token()], next_cursor: "page-2" },
    );
    const { user } = await renderApp("/admin/compute/workers/");
    const tokens = section("Registration tokens");
    expect(await tokens.findByRole("rowheader", { name: /GPU pool/ })).toBeVisible();
    expect(tokens.queryByRole("rowheader", { name: /Rotated in March/ })).not.toBeInTheDocument();
    await user.click(tokens.getByRole("button", { name: "Show older registration tokens" }));
    expect(await tokens.findByRole("rowheader", { name: /Rotated in March/ })).toBeVisible();
    expect(tokens.queryByRole("button", { name: /Show older/ })).not.toBeInTheDocument();
  });

  it("lists workers with their state and what they can run", async () => {
    onWorkers([worker(), worker({ id: "w2", name: "old-box", status: "offline", jobs: 0 })], []);
    await renderApp("/admin/compute/workers/");
    const workers = section("Workers");
    const pool = (await workers.findByRole("rowheader", { name: /gpu-pool-7f9c/ })).closest("tr");
    if (!pool) throw new Error("no row");
    expect(
      within(pool)
        .getAllByRole("cell")
        .map((c) => c.textContent),
    ).toEqual([
      "BackendToken “GPU pool (us-east-1)”",
      expect.stringContaining("Online"),
      expect.stringMatching(/^Machine keytest-key-fingerprintKey made /),
      "Any project",
      "2 jobs",
      "8 CPUs, 32 GiB, 1 GPU (80 GiB)",
      "just now",
      "Revoke",
    ]);
    expect(workers.getByRole("rowheader", { name: /old-box/ })).toBeVisible();
    const tabs = screen.getByRole("navigation", { name: "Compute" });
    expect(within(tabs).getByRole("link", { name: "Workers" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("filters by tier, and shows revoked ones when asked", async () => {
    onWorkers([worker()], []);
    const { user } = await renderApp("/admin/compute/workers/");
    await section("Workers").findByRole("rowheader", { name: /gpu-pool/ });
    await user.selectOptions(section("Workers").getByRole("combobox", { name: "Tier" }), "vm");
    await user.click(section("Workers").getByRole("checkbox", { name: "Show revoked ones" }));
    await waitFor(() => {
      const last = listReads().at(-1);
      expect(last?.query.get("tier")).toBe("vm");
      expect(last?.query.get("revoked")).toBe("true");
    });
  });

  it("opens filtered to the tier its address names, as the overview links it", async () => {
    onWorkers([worker()], []);
    const { router, user } = await renderApp("/admin/compute/workers/?tier=backend");
    const tier = section("Workers").getByRole("combobox", { name: "Tier" });
    expect(tier).toHaveValue("backend");
    await waitFor(() => {
      expect(listReads().at(-1)?.query.get("tier")).toBe("backend");
    });
    await user.selectOptions(tier, "all");
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
    expect(listReads().at(-1)?.query.get("tier")).toBeNull();
  });

  it("revokes a worker with a reason, saying what happens to its jobs", async () => {
    onWorkers([worker()], []);
    const path = "/api/v1/compute/workers/00000000-0000-7000-8000-0000000000w1/revoke";
    answer(`POST ${path}`, () => worker({ status: "revoked", revoked_at: NOW }));
    const { user } = await renderApp("/admin/compute/workers/");
    await user.click(
      await section("Workers").findByRole("button", { name: "Revoke gpu-pool-7f9c" }),
    );
    const dialog = within(screen.getByRole("dialog", { name: "Revoke gpu-pool-7f9c?" }));
    expect(dialog.getByText(/The 2 jobs it holds are interrupted/)).toBeVisible();
    // Not without a reason: it's for the audit log.
    await user.click(dialog.getByRole("button", { name: "Revoke worker" }));
    expect(dialog.getByRole("textbox", { name: "Why revoke it?" })).toHaveAccessibleDescription(
      /Say why, for the audit log\./,
    );
    expect(calls("POST", path)).toEqual([]);
    await user.type(dialog.getByRole("textbox", { name: "Why revoke it?" }), "  Pool retired ");
    await user.click(dialog.getByRole("button", { name: "Revoke worker" }));
    expect(await screen.findByText(/Revoked gpu-pool-7f9c\./)).toBeVisible();
    expect(calls("POST", path).map((c) => c.body)).toEqual([{ reason: "Pool retired" }]);
  });

  it("shows a self-hosted worker's teams, labels and what it's running", async () => {
    onWorkers([selfHosted()], []);
    await renderApp("/admin/compute/workers/");
    const workers = section("Workers");
    const row = (await workers.findByRole("rowheader", { name: /hplc-pc-1/ })).closest("tr");
    if (!row) throw new Error("no row");
    const cells = within(row).getAllByRole("cell");
    expect(cells[0]).toHaveTextContent("Self-hosted");
    expect(cells[3]).toHaveTextContent("Structural Biology; Chemistry: Assays");
    expect(cells[3]).toHaveTextContent("chromeleon lab-3");
    expect(within(row).getByRole("link", { name: "RUN-000042" })).toHaveAttribute(
      "href",
      "/runs/RUN-000042/",
    );
    expect(cells[4]).toHaveTextContent("chem.hplc-purity in Assays");
  });

  it("changes a self-hosted worker's teams, projects and labels", async () => {
    onWorkers([selfHosted()], []);
    onScopes();
    const path = "/api/v1/compute/workers/00000000-0000-7000-8000-0000000000w2";
    answer(`PATCH ${path}`, () => selfHosted({ teams: [CHEM], projects: [], labels: ["empower"] }));
    const { user } = await renderApp("/admin/compute/workers/");
    await user.click(await section("Workers").findByRole("button", { name: "Change hplc-pc-1" }));
    const dialog = within(screen.getByRole("dialog", { name: "Change hplc-pc-1" }));
    const teams = within(dialog.getByRole("group", { name: /Teams/ }));
    expect(teams.getByRole("checkbox", { name: "Chemistry" })).toBeChecked();
    // Leaving a team drops what was chosen of its projects.
    await user.click(teams.getByRole("checkbox", { name: "Structural Biology" }));
    const projects = within(dialog.getByRole("group", { name: /Only these projects/ }));
    // Named by the project alone; its team describes it.
    const assays = projects.getByRole("checkbox", { name: "Assays" });
    expect(assays).toHaveAccessibleDescription("Chemistry team");
    await user.click(assays);
    const labels = dialog.getByRole("textbox", { name: /Labels/ });
    await user.clear(labels);
    await user.type(labels, "Empower");
    await user.click(dialog.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/Changed hplc-pc-1\./)).toBeVisible();
    expect(calls("PATCH", path).map((c) => c.body)).toEqual([
      { labels: ["empower"], teams: [CHEM.id], projects: [] },
    ]);
  });

  it("says how to get workers when there are none", async () => {
    onWorkers([], []);
    await renderApp("/admin/compute/workers/");
    expect(await screen.findByText(/No workers have registered yet/)).toBeVisible();
    expect(section("Registration tokens").getByText("None yet.")).toBeVisible();
  });

  it("makes a registration token and shows it once", async () => {
    const tokens: Schemas["WorkerRegistrationOut"][] = [];
    onWorkers([], tokens);
    onScopes();
    answer("POST /api/v1/compute/registration-tokens", () => {
      tokens.push(token({ workers: 0 }));
      return { ...token({ workers: 0 }), token: "iki_reg_secret-value" };
    });
    const { user } = await renderApp("/admin/compute/workers/");
    const tokensCard = section("Registration tokens");
    await user.click(await tokensCard.findByRole("button", { name: "Make token" }));
    expect(tokensCard.getByRole("textbox", { name: /What it’s for/ })).toHaveAccessibleDescription(
      /Say what it’s for\./,
    );
    expect(calls("POST", "/api/v1/compute/registration-tokens")).toEqual([]);

    await user.type(tokensCard.getByRole("textbox", { name: /What it’s for/ }), "GPU pool");
    await user.click(await tokensCard.findByRole("checkbox", { name: "Chemistry" }));
    await user.selectOptions(tokensCard.getByRole("combobox", { name: /Expires/ }), "7");
    await user.click(tokensCard.getByRole("button", { name: "Make token" }));
    expect(await tokensCard.findByText("Copy the token now.")).toBeVisible();
    expect(tokensCard.getByText("iki_reg_secret-value")).toBeVisible();
    const [made] = calls("POST", "/api/v1/compute/registration-tokens");
    const body = made?.body as { label: string; tier: string; expires_at: string };
    expect(body.label).toBe("GPU pool");
    expect(body.tier).toBe("self_hosted");
    const days = (Date.parse(body.expires_at) - Date.now()) / 86_400_000;
    expect(days).toBeGreaterThan(6.9);
    expect(days).toBeLessThan(7.1);

    // Once it's done, the value is gone for good.
    await user.click(tokensCard.getByRole("button", { name: "Done" }));
    expect(tokensCard.queryByText("iki_reg_secret-value")).not.toBeInTheDocument();
  });

  it("makes a self-hosted token for teams, with labels, and says how to register", async () => {
    onWorkers([], []);
    onScopes();
    answer("POST /api/v1/compute/registration-tokens", () => ({
      ...token({ tier: "self_hosted", label: "Lab 3", teams: [CHEM], labels: ["chromeleon"] }),
      workers: 0,
      token: "iki_wreg_secret-value",
    }));
    const { user } = await renderApp("/admin/compute/workers/");
    const card = section("Registration tokens");
    await user.type(await card.findByRole("textbox", { name: /What it’s for/ }), "Lab 3");
    // A team first.
    await user.click(card.getByRole("button", { name: "Make token" }));
    expect(await card.findByText("Choose the teams whose runs it takes.")).toBeVisible();
    expect(calls("POST", "/api/v1/compute/registration-tokens")).toEqual([]);
    await user.click(await card.findByRole("checkbox", { name: "Chemistry" }));
    await user.click(await card.findByRole("checkbox", { name: "Assays" }));
    await user.type(card.getByRole("textbox", { name: /Labels/ }), "chromeleon, Lab-3");
    await user.click(card.getByRole("button", { name: "Make token" }));
    expect(await card.findByText("Copy the token now.")).toBeVisible();
    expect(
      card.getByText(
        `iki-worker register --url ${window.location.origin} --token-file registration.txt`,
      ),
    ).toBeVisible();
    const [made] = calls("POST", "/api/v1/compute/registration-tokens");
    expect(made?.body).toMatchObject({
      label: "Lab 3",
      tier: "self_hosted",
      teams: [CHEM.id],
      projects: [ASSAYS.id],
      labels: ["chromeleon", "lab-3"],
    });
    expect(made?.body).not.toHaveProperty("auto_approve");
    expect(made?.body).not.toHaveProperty("slurm_cluster");
  });

  it("makes a collection-only token and shows the collector registration command", async () => {
    onWorkers([], []);
    onScopes();
    answer("POST /api/v1/compute/registration-tokens", () => ({
      ...token({
        tier: "self_hosted",
        collection_only: true,
        label: "Plate reader",
        teams: [CHEM],
      }),
      workers: 0,
      token: "iki_wreg_collector-secret",
    }));
    const { user } = await renderApp("/admin/compute/workers/");
    const card = section("Registration tokens");
    await user.type(await card.findByRole("textbox", { name: /What it’s for/ }), "Plate reader");
    await user.click(await card.findByRole("checkbox", { name: "Instrument collection only" }));
    await user.click(await card.findByRole("checkbox", { name: "Chemistry" }));
    await user.click(card.getByRole("button", { name: "Make token" }));
    expect(
      await card.findByText(
        `iki-collector register ${window.location.origin} "<worker name>" --token-file registration.txt`,
      ),
    ).toBeVisible();
    expect(calls("POST", "/api/v1/compute/registration-tokens")[0]?.body).toMatchObject({
      label: "Plate reader",
      tier: "self_hosted",
      collection_only: true,
      teams: [CHEM.id],
    });
  });

  it("puts Make token above the workers, and holds its teams still under a press", async () => {
    onWorkers([worker()], []);
    let release = (): void => undefined;
    const held = new Promise<void>((done) => {
      release = done;
    });
    answer("GET /api/v1/compute/quota-scopes", async (r: { query: URLSearchParams }) => {
      await held;
      return page<Schemas["QuotaScopeOut"]>(
        r.query.get("kind") === "team" ? [{ ...CHEM, team: null, team_id: null }] : [],
      );
    });
    await renderApp("/admin/compute/workers/");
    const tokens = await screen.findByRole("region", { name: "Registration tokens" });
    const workers = screen.getByRole("region", { name: "Workers" });
    // The form comes first: the long list is below it.
    expect(tokens.compareDocumentPosition(workers) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(tokens).getByText("Loading teams…")).toBeVisible();
    // A finger on Make token as the teams answer: they wait for the press to end.
    fireEvent.pointerDown(within(tokens).getByRole("button", { name: "Make token" }));
    await act(async () => {
      release();
      await held;
      await new Promise((done) => setTimeout(done, 50));
    });
    expect(within(workers).getByRole("rowheader", { name: /gpu-pool-7f9c/ })).toBeVisible();
    expect(within(tokens).queryByRole("checkbox", { name: "Chemistry" })).not.toBeInTheDocument();
    expect(within(tokens).getByText("Loading teams…")).toBeVisible();
    fireEvent.pointerUp(window);
    expect(await within(tokens).findByRole("checkbox", { name: "Chemistry" })).toBeVisible();
  });

  it("says when more teams match than it lists, till what's typed narrows them", async () => {
    onWorkers([], []);
    const every = Array.from({ length: 25 }, (_, i) => ({
      id: `00000000-0000-7000-8000-0000000002${String(i).padStart(2, "0")}`,
      name: `Lab ${String(i + 1)}`,
      team: null,
      team_id: null,
    }));
    answer("GET /api/v1/compute/quota-scopes", (r: { query: URLSearchParams }) => {
      const q = (r.query.get("q") ?? "").toLowerCase();
      const limit = Number(r.query.get("limit"));
      const found = every.filter((t) => t.name.toLowerCase().includes(q));
      return { items: found.slice(0, limit), next_cursor: found.length > limit ? "next" : null };
    });
    const { user } = await renderApp("/admin/compute/workers/");
    const tokens = await screen.findByRole("region", { name: "Registration tokens" });
    expect(
      await within(tokens).findByText("Showing the first 20. Type to narrow them."),
    ).toBeVisible();
    expect(within(tokens).getAllByRole("checkbox", { name: /^Lab/ })).toHaveLength(20);
    await user.type(within(tokens).getByRole("textbox", { name: /Find a team/ }), "lab 2");
    expect(await within(tokens).findByRole("checkbox", { name: "Lab 25" })).toBeVisible();
    expect(within(tokens).getAllByRole("checkbox", { name: /^Lab/ })).toHaveLength(7);
    expect(within(tokens).queryByText(/Type to narrow them/)).not.toBeInTheDocument();
  });

  it("makes self-hosted tokens only, and names the operator's command for pools", async () => {
    onWorkers(
      [],
      [
        token({
          label: "HPC login node",
          tier: "container",
          slurm_cluster: "hpc",
          created_by: null,
          auto_approve: true,
        }),
      ],
    );
    await renderApp("/admin/compute/workers/");
    const card = section("Registration tokens");
    await card.findByRole("textbox", { name: /What it’s for/ });
    expect(card.queryByRole("combobox", { name: /Tier/ })).not.toBeInTheDocument();
    expect(card.queryByRole("combobox", { name: /Slurm cluster/ })).not.toBeInTheDocument();
    expect(card.queryByRole("checkbox", { name: /approve/i })).not.toBeInTheDocument();
    expect(card.getByText("iki-server create_registration_token")).toBeVisible();
    expect(calls("GET", "/api/v1/compute/slurm-clusters")).toEqual([]);
    // The operator's tokens are listed with the rest.
    const row = (await card.findByRole("rowheader", { name: /HPC login node/ })).closest("tr");
    if (!row) throw new Error("no row");
    expect(within(row).getByRole("rowheader")).toHaveTextContent("made by an operator");
    expect(within(row).getAllByRole("cell")[0]).toHaveTextContent(
      "ContainerOn the Slurm cluster hpcAuto-approval",
    );
    expect(within(row).getByRole("link", { name: "hpc" })).toHaveAttribute(
      "href",
      "/admin/compute/slurm/",
    );
  });

  it("shows the Slurm cluster a worker submits jobs to", async () => {
    onWorkers(
      [worker({ name: "hpc-login-1", tier: "container", slurm_cluster: "hpc", jobs: 14 })],
      [],
    );
    await renderApp("/admin/compute/workers/");
    const row = (await section("Workers").findByRole("rowheader", { name: /hpc-login-1/ })).closest(
      "tr",
    );
    if (!row) throw new Error("no row");
    const cells = within(row).getAllByRole("cell");
    expect(cells[0]).toHaveTextContent("ContainerOn the Slurm cluster hpc");
    expect(cells[4]).toHaveTextContent("14 jobs");
  });

  it("revokes a token, and its workers too if asked", async () => {
    onWorkers([], [token()]);
    answer(
      "POST /api/v1/compute/registration-tokens/00000000-0000-7000-8000-0000000000t1/revoke",
      () => token({ revoked_at: NOW }),
    );
    const { user } = await renderApp("/admin/compute/workers/");
    await user.click(
      await section("Registration tokens").findByRole("button", {
        name: "Revoke GPU pool (us-east-1)",
      }),
    );
    const dialog = screen.getByRole("alertdialog", { name: "Revoke “GPU pool (us-east-1)”?" });
    await user.click(
      within(dialog).getByRole("checkbox", {
        name: "Also revoke the 3 workers that registered with it",
      }),
    );
    await user.click(within(dialog).getByRole("button", { name: "Revoke token" }));
    expect(await screen.findByText(/and the workers that registered with it\./)).toBeVisible();
    const [sentRevoke] = calls(
      "POST",
      "/api/v1/compute/registration-tokens/00000000-0000-7000-8000-0000000000t1/revoke",
    );
    expect(sentRevoke?.body).toEqual({ workers: true });
  });

  it("isn't anyone else's", async () => {
    signedIn();
    await renderApp("/admin/compute/workers/");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Not found");
    expect(calls("GET", "/api/v1/compute/workers")).toEqual([]);
  });
});

const FINGERPRINT = "q3J8mZp1Xc7Vb2Nw5Ty9Rk4Lh6Gd0Fs8Ae3Uo1Ii7Pe";
const PENDING_ID = "00000000-0000-7000-8000-0000000000w3";

function waiting(overrides: Partial<Schemas["WorkerOut"]> = {}): Schemas["WorkerOut"] {
  return selfHosted({
    id: PENDING_ID,
    name: "plate-reader-12",
    hostname: "LAB3-PR12",
    operating_system: "windows",
    source_ip: "10.20.3.41",
    collection_only: true,
    key_fingerprint: FINGERPRINT,
    registration: "00000000-0000-7000-8000-0000000000t3",
    registration_label: "Lab 3 plate readers",
    made_by: [GRACE],
    status: "pending",
    jobs: 0,
    running: [],
    ...overrides,
  });
}

describe("what the page says", () => {
  it("groups a fingerprint in fours, as people read one out", () => {
    expect(fingerprintGroups("q3J8mZp1Xc")).toEqual(["q3J8", "mZp1", "Xc"]);
    expect(fingerprintGroups("")).toEqual([]);
  });

  it("says the cap as a count of approved workers", () => {
    expect(fleetText({ approved_self_hosted: 7, max_self_hosted: 10 })).toBe("7 of at most 10");
    expect(fleetText({ approved_self_hosted: 7, max_self_hosted: null })).toBe("7, no cap");
  });

  it("takes a cap as a whole number, or blank for none", () => {
    expect(capError("")).toBe(false);
    expect(capError(" 12 ")).toBe(false);
    expect(capError("1.5")).toMatch(/whole number/);
    expect(capError("-1")).toMatch(/whole number/);
    expect(capError("99999999999")).toMatch(/whole number/);
  });

  it("explains that lowering the cap keeps the workers already approved", () => {
    expect(lowerCapText(7, 5)).toBe(
      "7 self-hosted workers are approved now, more than 5. They stay approved and keep running their jobs. No more are approved until fewer than 5 remain.",
    );
    expect(lowerCapText(7, 7)).toBeUndefined();
    expect(lowerCapText(7, null)).toBeUndefined();
  });

  it("says why the list is empty, for its filters", () => {
    expect(emptyText("all", "all", false)).toMatch(/No workers have registered yet/);
    expect(emptyText("all", "pending", false)).toBe("No machines are waiting for approval.");
    expect(emptyText("vm", "quarantined", false)).toBe(
      "No VM, quarantined workers that aren’t revoked.",
    );
  });
});

describe("Approving machines", () => {
  it("says machines are waiting, and opens them", async () => {
    onWorkers([worker(), waiting()], []);
    const { router, user } = await renderApp("/admin/compute/workers/");
    const workers = section("Workers");
    expect(workers.getByRole("status")).toHaveTextContent(
      "1 machine is waiting for approval. Show it",
    );
    await user.click(workers.getByRole("link", { name: "Show it" }));
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ state: "pending" });
    });
    expect(workers.getByRole("combobox", { name: "State" })).toHaveValue("pending");
    await waitFor(() => {
      expect(listReads().at(-1)?.query.get("admission")).toBe("pending");
    });
    expect(await workers.findByRole("rowheader", { name: /plate-reader-12/ })).toBeVisible();
    expect(workers.queryByRole("rowheader", { name: /gpu-pool/ })).not.toBeInTheDocument();
  });

  it("shows how each machine proves who it is, its scope and its key's age", async () => {
    onWorkers(
      [
        waiting({ status: "online" }),
        worker({ id: "w4", name: "k8s-pool-1", enrollment: "federation" }),
        worker({ id: "w5", name: "gmp-pc-2", enrollment: "device_certificate" }),
      ],
      [],
    );
    await renderApp("/admin/compute/workers/");
    const row = (name: RegExp) => {
      const found = section("Workers").getByRole("rowheader", { name }).closest("tr");
      if (!found) throw new Error("no row");
      return within(found).getAllByRole("cell");
    };
    const reader = row(/plate-reader-12/);
    expect(reader[0]).toHaveTextContent("Instrument collection only");
    expect(reader[0]).toHaveTextContent("Token “Lab 3 plate readers”");
    expect(reader[2]).toHaveTextContent(`Machine key${FINGERPRINT}Key made just now`);
    expect(row(/k8s-pool-1/)[2]).toHaveTextContent(/^Workload identity/);
    expect(row(/gmp-pc-2/)[2]).toHaveTextContent(/^Device certificate/);
  });

  it("flags a key seen from two machines", async () => {
    onWorkers([worker({ duplicate_key_at: NOW })], []);
    await renderApp("/admin/compute/workers/");
    const row = section("Workers")
      .getByRole("rowheader", { name: /gpu-pool/ })
      .closest("tr");
    if (!row) throw new Error("no row");
    expect(within(row).getAllByRole("cell")[1]).toHaveTextContent(
      "Online Key seen on two hostsjust now",
    );
  });

  it("approves a machine once its fingerprint matches, with a reason", async () => {
    onWorkers([waiting()], []);
    const path = `/api/v1/compute/workers/${PENDING_ID}/approve`;
    answer(`POST ${path}`, () => waiting({ status: "online" }));
    const { user } = await renderApp("/admin/compute/workers/");
    await user.click(section("Workers").getByRole("button", { name: "Approve plate-reader-12" }));
    const dialog = within(screen.getByRole("dialog", { name: "Approve plate-reader-12?" }));
    // What it said of itself, and its fingerprint whole, to copy.
    expect(dialog.getByText("LAB3-PR12")).toBeVisible();
    expect(dialog.getByText("10.20.3.41")).toBeVisible();
    expect(dialog.getByText("Lab 3 plate readers")).toBeVisible();
    expect(dialog.getByText("iki-collector status")).toBeVisible();
    const shownInIki = dialog.getByText((_, el) => el?.className === "copy-value fingerprint");
    expect(shownInIki.textContent).toBe(FINGERPRINT);
    expect(dialog.getByRole("button", { name: "Copy key fingerprint" })).toBeVisible();

    // What the machine shows, pasted: with a different one, Approve can't be pressed, and
    // says why.
    const shown = dialog.getByRole("textbox", { name: /Fingerprint the machine shows/ });
    await user.type(shown, `${FINGERPRINT.slice(0, -1)}x`);
    const mismatch =
      "They don’t match, so it can’t be approved. Check you pasted all of it, or reject the machine.";
    expect(dialog.getByText(mismatch)).toBeVisible();
    await user.type(dialog.getByRole("textbox", { name: "Why approve it?" }), "Matched");
    const approve = dialog.getByRole("button", { name: "Approve" });
    expect(approve).toHaveAttribute("aria-disabled", "true");
    expect(approve).toHaveAccessibleDescription(mismatch);
    await user.click(approve);
    // Nor does Enter in the fingerprint's box send it.
    await user.click(shown);
    await user.keyboard("{Enter}");
    expect(calls("POST", path)).toEqual([]);

    // The same one, spaced as it was read out, matches.
    await user.clear(shown);
    await user.type(shown, fingerprintGroups(FINGERPRINT).join(" "));
    expect(dialog.getByText("They match.")).toBeVisible();
    expect(approve).not.toHaveAttribute("aria-disabled");
    await user.click(approve);
    expect(
      await screen.findByText("Approved plate-reader-12. It can take work now."),
    ).toBeVisible();
    expect(calls("POST", path).map((c) => c.body)).toEqual([{ reason: "Matched" }]);
  });

  it("says why an approval would go over the cap", async () => {
    onWorkers([waiting()], []);
    const path = `/api/v1/compute/workers/${PENDING_ID}/approve`;
    answer(`POST ${path}`, () =>
      problem(
        409,
        "worker_fleet_full",
        "The limit of 10 approved self-hosted workers has been reached. Remove a worker or have an Organization Admin raise the limit.",
      ),
    );
    const { user } = await renderApp("/admin/compute/workers/");
    await user.click(section("Workers").getByRole("button", { name: "Approve plate-reader-12" }));
    const dialog = within(screen.getByRole("dialog", { name: "Approve plate-reader-12?" }));
    await user.type(dialog.getByRole("textbox", { name: "Why approve it?" }), "Compared by phone");
    await user.click(dialog.getByRole("button", { name: "Approve" }));
    expect(await dialog.findByText(/The limit of 10 approved self-hosted workers/)).toBeVisible();
  });

  it("rejects a machine with a reason", async () => {
    onWorkers([waiting()], []);
    const path = `/api/v1/compute/workers/${PENDING_ID}/reject`;
    answer(`POST ${path}`, () => waiting({ status: "rejected" }));
    const { user } = await renderApp("/admin/compute/workers/");
    await user.click(section("Workers").getByRole("button", { name: "Reject plate-reader-12" }));
    const dialog = within(screen.getByRole("dialog", { name: "Reject plate-reader-12?" }));
    await user.type(
      dialog.getByRole("textbox", { name: "Why reject it?" }),
      "Nobody in lab 3 registered it",
    );
    await user.click(dialog.getByRole("button", { name: "Reject" }));
    expect(await screen.findByText("Rejected plate-reader-12. It can’t take work.")).toBeVisible();
    expect(calls("POST", path).map((c) => c.body)).toEqual([
      { reason: "Nobody in lab 3 registered it" },
    ]);
  });

  it("releases a quarantined worker with a reason", async () => {
    onWorkers([waiting({ status: "quarantined" })], []);
    const path = `/api/v1/compute/workers/${PENDING_ID}/approve`;
    answer(`POST ${path}`, () => waiting({ status: "online" }));
    const { user } = await renderApp("/admin/compute/workers/");
    const row = section("Workers")
      .getByRole("rowheader", { name: /plate-reader-12/ })
      .closest("tr");
    if (!row) throw new Error("no row");
    expect(within(row).queryByRole("button", { name: /^Approve/ })).not.toBeInTheDocument();
    await user.click(within(row).getByRole("button", { name: "Release plate-reader-12" }));
    const dialog = within(
      screen.getByRole("dialog", { name: "Release plate-reader-12 from quarantine?" }),
    );
    await user.type(dialog.getByRole("textbox", { name: "Why release it?" }), "Back from the move");
    await user.click(dialog.getByRole("button", { name: "Release" }));
    expect(
      await screen.findByText("Released plate-reader-12. It can take work again."),
    ).toBeVisible();
    expect(calls("POST", path).map((c) => c.body)).toEqual([{ reason: "Back from the move" }]);
  });

  it("approves the machines waiting from one token, naming them", async () => {
    const second = waiting({ id: "00000000-0000-7000-8000-0000000000w6", name: "plate-reader-13" });
    onWorkers(
      [waiting(), second],
      [token({ id: "00000000-0000-7000-8000-0000000000t3", label: "Lab 3 plate readers" })],
    );
    const path =
      "/api/v1/compute/registration-tokens/00000000-0000-7000-8000-0000000000t3/approve-workers";
    answer(`POST ${path}`, () => ({ approved: 2 }));
    const { user } = await renderApp("/admin/compute/workers/");
    await user.click(
      section("Registration tokens").getByRole("button", {
        name: "Approve 2 waiting from Lab 3 plate readers",
      }),
    );
    const dialog = within(
      screen.getByRole("dialog", {
        name: "Approve the machines waiting from “Lab 3 plate readers”?",
      }),
    );
    const listed = within(dialog.getByRole("list", { name: "Machines waiting" }));
    expect(listed.getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      expect.stringContaining("plate-reader-12 (LAB3-PR12) from 10.20.3.41"),
      expect.stringContaining("plate-reader-13 (LAB3-PR12) from 10.20.3.41"),
    ]);
    await user.type(dialog.getByRole("textbox", { name: "Why approve them?" }), "Compared on site");
    await user.click(dialog.getByRole("button", { name: "Approve 2" }));
    expect(
      await screen.findByText("Approved 2 machines from “Lab 3 plate readers”."),
    ).toBeVisible();
    expect(calls("POST", path).map((c) => c.body)).toEqual([
      { reason: "Compared on site", workers: [PENDING_ID, second.id] },
    ]);
  });

  it("leaves a machine from my own token to another Compute admin", async () => {
    const me = { id: ME.id, name: ME.name };
    const other = waiting({ id: "00000000-0000-7000-8000-0000000000w7", name: "plate-reader-14" });
    onWorkers(
      [
        waiting({ made_by: [me] }),
        waiting({
          id: "00000000-0000-7000-8000-0000000000w8",
          name: "hplc-pc-9",
          made_by: [me],
          status: "quarantined",
        }),
        other,
      ],
      [token({ id: "00000000-0000-7000-8000-0000000000t3", label: "Mine", created_by: me })],
    );
    await renderApp("/admin/compute/workers/");
    const workers = section("Workers");
    const row = (name: RegExp) => {
      const found = workers.getByRole("rowheader", { name }).closest("tr");
      if (!found) throw new Error("no row");
      return within(found);
    };
    await workers.findByRole("rowheader", { name: /plate-reader-12/ });
    const mine = row(/plate-reader-12/);
    expect(mine.queryByRole("button", { name: /^Approve/ })).not.toBeInTheDocument();
    expect(mine.getByText("Another Compute admin approves it")).toBeVisible();
    expect(mine.getByRole("button", { name: "Reject plate-reader-12" })).toBeVisible();
    const held = row(/hplc-pc-9/);
    expect(held.queryByRole("button", { name: /^Release/ })).not.toBeInTheDocument();
    expect(held.getByText("Another Compute admin approves it")).toBeVisible();
    // Grace's machine is mine to approve.
    expect(
      row(/plate-reader-14/).getByRole("button", { name: "Approve plate-reader-14" }),
    ).toBeVisible();
    // Nor does my token offer its waiting machines to me.
    const tokens = section("Registration tokens");
    const tokenRow = (await tokens.findByRole("rowheader", { name: /Mine/ })).closest("tr");
    if (!tokenRow) throw new Error("no row");
    expect(within(tokenRow).queryByRole("button", { name: /^Approve/ })).not.toBeInTheDocument();
    expect(within(tokenRow).getByText("Another Compute admin approves it")).toBeVisible();
  });

  it("links an Auditor to each worker's entries in the audit log", async () => {
    onWorkers([worker()], [], { can: { ...COMPUTE_ADMIN, read_audit: true } });
    await renderApp("/admin/compute/workers/");
    expect(
      section("Workers").getByRole("link", { name: "Audit log for gpu-pool-7f9c" }),
    ).toHaveAttribute(
      "href",
      "/admin/audit/?record_type=worker&target=00000000-0000-7000-8000-0000000000w1",
    );
    expect(section("Workers").getByRole("link", { name: "Cap changes" })).toHaveAttribute(
      "href",
      "/admin/audit/?action=worker_fleet.limit_changed",
    );
  });

  it("leaves the audit links out for those who can't read the log", async () => {
    onWorkers([worker()], []);
    await renderApp("/admin/compute/workers/");
    expect(section("Workers").queryByRole("link", { name: /Audit log/ })).not.toBeInTheDocument();
  });
});

describe("The cap on self-hosted workers", () => {
  it("shows the cap to a Compute admin, who can't change it", async () => {
    onWorkers([], [], { fleet: { approved_self_hosted: 7, max_self_hosted: 10 } });
    await renderApp("/admin/compute/workers/");
    const workers = section("Workers");
    expect(workers.getByText(/Approved self-hosted workers:/)).toHaveTextContent(
      "Approved self-hosted workers: 7 of at most 10. An Organization admin sets the cap.",
    );
    expect(workers.queryByRole("button", { name: "Change cap" })).not.toBeInTheDocument();
  });

  it("lets an Organization admin lower it, saying the approved ones stay", async () => {
    onWorkers([], [], {
      can: { ...COMPUTE_ADMIN, manage_org: true },
      fleet: { approved_self_hosted: 7, max_self_hosted: null },
    });
    answer("PUT /api/v1/compute/worker-fleet", () => ({
      approved_self_hosted: 7,
      max_self_hosted: 5,
    }));
    const { user } = await renderApp("/admin/compute/workers/");
    expect(section("Workers").getByText(/7, no cap/)).toBeVisible();
    await user.click(section("Workers").getByRole("button", { name: "Change cap" }));
    const dialog = within(screen.getByRole("dialog", { name: "Cap self-hosted workers" }));
    const field = dialog.getByRole("textbox", { name: /Most approved self-hosted workers/ });
    await user.type(field, "five");
    await user.click(dialog.getByRole("button", { name: "Save" }));
    expect(field).toHaveAccessibleDescription(/Enter a whole number/);
    await user.clear(field);
    await user.type(field, "5");
    expect(dialog.getByRole("status")).toHaveTextContent(
      /7 self-hosted workers are approved now, more than 5\. They stay approved/,
    );
    await user.click(dialog.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Capped self-hosted workers at 5.")).toBeVisible();
    expect(calls("PUT", "/api/v1/compute/worker-fleet").map((c) => c.body)).toEqual([
      { max_self_hosted: 5 },
    ]);
  });

  it("lifts it when the field is left blank", async () => {
    onWorkers([], [], {
      can: { ...COMPUTE_ADMIN, manage_org: true },
      fleet: { approved_self_hosted: 2, max_self_hosted: 4 },
    });
    answer("PUT /api/v1/compute/worker-fleet", () => ({
      approved_self_hosted: 2,
      max_self_hosted: null,
    }));
    const { user } = await renderApp("/admin/compute/workers/");
    await user.click(section("Workers").getByRole("button", { name: "Change cap" }));
    const dialog = within(screen.getByRole("dialog", { name: "Cap self-hosted workers" }));
    await user.clear(dialog.getByRole("textbox", { name: /Most approved/ }));
    await user.click(dialog.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Removed the cap on self-hosted workers.")).toBeVisible();
    expect(calls("PUT", "/api/v1/compute/worker-fleet").map((c) => c.body)).toEqual([
      { max_self_hosted: null },
    ]);
  });
});
