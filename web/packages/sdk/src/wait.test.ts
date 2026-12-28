import { expect, it, vi } from "vitest";

import { createIkiClient, RunFailed, waitForRuns } from "./index.js";

const baseUrl = "https://iki.test";
const batch = { id: "batch", hrid: "BAT-000123" };
const one = { hrid: "RUN-000001", batch };
const two = { hrid: "RUN-000002", batch };
const failed = { ...two, status: "failed", error: { message: "Bad sequence" } };
const page = (items: unknown[], next_cursor: string | null = null) =>
  Response.json({ items, next_cursor });

it("reads a thousand runs in ten pages and keeps duplicates in input order", async () => {
  const runs = Array.from({ length: 1000 }, (_, i) => ({
    hrid: `RUN-${String(i + 1).padStart(6, "0")}`,
    batch,
    status: "succeeded",
  }));
  const fetch = vi.fn<typeof globalThis.fetch>((input) => {
    const { pathname, searchParams } = new URL((input as Request).url);
    expect(pathname).toBe("/api/v1/runs");
    expect(searchParams.get("batch")).toBe(batch.hrid);
    expect(searchParams.get("limit")).toBe("100");
    const offset = Number(searchParams.get("cursor"));
    const end = offset + 100;
    return Promise.resolve(
      page(runs.slice(offset, end), end < runs.length ? `+${String(end)}` : null),
    );
  });
  const client = createIkiClient({ baseUrl, fetch });
  const ordered = runs.toReversed();
  expect(await waitForRuns(client, [one, ...ordered])).toEqual([runs[0], ...ordered]);
  expect(fetch).toHaveBeenCalledTimes(10);
});

it("restarts each sweep, skips finished runs and stops at the last requested run", async () => {
  const single = { hrid: "RUN-000003", status: "succeeded" };
  const another = {
    ...one,
    hrid: "RUN-000004",
    batch: { id: "b", hrid: "BAT-000456" },
    status: "cancelled",
  };
  const finished = { ...one, status: "succeeded" };
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(page([failed], "next+"))
    .mockResolvedValueOnce(page([{ ...one, status: "running" }]))
    .mockResolvedValueOnce(Response.json(single))
    .mockResolvedValueOnce(page([another]))
    .mockResolvedValueOnce(page([finished], "unused"));
  const client = createIkiClient({ baseUrl, fetch });
  const result = await waitForRuns(client, [one, single.hrid, another, one], {
    check: false,
    poll: 0,
  });
  expect(result).toEqual([finished, single, another, finished]);
  expect(fetch.mock.calls.map(([req]) => (req as Request).url.replace(baseUrl, ""))).toEqual([
    "/api/v1/runs?batch=BAT-000123&limit=100",
    "/api/v1/runs?batch=BAT-000123&limit=100&cursor=next%2B",
    "/api/v1/runs/RUN-000003",
    "/api/v1/runs?batch=BAT-000456&limit=100",
    "/api/v1/runs?batch=BAT-000123&limit=100",
  ]);
});

it("reports failed runs and missing references", async () => {
  const client = createIkiClient({ baseUrl, fetch: () => Promise.resolve(page([failed])) });
  await expect(waitForRuns(client, [two])).rejects.toBeInstanceOf(RunFailed);
  await expect(waitForRuns(client, [one])).rejects.toThrow("Missing from batch BAT-000123");
});

it("checks the signal before continuing a page", async () => {
  const stop = new AbortController();
  const fetch = vi.fn<typeof globalThis.fetch>(() => {
    stop.abort(new Error("Deadline reached"));
    return Promise.resolve(page([failed], "next"));
  });
  const client = createIkiClient({ baseUrl, fetch });
  await expect(waitForRuns(client, [one], { signal: stop.signal })).rejects.toThrow(
    "Deadline reached",
  );
  expect(fetch).toHaveBeenCalledTimes(1);
});
