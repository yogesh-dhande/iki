/**
 * A project's instrument collection rules, against a fake API: how a rule reads and saves
 * from its editor, the list and its statuses, a rule's page with Start, Stop and Dry run,
 * what its dry run found, linking a collected file nothing matched, its changes at the
 * source and editions; and a Compute admin approving a new source.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderApp } from "./entity-fixtures";
import {
  configOf,
  draftErrors,
  draftOf,
  effectiveText,
  NEW_RULE,
  onlyTheDate,
  sourceText,
  type RuleConfig,
} from "./instrument-collection";
import { answer, calls, ME, page, problem, project, signedIn } from "./test-server";

const P = project();
const NOW = new Date().toISOString();
const RULE_ID = "00000000-0000-7000-8000-0000000000r1";
const READER = "00000000-0000-7000-8000-0000000000w1";
const RULES = `/api/v1/projects/${P.id}/collection-rules`;

const CONFIG: RuleConfig = {
  instrument: "Plate reader 12",
  folder: "D:\\Exports\\Plates",
  worker_id: READER,
  label: null,
  enabled: true,
  include: ["**/*.csv"],
  exclude: ["**/qc-*.csv"],
  effective_from: null,
  stable_seconds: 10,
  marker_suffix: null,
  mode: "upload",
  object_prefix: null,
  linking: {
    content_field: "plate_id",
    from_path: null,
    pattern: null,
    entity_type: "iki/core.Plate",
    field: null,
  },
  grouping: { by: "folder", separator: null },
  quiet_seconds: 3600,
};

function rule(overrides: Partial<Schemas["CollectionRuleOut"]> = {}): Schemas["CollectionRuleOut"] {
  return {
    id: RULE_ID,
    project_id: P.id,
    version: 2,
    config: CONFIG,
    configured_by: { id: ME.id, name: "Priya Raman" },
    configured_at: NOW,
    chosen_worker: { id: READER, name: "Reader 12 PC" },
    worker_id: READER,
    worker_name: "Reader 12 PC",
    heartbeat_at: NOW,
    last_collection_at: NOW,
    backlog: 3,
    error: "",
    quiet_notified: false,
    approved_at: NOW,
    started_at: NOW,
    preview_at: NOW,
    effective_from: "2026-11-01T08:00:00Z",
    paused: "",
    status: "online",
    ...overrides,
  };
}

function collected(
  overrides: Partial<Schemas["CollectedFileOut"]> = {},
): Schemas["CollectedFileOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000c1",
    file_id: "00000000-0000-7000-8000-0000000000f1",
    file_name: "Plate-000012.csv",
    original_file_id: null,
    folder: CONFIG.folder,
    relative_path: "2026-11-02/Plate-000012.csv",
    rule_id: RULE_ID,
    rule_version: 2,
    instrument: CONFIG.instrument,
    worker_id: READER,
    worker_name: "Reader 12 PC",
    sha256: "a".repeat(64),
    size: 2048,
    source_created_at: null,
    source_changed_at: null,
    first_seen_at: NOW,
    source_modified_at: "2026-11-02T09:15:00Z",
    observed_at: NOW,
    collected_at: NOW,
    acquisition_id: "00000000-0000-7000-8000-0000000000a1",
    acquisition_key: "2026-11-02",
    original_id: null,
    link: null,
    ...overrides,
  };
}

