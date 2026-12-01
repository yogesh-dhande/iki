/**
 * A change refreshes the views it affects: every write the app makes declares what it
 * refreshes, in one typed map, and the app's client refreshes it, whoever made the write.
 * Then the pairs QC kept meeting: an import ending and the project's counts and lists, an
 * app saved and the dashboard's choices, a hold lifted and the banners of what it held, a
 * run ending and the lists of runs.
 */

import { unwrap } from "@ikisci/sdk";
import { QueryClient, type QueryKey } from "@tanstack/react-query";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { afterRefreshes, iki, queryClient } from "./api";
import { dashboardChoicesQuery, dashboardQuery } from "./apps";
import { entitiesQuery, entityQuery } from "./entities";
import { countsQuery } from "./lists";
import { projectOverviewQuery } from "./project";
import { projectChangesQuery } from "./project-page";
import { REFRESHED_WHEN } from "./refreshed-when";
import { REFRESHES, refreshesOf } from "./refreshes";
import { batchRunsQuery, projectRunsQuery, projectWorkflowRunsQuery } from "./runs";
import { answer, problem } from "./test-server";

const PROJECT = "00000000-0000-7000-8000-0000000000a1";

/** The app's own source files, not its tests. */
function sources(dir = join(process.cwd(), "src")): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sources(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

/** Every write the app's source makes through its client, as "METHOD /path". */
function writesMade(): Map<string, string[]> {
  const made = new Map<string, string[]>();
  for (const file of sources()) {
    const text = readFileSync(file, "utf8");
    for (const found of text.matchAll(/\biki\.(POST|PUT|PATCH|DELETE)\(\s*"([^"]+)"/g)) {
      const write = `${found[1] ?? ""} ${found[2] ?? ""}`;
      made.set(write, [...(made.get(write) ?? []), file.slice(process.cwd().length + 1)]);
    }
  }
  return made;
}

/** Whether refreshing `keys` reads `query` again: TanStack's own matching. */
function refreshes(keys: readonly QueryKey[], query: QueryKey): boolean {
  const client = new QueryClient();
  client.setQueryData(query, "read");
  for (const queryKey of keys) void client.invalidateQueries({ queryKey, refetchType: "none" });
  return client.getQueryState(query)?.isInvalidated ?? false;
}

describe("what each write refreshes", () => {
  it("is declared for every write the app makes", () => {
    const made = writesMade();
    expect(made.size).toBeGreaterThan(100);
    const undeclared = [...made].filter(([write]) => !(write in REFRESHES));
    expect(undeclared, "writes with nothing declared in refreshes.ts").toEqual([]);
  });

  it("names only writes the app makes", () => {
    const made = writesMade();
    expect(Object.keys(REFRESHES).filter((write) => !made.has(write))).toEqual([]);
  });

  it("is refreshed when a write succeeds, and not when it's refused", async () => {
    const counts = countsQuery(PROJECT).queryKey;
    queryClient.setQueryData(counts, { total: 0, types: [] });
    answer("POST /api/v1/entities/PRT-000001/hold/lift", problem(403, "forbidden", "No."));
    await iki.POST("/api/v1/entities/{ref}/hold/lift", {
      params: { path: { ref: "PRT-000001" } },
      body: { reason: "Retested" },
    });
    expect(queryClient.getQueryState(counts)?.isInvalidated).toBe(false);

    answer("POST /api/v1/entities/PRT-000001/hold/lift", {});
    await afterRefreshes(async () =>
      unwrap(
        await iki.POST("/api/v1/entities/{ref}/hold/lift", {
          params: { path: { ref: "PRT-000001" } },
          body: { reason: "Retested" },
        }),
      ),
    );
    expect(queryClient.getQueryState(counts)?.isInvalidated).toBe(true);
  });

  it("is worked out from the path the write named", () => {
    const keys = refreshesOf("POST", "/api/v1/webhooks/{webhook_id}/ping", { webhook_id: "w1" });
    expect(keys).toEqual([["webhooks", "deliveries", "w1"]]);
    expect(refreshesOf("POST", "/api/v1/nothing-declared", {})).toBeUndefined();
  });
});

describe("the views a change refreshes", () => {
  it("include the project's Overview when one of its triggers is turned on or off", () => {
    for (const write of [
      "POST /api/v1/projects/{project_id}/triggers/{name}/enable",
      "POST /api/v1/projects/{project_id}/triggers/{name}/disable",
    ] as const) {
      const keys = REFRESHES[write]({ project_id: PROJECT, name: "record_added" });
      expect(refreshes(keys, projectOverviewQuery(PROJECT).queryKey), write).toBe(true);
      expect(refreshes(keys, projectOverviewQuery("another-project").queryKey), write).toBe(false);
    }
  });

  it("include an app's project's dashboard choices when an app is saved", () => {
    for (const write of ["POST /api/v1/entities", "PATCH /api/v1/entities/{ref}"] as const) {
      const keys = REFRESHES[write]();
      expect(refreshes(keys, dashboardChoicesQuery(PROJECT).queryKey), write).toBe(true);
      expect(refreshes(keys, dashboardQuery(PROJECT).queryKey), write).toBe(true);
    }
  });

  it("include every record's banner when a hold is set, lifted or reviewed", () => {
    // A derived record's banner says whether its source is still on hold (ADR 0321): the
    // derived record is another record than the one the write names.
    for (const write of [
      "POST /api/v1/entities/{ref}/hold",
      "POST /api/v1/entities/{ref}/hold/lift",
      "POST /api/v1/entities/{ref}/holds/{hold_id}/review",
    ] as const) {
      const keys = REFRESHES[write]();
      expect(refreshes(keys, entityQuery("TUB-000042").queryKey), write).toBe(true);
      expect(refreshes(keys, entityQuery("TUB-000042", PROJECT).queryKey), write).toBe(true);
    }
  });

  it("include a project's counts and lists when an import it's watched ends", () => {
    for (const ending of ["import applied", "spreadsheet imported"] as const) {
      const keys = REFRESHED_WHEN[ending]();
      expect(refreshes(keys, countsQuery(PROJECT).queryKey), ending).toBe(true);
      expect(refreshes(keys, countsQuery().queryKey), ending).toBe(true);
      expect(
        refreshes(keys, entitiesQuery({ project: PROJECT, type: "lab.Sample" }).queryKey),
        ending,
      ).toBe(true);
      expect(refreshes(keys, projectChangesQuery(PROJECT, 10).queryKey), ending).toBe(true);
      expect(refreshes(keys, projectRunsQuery(PROJECT, undefined).queryKey), ending).toBe(true);
    }
  });

  it("include the lists of runs when a run, a batch or a workflow run ends", () => {
    const run = REFRESHED_WHEN["run ended"]("RUN-000007");
    for (const [name, keys] of [
      ["run ended", run],
      ["batch ended", REFRESHED_WHEN["batch ended"]()],
      ["workflow run ended", REFRESHED_WHEN["workflow run ended"]()],
    ] as const) {
      expect(refreshes(keys, projectRunsQuery(PROJECT, undefined).queryKey), name).toBe(true);
      expect(refreshes(keys, projectRunsQuery(undefined, "running").queryKey), name).toBe(true);
      expect(refreshes(keys, projectWorkflowRunsQuery(PROJECT, undefined).queryKey), name).toBe(
        true,
      );
      expect(refreshes(keys, batchRunsQuery("BAT-000001").queryKey), name).toBe(true);
      expect(refreshes(keys, countsQuery(PROJECT).queryKey), name).toBe(true);
    }
    // A run ending in a list reads the project's counts again; the list reads itself.
    expect(refreshes(REFRESHED_WHEN["run in a list ended"](), countsQuery(PROJECT).queryKey)).toBe(
      true,
    );
  });

  it("include a run's own attempts and artifacts when it ends", () => {
    const keys = REFRESHED_WHEN["run ended"]("RUN-000007");
    expect(keys).toContainEqual(["runs", "attempts", "RUN-000007"]);
    expect(keys).toContainEqual(["runs", "artifacts", "RUN-000007"]);
  });
});
