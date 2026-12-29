import { afterEach, beforeEach, describe, expect, expectTypeOf, it, vi } from "vitest";

import { createIkiClient, pages, type Schemas, Unreachable, unwrap } from "./index.js";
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

  it("sends a submission again with the same body and key until Iki answers", async () => {
    const bodies: string[] = [];
    const keys: (string | null)[] = [];
    const answers = [
      unavailable(429, "7"),
      undefined, // the connection fails
      unavailable(502),
      Response.json({ status: 409, code: "in_progress", detail: "Running" }, { status: 409 }),
      Response.json({ id: "team" }, { status: 201 }),
    ];
    const fetch = vi.fn<typeof globalThis.fetch>(async (input) => {
      const request = input as Request;
      keys.push(request.headers.get("Idempotency-Key"));
      bodies.push(await request.text());
      const answer = answers[bodies.length - 1];
      if (!answer) throw new TypeError("offline");
      return answer;
    });
    const client = createIkiClient({ baseUrl, fetch });
    const body = { name: "Lab", description: "" };
    const call = client.POST("/api/v1/teams", { body });
    const start = Date.now();
    await vi.runAllTimersAsync();
    const result = await call;
    expect(Date.now() - start).toBe(7000 + 2000 + 4000 + 8000);
    expect(result.response.status).toBe(201);
    expect(keys[0]).toBeTruthy();
    expect(new Set(keys)).toEqual(new Set([keys[0]]));
    expect(bodies).toEqual(Array(5).fill(JSON.stringify(body)));
  });

  it("gives an unreachable submission's key, to send it again under the same key", async () => {
    const keys: (string | null)[] = [];
    const fetch = vi.fn<typeof globalThis.fetch>((input) => {
      keys.push((input as Request).headers.get("Idempotency-Key"));
      return Promise.reject(new TypeError("offline"));
    });
    const client = createIkiClient({ baseUrl, fetch });
    const body = { name: "Lab", description: "" };
    const call = client.POST("/api/v1/teams", { body }).then(
      () => undefined,
      (e: unknown) => e,
    );
    await vi.runAllTimersAsync();
    const error = await call;
    if (!(error instanceof Unreachable)) throw new Error("It should be unreachable.");
    expect(fetch).toHaveBeenCalledTimes(5);
    expect(error.idempotencyKey).toBe(keys[0]);
    expect(error.message).toContain(`Idempotency-Key ${String(keys[0])}`);
    expect(error.cause).toBeInstanceOf(TypeError);

    fetch.mockResolvedValue(unavailable(503, "61"));
    const header = { "Idempotency-Key": error.idempotencyKey ?? "" };
    const again = await client.POST("/api/v1/teams", { body, params: { header } });
    expect(keys.at(-1)).toBe(keys[0]);
    expect(() => unwrap(again)).toThrow(expect.objectContaining({ idempotencyKey: keys[0] }));
  });

  it.each([
    ["already_exists", 409],
    ["conflict", 409],
    ["idempotency_key_reused", 422],
    ["internal_error", 500],
  ])("leaves a submission's %s to the caller", async (code, status) => {
    const fetch = vi
      .fn<typeof globalThis.fetch>()
      .mockResolvedValue(Response.json({ status, code, detail: "No" }, { status }));
    const client = createIkiClient({ baseUrl, fetch });
    const result = await client.POST("/api/v1/teams", { body: { name: "Lab", description: "" } });
    expect(fetch).toHaveBeenCalledTimes(1);
    const key = (fetch.mock.calls[0]?.[0] as Request).headers.get("Idempotency-Key");
    expect(() => unwrap(result)).toThrow(expect.objectContaining({ code, idempotencyKey: key }));
  });

  it.each(["POST", "PATCH", "PUT", "DELETE"])(
    "never sends a %s without a key again",
    async (method) => {
      const fetch = vi
        .fn<typeof globalThis.fetch>()
        .mockResolvedValueOnce(unavailable(503, "1"))
        .mockRejectedValueOnce(new TypeError("offline"));
      const change = () => new Request(baseUrl, { method, body: "{}" });
      const response = await send(change(), fetch, undefined);
      expect(response.status).toBe(503);
      expect(() => unwrap({ response })).toThrow(
        expect.objectContaining({ idempotencyKey: undefined }),
      );
      await expect(send(change(), fetch, undefined)).rejects.toMatchObject({
        name: "Unreachable",
        idempotencyKey: undefined,
      });
      expect(fetch).toHaveBeenCalledTimes(2);
    },
  );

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

  it("never retries a request the caller cancelled", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(unavailable(429, "7"));
    const client = createIkiClient({ baseUrl, fetch });
    const controller = new AbortController();
    const call = client.GET("/api/v1/me", { signal: controller.signal });
    await vi.advanceTimersByTimeAsync(100);
    controller.abort();
    await expect(call).rejects.toMatchObject({ name: "AbortError" });
    expect(vi.getTimerCount()).toBe(0);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});
