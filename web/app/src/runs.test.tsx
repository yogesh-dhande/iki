/**
 * A project's runs and a run's page, against a fake API: the page follows a
 * run that's going through its live updates.
 */

import type { Schemas } from "@ikisci/sdk";
import { act, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  entity,
  fieldHistory,
  KINASE,
  nth,
  renderApp,
  revision,
  withTypes,
} from "./entity-fixtures";
import { queryClient } from "./api";
import { ACTION, AGENT, approval, attempt, run, RUN_ID } from "./run-fixtures";
import { RUNS } from "./runs";
import {
  answer,
  calls,
  CLEAN_SCAN,
  FakeEventSource,
  ME,
  page,
  problem,
  signedIn,
} from "./test-server";

const EVENTS = "/api/v1/runs/RUN-000001/events";

/** The log, as the server keeps it: answers from any offset. */
function withLog(text: () => string, ended: () => boolean = () => false): void {
  answer("GET /api/v1/runs/RUN-000001/attempts/1/log", (r: { query: URLSearchParams }) => {
    const all = new TextEncoder().encode(text());
    const offset = Number(r.query.get("offset") ?? 0);
    return {
      offset,
      text: new TextDecoder().decode(all.slice(offset)),
      next_offset: all.length,
      more: false,
      size: all.length,
      ended: ended(),
    };
  });
}

function onRun(found: () => Schemas["RunOut"], attempts: () => Schemas["RunAttemptOut"][]): void {
  withTypes();
  answer("GET /api/v1/projects", page([KINASE]));
  answer(`GET /api/v1/projects/${KINASE.id}`, KINASE);
  answer("GET /api/v1/actions", page([ACTION]));
  answer("GET /api/v1/runs/RUN-000001", () => found());
  answer("GET /api/v1/runs/RUN-000001/attempts", () => page(attempts()));
  answer("GET /api/v1/runs/RUN-000001/artifacts", page([]));
}

function artifact(overrides: Partial<Schemas["RunArtifactOut"]> = {}): Schemas["RunArtifactOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000a1",
    attempt: 1,
    path: "alignment.txt",
    name: "alignment.txt",
    media_type: "text/plain",
    size: 2048,
    sha256: "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    state: "kept",
    scan: CLEAN_SCAN,
    created_at: "2026-03-14T09:01:00Z",
    expires_at: "2026-06-12T09:01:00Z",
    deleted_at: null,
    ...overrides,
  };
}

function runStream(): FakeEventSource {
  const stream = FakeEventSource.opened.filter((s) => s.url === EVENTS).at(-1);
  if (!stream) throw new Error("The run's page has no stream open");
  return stream;
}

beforeEach(() => {
  FakeEventSource.opened = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a project's runs", () => {
  it("lists them newest first, by action, with their status", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer(`GET /api/v1/projects/${KINASE.id}`, KINASE);
    answer("GET /api/v1/actions", page([ACTION]));
    answer(
      "GET /api/v1/runs",
      page([
        run({ status: "succeeded", finished_at: "2026-03-14T09:01:00Z", reason: "Weekly batch" }),
        run({ id: "00000000-0000-7000-8000-0000000000r0", hrid: "RUN-000000", status: "failed" }),
      ]),
    );
    const { user } = await renderApp("/projects/kinase-atlas/runs/");
    expect(
      within(await screen.findByRole("navigation", { name: "Project" })).getByRole("link", {
        name: "Runs",
      }),
    ).toHaveAttribute("aria-current", "page");
    const links = await screen.findAllByRole("link", { name: "Compute properties" });
    expect(links.map((l) => l.getAttribute("href"))).toEqual([
      "/runs/RUN-000001/",
      "/runs/RUN-000000/",
    ]);
    const row = (index: number) => within(nth(links, index).closest("tr") ?? document.body);
    expect(row(0).getByText("Succeeded")).toHaveClass("badge-good");
    expect(row(1).getByText("Failed")).toHaveClass("badge-bad");
    expect(screen.getByText(/Weekly batch/)).toBeInTheDocument();
    expect(calls("GET", "/api/v1/runs").at(-1)?.query.get("project")).toBe(KINASE.id);
    expect(document.title).toBe("Runs · Kinase Atlas · Example Bio");

    await user.selectOptions(screen.getByRole("combobox", { name: "Status" }), "Failed");
    await waitFor(() => {
      expect(calls("GET", "/api/v1/runs").at(-1)?.query.get("status")).toBe("failed");
    });
  });

  it("counts what a run made in the project's tabs once the list sees it end", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer(`GET /api/v1/projects/${KINASE.id}`, KINASE);
    answer("GET /api/v1/actions", page([ACTION]));
    let status: Schemas["RunOut"]["status"] = "running";
    answer("GET /api/v1/runs", () => page([run({ status })]));
    let total = 3;
    answer("GET /api/v1/entities/counts", () => ({ types: [], total }));
    await renderApp("/projects/kinase-atlas/runs/");
    const tabs = await screen.findByRole("navigation", { name: "Project" });
    expect(await within(tabs).findByRole("link", { name: "Entities 3" })).toBeVisible();
    status = "succeeded";
    total = 4;
    // As the list reads its runs again while one is going.
    await act(() => queryClient.invalidateQueries({ queryKey: [...RUNS, "list"] }));
    expect(await within(tabs).findByRole("link", { name: "Entities 4" })).toBeVisible();
  });

  it("says when there are none", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer(`GET /api/v1/projects/${KINASE.id}`, KINASE);
    answer("GET /api/v1/actions", page([ACTION]));
    answer("GET /api/v1/runs", page([]));
    await renderApp("/projects/kinase-atlas/runs/");
    expect(
      await screen.findByText(/No runs yet\. When someone runs an action in this project/),
    ).toBeInTheDocument();
  });
});