function onRule(
  shown: Schemas["CollectionRuleOut"],
  {
    files = [collected()],
    flags = [],
    dryRun = [],
  }: {
    files?: Schemas["CollectedFileOut"][];
    flags?: Schemas["CollectionFlagOut"][];
    dryRun?: Schemas["CollectionPreviewEntryOut"][];
  } = {},
) {
  signedIn();
  answer("GET /api/v1/projects", page([P]));
  answer(`GET ${RULES}`, page([shown]));
  answer(`GET ${RULES}/${RULE_ID}`, shown);
  answer(`GET ${RULES}/${RULE_ID}/files`, (r: { query: URLSearchParams }) =>
    page(r.query.get("unmatched") ? files.filter((f) => !f.link) : files),
  );
  answer(`GET ${RULES}/${RULE_ID}/flags`, page(flags));
  answer(`GET ${RULES}/${RULE_ID}/versions`, {
    items: [
      {
        version: 2,
        configured_by_id: ME.id,
        configured_by: shown.configured_by,
        created_at: NOW,
        config: CONFIG,
      },
      {
        version: 1,
        configured_by_id: ME.id,
        configured_by: shown.configured_by,
        created_at: NOW,
        config: { ...CONFIG, folder: "C:\\Old" },
      },
    ],
    next_cursor: null,
  });
  answer(`GET ${RULES}/${RULE_ID}/preview`, {
    ...page(dryRun),
    before: dryRun.length ? 1 : 0,
    on_or_after: dryRun.length ? dryRun.length - 1 : 0,
    effective_from: "2026-11-01T08:00:00Z",
    completed_at: dryRun.length ? NOW : null,
  });
  answer(
    `GET /api/v1/projects/${P.id}/collection-workers`,
    page([
      {
        id: READER,
        name: "Reader 12 PC",
        hostname: "LAB3-PR12",
        labels: ["plates"],
        online: true,
        last_seen_at: NOW,
      },
    ]),
  );
}

function section(name: string) {
  return within(screen.getByRole("region", { name }));
}

describe("a rule as its editor holds it", () => {
  it("reads back what it saved", () => {
    expect(configOf(draftOf(CONFIG))).toEqual(CONFIG);
    const dated = { ...CONFIG, effective_from: "2026-11-01T08:00:00Z" };
    expect(configOf(draftOf(dated)).effective_from).toBe("2026-11-01T08:00:00Z");
    expect(configOf(draftOf({ ...CONFIG, effective_from: "all" })).effective_from).toBe("all");
  });

  it("says what's wrong with each field, by the key the API names", () => {
    const errors = draftErrors({
      ...NEW_RULE,
      folder: "Exports",
      source: "label",
      label: "Plate Readers",
      include: " ",
      link: "record",
      fromPath: "name",
      pattern: "Plate.csv",
      quietMinutes: "0",
    });
    expect(errors).toMatchObject({
      instrument: "Name the instrument.",
      folder: "Enter its full path, such as D:\\Exports or \\\\lab-nas\\plates.",
      label: "Use lowercase letters, digits, dots, dashes and underscores.",
      include: "Enter at least one pattern, such as **/*.csv.",
      linking: "Put {id} once in the pattern, where the ID is, such as Plate-{id}.csv.",
      quiet_seconds: "Enter whole minutes from 1 to 43,200.",
    });
    const fine = draftErrors(draftOf(CONFIG));
    expect(Object.values(fine).filter(Boolean)).toEqual([]);
    expect(draftErrors({ ...draftOf(CONFIG), effective: "from" })["effective_from"]).toBe(
      "Enter the date and time.",
    );
  });

  it("tells a change of date alone from a change of source", () => {
    const draft = draftOf(CONFIG);
    expect(onlyTheDate(CONFIG, { ...draft, effective: "all" })).toBe(true);
    expect(onlyTheDate(CONFIG, { ...draft, folder: "D:\\Exports" })).toBe(false);
  });

  it("names its collector and which files it takes", () => {
    expect(sourceText(rule())).toBe("Reader 12 PC");
    expect(
      sourceText(
        rule({ config: { ...CONFIG, worker_id: null, label: "plates" }, chosen_worker: null }),
      ),
    ).toBe("Any collector labelled “plates”");
    expect(effectiveText(rule({ config: { ...CONFIG, effective_from: "all" } }))).toBe("All files");
    expect(effectiveText(rule({ effective_from: null }))).toBe("When turned on");
    expect(effectiveText(rule())).toMatch(/^When turned on: /);
  });
});

