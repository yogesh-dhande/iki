import { afterEach, beforeEach, describe, expect, expectTypeOf, it, vi } from "vitest";

import { ApiError, createIkiClient, pages, type Schemas, unwrap } from "./index.js";
import { send } from "./request.js";

const baseUrl = "https://iki.test";
const unavailable = (status: number, delay?: string) =>
  Response.json({}, { status, headers: delay === undefined ? {} : { "Retry-After": delay } });

it("follows opaque cursors lazily, even after an empty page, and keeps the query", async () => {
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json({ items: [], next_cursor: "a+b/=" }))
    .mockResolvedValueOnce(Response.json({ items: [{ name: "Lab" }], next_cursor: null }));
  const client = createIkiClient({ baseUrl, fetch });
  const results = pages((cursor) =>
    client.GET("/api/v1/projects", { params: { query: { member: true, cursor } } }),
  );
  expect(fetch).not.toHaveBeenCalled();
  for await (const page of results) {
    expectTypeOf(page).toEqualTypeOf<Schemas["Page_ProjectOut_"]>();
    expect(fetch).toHaveBeenCalledTimes(page.next_cursor ? 1 : 2);
  }
  expect(
    fetch.mock.calls.map(([req]) => new URL((req as Request).url).searchParams.toString()),
  ).toEqual(["member=true", "member=true&cursor=a%2Bb%2F%3D"]);
});

it("stops without fetching ahead and propagates a refused page", async () => {
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json({ items: [], next_cursor: "next" }))
    .mockResolvedValueOnce(unavailable(429, "61"));
  const client = createIkiClient({ baseUrl, fetch });
  const read = (cursor: string | null) =>
    client.GET("/api/v1/projects", { params: { query: { cursor } } });
  const results = pages(read);
  await results.next();
  await results.return(undefined);
  expect(fetch).toHaveBeenCalledTimes(1);
  await expect(pages(read).next()).rejects.toMatchObject({ status: 429, retryAfter: 61 });
});

describe("one retry budget per API request", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it.each(["GET", "HEAD"])(
    "shares four waits on %s and preserves the final Retry-After",
    async (method) => {
      const fetch = vi
        .fn<typeof globalThis.fetch>()
        .mockRejectedValueOnce(new TypeError("offline"))
        .mockResolvedValueOnce(unavailable(429, "0"))
        .mockResolvedValueOnce(unavailable(503, "invalid"))
        .mockRejectedValueOnce(new TypeError("offline"))
        .mockResolvedValueOnce(unavailable(429, "17"));
      const start = Date.now();
      const call = send(new Request(baseUrl, { method }), fetch, undefined);
      await vi.runAllTimersAsync();
      const response = await call;
      expect(Date.now() - start).toBe(1000 + 500 + 4000 + 8000);
      expect(fetch).toHaveBeenCalledTimes(5);
      expect(() => unwrap({ response })).toThrow(expect.objectContaining({ retryAfter: 17 }));
    },
  );

  it("replays a rate-limited write with the same body and key, and leaves a 503 to the caller", async () => {
    const bodies: string[] = [];
    const keys: (string | null)[] = [];
    const fetch = vi.fn<typeof globalThis.fetch>(async (input) => {
      const request = input as Request;
      keys.push(request.headers.get("Idempotency-Key"));
      bodies.push(await request.text());
      return bodies.length === 1 ? unavailable(429, "7") : unavailable(503, "3");
    });
    const client = createIkiClient({ baseUrl, fetch });
    const body = { name: "Lab", description: "" };
    const call = client.POST("/api/v1/teams", { body });
    const start = Date.now();
    await vi.runAllTimersAsync();
    const result = await call;
    expect(Date.now() - start).toBe(7000);
    expect(keys[0]).toBeTruthy();
    expect(keys).toEqual([keys[0], keys[0]]);
    expect(bodies).toEqual([JSON.stringify(body), JSON.stringify(body)]);
    expect(() => unwrap(result)).toThrow(ApiError);
    expect(result.response.status).toBe(503);
  });

  it("renews once even on the last attempt without resetting the budget", async () => {
    const grant = (token: string) => Response.json({ access_token: token, expires_in: 3600 });
    const fetch = vi
      .fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(grant("first"))
      .mockResolvedValueOnce(unavailable(429, "60"))
      .mockResolvedValueOnce(unavailable(503))
      .mockResolvedValueOnce(unavailable(503))
      .mockResolvedValueOnce(unavailable(503))
      .mockResolvedValueOnce(unavailable(401))
      .mockResolvedValueOnce(grant("second"))
      .mockResolvedValueOnce(unavailable(503));
    const client = createIkiClient({ baseUrl, fetch, clientId: "service", clientSecret: "secret" });
    const start = Date.now();
    const call = client.GET("/api/v1/me");
    await vi.runAllTimersAsync();
    expect((await call).response.status).toBe(503);
    expect(Date.now() - start).toBe(74000);
    expect(fetch).toHaveBeenCalledTimes(8);
  });

  it("never retries a transport failure on a write, or a request the caller cancelled", async () => {
    const fetch = vi
      .fn<typeof globalThis.fetch>()
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockResolvedValueOnce(unavailable(429, "7"));
    const client = createIkiClient({ baseUrl, fetch });
    await expect(
      client.POST("/api/v1/teams", { body: { name: "Lab", description: "" } }),
    ).rejects.toThrow("offline");
    const controller = new AbortController();
    const call = client.GET("/api/v1/me", { signal: controller.signal });
    await vi.advanceTimersByTimeAsync(100);
    controller.abort();
    await expect(call).rejects.toMatchObject({ name: "AbortError" });
    expect(vi.getTimerCount()).toBe(0);
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});