describe("a run's page", () => {
  it("shows what it ran on, with which inputs, and how far it's got", async () => {
    onRun(run, () => [attempt()]);
    withLog(() => "hello\n");
    await renderApp("/runs/RUN-000001/");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      /^Compute properties\s*RUN-000001\s*Running$/,
    );
    expect(document.title).toBe("Compute properties (RUN-000001) · Example Bio");
    expect(
      await within(screen.getByRole("main")).findByRole("link", { name: "Kinase Atlas" }),
    ).toHaveAttribute("href", "/projects/kinase-atlas/runs/");
    const inputs = screen.getByRole("region", { name: "Inputs" });
    expect(within(inputs).getByRole("link", { name: "PRT-000001" })).toHaveAttribute(
      "href",
      "/entities/PRT-000001/",
    );
    // The exact revision it used opens as that revision, never as the record is now.
    expect(within(inputs).getByRole("link", { name: "revision 2" })).toHaveAttribute(
      "href",
      "/entities/PRT-000001/revisions/2/",
    );
    expect(within(inputs).getByText("pH").nextSibling).toHaveTextContent("7.4");
    const attempts = screen.getByRole("region", { name: "Attempts" });
    expect(await within(attempts).findByText(/On pod-7/)).toHaveTextContent(
      /environment 4f2a9c1e7b3d/,
    );
    expect(within(attempts).getByRole("progressbar", { name: "Attempt 1 progress" })).toHaveValue(
      0.25,
    );
    expect(within(attempts).getByText("25% · Weighing")).toBeInTheDocument();
    expect(await screen.findByRole("log", { name: "Log of attempt 1" })).toHaveTextContent("hello");
    expect(screen.getByRole("link", { name: "Download log" })).toHaveAttribute(
      "href",
      "/api/v1/runs/RUN-000001/attempts/1/log.txt",
    );
    const details = screen.getByRole("region", { name: "Details" });
    expect(within(details).getByText("Requested").nextSibling).toHaveTextContent(
      /^By Rosalind Franklin .+ in the web app$/,
    );
    expect(within(details).getByText(/A backend worker, in the/)).toHaveTextContent(
      "A backend worker, in the sequence-tools environment",
    );
  });

  it("lists what it read through its inputs' references", async () => {
    onRun(
      () =>
        run({
          included: [
            {
              input: "protein",
              position: 0,
              field: "encoded_by",
              index: 0,
              entity: "00000000-0000-7000-8000-00000000d001",
              hrid: "DNA-000004",
              revision: 3,
            },
            // A complex's parts, a list of rows' references (ADR 0161).
            {
              input: "protein",
              position: 0,
              field: "components.part",
              index: 1,
              entity: "00000000-0000-7000-8000-00000000d002",
              hrid: "PRT-000007",
              revision: 2,
            },
          ],
        }),
      () => [attempt()],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    const inputs = await screen.findByRole("region", { name: "Inputs" });
    const read = within(inputs).getByText("Encoded by").nextSibling;
    expect(read).toHaveTextContent("DNA-000004 as of revision 3, which PRT-000001 names");
    expect(within(inputs).getByText("Components · Part").nextSibling).toHaveTextContent(
      "PRT-000007 as of revision 2, which PRT-000001 names",
    );
    expect(within(inputs).getByRole("link", { name: "DNA-000004" })).toHaveAttribute(
      "href",
      "/entities/DNA-000004/",
    );
  });

  it("keeps a place for each unreadable input and included reference", async () => {
    onRun(
      () =>
        run({
          inputs: [{ name: "protein", entity: null, hrid: null, revision: null }],
          included: [
            {
              input: "protein",
              position: 0,
              field: "encoded_by",
              index: 0,
              entity: null,
              hrid: null,
              revision: null,
            },
          ],
        }),
      () => [attempt()],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    const inputs = await screen.findByRole("region", { name: "Inputs" });
    expect(within(inputs).getAllByText("An entity you can’t read")).toHaveLength(2);
    expect(inputs.querySelector('a[href^="/entities/"]')).toBeNull();
  });

  it("names an import's file, and the plugin settings it ran with", async () => {
    const FILE = "00000000-0000-7000-8000-00000000f001";
    const HIDDEN = "00000000-0000-7000-8000-00000000f002";
    const [ph] = ACTION.params as [Schemas["ParamOut"]];
    const IMPORT = {
      ...ACTION,
      name: "iki/protein.import_proteins",
      inputs: [],
      params: [
        { ...ph, name: "file", label: "FASTA file", type: "file" as const },
        { ...ph, name: "extra", label: "Extra file", type: "file" as const },
      ],
    };
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer(`GET /api/v1/projects/${KINASE.id}`, KINASE);
    answer("GET /api/v1/actions", page([IMPORT]));
    const imported = run({
      action: IMPORT.name,
      inputs: [],
      params: { file: FILE, extra: HIDDEN },
      files: { [FILE]: { name: "kinases.fasta", media_type: "chemical/seq-aa-fasta", size: 2048 } },
      settings: { default_model: "colabfold", allowed_presets: ["monomer"] },
    });
    answer("GET /api/v1/runs/RUN-000001", imported);
    answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
    await renderApp("/runs/RUN-000001/");
    const inputs = screen.getByRole("region", { name: "Inputs" });
    expect(await within(inputs).findByRole("link", { name: "kinases.fasta" })).toHaveAttribute(
      "href",
      `/api/v1/files/${FILE}/content`,
    );
    expect(within(inputs).getByText("2.0 KiB · protein FASTA")).toBeInTheDocument();
    expect(within(inputs).getByText("Extra file").nextSibling).toHaveTextContent(
      "A file you can’t read",
    );
    const details = screen.getByRole("region", { name: "Details" });
    expect(within(details).getByText("Plugin settings").nextSibling).toHaveTextContent(
      'default_model: colabfold; allowed_presets: ["monomer"]',
    );
  });

  it("says where an imported run ran, and what it read there that didn't come", async () => {
    onRun(
      () =>
        run({
          imported: {
            deployment: "staging",
            hrid: "RUN-000042",
            bundle_import: "00000000-0000-7000-8000-0000000000i1",
            approval: {
              state: "approved",
              requested_by: "Rosalind Franklin",
              decided_by: "Ada Lovelace",
              decided_at: "2026-03-14T08:59:00Z",
              note: "",
            },
            batch: "BAT-000003",
            workflow_run: null,
            inputs_elsewhere: [
              {
                name: "protein",
                position: 0,
                entity: "00000000-0000-7000-8000-0000000000e9",
                revision: 2,
              },
            ],
            included_elsewhere: [
              {
                input: "protein",
                position: 0,
                field: "encoded_by",
                index: 0,
                entity: "00000000-0000-7000-8000-0000000000e8",
                revision: 3,
              },
            ],
            workers: { "1": "pod-7" },
            project_slug: KINASE.slug,
          },
        }),
      // Its attempt ran on a worker there: nothing here picked it up.
      () => [attempt({ worker: null, state: "succeeded", finished_at: "2026-03-14T09:01:00Z" })],
    );
    await renderApp("/runs/RUN-000001/");
    const details = screen.getByRole("region", { name: "Details" });
    const from = await within(details).findByText("Imported from");
    expect(from.nextSibling).toHaveTextContent(
      "staging, where it’s RUN-000042 (the import), launched in BAT-000003 there. It ran on pod-7.",
    );
    expect(within(details).getByRole("link", { name: "the import" })).toHaveAttribute(
      "href",
      `/projects/${KINASE.slug}/imports/00000000-0000-7000-8000-0000000000i1/`,
    );
    expect(within(details).getByText("Approval there").nextSibling).toHaveTextContent(
      /^Approved by Ada Lovelace .+, for Rosalind Franklin$/,
    );
    const inputs = screen.getByRole("region", { name: "Inputs" });
    expect(inputs).toHaveTextContent(
      "An entity on staging that didn’t come with it (00000000-0000-7000-8000-0000000000e9, revision 2)",
    );
    expect(within(inputs).getByText("Encoded by").nextSibling).toHaveTextContent(
      "An entity on staging that didn’t come with it (00000000-0000-7000-8000-0000000000e8, revision 3)",
    );
    const attempts = screen.getByRole("region", { name: "Attempts" });
    expect(await within(attempts).findByText(/On pod-7 on staging · started/)).toBeVisible();
    expect(within(attempts).queryByText(/Not picked up yet/)).not.toBeInTheDocument();
  });

  it("says what a run may reach, and what each attempt reached or was refused", async () => {
    const at = "2026-03-14T09:00:10Z";
    const reached = { port: 443, first_at: at, last_at: at };
    onRun(
      () => run({ action: "iki/protein.fetch_proteins", network: ["rest.uniprot.org"] }),
      () => [
        attempt({
          secrets: ["UNIPROT_TOKEN"],
          network: [
            {
              ...reached,
              host: "rest.uniprot.org",
              refused: null,
              connections: 2,
              bytes_sent: 1024,
              bytes_received: 3 * 1024 * 1024,
            },
            {
              ...reached,
              host: "www.uniprot.org",
              refused: "iki/protein.fetch_proteins doesn't declare www.uniprot.org.",
              connections: 1,
              bytes_sent: 0,
              bytes_received: 0,
            },
          ],
        }),
      ],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    const details = screen.getByRole("region", { name: "Details" });
    expect(await within(details).findByText("Network")).toBeInTheDocument();
    expect(within(details).getByText("Network").nextSibling).toHaveTextContent(
      "May reach rest.uniprot.org, through Iki’s egress proxy",
    );
    const used = await screen.findByRole("list", { name: "Network use of attempt 1" });
    expect(screen.getByText("UNIPROT_TOKEN").closest("p")).toHaveTextContent(
      "Given UNIPROT_TOKEN from this deployment’s secrets",
    );
    const [ok, refused] = within(used).getAllByRole("listitem");
    expect(ok).toHaveTextContent(
      "rest.uniprot.org · 2 connections, 3.0 MiB received, 1.0 KiB sent",
    );
    expect(refused).toHaveTextContent(
      "www.uniprot.org · refused: iki/protein.fetch_proteins doesn't declare www.uniprot.org.",
    );
  });

  it("says which version of its environment's reference data each attempt read", async () => {
    onRun(run, () => [
      attempt({
        volumes: {
          "af-db": {
            build: "00000000-0000-7000-8000-0000000000s1",
            hrid: "SETUP-000003",
            version: 2,
            data_version: "AlphaFold DBs 2026-10",
          },
        },
      }),
    ]);
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    expect((await screen.findByText("af-db")).closest("p")).toHaveTextContent(
      "Read af-db version 2 (SETUP-000003, AlphaFold DBs 2026-10)",
    );
  });

  it("says when a run couldn't reach the internet", async () => {
    onRun(
      () => run({ status: "succeeded", finished_at: "2026-03-14T09:01:05Z" }),
      () => [attempt()],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    const details = screen.getByRole("region", { name: "Details" });
    expect(await within(details).findByText("Network")).toBeInTheDocument();
    expect(within(details).getByText("Network").nextSibling).toHaveTextContent(
      "None: it couldn’t reach the internet",
    );
    expect(within(details).getByText("Ran on").nextSibling).toHaveTextContent(
      "A backend worker, in the sequence-tools environment",
    );
    expect(screen.queryByRole("list", { name: /Network use/ })).not.toBeInTheDocument();
  });

  it.each([
    {
      when: "it waits for a worker",
      at: { status: "queued", started_at: null },
      where: "Will run on",
      reach: "May reach",
      none: "None: it won’t be able to reach the internet",
    },
    {
      when: "it's running",
      at: { status: "running" },
      where: "Running on",
      reach: "May reach",
      none: "None: it can’t reach the internet",
    },
    {
      when: "it's done",
      at: { status: "failed", finished_at: "2026-03-14T09:01:05Z" },
      where: "Ran on",
      reach: "Could reach",
      none: "None: it couldn’t reach the internet",
    },
    {
      when: "it was cancelled before it started",
      at: { status: "cancelled", started_at: null, finished_at: "2026-03-14T09:01:05Z" },
      where: "Was to run on",
      reach: "Could have reached",
      none: "None: it couldn’t have reached the internet",
    },
  ] as const)("says where it runs and what it may reach as $when", async (c) => {
    onRun(
      () => run({ ...c.at }),
      () => [],
    );
    await renderApp("/runs/RUN-000001/");
    const details = screen.getByRole("region", { name: "Details" });
    expect((await within(details).findByText(c.where)).nextSibling).toHaveTextContent(
      "A backend worker, in the sequence-tools environment",
    );
    expect(within(details).getByText("Network").nextSibling).toHaveTextContent(c.none);
  });

  it.each([
    {
      when: "it waits for a worker",
      at: { status: "queued", started_at: null },
      reach: "May reach",
    },
    { when: "it's running", at: { status: "running" }, reach: "May reach" },
    {
      when: "it's done",
      at: { status: "succeeded", finished_at: "2026-03-14T09:01:05Z" },
      reach: "Could reach",
    },
    {
      when: "it was rejected before it started",
      at: { status: "rejected", started_at: null, finished_at: "2026-03-14T09:01:05Z" },
      reach: "Could have reached",
    },
  ] as const)("says which hosts it may reach as $when", async (c) => {
    onRun(
      () => run({ ...c.at, network: ["eutils.ncbi.nlm.nih.gov"] }),
      () => [],
    );
    await renderApp("/runs/RUN-000001/");
    const details = screen.getByRole("region", { name: "Details" });
    expect((await within(details).findByText("Network")).nextSibling).toHaveTextContent(
      `${c.reach} eutils.ncbi.nlm.nih.gov, through Iki’s egress proxy`,
    );
  });

  it("says what each param is for, as its form did", async () => {
    // The dna plugin's import: its topology is only for FASTA records.
    const [ph] = ACTION.params as [Schemas["ParamOut"]];
    const IMPORT = {
      ...ACTION,
      name: "iki/dna.import_sequences",
      inputs: [],
      params: [
        { ...ph, name: "file", label: "FASTA or GenBank file", type: "file" as const },
        {
          ...ph,
          name: "topology",
          label: "Topology",
          type: "enum" as const,
          description: "For FASTA records, which don't say. GenBank records do.",
        },
      ],
    };
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer(`GET /api/v1/projects/${KINASE.id}`, KINASE);
    answer("GET /api/v1/actions", page([IMPORT]));
    const FILE = "00000000-0000-7000-8000-00000000f001";
    answer(
      "GET /api/v1/runs/RUN-000001",
      run({
        action: IMPORT.name,
        inputs: [],
        params: { file: FILE, topology: "linear" },
        files: {
          [FILE]: { name: "L09137.2.gb", media_type: "chemical/seq-na-genbank", size: 6044 },
        },
      }),
    );
    answer("GET /api/v1/runs/RUN-000001/attempts", page([]));
    await renderApp("/runs/RUN-000001/");
    const inputs = screen.getByRole("region", { name: "Inputs" });
    const topology = (await within(inputs).findByText("Topology")).nextSibling as HTMLElement;
    expect(topology).toHaveTextContent(/^linear/);
    expect(
      within(topology).getByText("For FASTA records, which don't say. GenBank records do."),
    ).toHaveClass("field-help");
    expect(within(inputs).getByText("FASTA or GenBank file").nextSibling).toHaveTextContent(
      "L09137.2.gb 5.9 KiB · GenBank",
    );
  });

  it("says what its machine has cost so far, and in the end", async () => {
    let cost: Schemas["RunOut"]["cost"] = {
      amount: "0.42",
      currency: "USD",
      seconds: 1260,
      final: false,
    };
    onRun(
      () => run({ tier: "container", cost }),
      () => [attempt()],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    const details = screen.getByRole("region", { name: "Details" });
    expect(await within(details).findByText("Cost")).toBeInTheDocument();
    expect(within(details).getByText("Cost").nextSibling).toHaveTextContent(
      "$0.42 so far for 21 min of machine time",
    );
    cost = { ...cost, amount: "0.5", seconds: 1500, final: true };
    act(() => {
      runStream().send("run", { id: RUN_ID });
    });
    await waitFor(() => {
      expect(within(details).getByText("Cost").nextSibling).toHaveTextContent(
        "$0.50 for 25 min of machine time",
      );
    });
  });

  it("says a run's machine time when its template has no price, and nothing on the backend", async () => {
    onRun(
      () =>
        run({ tier: "container", cost: { amount: "0", currency: null, seconds: 60, final: true } }),
      () => [attempt()],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    const details = screen.getByRole("region", { name: "Details" });
    expect(await within(details).findByText("Cost")).toBeInTheDocument();
    expect(within(details).getByText("Cost").nextSibling).toHaveTextContent(
      "1 min of machine time (its machine’s template has no price)",
    );
  });

  it("follows the log as it grows, and the run until it ends", async () => {
    let log = "hello\n";
    let current = run();
    let attempts = [attempt({ log_size: 6 })];
    onRun(
      () => current,
      () => attempts,
    );
    withLog(() => log);
    await renderApp("/runs/RUN-000001/");
    const box = await screen.findByRole("log", { name: "Log of attempt 1" });
    expect(box).toHaveTextContent(/^hello$/);
    const stream = runStream();
    expect(stream.init).toEqual({ withCredentials: true });

    log += "wörld\n";
    act(() => {
      stream.send("log", { attempt: 1, size: 13 });
    });
    await waitFor(() => {
      expect(box.textContent).toBe("hello\nwörld\n");
    });
    // It asked for what was new, not all of it again.
    expect(
      calls("GET", "/api/v1/runs/RUN-000001/attempts/1/log").map((c) => c.query.get("offset")),
    ).toEqual(["0", "6"]);

    current = run({
      status: "succeeded",
      finished_at: "2026-03-14T09:01:00Z",
      can: { cancel: false, reproduce: false, run_again: false },
      effects: [
        {
          entity: "00000000-0000-7000-8000-00000000e001",
          hrid: "PRT-000001",
          type: "iki/protein.Protein",
          kind: "updated",
          revision: 3,
        },
      ],
      effect_counts: { created: 0, updated: 1, reused: 0 },
      metrics: { identity_percent: (100 * 899) / 999 },
      messages: [{ level: "warning", text: "pI is outside the usual range." }],
    });
    attempts = [attempt({ state: "succeeded", finished_at: "2026-03-14T09:01:00Z", log_size: 13 })];
    act(() => {
      stream.send("run", { id: RUN_ID });
    });
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(/Succeeded$/);
    });
    // How it ended is said as it ends, once, and not for each line of its log.
    const said = await screen.findAllByText("RUN-000001 succeeded.");
    expect(said).toHaveLength(1);
    expect(said[0]?.closest('[role="status"]')).not.toBeNull();
    await waitFor(() => {
      expect(stream.readyState).toBe(FakeEventSource.CLOSED);
    });
    const results = screen.getByRole("region", { name: "Results" });
    expect(within(results).getByText(/^Updated/)).toHaveTextContent(
      "Updated PRT-000001 Protein, revision 3",
    );
    // Kept unrounded (89.98999…), shown rounded.
    expect(within(results).getByText("identity_percent").nextSibling).toHaveTextContent(/^89\.99$/);
    expect(screen.getByRole("region", { name: "Messages" })).toHaveTextContent(
      "Warning pI is outside the usual range.",
    );
    expect(screen.queryByRole("button", { name: "Cancel run" })).not.toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("pages through what an import made, and says how far importing has got", async () => {
    const effect = (n: number): Schemas["EffectOut"] => ({
      entity: `00000000-0000-7000-8000-${String(n).padStart(12, "0")}`,
      hrid: `PRT-${String(n).padStart(6, "0")}`,
      type: "iki/protein.Protein",
      kind: "created",
      revision: 1,
    });
    const range = (from: number, to: number) =>
      Array.from({ length: to - from }, (_, i) => effect(from + i));
    onRun(
      () =>
        run({
          status: "succeeded",
          finished_at: "2026-03-14T09:01:00Z",
          can: { cancel: false, reproduce: false, run_again: false },
          effects: range(1, 101),
          effects_next_cursor: "after-100",
          effect_counts: { created: 250, updated: 0, reused: 3 },
        }),
      () => [
        attempt({
          state: "succeeded",
          finished_at: "2026-03-14T09:01:00Z",
          bulk_import: {
            phase: "ended",
            size: 3_000_000,
            read: 3_000_000,
            lines: 253,
            staged: 253,
            created: 250,
            reused: 3,
          },
        }),
      ],
    );
    answer("GET /api/v1/runs/RUN-000001/effects", (r: { query: URLSearchParams }) =>
      r.query.get("cursor") === "after-100"
        ? { items: range(101, 201), next_cursor: "after-200" }
        : { items: range(201, 254), next_cursor: null },
    );
    await renderApp("/runs/RUN-000001/");
    const results = await screen.findByRole("region", { name: "Results" });
    expect(results).toHaveTextContent(
      "It created 250 entities and found 3 that already existed. Showing 100.",
    );
    const list = within(results).getByRole("list", { name: "Entities it changed" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(100);
    expect(screen.getByText(/Gave its creates in a file/)).toHaveTextContent(
      "Gave its creates in a file of 2.9 MiB, 253 lines.",
    );

    within(results).getByRole("button", { name: "Show more" }).click();
    await waitFor(() => {
      expect(within(list).getAllByRole("listitem")).toHaveLength(200);
    });
    within(results).getByRole("button", { name: "Show more" }).click();
    await waitFor(() => {
      expect(within(list).getAllByRole("listitem")).toHaveLength(253);
    });
    expect(within(results).queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
    expect(results).toHaveTextContent("Showing 253.");
    expect(
      calls("GET", "/api/v1/runs/RUN-000001/effects").map((c) => c.query.get("cursor")),
    ).toEqual(["after-100", "after-200"]);
  });

  it("subscribes before its first read and catches up after reconnecting", async () => {
    let found = run();
    onRun(
      () => found,
      () => [attempt({ log_size: 0 })],
    );
    const rendered = renderApp("/runs/RUN-000001/");
    const requests = () => calls("GET", "/api/v1/runs/RUN-000001/page");
    await waitFor(() => {
      expect(FakeEventSource.opened.some((s) => s.url === EVENTS)).toBe(true);
    });
    expect(requests()).toHaveLength(0);
    const stream = runStream();
    act(() => {
      stream.send("ready", { id: RUN_ID });
    });
    await rendered;
    expect(requests()).toHaveLength(1);
    expect(calls("GET", "/api/v1/runs/RUN-000001/attempts")).toHaveLength(0);
    expect(calls("GET", "/api/v1/runs/RUN-000001/attempts/1/log")).toHaveLength(0);

    found = run({ status: "succeeded", finished_at: "2026-03-14T09:01:00Z" });
    act(() => {
      stream.send("ready", { id: RUN_ID });
    });
    await waitFor(() => {
      expect(requests()).toHaveLength(2);
    });
    await waitFor(() => {
      expect(stream.readyState).toBe(FakeEventSource.CLOSED);
    });
  });

  it("closes its stream as a navigation away begins, and opens it if the page stays", async () => {
    onRun(
      () => run(),
      () => [attempt()],
    );
    withLog(() => "hello\n");
    await renderApp("/runs/RUN-000001/");
    await screen.findByRole("log", { name: "Log of attempt 1" });
    const stream = runStream();
    act(() => {
      window.dispatchEvent(new Event("beforeunload"));
    });
    expect(stream.readyState).toBe(FakeEventSource.CLOSED);
    // The navigation didn't happen: the next thing done on the page opens it again.
    act(() => {
      // Shift: a key react-aria, which also listens, doesn't take as keyboard use.
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Shift" }));
    });
    expect(runStream()).not.toBe(stream);
    expect(runStream().readyState).not.toBe(FakeEventSource.CLOSED);
  });

  it("closes the stream for a finished run, and says why it failed", async () => {
    onRun(
      () =>
        run({
          status: "failed",
          finished_at: "2026-03-14T09:01:00Z",
          can: { cancel: false, reproduce: false, run_again: false },
          error: {
            code: "invalid_output",
            message: "Its output didn't match what the action declares.",
            errors: [{ pointer: "/updates/0/values/pi", detail: "Not a number." }],
          },
        }),
      () => [attempt({ state: "failed", finished_at: "2026-03-14T09:01:00Z", progress: null })],
    );
    withLog(
      () => "",
      () => true,
    );
    await renderApp("/runs/RUN-000001/");
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Its output didn't match what the action declares.");
    expect(alert).toHaveTextContent("/updates/0/values/pi: Not a number.");
    expect(await screen.findByText("It printed nothing.")).toBeInTheDocument();
    // Opened once it's ended, it says nothing of how it ended: the page shows it.
    expect(screen.queryByText("RUN-000001 failed.")).not.toBeInTheDocument();
    expect(
      FakeEventSource.opened
        .filter((s) => s.url === EVENTS)
        .every((s) => s.readyState === FakeEventSource.CLOSED),
    ).toBe(true);
  });

  it("says what each attempt saved, and what it resumed from", async () => {
    const saved = {
      attempt: 1,
      saved_at: "2026-03-14T09:00:30Z",
      size: 3 * 1024 ** 2,
      sha256: "a".repeat(64),
      kept: true,
    };
    onRun(run, () => [
      attempt({ state: "interrupted", finished_at: "2026-03-14T09:00:40Z", checkpoint: saved }),
      attempt({ attempt: 2, resumed_from: saved }),
    ]);
    await renderApp("/runs/RUN-000001/");
    const attempts = await screen.findByRole("region", { name: "Attempts" });
    expect(await within(attempts).findByText(/^Saved a checkpoint/)).toHaveTextContent(
      /^Saved a checkpoint of 3\.0 MiB .+, for a later attempt to resume from$/,
    );
    expect(within(attempts).getByText(/^Resumed from/)).toHaveTextContent(
      /^Resumed from the checkpoint attempt 1 saved .+/,
    );
  });

  it("lists the artifacts it kept, until when, and those deleted since", async () => {
    onRun(
      () => run({ status: "succeeded", finished_at: "2026-03-14T09:01:00Z" }),
      () => [attempt({ state: "succeeded", finished_at: "2026-03-14T09:01:00Z" })],
    );
    withLog(
      () => "",
      () => true,
    );
    answer(
      "GET /api/v1/runs/RUN-000001/artifacts",
      page([
        artifact({
          id: "00000000-0000-7000-8000-0000000000a0",
          path: "msas/uniref90.a3m",
          name: "uniref90.a3m",
          state: "deleted",
          deleted_at: "2026-06-12T10:17:00Z",
        }),
        artifact({ expires_at: "2099-06-12T10:17:00Z" }),
        artifact({
          id: "00000000-0000-7000-8000-0000000000a2",
          path: "pae.json",
          name: "pae.json",
          expires_at: "2026-06-12T10:17:00Z",
        }),
      ]),
    );
    await renderApp("/runs/RUN-000001/");
    const card = await screen.findByRole("region", { name: "Artifacts" });
    const kept = within(card).getByRole("link", { name: "alignment.txt" });
    expect(kept).toHaveAttribute(
      "href",
      "/api/v1/runs/RUN-000001/artifacts/00000000-0000-7000-8000-0000000000a1/content",
    );
    expect(kept).toHaveAttribute("download", "alignment.txt");
    const [, deleted, rest, held] = within(card).getAllByRole("row");
    if (!deleted || !rest || !held) throw new Error("Not three artifacts");
    // Past its retention but not deleted: the organization keeps it, as a legal hold does.
    expect(held).toHaveTextContent("Kept past its retention");
    const rows = [undefined, deleted, rest];
    expect(rows[1]).toHaveTextContent("msas/uniref90.a3m");
    expect(rows[1]).toHaveTextContent("Deleted 12 Jun 2026, its retention over");
    expect(within(deleted).queryByRole("link")).toBeNull();
    expect(rows[2]).toHaveTextContent("2.0 KiB");
    expect(rows[2]).toHaveTextContent("Until 12 Jun 2099");
    expect(rows[2]).toHaveTextContent("SHA-256 9f86d081884c…");
    // One attempt: no column for it.
    expect(within(card).queryByRole("columnheader", { name: "Attempt" })).toBeNull();
  });

  it("says why a queued run is waiting", async () => {
    onRun(
      () =>
        run({
          status: "queued",
          started_at: null,
          waiting: "The team’s 4 backend runs at once are all in use.",
        }),
      () => [
        attempt({ state: "queued", worker: null, started_at: null, progress: null, log_size: 0 }),
      ],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    expect(
      screen.getByText("Waiting to start: The team’s 4 backend runs at once are all in use."),
    ).toBeInTheDocument();
    expect(await screen.findByText(/Not picked up yet/)).toBeInTheDocument();
    expect(await screen.findByText("Nothing printed yet.")).toBeInTheDocument();
  });

  it("says a run waits for a malware scan, of which files, and links each", async () => {
    const waiting = {
      since: "2026-03-14T09:00:00Z",
      files: [{ id: "0195f2a8-0000-7000-8000-00000000c0a1", name: "CoA lot KA-24-117.pdf" }],
      others: 1,
    };
    onRun(
      () =>
        run({
          status: "queued",
          started_at: null,
          waiting: "2 files it reads (CoA lot KA-24-117.pdf and others) are being scanned.",
          waiting_for_scan: waiting,
        }),
      () => [
        attempt({
          state: "queued",
          worker: null,
          started_at: null,
          progress: null,
          log_size: 0,
          scan_wait: { started_at: "2026-03-14T09:00:00Z", ended_at: null, files: 2 },
        }),
      ],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    const note = screen
      .getAllByRole("status")
      .find((s) => s.textContent.startsWith("Waiting for a malware scan"));
    if (!note) throw new Error("No note says the run waits for a malware scan.");
    expect(note).toHaveTextContent(
      /^Waiting for a malware scan2 files it reads \(CoA lot KA-24-117\.pdf, and 1 you can’t read\) are being scanned, since .+\. No worker takes the run until they’re found clean; then it starts by itself\. If one is quarantined, the run fails, saying why\.Files it reads or made$/,
    );
    expect(within(note).getByRole("link", { name: "CoA lot KA-24-117.pdf" })).toHaveAttribute(
      "href",
      "/files/0195f2a8-0000-7000-8000-00000000c0a1/",
    );
    // The note says it all: not again as the generic reason.
    expect(screen.queryByText(/^Waiting to start/)).toBeNull();
    const attempts = await screen.findByRole("region", { name: "Attempts" });
    expect(within(attempts).getByText(/^Waiting for 2 files/)).toHaveTextContent(
      /^Waiting for 2 files it reads to be scanned for malware, since .+$/,
    );
  });

  it("says how long an attempt waited for its files' scans", async () => {
    onRun(run, () => [
      attempt({
        scan_wait: {
          started_at: "2026-03-14T08:56:30Z",
          ended_at: "2026-03-14T09:00:00Z",
          files: 1,
        },
      }),
    ]);
    await renderApp("/runs/RUN-000001/");
    const attempts = await screen.findByRole("region", { name: "Attempts" });
    expect(await within(attempts).findByText(/^Waited/)).toHaveTextContent(
      /^Waited 3 min 30 s for a file it reads to be scanned for malware, until .+$/,
    );
  });

  function waitingSelfHosted(why: "unregistered" | "offline" | "busy") {
    onRun(
      () => run({ status: "queued", started_at: null, tier: "self_hosted", needs_worker: why }),
      () => [
        attempt({ state: "queued", worker: null, started_at: null, progress: null, log_size: 0 }),
      ],
    );
    withLog(() => "");
  }

  it("says a self-hosted run has no machine registered for its project", async () => {
    waitingSelfHosted("unregistered");
    await renderApp("/runs/RUN-000001/");
    expect(
      screen.getByText(/no machine is registered for this project\. A Compute admin registers/),
    ).toBeInTheDocument();
    // Only Compute admins are told how.
    expect(
      screen.queryByRole("link", { name: "Make a self-hosted registration token" }),
    ).not.toBeInTheDocument();
  });

  it("tells a Compute admin how to register a machine for it", async () => {
    waitingSelfHosted("unregistered");
    signedIn({ can: { ...ME.can, manage_compute: true } });
    await renderApp("/runs/RUN-000001/");
    expect(
      screen.getByRole("link", { name: "Make a self-hosted registration token" }),
    ).toHaveAttribute("href", "/admin/compute/workers/");
  });

  it("says when its machines are offline", async () => {
    waitingSelfHosted("offline");
    await renderApp("/runs/RUN-000001/");
    expect(screen.getByText(/registered for this project are offline/)).toBeInTheDocument();
  });

  it("says when its machines are busy", async () => {
    waitingSelfHosted("busy");
    await renderApp("/runs/RUN-000001/");
    expect(screen.getByText(/are busy with other runs/)).toBeInTheDocument();
  });

  it("says no machine has the labels a self-hosted run needs", async () => {
    onRun(
      () =>
        run({
          status: "queued",
          started_at: null,
          tier: "self_hosted",
          labels: ["chromeleon", "lab-3"],
          needs_worker: "unregistered",
        }),
      () => [
        attempt({ state: "queued", worker: null, started_at: null, progress: null, log_size: 0 }),
      ],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    expect(
      screen.getByText(/no machine registered for this project has the labels chromeleon, lab-3\./),
    ).toBeInTheDocument();
  });

  it("names the labels a self-hosted run needed and its machine had", async () => {
    onRun(
      () => run({ tier: "self_hosted", labels: ["chromeleon"] }),
      () => [attempt({ worker: "hplc-pc-2", worker_labels: ["chromeleon", "lab-3"] })],
    );
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    const details = screen.getByRole("region", { name: "Details" });
    expect(within(details).getByText(/A self-hosted worker labelled/)).toHaveTextContent(
      "A self-hosted worker labelled chromeleon, in the sequence-tools environment",
    );
    const attempts = screen.getByRole("region", { name: "Attempts" });
    expect(
      await within(attempts).findByText(/^On hplc-pc-2 \(chromeleon, lab-3\) · started/),
    ).toBeInTheDocument();
  });

  it("shows each attempt's Slurm job: where it went, how long it waited, what it used", async () => {
    const GI = 1024 ** 3;
    const job: Schemas["AttemptSlurmOut"] = {
      cluster: "hpc",
      partition: "gpu",
      account: "cryo-em",
      qos: "normal",
      slurm_id: "48213",
      state: "TIMEOUT",
      reason: "TimeLimit",
      nodes: "gpu-node-07",
      exit_code: "0:15",
      requested: { cpus: 8, memory: 32 * GI, gpus: 1, scratch_disk: 0, walltime: 7200 },
      usage: {
        elapsed: 7200,
        cpu_seconds: 27_600,
        max_rss: 12 * GI,
        alloc: { cpu: 8, memory: 32 * GI, gpu_count: 1 },
      },
      image_signer:
        "https://github.com/ikisci/plugins/.github/workflows/release.yml@refs/heads/main",
      submitted_at: "2026-03-14T09:00:05Z",
      started_at: "2026-03-14T09:12:05Z",
      ended_at: "2026-03-14T11:12:05Z",
    };
    onRun(run, () => [
      attempt({
        state: "timed_out",
        worker: "hpc-login-1",
        finished_at: "2026-03-14T11:12:10Z",
        slurm: job,
      }),
      attempt({
        attempt: 2,
        state: "pending",
        worker: "hpc-login-1",
        progress: null,
        log_size: 0,
        slurm: {
          ...job,
          slurm_id: "48990",
          state: "PENDING",
          reason: "Priority",
          nodes: "",
          exit_code: "",
          usage: {},
          started_at: null,
          ended_at: null,
        },
      }),
    ]);
    withLog(() => "");
    await renderApp("/runs/RUN-000001/");
    const first = within(await screen.findByRole("group", { name: "Slurm job of attempt 1" }));
    const fact = (term: string) => first.getByText(term).nextSibling;
    expect(fact("Slurm job")).toHaveTextContent("48213 on hpc");
    expect(fact("Slurm state")).toHaveTextContent("TIMEOUT (TimeLimit)");
    expect(fact("Partition")).toHaveTextContent("gpu, QOS normal");
    expect(fact("Account")).toHaveTextContent("cryo-em");
    expect(fact("Nodes")).toHaveTextContent("gpu-node-07");
    expect(fact("Asked for")).toHaveTextContent("8 CPUs, 32 GiB, 1 GPU, for up to 2 h");
    expect(fact("Used, as sacct says")).toHaveTextContent(
      "Ran for 2 h on 8 CPUs, 32 GiB, 1 GPU, 7 h 40 min of CPU time, at most 12 GiB of memory in use",
    );
    expect(fact("Exit code")).toHaveTextContent("0:15");
    expect(fact("Image signed by")).toHaveTextContent(
      "https://github.com/ikisci/plugins/.github/workflows/release.yml@refs/heads/main, as its worker checked",
    );
    expect(fact("Started")).toHaveTextContent("after 12 min 0 s in the queue");
    expect(fact("Ended")).toHaveTextContent("14 Mar 2026");

    // The second waits in the cluster's queue: nothing used yet.
    const attempts = screen.getByRole("region", { name: "Attempts" });
    expect(within(attempts).getByText("Waiting in the cluster’s queue")).toBeVisible();
    const second = within(screen.getByRole("group", { name: "Slurm job of attempt 2" }));
    expect(second.getByText("Slurm state").nextSibling).toHaveTextContent("PENDING (Priority)");
    expect(second.queryByText("Used, as sacct says")).not.toBeInTheDocument();
    expect(second.queryByText("Started")).not.toBeInTheDocument();
  });

  it("cancels, with a reason for the record", async () => {
    onRun(run, () => [attempt()]);
    withLog(() => "");
    answer(`POST /api/v1/runs/${RUN_ID}/cancel`, () => {
      const cancelled = run({
        cancel_requested_at: "2026-03-14T09:00:30Z",
        can: { cancel: false, reproduce: false, run_again: false },
      });
      answer("GET /api/v1/runs/RUN-000001", cancelled);
      return cancelled;
    });
    const { user } = await renderApp("/runs/RUN-000001/");
    await user.click(screen.getByRole("button", { name: "Cancel run" }));
    const dialog = screen.getByRole("alertdialog", { name: "Cancel RUN-000001?" });
    expect(dialog).toHaveTextContent(/Its worker stops the command/);
    await user.type(within(dialog).getByRole("textbox", { name: /Reason/ }), "Wrong pH");
    await user.click(within(dialog).getByRole("button", { name: "Cancel run" }));
    expect(await screen.findByText("Asked RUN-000001 to stop. Its worker ends it.")).toBeVisible();
    expect(calls("POST").at(-1)?.body).toEqual({ reason: "Wrong pH" });
    expect(screen.getByText(/^Cancelling: asked to stop/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel run" })).not.toBeInTheDocument();
  });

  describe("reuse and Reproduce exactly", () => {
    const AGAIN = "00000000-0000-7000-8000-0000000000r2";
    const done = {
      status: "succeeded" as const,
      finished_at: "2026-03-14T09:01:00Z",
      plugin_sha: "a".repeat(40),
    };
    const original = { id: RUN_ID, hrid: "RUN-000001", action: ACTION.name };

    function onAgain(found: () => Schemas["RunOut"]): void {
      answer("GET /api/v1/runs/RUN-000002", () => found());
      answer("GET /api/v1/runs/RUN-000002/attempts", () => page([attempt({ state: "queued" })]));
      answer("GET /api/v1/runs/RUN-000002/attempts/1/log", {
        offset: 0,
        text: "",
        next_offset: 0,
        more: false,
        size: 0,
        ended: false,
      });
    }

    it("reproduces a run exactly, with a reason for the record", async () => {
      onRun(
        () => run({ ...done, can: { cancel: false, reproduce: true, run_again: false } }),
        () => [attempt({ state: "succeeded" })],
      );
      withLog(
        () => "",
        () => true,
      );
      const queued = () =>
        run({ id: AGAIN, hrid: "RUN-000002", status: "queued", reproduces: original });
      answer(`POST /api/v1/runs/${RUN_ID}/reproduce`, queued);
      onAgain(queued);
      const { user } = await renderApp("/runs/RUN-000001/");
      await user.click(await screen.findByRole("button", { name: "Reproduce exactly" }));
      const dialog = screen.getByRole("dialog", { name: "Reproduce RUN-000001 exactly?" });
      expect(dialog).toHaveTextContent(/It changes no entities/);
      await user.type(within(dialog).getByRole("textbox", { name: /Reason/ }), "Audit");
      await user.click(within(dialog).getByRole("button", { name: "Reproduce" }));
      expect(await screen.findByText("Started RUN-000002, reproducing RUN-000001.")).toBeVisible();
      expect(calls("POST").at(-1)?.body).toEqual({ reason: "Audit", consent: [] });
      expect(await screen.findByText(/^Reproduces/)).toHaveTextContent(
        /When it ends, it compares its results with those/,
      );
      expect(screen.getByRole("link", { name: "RUN-000001" })).toHaveAttribute(
        "href",
        "/runs/RUN-000001/",
      );
    });

    it("says whether a reproduction's results match, and where they differ", async () => {
      const builds = { original: "sha256:b", reproduced: "sha256:b" };
      const reproduction: Schemas["RunOut"]["reproduction"] = {
        matches: true,
        differences: [],
        more_differences: 0,
        environment_build: builds,
        compared: ["creates", "creates_file", "updates", "metrics"],
        not_compared: ["#/creates/*/origin/retrieved_at", "#/messages"],
        fetched_again: [],
        more_fetched_again: 0,
      };
      onRun(
        () =>
          run({
            ...done,
            reproduces: { ...original, id: AGAIN, hrid: "RUN-000000" },
            reproduction,
          }),
        () => [attempt({ state: "succeeded" })],
      );
      withLog(
        () => "",
        () => true,
      );
      await renderApp("/runs/RUN-000001/");
      expect(await screen.findByText("Reproduced")).toBeVisible();
      expect(screen.getByText("Reproduced").closest(".alert")).toHaveTextContent(
        "Its results are the same as RUN-000000’s, in the same environment build.",
      );
    });

    it("says what a reproduction compared, and the records it fetched again", async () => {
      // A fetch of a versioned record, done again: when it was fetched isn't compared.
      const reproduction: Schemas["RunOut"]["reproduction"] = {
        matches: true,
        differences: [],
        more_differences: 0,
        environment_build: { original: "sha256:b", reproduced: "sha256:b" },
        compared: ["creates", "creates_file", "updates", "metrics"],
        not_compared: ["#/creates/*/origin/retrieved_at", "#/messages"],
        fetched_again: [
          {
            pointer: "#/creates/0/origin/retrieved_at",
            source: "NCBI Nucleotide",
            record: "L09137.2",
            original: "2026-11-30T05:24:14Z",
            reproduced: "2026-11-30T05:24:26Z",
          },
        ],
        more_fetched_again: 0,
      };
      onRun(
        () =>
          run({
            ...done,
            reproduces: { ...original, id: AGAIN, hrid: "RUN-000000" },
            reproduction,
          }),
        () => [attempt({ state: "succeeded" })],
      );
      withLog(
        () => "",
        () => true,
      );
      await renderApp("/runs/RUN-000001/");
      const note = (await screen.findByText("Reproduced")).closest(".alert");
      expect(note).toHaveTextContent(
        "Compared: the records it creates and updates, the files it makes by their content, " +
          "and its metrics. Not compared: its messages, and when it fetched each record from " +
          "its source.",
      );
      expect(note).toHaveTextContent("It fetched 1 record from its source again:");
      expect(note).toHaveTextContent(
        /NCBI Nucleotide L09137\.2 at \d+ Nov 2026, \d\d:\d\d:26 \S+, where RUN-000000 fetched it at \d+ Nov 2026, \d\d:\d\d:14/,
      );
    });

    it("lists a reproduction's differences", async () => {
      onRun(
        () =>
          run({
            ...done,
            reproduces: { ...original, id: AGAIN, hrid: "RUN-000000" },
            reproduction: {
              matches: false,
              differences: [
                { pointer: "#/metrics/score", original: 0.91, reproduced: 0.93 },
                { pointer: "#/creates/0/values/name", original: "ABL1", reproduced: null },
              ],
              more_differences: 3,
              environment_build: { original: "sha256:b", reproduced: "sha256:c" },
              compared: ["creates", "creates_file", "updates", "metrics"],
              not_compared: ["#/creates/*/origin/retrieved_at", "#/messages"],
              fetched_again: [],
              more_fetched_again: 0,
            },
          }),
        () => [attempt({ state: "succeeded" })],
      );
      withLog(
        () => "",
        () => true,
      );
      await renderApp("/runs/RUN-000001/");
      expect(await screen.findByText("Didn’t reproduce")).toBeVisible();
      expect(
        screen.getByText(
          "Its results differ from RUN-000000’s in 5 places, and it ran in another environment build.",
        ),
      ).toBeVisible();
      expect(screen.getByText("#/metrics/score").closest("li")).toHaveTextContent(
        "#/metrics/score: 0.91 → 0.93",
      );
      expect(screen.getByText("#/creates/0/values/name").closest("li")).toHaveTextContent(
        "ABL1 → nothing",
      );
      expect(screen.getByText("and 3 more places")).toBeVisible();
    });

    it("says which run's results a run reused, and runs it again when asked", async () => {
      onRun(
        () =>
          run({
            ...done,
            attempts: 0,
            reason: "Weights",
            reused: true,
            reused_from: { ...original, id: AGAIN, hrid: "RUN-000000" },
            can: { cancel: false, reproduce: true, run_again: true },
          }),
        () => [],
      );
      const queued = () => run({ id: AGAIN, hrid: "RUN-000002", status: "queued" });
      answer(`POST /api/v1/actions/${ACTION.name}/runs`, queued);
      onAgain(queued);
      const { user } = await renderApp("/runs/RUN-000001/");
      expect(await screen.findByText(/^Reused the results of/)).toHaveTextContent(
        "Reused the results of RUN-000000, an identical run",
      );
      await user.click(screen.getByRole("button", { name: "Run again" }));
      expect(await screen.findByText("Started RUN-000002.")).toBeVisible();
      expect(calls("POST").at(-1)?.body).toEqual({
        project: KINASE.id,
        inputs: { protein: ["00000000-0000-7000-8000-00000000e001"] },
        params: { ph: 7.4 },
        reason: "Weights",
        reuse: false,
        add_to_project: false,
      });
    });

    it("shows the seed its command was given", async () => {
      onRun(
        () => run(done),
        () => [attempt({ state: "succeeded" })],
      );
      withLog(
        () => "",
        () => true,
      );
      await renderApp("/runs/RUN-000001/");
      expect(await screen.findByText("Seed")).toBeVisible();
      expect(screen.getByText("1234567")).toBeVisible();
    });
  });

  describe("that failed because an outside service was unavailable", () => {
    const AGAIN = "00000000-0000-7000-8000-0000000000r2";
    const FETCH = `POST /api/v1/actions/${ACTION.name}/runs`;
    const unavailable = {
      code: "outside_service_unavailable",
      message: "PubChem isn’t answering right now. Try again in a few minutes.",
      service: "PubChem",
      retryable: true,
      errors: [],
    };
    const failed = (overrides: Partial<Schemas["RunOut"]> = {}) =>
      run({
        status: "failed",
        finished_at: "2026-03-14T09:01:00Z",
        reason: "Weights",
        error: unavailable,
        can: { cancel: false, reproduce: false, run_again: true },
        ...overrides,
      });
    const queued = () => run({ id: AGAIN, hrid: "RUN-000002", status: "queued" });

    function onFailed(found: () => Schemas["RunOut"]): void {
      onRun(found, () => [
        attempt({ state: "failed", finished_at: "2026-03-14T09:01:00Z", progress: null }),
      ]);
      withLog(
        () => "",
        () => true,
      );
      answer("GET /api/v1/runs/RUN-000002", queued);
      answer("GET /api/v1/runs/RUN-000002/attempts", () => page([attempt({ state: "queued" })]));
      answer("GET /api/v1/runs/RUN-000002/attempts/1/log", {
        offset: 0,
        text: "",
        next_offset: 0,
        more: false,
        size: 0,
        ended: false,
      });
    }

    it("says which service, and tries the same run again", async () => {
      onFailed(failed);
      answer(FETCH, queued);
      const { router, user } = await renderApp("/runs/RUN-000001/");
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent(
        "PubChem was unavailable when this ran. It changed no entities.",
      );
      await user.click(within(alert).getByRole("button", { name: "Try again" }));
      expect(await screen.findByText("Started RUN-000002.")).toBeVisible();
      expect(router.state.location.pathname).toBe("/runs/RUN-000002/");
      expect(calls("POST").at(-1)?.body).toEqual({
        project: KINASE.id,
        inputs: { protein: ["00000000-0000-7000-8000-00000000e001"] },
        params: { ph: 7.4 },
        reason: "Weights",
        reuse: false,
        add_to_project: false,
      });
    });

    it("asks for a reason when Iki needs one the run didn't give, and starts it with that", async () => {
      // Its project was made regulated since: what it changes needs a reason now.
      onFailed(() => failed({ reason: "" }));
      const refused = "Give a reason for changing a saved value on PRT-000001.";
      answer(
        FETCH,
        problem(422, "validation_failed", refused, [{ pointer: "#/reason", detail: refused }]),
      );
      const { user } = await renderApp("/runs/RUN-000001/");
      const alert = await screen.findByRole("alert");
      await user.click(within(alert).getByRole("button", { name: "Try again" }));
      const reason = await screen.findByRole("textbox", { name: "Reason for this run" });
      await waitFor(() => {
        expect(reason).toHaveFocus();
      });
      expect(reason).toHaveAccessibleDescription(new RegExp(`^${refused}`));
      expect(screen.queryByText("Check the highlighted fields.")).not.toBeInTheDocument();
      answer(FETCH, queued);
      await user.type(reason, "Weights for the regulated lot release");
      await user.click(screen.getByRole("button", { name: "Try again" }));
      expect(await screen.findByText("Started RUN-000002.")).toBeVisible();
      expect(
        calls("POST", `/api/v1/actions/${ACTION.name}/runs`).map(
          (c) => (c.body as { reason: string }).reason,
        ),
      ).toEqual(["", "Weights for the regulated lot release"]);
    });

    it("offers no try again for a failure that would fail the same way", async () => {
      onFailed(() =>
        failed({
          error: {
            code: "outside_record_not_found",
            message: "PubChem has no compound with the name caffiene.",
            service: "PubChem",
            retryable: false,
            errors: [],
          },
          can: { cancel: false, reproduce: false, run_again: false },
        }),
      );
      await renderApp("/runs/RUN-000001/");
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("PubChem has no compound with the name caffiene.");
      expect(alert).not.toHaveTextContent("was unavailable");
      expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    });

    it("says so when it may not start the run, and offers no button", async () => {
      onFailed(() => failed({ can: { cancel: false, reproduce: false, run_again: false } }));
      await renderApp("/runs/RUN-000001/");
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "PubChem was unavailable when this ran.",
      );
      expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    });

    it("shows why the server refused to start it, and stays", async () => {
      onFailed(failed);
      answer(FETCH, () =>
        problem(
          409,
          "inputs_outside_project",
          "Some inputs aren't in Kinase atlas: PRO-000001. Add them to it first.",
        ),
      );
      const { router, user } = await renderApp("/runs/RUN-000001/");
      await user.click(await screen.findByRole("button", { name: "Try again" }));
      expect(
        await screen.findByText(
          "Some inputs aren't in Kinase atlas: PRO-000001. Add them to it first.",
        ),
      ).toBeVisible();
      expect(router.state.location.pathname).toBe("/runs/RUN-000001/");
      expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
    });

    it("asks to agree to what it sends outside Iki before trying again", async () => {
      const statement = {
        api: "acme/hosted_models.foldcloud",
        label: "FoldCloud",
        host: "api.foldcloud.example",
        purpose: "Predicts protein structures from their sequences.",
        inputs: { protein: ["sequence"] },
        params: [],
        statement:
          "This sends your data to FoldCloud (api.foldcloud.example): each Protein’s sequence.",
      };
      onFailed(() => failed({ error: { ...unavailable, service: "FoldCloud" } }));
      answer(
        "GET /api/v1/actions",
        page([{ ...ACTION, apis: [{ ...statement, priced: false, parks: false }] }]),
      );
      answer(FETCH, queued);
      const { user } = await renderApp("/runs/RUN-000001/");
      await user.click(await screen.findByRole("button", { name: "Try again" }));
      const dialog = screen.getByRole("dialog", { name: "Run RUN-000001 again?" });
      expect(dialog).toHaveTextContent(statement.statement);
      await user.click(within(dialog).getByRole("button", { name: "Try again" }));
      expect(dialog).toHaveTextContent("Agree to send this data again, or don’t start the run.");
      await user.click(within(dialog).getByRole("checkbox"));
      await user.click(within(dialog).getByRole("button", { name: "Try again" }));
      expect(await screen.findByText("Started RUN-000002.")).toBeVisible();
      expect(calls("POST").at(-1)?.body).toMatchObject({
        consent: ["acme/hosted_models.foldcloud"],
      });
    });
  });

  describe("that an AI agent asked for, on a tier that needs approval", () => {
    const APPROVAL = "/api/v1/run-approvals/00000000-0000-7000-8000-0000000000a1";
    const waiting = {
      status: "awaiting_approval" as const,
      tier: "container" as const,
      via: "mcp",
      client: "Claude (c-81f3)",
      agent: AGENT,
      started_at: null,
    };
    const unstarted = () => [
      attempt({
        state: "awaiting_approval",
        worker: null,
        started_at: null,
        progress: null,
        log_size: 0,
      }),
    ];

    it("waits for the person's approval, and starts when they give it", async () => {
      let current = run({ ...waiting, approval: approval() });
      onRun(() => current, unstarted);
      withLog(() => "");
      answer(`POST ${APPROVAL}/approve`, () => {
        const approved = approval({
          state: "approved",
          decided_by: current.requested_by,
          decided_at: "2026-03-14T09:05:00Z",
          can: { decide: false },
        });
        current = run({ ...waiting, status: "queued", approval: approved });
        return approved;
      });
      const { user } = await renderApp("/runs/RUN-000001/");
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Awaiting approval");
      const request = screen.getByRole("region", { name: "Waiting for your approval" });
      expect(request).toHaveTextContent(
        /Claude asked to start this run for Rosalind Franklin .* on the container tier, which an AI agent can’t start by itself, so it waits for you\./,
      );
      expect(request).toHaveTextContent(/If nobody decides, the request expires/);
      expect(screen.getByText(/by an AI assistant \(MCP\), through Claude/)).toBeInTheDocument();
      // Who the agent is, and what it says it is, in its own word.
      expect(screen.getByText("Agent").nextElementSibling).toHaveTextContent(
        "Claude (client c-81f3), grant 00000000-0000-7000-8000-0000000000g1",
      );
      expect(screen.getByText("MCP session").nextElementSibling).toHaveTextContent("5e55");
      expect(screen.getByText("Says it is").nextElementSibling).toHaveTextContent(
        "claude-code 2.1, claude-opus-5-5 (as the agent reports it)",
      );

      await user.click(within(request).getByRole("button", { name: "Approve" }));
      expect(await screen.findByText("Approved RUN-000001.")).toBeVisible();
      await waitFor(() => {
        expect(screen.queryByRole("region", { name: /approval/ })).not.toBeInTheDocument();
      });
      expect(screen.getByText("Queued")).toBeInTheDocument();
      expect(screen.getByText(/^Approved by Rosalind Franklin/)).toBeInTheDocument();
    });

    it("declines, with a note for the record", async () => {
      let current = run({ ...waiting, approval: approval() });
      onRun(() => current, unstarted);
      withLog(() => "");
      answer(`POST ${APPROVAL}/decline`, () => {
        const declined = approval({
          state: "declined",
          decided_by: current.requested_by,
          decided_at: "2026-03-14T09:05:00Z",
          note: "Not on the big machines",
          can: { decide: false },
        });
        current = run({ ...waiting, status: "declined", approval: declined });
        return declined;
      });
      const { user } = await renderApp("/runs/RUN-000001/");
      await user.click(screen.getByRole("button", { name: "Decline" }));
      const dialog = screen.getByRole("alertdialog", { name: "Decline RUN-000001?" });
      expect(dialog).toHaveTextContent(/It ends without running/);
      await user.type(
        within(dialog).getByRole("textbox", { name: "Reason" }),
        "  Not on the big machines ",
      );
      await user.click(within(dialog).getByRole("button", { name: "Decline" }));
      expect(await screen.findByText("Declined RUN-000001.")).toBeVisible();
      expect(calls("POST").at(-1)?.body).toEqual({ note: "Not on the big machines" });
      expect(await screen.findByText(/^Declined by Rosalind Franklin/)).toHaveTextContent(
        /: Not on the big machines$/,
      );
      expect(screen.getAllByText("Declined").length).toBeGreaterThan(0);
    });

    it("declines only with a reason, as the server requires", async () => {
      onRun(() => run({ ...waiting, approval: approval() }), unstarted);
      withLog(() => "");
      answer(
        `POST ${APPROVAL}/decline`,
        problem(422, "validation_failed", "Check the note.", [
          { pointer: "#/note", detail: "Say why it's declined." },
        ]),
      );
      const { user } = await renderApp("/runs/RUN-000001/");
      await user.click(screen.getByRole("button", { name: "Decline" }));
      const dialog = screen.getByRole("alertdialog", { name: "Decline RUN-000001?" });
      const reason = within(dialog).getByRole("textbox", { name: "Reason" });
      expect(reason).toBeRequired();
      // Blank, or only spaces: it isn't sent, and the field says why.
      await user.type(reason, "   ");
      await user.click(within(dialog).getByRole("button", { name: "Decline" }));
      expect(reason).toHaveAccessibleDescription(/^Say why it’s declined\./);
      expect(reason).toHaveAttribute("aria-invalid", "true");
      expect(reason).toHaveFocus();
      expect(calls("POST", `${APPROVAL}/decline`)).toHaveLength(0);
      // The server's own refusal of the note shows on the field too.
      await user.type(reason, "Too big");
      expect(reason).not.toHaveAttribute("aria-invalid");
      await user.click(within(dialog).getByRole("button", { name: "Decline" }));
      expect(await within(dialog).findByText("Say why it's declined.")).toBeVisible();
      expect(within(dialog).getByRole("alert")).toHaveTextContent("Check the highlighted fields.");
      expect(calls("POST", `${APPROVAL}/decline`).at(-1)?.body).toEqual({ note: "Too big" });
    });

    it("decides a batch together", async () => {
      const runs = Array.from({ length: 8 }, (_, i) => ({
        id: i ? `00000000-0000-7000-8000-00000000000${String(i)}` : RUN_ID,
        hrid: `RUN-00000${String(i + 1)}`,
      }));
      onRun(() => run({ ...waiting, approval: approval({ runs }) }), unstarted);
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const request = screen.getByRole("region", { name: "Waiting for your approval" });
      expect(request).toHaveTextContent(
        /start these 8 runs .* They run on the container tier, which an AI agent can’t start by itself, so they wait for you\./,
      );
      expect(request).toHaveTextContent(
        /one of 8 runs asked for together, and they’re decided together: RUN-000002, RUN-000003, RUN-000004, RUN-000005, RUN-000006 and 2 more\./,
      );
      expect(within(request).getByRole("link", { name: "RUN-000002" })).toHaveAttribute(
        "href",
        "/runs/RUN-000002/",
      );
      expect(within(request).getByRole("button", { name: "Approve 8 runs" })).toBeVisible();
    });

    it("says who decides when it isn't the reader", async () => {
      onRun(
        () =>
          run({
            ...waiting,
            requested_by: { id: "someone", name: "Ada Lovelace" },
            approval: approval({
              requested_by: { id: "someone", name: "Ada Lovelace" },
              decider: { id: "someone", name: "Ada Lovelace" },
              can: { decide: false },
            }),
          }),
        unstarted,
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const request = screen.getByRole("region", { name: "Waiting for approval" });
      expect(request).toHaveTextContent(/so it waits for Ada Lovelace to approve it in Iki\./);
      expect(within(request).queryByRole("button")).not.toBeInTheDocument();
    });

    it("says when a trigger asked, for the Admin who turned it on", async () => {
      const trigger = {
        name: "iki/protein.relax_new_structures",
        label: "Relax new structures",
        event: "created" as const,
        entity: "00000000-0000-7000-8000-0000000000e1",
        revision: 1,
        source: null,
        source_revision: null,
        by_reference: false,
        scheduled_for: null,
        since: null,
        enabled_by: { id: "00000000-0000-7000-8000-00000000a11c", name: "Alice Admin" },
      };
      onRun(
        () =>
          run({
            ...waiting,
            via: "trigger",
            client: "",
            agent: null,
            reason: "Trigger “Relax new structures”: PRT-000001 was created.",
            trigger,
            approval: approval({
              client: "",
              agent: null,
              trigger: { name: trigger.name, label: trigger.label },
            }),
          }),
        unstarted,
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const request = screen.getByRole("region", { name: "Waiting for your approval" });
      expect(request).toHaveTextContent(
        /The trigger “Relax new structures” asked to start this run for .*container tier, which a trigger can’t start by itself, so it waits for you\./,
      );
      expect(screen.getByText(/by a trigger/)).toBeInTheDocument();
      expect(screen.getByText(/Relax new structures, when/)).toHaveTextContent(
        /when its entity was created \(revision 1\)\. It runs as .*, who turned the trigger on\./,
      );
    });

    it("says when a scheduled trigger asked, as its service account", async () => {
      const robot = { id: "00000000-0000-7000-8000-0000000000b7", name: "Nightly robot" };
      const admin = { id: "00000000-0000-7000-8000-00000000a11c", name: "Alice Admin" };
      const trigger = {
        name: "iki/protein.fetch_hemoglobin_nightly",
        label: "Fetch hemoglobin nightly",
        event: "schedule" as const,
        entity: null,
        revision: null,
        source: null,
        source_revision: null,
        by_reference: false,
        scheduled_for: "2026-03-14T02:00:00Z",
        since: "2026-03-13T02:00:00Z",
        enabled_by: admin,
      };
      onRun(
        () =>
          run({
            ...waiting,
            action: "iki/protein.fetch_proteins",
            via: "trigger",
            client: "",
            agent: null,
            requested_by: robot,
            trigger,
            approval: approval({
              client: "",
              agent: null,
              trigger: { name: trigger.name, label: trigger.label },
              requested_by: robot,
              decider: admin,
              can: { decide: false },
            }),
          }),
        unstarted,
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const request = screen.getByRole("region", { name: "Waiting for approval" });
      expect(request).toHaveTextContent(/it waits for Alice Admin to approve it in Iki\./);
      expect(screen.getByText(/Fetch hemoglobin nightly, on its schedule/)).toHaveTextContent(
        /carries on from the run for .*\. It runs as Nightly robot on Alice Admin’s authority/,
      );
    });

    it("says when a request's arrival asked, as the service's account", async () => {
      const robot = { id: "00000000-0000-7000-8000-0000000000b7", name: "Queue ranker" };
      const admin = { id: "00000000-0000-7000-8000-00000000a11c", name: "Alice Admin" };
      const trigger = {
        name: "acme/request_priority.rank_arriving_requests",
        label: "Rank requests as they arrive",
        event: "received" as const,
        entity: "00000000-0000-7000-8000-0000000000e1",
        revision: 2,
        source: null,
        source_revision: null,
        by_reference: false,
        scheduled_for: null,
        since: null,
        enabled_by: admin,
      };
      onRun(
        () =>
          run({
            ...waiting,
            action: "acme/request_priority.rank_requests",
            via: "trigger",
            client: "",
            agent: null,
            requested_by: robot,
            trigger,
            approval: approval({
              client: "",
              agent: null,
              trigger: { name: trigger.name, label: trigger.label },
              requested_by: robot,
              decider: admin,
              can: { decide: false },
            }),
          }),
        unstarted,
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      expect(screen.getByText(/Rank requests as they arrive, when/)).toHaveTextContent(
        /arrived from the project that asked \(revision 2\)\. It runs as Queue ranker on Alice Admin’s authority, who turned the trigger on\./,
      );
    });

    const robot = { id: "00000000-0000-7000-8000-0000000000b7", name: "Nightly robot" };
    const unrecorded = {
      source: null,
      source_revision: null,
      by_reference: false,
      enabled_by: null,
    };
    const unknown =
      "It runs as Nightly robot on the authority of the Admin who turned the trigger on. Who that was isn’t recorded.";

    it("says a scheduled run is on an Admin's authority when who isn't recorded", async () => {
      const trigger = {
        ...unrecorded,
        name: "iki/protein.fetch_hemoglobin_nightly",
        label: "Fetch hemoglobin nightly",
        event: "schedule" as const,
        entity: null,
        revision: null,
        scheduled_for: "2026-03-14T02:00:00Z",
        since: null,
      };
      onRun(() => run({ via: "trigger", agent: null, requested_by: robot, trigger }), unstarted);
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const said = await screen.findByText(/Fetch hemoglobin nightly, on its schedule/);
      expect(said).toHaveTextContent(`; its first. ${unknown}`);
      expect(said).not.toHaveTextContent("’s authority");
    });

    it("says an arrival's run is on an Admin's authority when who isn't recorded", async () => {
      const trigger = {
        ...unrecorded,
        name: "acme/request_priority.rank_arriving_requests",
        label: "Rank requests as they arrive",
        event: "received" as const,
        entity: "00000000-0000-7000-8000-0000000000e1",
        revision: 2,
        scheduled_for: null,
        since: null,
      };
      onRun(
        () =>
          run({
            action: "acme/request_priority.rank_requests",
            via: "trigger",
            agent: null,
            requested_by: robot,
            trigger,
          }),
        unstarted,
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      expect(await screen.findByText(/Rank requests as they arrive, when/)).toHaveTextContent(
        `arrived from the project that asked (revision 2). ${unknown}`,
      );
    });

    it("names the record whose change fired it, when its entity refers to it", async () => {
      // A trigger on `protein.lims_id` (ADR 0312): the sample's protein was relabelled.
      const trigger = {
        name: "acme/protein.measure_relabelled_samples",
        label: "Measure relabelled samples",
        event: "changed" as const,
        entity: "00000000-0000-7000-8000-0000000000e1",
        revision: 2,
        source: { id: "00000000-0000-7000-8000-0000000000e9", hrid: "PRT-000009" },
        source_revision: 4,
        by_reference: true,
        scheduled_for: null,
        since: null,
        enabled_by: { id: "00000000-0000-7000-8000-00000000a11c", name: "Alice Admin" },
      };
      onRun(() => run({ via: "trigger", reason: "", trigger }), unstarted);
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const said = await screen.findByText(/Measure relabelled samples/);
      expect(said).toHaveTextContent(/refers to PRT-000009, which changed \(revision 4\)\./);
      expect(within(said).getByRole("link", { name: "PRT-000009" })).toHaveAttribute(
        "href",
        "/entities/PRT-000009/",
      );
    });

    it("names the trigger's plugin when it ran another plugin's action", async () => {
      // A lab's trigger on its own subtype runs Protein's calculation (ADR 0298).
      const trigger = {
        name: "acme/nanobodies.weigh_new_nanobodies",
        label: "Weigh new nanobodies",
        event: "created" as const,
        entity: "00000000-0000-7000-8000-0000000000e1",
        revision: 1,
        source: null,
        source_revision: null,
        by_reference: false,
        scheduled_for: null,
        since: null,
        enabled_by: { id: "00000000-0000-7000-8000-00000000a11c", name: "Alice Admin" },
      };
      onRun(
        () =>
          run({
            via: "trigger",
            reason: "Trigger “Weigh new nanobodies”: NB-000001 was created.",
            trigger,
          }),
        unstarted,
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      expect(
        await screen.findByText(
          /Weigh new nanobodies \(a trigger of the acme\/nanobodies plugin\), when/,
        ),
      ).toHaveTextContent(/when its entity was created \(revision 1\)/);
    });

    it("says why its run budget didn't cover it, and that approving leaves the budget", async () => {
      const reason =
        "This launch would exceed the pre-authorised monthly budget. After spending and " +
        "reservations, $0.40 remains this month. The estimated cost is $1.00.";
      onRun(() => run({ ...waiting, approval: approval({ reason }) }), unstarted);
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const request = screen.getByRole("region", { name: "Waiting for your approval" });
      expect(request).toHaveTextContent(`Claude asked to start this run for Rosalind Franklin`);
      expect(request).toHaveTextContent(`${reason} It waits for you.`);
      expect(request).not.toHaveTextContent("can’t start by itself");
      expect(request).toHaveTextContent(
        "Approving covers this launch only. The monthly run budget stays as it is.",
      );
      expect(within(request).getByRole("button", { name: "Approve" })).toBeVisible();
    });

    it("says approving a batch past its budget covers that batch only", async () => {
      const runs = [
        { id: RUN_ID, hrid: "RUN-000001" },
        { id: "00000000-0000-7000-8000-000000000002", hrid: "RUN-000002" },
      ];
      onRun(
        () =>
          run({
            ...waiting,
            requested_by: { id: "someone", name: "Ada Lovelace" },
            approval: approval({
              runs,
              reason: "This kind of run needs a person's approval.",
              decider: { id: "someone", name: "Ada Lovelace" },
              can: { decide: false },
            }),
          }),
        unstarted,
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const request = screen.getByRole("region", { name: "Waiting for approval" });
      expect(request).toHaveTextContent(
        "This kind of run needs a person's approval. They wait for Ada Lovelace to approve them in Iki.",
      );
      expect(request).toHaveTextContent(
        "Approving covers this batch only. The monthly run budget stays as it is.",
      );
    });

    it("says nothing of a run budget when none was involved", async () => {
      onRun(() => run({ ...waiting, approval: approval() }), unstarted);
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      expect(
        screen.getByRole("region", { name: "Waiting for your approval" }),
      ).not.toHaveTextContent("run budget");
    });

    it("says when a run budget covered it", async () => {
      onRun(
        () =>
          run({
            ...waiting,
            status: "queued",
            preauthorisation: "00000000-0000-7000-8000-0000000000d1",
          }),
        unstarted,
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      expect(screen.getByText("Approval").nextElementSibling).toHaveTextContent(
        "Within a monthly run budget a person set in advance, so it started without asking",
      );
    });

    it("says when nobody approved it in time", async () => {
      onRun(
        () => run({ ...waiting, status: "declined", approval: approval({ state: "expired" }) }),
        unstarted,
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      expect(screen.getByText("Expired: nobody approved it in time")).toBeInTheDocument();
      expect(screen.queryByRole("region", { name: /approval/ })).not.toBeInTheDocument();
    });
  });

  describe("whose agent's grant changed after it was requested", () => {
    const revoked = { narrowed: false, at: "2026-03-14T09:30:00Z" };
    const narrowed = { narrowed: true, at: "2026-03-14T09:30:00Z" };
    const ended = {
      status: "succeeded" as const,
      finished_at: "2026-03-14T09:01:00Z",
      via: "mcp",
      client: "Claude (c-81f3)",
      agent: AGENT,
      // The server offers neither once the grant has changed.
      can: { cancel: false, reproduce: false, run_again: false },
    };

    it("says the grant was revoked, that its results stay, and that nothing more starts", async () => {
      onRun(
        () => run({ ...ended, grant_restriction: revoked }),
        () => [attempt({ state: "succeeded" })],
      );
      withLog(
        () => "",
        () => true,
      );
      await renderApp("/runs/RUN-000001/");
      const note = (await screen.findByText("Grant revoked")).closest("[role=status]");
      expect(note).toHaveTextContent(
        `${ME.name}’s grant to Claude was revoked 14 Mar 2026. Its results stay as recorded, under ${ME.name} through Claude. It can’t be retried or reproduced under that grant. To run it again, start a new run.`,
      );
      expect(within(note as HTMLElement).getByText("14 Mar 2026")).toHaveAttribute(
        "datetime",
        revoked.at,
      );
      expect(screen.queryByRole("button", { name: "Reproduce exactly" })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /again/ })).not.toBeInTheDocument();
    });

    it("says a running run finishes under the narrowed grant's person and agent", async () => {
      onRun(
        () =>
          run({
            ...ended,
            status: "running",
            finished_at: null,
            can: { cancel: true, reproduce: false, run_again: false },
            grant_restriction: narrowed,
          }),
        () => [attempt({ state: "running" })],
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const note = (await screen.findByText("Grant narrowed")).closest("[role=status]");
      expect(note).toHaveTextContent(
        `${ME.name}’s grant to Claude was narrowed 14 Mar 2026, so it allows less than when this run was requested. It finishes and records its results under ${ME.name} through Claude. It can’t be retried or reproduced under that grant.`,
      );
      expect(screen.queryByRole("button", { name: "Reproduce exactly" })).not.toBeInTheDocument();
    });

    it("says a queued run doesn't start", async () => {
      onRun(
        () =>
          run({
            ...ended,
            status: "queued",
            started_at: null,
            finished_at: null,
            grant_restriction: revoked,
          }),
        () => [attempt({ state: "queued", worker: null, started_at: null, log_size: 0 })],
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const note = (await screen.findByText("Grant revoked")).closest("[role=status]");
      expect(note).toHaveTextContent(
        "was revoked 14 Mar 2026. It doesn’t start. It can’t be retried or reproduced under that grant.",
      );
    });

    it.each([
      ["between attempts", "queued" as const],
      ["parked", "parked" as const],
    ])("says a run that's %s doesn't start its next attempt", async (_, status) => {
      onRun(
        () => run({ ...ended, status, finished_at: null, grant_restriction: revoked }),
        () => [attempt({ state: "failed" })],
      );
      withLog(() => "");
      await renderApp("/runs/RUN-000001/");
      const note = (await screen.findByText("Grant revoked")).closest("[role=status]");
      expect(note).toHaveTextContent(
        "was revoked 14 Mar 2026. Its next attempt doesn’t start. It can’t be retried",
      );
      expect(note).not.toHaveTextContent("It finishes");
    });

    it("says nothing of the kind when its grant hasn't changed", async () => {
      onRun(
        () => run({ ...ended, grant_restriction: null }),
        () => [attempt({ state: "succeeded" })],
      );
      withLog(
        () => "",
        () => true,
      );
      await renderApp("/runs/RUN-000001/");
      expect(await screen.findByRole("region", { name: "Details" })).toHaveTextContent("Claude");
      expect(screen.queryByText(/^Grant (revoked|narrowed)$/)).not.toBeInTheDocument();
    });
  });

  describe("whose source run's grant changed", () => {
    const source = {
      id: "00000000-0000-7000-8000-0000000000r0",
      hrid: "RUN-000000",
      action: ACTION.name,
    };
    const at = "2026-03-14T09:30:00Z";
    const ended = {
      status: "succeeded" as const,
      finished_at: "2026-03-14T09:01:00Z",
      can: { cancel: false, reproduce: false, run_again: false },
    };
    const reused = { reused: true, reused_from: source };
    const reproduces = { reproduces: source };
    const advice = "To run it again, start a new run.";

    async function show(overrides: Partial<Schemas["RunOut"]>): Promise<void> {
      onRun(
        () => run({ ...ended, ...overrides }),
        () => [attempt({ state: "succeeded" })],
      );
      withLog(
        () => "",
        () => true,
      );
      await renderApp("/runs/RUN-000001/");
      await screen.findByRole("region", { name: "Details" });
    }

    function sourceNote(): HTMLElement {
      const note = screen.getByText("Can’t be reproduced").closest<HTMLElement>("[role=status]");
      if (!note) throw new Error("The note is a status");
      return note;
    }

    it.each([
      ["reused", "revoked", reused, "reused the results of"],
      ["reused", "narrowed", reused, "reused the results of"],
      ["reproduces", "revoked", reproduces, "reproduces"],
      ["reproduces", "narrowed", reproduces, "reproduces"],
    ])("says the run it %s used access that was %s", async (_, how, linked, says) => {
      await show({ ...linked, inherited_grant_restriction: { narrowed: how === "narrowed", at } });
      const note = sourceNote();
      expect(note).toHaveTextContent(
        `Can’t be reproducedThis run ${says} RUN-000000, which used access that was ${how} 14 Mar 2026. ${advice}`,
      );
      expect(within(note).getByRole("link", { name: "RUN-000000" })).toHaveAttribute(
        "href",
        "/runs/RUN-000000/",
      );
      expect(within(note).getByText("14 Mar 2026")).toHaveAttribute("datetime", at);
      expect(screen.queryByText(/^Grant (revoked|narrowed)$/)).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Reproduce exactly" })).not.toBeInTheDocument();
    });

    it("says a reproduction that's queued doesn't start", async () => {
      await show({
        ...reproduces,
        status: "queued",
        started_at: null,
        finished_at: null,
        inherited_grant_restriction: { narrowed: false, at },
      });
      expect(sourceNote()).toHaveTextContent(
        `revoked 14 Mar 2026. This run doesn’t start. ${advice}`,
      );
    });

    it("shows its own grant's note too, and says what to do once", async () => {
      await show({
        ...reproduces,
        via: "mcp",
        client: "Claude (c-81f3)",
        agent: AGENT,
        grant_restriction: { narrowed: true, at: "2026-03-15T09:30:00Z" },
        inherited_grant_restriction: { narrowed: false, at },
      });
      expect(screen.getByText("Grant narrowed").closest("[role=status]")).toHaveTextContent(
        `was narrowed 15 Mar 2026, so it allows less than when this run was requested. Its results stay as recorded, under ${ME.name} through Claude. It can’t be retried or reproduced under that grant. ${advice}`,
      );
      expect(sourceNote()).toHaveTextContent(
        /RUN-000000, which used access that was revoked 14 Mar 2026\.$/,
      );
      expect(screen.getAllByText(/start a new run/)).toHaveLength(1);
    });

    it.each([
      ["the source's grant hasn't changed", reproduces],
      ["the source is hidden", { reused: true, reused_from: null }],
    ])("says nothing of it when %s", async (_, linked) => {
      await show({ ...linked, inherited_grant_restriction: null });
      expect(screen.queryByText("Can’t be reproduced")).not.toBeInTheDocument();
      expect(screen.queryByText(/used access/)).not.toBeInTheDocument();
    });
  });

  it("says when there's no such run", async () => {
    withTypes();
    answer("GET /api/v1/actions", page([ACTION]));
    await renderApp("/runs/RUN-999999/");
    expect(
      screen.getByText("There’s nothing here, or you don’t have access to it."),
    ).toBeInTheDocument();
  });
});

describe("an entity's provenance", () => {
  it("links to the run that set a value", async () => {
    withTypes();
    answer("GET /api/v1/entities/PRT-000001", entity());
    answer("GET /api/v1/entities/PRT-000001/provenance", {
      molecular_weight: revision({
        number: 3,
        kind: "edited",
        via: "run",
        run: { id: RUN_ID, hrid: "RUN-000001", action: "iki/protein.compute_properties" },
      }),
      name: revision({ via: "run", run: null, run_withheld: true }),
      // A registry entry's value (ADR 0115), made through this project by a run.
      sequence: revision({
        number: 1,
        entry: true,
        via: "run",
        run: { id: RUN_ID, hrid: "RUN-000002", action: "iki/protein.import_proteins" },
      }),
    });
    answer("GET /api/v1/entities/PRT-000001/projects", page([]));
    const { user } = await renderApp("/entities/PRT-000001/");
    // Who set each value is on demand, in its history (ADR 0176).
    const weight = await fieldHistory(user, "Molecular weight");
    expect(within(weight).getByRole("link", { name: "RUN-000001" })).toHaveAttribute(
      "href",
      "/runs/RUN-000001/",
    );
    expect(weight).toHaveTextContent(/WhoRosalind FranklinHowby RUN-000001When.+ UTCRevision3/);
    await user.keyboard("{Escape}");
    const name = await fieldHistory(user, "Name");
    expect(within(name).getByText(/by a run in a project you can’t see/)).toBeInTheDocument();
    await user.keyboard("{Escape}");
    const sequence = await fieldHistory(user, "Sequence");
    expect(within(sequence).getByRole("link", { name: "RUN-000002" })).toBeInTheDocument();
    expect(sequence).toHaveTextContent(/Revision1 of its registry entry/);
  });

  it("says when no run is recorded for a value a run set", async () => {
    withTypes();
    answer("GET /api/v1/entities/PRT-000001", entity());
    answer("GET /api/v1/entities/PRT-000001/provenance", {
      name: revision({ via: "run", run: null, run_withheld: false }),
    });
    answer("GET /api/v1/entities/PRT-000001/projects", page([]));
    const { user } = await renderApp("/entities/PRT-000001/");
    const name = await fieldHistory(user, "Name");
    expect(within(name).getByText(/by a run not recorded here/)).toBeInTheDocument();
    expect(within(name).queryByText(/can’t see/)).not.toBeInTheDocument();
  });
});