describe("the rules list", () => {
  it("lists each rule's collector, status and heartbeat, for the project's Admins", async () => {
    onRule(rule({ status: "unresponsive", error: "Access is denied." }));
    await renderApp(`/projects/${P.slug}/files/collection/`);
    const list = section("Collection rules");
    const row = await list.findByRole("row", { name: /Plate reader 12/ });
    expect(within(row).getByText("Unresponsive")).toHaveClass("badge-bad");
    expect(row).toHaveTextContent("Reader 12 PC");
    expect(row).toHaveTextContent("3 files");
    expect(row).toHaveTextContent("Access is denied.");
    expect(screen.getByRole("navigation", { name: "Files" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Collection rules" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(list.getByRole("link", { name: "New rule" })).toBeInTheDocument();
  });

  it("isn't there for an Editor", async () => {
    onRule(rule());
    answer("GET /api/v1/projects", page([project({ can: { ...P.can, manage: false } })]));
    await renderApp(`/projects/${P.slug}/files/collection/`);
    expect(
      await screen.findByText("Only the project’s Admins keep its collection rules."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Files" })).toBeNull();
    expect(calls("GET", RULES)).toEqual([]);
  });
});

describe("a rule's page", () => {
  it("stops a rule after asking, and starts it again", async () => {
    onRule(rule());
    answer(`POST ${RULES}/${RULE_ID}/control`, rule({ started_at: null, status: "stopped" }));
    const { user } = await renderApp(`/projects/${P.slug}/files/collection/${RULE_ID}/`);
    const summary = section("Plate reader 12");
    await user.click(summary.getByRole("button", { name: "Stop" }));
    const dialog = screen.getByRole("alertdialog", {
      name: "Stop collecting for Plate reader 12?",
    });
    await user.click(within(dialog).getByRole("button", { name: "Stop" }));
    await screen.findByText("Stopped collecting for Plate reader 12. What it collected stays.");
    expect(calls("POST", `${RULES}/${RULE_ID}/control`)[0]?.body).toEqual({
      version: 2,
      change: "stop",
    });
  });

  it("can't start or run a dry run before a Compute admin approves it, and says so", async () => {
    onRule(
      rule({
        version: 1,
        approved_at: null,
        started_at: null,
        preview_at: null,
        status: "stopped",
      }),
    );
    await renderApp(`/projects/${P.slug}/files/collection/${RULE_ID}/`);
    const start = await screen.findByRole("button", { name: "Start" });
    expect(start).toHaveAttribute("aria-disabled", "true");
    expect(start).toHaveAccessibleDescription("A Compute admin approves the source first.");
    expect(screen.getByRole("button", { name: "Dry run" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(screen.getByText("Waiting for a Compute admin to approve it.")).toBeInTheDocument();
  });

  it("says why a rule imported without its collector is paused, and can't start it", async () => {
    const elsewhere = "00000000-0000-7000-8000-0000000000w9";
    const why =
      "No collection worker here is SPECTRAMAX-PC, which collected for the rule at lab-a: " +
      "register that PC's worker here, then edit the rule to choose it.";
    onRule(
      rule({
        config: { ...CONFIG, worker_id: elsewhere },
        chosen_worker: null,
        worker_id: null,
        worker_name: "",
        heartbeat_at: null,
        approved_at: null,
        started_at: null,
        preview_at: null,
        paused: why,
        status: "paused",
      }),
    );
    await renderApp(`/projects/${P.slug}/files/collection/${RULE_ID}/`);
    const start = await screen.findByRole("button", { name: "Start" });
    expect(start).toHaveAttribute("aria-disabled", "true");
    expect(start).toHaveAccessibleDescription(why);
    expect(screen.getByText("Paused")).toBeInTheDocument();
    expect(screen.getByText("It can’t collect here until an Admin edits it.")).toBeInTheDocument();
    expect(screen.getByText("A collector that isn’t registered here")).toBeInTheDocument();
  });

  it("shows what a dry run found and would link", async () => {
    onRule(rule({ started_at: null, status: "stopped" }), {
      dryRun: [
        {
          id: "e1",
          relative_path: "old/Plate-000001.csv",
          size: 100,
          complete: true,
          modified_at: "2026-10-01T09:00:00Z",
          acquisition: "old",
          entity_id: null,
          run_id: null,
          record: null,
          run: null,
        },
        {
          id: "e2",
          relative_path: "2026-11-02/Plate-000012.csv",
          size: 2048,
          complete: false,
          modified_at: "2026-11-02T09:15:00Z",
          acquisition: "2026-11-02",
          entity_id: "00000000-0000-7000-8000-0000000000e1",
          run_id: null,
          record: {
            id: "00000000-0000-7000-8000-0000000000e1",
            hrid: "PLT-000012",
            type: "iki/core.Plate",
          },
          run: null,
        },
      ],
    });
    const { user } = await renderApp(`/projects/${P.slug}/files/collection/${RULE_ID}/`);
    const dry = section("Dry run");
    expect(await dry.findByRole("status")).toHaveTextContent(
      /1 file on or after .* would be collected; 1 file before it wouldn’t\./,
    );
    const row = dry.getByRole("row", { name: /Plate-000012/ });
    expect(row).toHaveTextContent("Not yet");
    expect(within(row).getByRole("link", { name: "PLT-000012" })).toHaveAttribute(
      "href",
      "/entities/PLT-000012/",
    );
    expect(dry.getByRole("row", { name: /Plate-000001/ })).toHaveTextContent("No match");
    answer(`POST ${RULES}/${RULE_ID}/control`, rule({ started_at: null, preview_at: null }));
    await user.click(screen.getByRole("button", { name: "Dry run" }));
    await waitFor(() => {
      expect(calls("POST", `${RULES}/${RULE_ID}/control`)[0]?.body).toEqual({
        version: 2,
        change: "preview",
      });
    });
  });

  it("links a collected file nothing matched to a record in the project", async () => {
    const PLATE = "00000000-0000-7000-8000-0000000000e1";
    onRule(rule(), {
      files: [
        collected(),
        collected({
          id: "00000000-0000-7000-8000-0000000000c2",
          file_id: "00000000-0000-7000-8000-0000000000f2",
          file_name: "Plate-000013.csv",
          original_file_id: "00000000-0000-7000-8000-0000000000f9",
          link: {
            entity_id: PLATE,
            run_id: null,
            record: { id: PLATE, hrid: "PLT-000013", type: "iki/core.Plate" },
            run: null,
            created_at: NOW,
          },
        }),
      ],
    });
    answer("GET /api/v1/search", {
      q: "PLT",
      groups: [
        {
          kind: "entity",
          label: "Records",
          results: [
            {
              id: PLATE,
              kind: "entity",
              title: "Plate 12",
              hrid: "PLT-000012",
              detail: "Plate",
              projects: [{ id: P.id, name: P.name, slug: P.slug }],
            },
          ],
        },
      ],
      recent: [],
    });
    answer(
      `POST /api/v1/projects/${P.id}/collected-files/00000000-0000-7000-8000-0000000000c1/link`,
      {
        entity_id: PLATE,
        run_id: null,
        created_at: NOW,
      },
    );
    const { user, router } = await renderApp(`/projects/${P.slug}/files/collection/${RULE_ID}/`);
    const files = section("Collected files");
    const later = await files.findByRole("row", { name: /Plate-000013/ });
    expect(later).toHaveTextContent("Later version");
    expect(within(later).getByRole("link", { name: "Original" })).toHaveAttribute(
      "href",
      "/files/00000000-0000-7000-8000-0000000000f9/",
    );
    // Only those nothing links, from the address.
    await user.click(files.getByRole("checkbox", { name: "Unmatched only" }));
    await waitFor(() => {
      expect(files.queryByRole("row", { name: /Plate-000013/ })).toBeNull();
    });
    expect(router.state.location.search).toEqual({ show: "unmatched" });
    await user.click(files.getByRole("button", { name: "Link Plate-000012.csv" }));
    const dialog = screen.getByRole("alertdialog", { name: "Link Plate-000012.csv" });
    await user.type(within(dialog).getByRole("combobox", { name: /Record or run/ }), "PLT");
    await user.click(await within(dialog).findByRole("option", { name: /Plate 12/ }));
    await user.click(within(dialog).getByRole("button", { name: "Link" }));
    await screen.findByText("Linked Plate-000012.csv to PLT-000012.");
    expect(
      calls(
        "POST",
        `/api/v1/projects/${P.id}/collected-files/00000000-0000-7000-8000-0000000000c1/link`,
      )[0]?.body,
    ).toEqual({ entity_id: PLATE });
  });

  it("links a file by hand in a regulated project only with a reason", async () => {
    const PLATE = "00000000-0000-7000-8000-0000000000e1";
    onRule(rule());
    answer("GET /api/v1/projects", page([{ ...P, regulated: true }]));
    answer("GET /api/v1/search", {
      q: "PLT",
      groups: [
        {
          kind: "entity",
          label: "Records",
          results: [
            {
              id: PLATE,
              kind: "entity",
              title: "Plate 12",
              hrid: "PLT-000012",
              detail: "Plate",
              projects: [{ id: P.id, name: P.name, slug: P.slug }],
            },
          ],
        },
      ],
      recent: [],
    });
    const LINK = `/api/v1/projects/${P.id}/collected-files/00000000-0000-7000-8000-0000000000c1/link`;
    answer(`POST ${LINK}`, { entity_id: PLATE, run_id: null, created_at: NOW });
    const { user } = await renderApp(`/projects/${P.slug}/files/collection/${RULE_ID}/`);
    const files = section("Collected files");
    await user.click(await files.findByRole("button", { name: "Link Plate-000012.csv" }));
    const dialog = screen.getByRole("alertdialog", { name: "Link Plate-000012.csv" });
    await user.type(within(dialog).getByRole("combobox", { name: /Record or run/ }), "PLT");
    await user.click(await within(dialog).findByRole("option", { name: /Plate 12/ }));
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await user.click(within(dialog).getByRole("button", { name: "Link" }));
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAccessibleDescription(
      `Give a reason for this change. ${P.name} is regulated, so a link made by hand needs a reason. It’s kept with the link in the audit log.`,
    );
    expect(calls("POST", LINK)).toEqual([]);
    await user.type(reason, "Exported under the plate's old barcode, PLT-12.");
    await user.click(within(dialog).getByRole("button", { name: "Link" }));
    await screen.findByText("Linked Plate-000012.csv to PLT-000012.");
    expect(calls("POST", LINK)[0]?.body).toEqual({
      entity_id: PLATE,
      reason: "Exported under the plate's old barcode, PLT-12.",
    });
  });

  it("shows both checksums of a change at the source, and when it was seen", async () => {
    onRule(rule(), {
      flags: [
        {
          id: "x1",
          relative_path: "2026-11-02/Plate-000012.csv",
          folder: CONFIG.folder,
          rule_version: 2,
          worker_id: READER,
          worker_name: "Reader 12 PC",
          kind: "changed",
          previous_sha256: "a".repeat(64),
          observed_sha256: "b".repeat(64),
          observed_at: "2026-11-03T10:00:00Z",
          created_at: NOW,
        },
      ],
    });
    await renderApp(`/projects/${P.slug}/files/collection/${RULE_ID}/`);
    const row = await section("Changes at the source").findByRole("row", { name: /Plate-000012/ });
    expect(row).toHaveTextContent("Changed");
    expect(row).toHaveTextContent("a".repeat(64));
    expect(row).toHaveTextContent("b".repeat(64));
    expect(section("Editions").getAllByRole("row")).toHaveLength(3);
  });
});

describe("the editor", () => {
  it("makes a rule, and says what's missing first", async () => {
    onRule(rule());
    answer(`POST ${RULES}`, rule({ version: 1, approved_at: null }));
    const { user } = await renderApp(`/projects/${P.slug}/files/collection/new/`);
    await user.click(await screen.findByRole("button", { name: "Make rule" }));
    expect(screen.getByRole("textbox", { name: "Instrument" })).toHaveAccessibleDescription(
      /Name the instrument\./,
    );
    expect(calls("POST", RULES)).toEqual([]);
    await user.type(screen.getByRole("textbox", { name: "Instrument" }), "Plate reader 12");
    await user.selectOptions(screen.getByRole("combobox", { name: "Collector" }), READER);
    await user.type(screen.getByRole("textbox", { name: "Folder" }), "D:\\Exports\\Plates");
    await user.click(screen.getByRole("radio", { name: /All files/ }));
    await user.click(screen.getByRole("button", { name: "Make rule" }));
    await screen.findByText(
      "Made a rule for Plate reader 12. A Compute admin approves its source next.",
    );
    expect(calls("POST", RULES)[0]?.body).toMatchObject({
      instrument: "Plate reader 12",
      worker_id: READER,
      label: null,
      folder: "D:\\Exports\\Plates",
      include: ["**"],
      effective_from: "all",
    });
  });

  it("saves a new edition from the one it opened, and warns that a new source is approved again", async () => {
    onRule(rule());
    answer(
      `PUT ${RULES}/${RULE_ID}`,
      problem(
        409,
        "conflict",
        "The collection rule has changed. Read its current version and try again.",
      ),
    );
    const { user } = await renderApp(`/projects/${P.slug}/files/collection/${RULE_ID}/edit/`);
    const folder = await screen.findByRole("textbox", { name: "Folder" });
    await user.clear(folder);
    await user.type(folder, "D:\\Exports\\Reader12");
    expect(
      screen.getByText(/This changes its source\. A Compute admin approves it again/).parentElement,
    ).toHaveAttribute("role", "status");
    await user.click(screen.getByRole("button", { name: "Save edition" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The collection rule has changed.");
    expect(calls("PUT", `${RULES}/${RULE_ID}`)[0]?.body).toMatchObject({
      version: 2,
      config: { folder: "D:\\Exports\\Reader12" },
    });
  });
});

describe("Compute admins", () => {
  it("approve a waiting rule's source after reading it", async () => {
    signedIn({ can: { ...ME.can, manage_compute: true } });
    answer("GET /api/v1/compute/workers", page([]));
    answer("GET /api/v1/compute/registration-tokens", page([]));
    answer("GET /api/v1/compute/worker-fleet", { approved_self_hosted: 0, max_self_hosted: null });
    answer(
      "GET /api/v1/compute/collection-rules",
      page([
        {
          ...rule({ approved_at: null, started_at: null }),
          project: { id: P.id, name: P.name, slug: P.slug },
        },
      ]),
    );
    answer(`POST ${RULES}/${RULE_ID}/control`, rule());
    const { user } = await renderApp("/admin/compute/workers/");
    const card = section("Collection rules to approve");
    await user.click(
      await card.findByRole("button", { name: "Approve Plate reader 12 in Kinase Atlas" }),
    );
    const dialog = screen.getByRole("alertdialog", { name: "Approve Plate reader 12’s source?" });
    expect(dialog).toHaveTextContent("D:\\Exports\\Plates");
    expect(dialog).toHaveTextContent("Reader 12 PC");
    await user.click(within(dialog).getByRole("button", { name: "Approve" }));
    await screen.findByText(
      "Approved Plate reader 12 in Kinase Atlas. Its collector runs a dry run next.",
    );
    expect(calls("POST", `${RULES}/${RULE_ID}/control`)[0]?.body).toEqual({
      version: 2,
      change: "approve",
    });
  });
});
