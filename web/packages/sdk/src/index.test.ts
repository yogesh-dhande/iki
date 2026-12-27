import { describe, expect, expectTypeOf, it, vi } from "vitest";

import type { operations } from "./schema.js";
import {
  ApiError,
  createIkiClient,
  encodeName,
  ifMatch,
  ifNoneMatchAny,
  isApiError,
  isPreconditionRequired,
  isProblem,
  isStale,
  type Problem,
  unwrap,
} from "./index.js";

function recorder(body: unknown, status = 200) {
  const requests: Request[] = [];
  const fetch = (input: Request): Promise<Response> => {
    requests.push(input);
    const type = status >= 400 ? "application/problem+json" : "application/json";
    return Promise.resolve(
      new Response(status === 204 ? null : JSON.stringify(body), {
        status,
        headers: { "Content-Type": type },
      }),
    );
  };
  return { requests, fetch: fetch as typeof globalThis.fetch };
}

// Node has no page origin to resolve relative URLs against.
const BASE = "https://iki.test";

const PROBLEM = {
  type: "about:blank",
  title: "Conflict",
  status: 409,
  detail: "A project already has that name.",
  code: "refused",
};

describe("createIkiClient", () => {
  it("selects a key per submission and preserves the caller's key", async () => {
    const { requests, fetch } = recorder({});
    const client = createIkiClient({ baseUrl: BASE, fetch });
    const body = { name: "Team", description: "" };
    await client.POST("/api/v1/teams", { body });
    await client.POST("/api/v1/teams", { body });
    await client.POST("/api/v1/teams", { body, headers: { "Idempotency-Key": "explicit" } });
    await client.GET("/api/v1/teams");
    const keys = requests.map((r) => r.headers.get("Idempotency-Key"));
    expect(keys[0]).toBeTruthy();
    expect(keys[1]).not.toBe(keys[0]);
    expect(keys[2]).toBe("explicit");
    expect(keys[3]).toBeNull();
  });

  it("reports a deprecated operation and preserves its response", async () => {
    const onDeprecated = vi.fn();
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({ items: [] }, { headers: { Deprecation: "@1803859200" } }),
      )
      .mockResolvedValueOnce(Response.json({ items: [] }));
    const client = createIkiClient({ baseUrl: BASE, onDeprecated, fetch });
    expect((await client.GET("/api/v1/projects")).data).toEqual({ items: [] });
    await client.GET("/api/v1/projects");
    expect(onDeprecated).toHaveBeenCalledTimes(1);
    expect(onDeprecated).toHaveBeenCalledWith({
      method: "GET",
      path: "/api/v1/projects",
      deprecation: "@1803859200",
      sunset: null,
      link: null,
    });
  });

  it("sends the CSRF token on unsafe methods only, with the session", async () => {
    const { requests, fetch } = recorder({ items: [], next_cursor: null });
    const iki = createIkiClient({ baseUrl: "https://iki.test", csrfToken: () => "tok", fetch });
    await iki.GET("/api/v1/projects");
    await iki.POST("/api/v1/projects", {
      body: { team: "01a1c33f-ee39-74dc-a04f-4b57bb940194", name: "Atlas", description: "" },
    });
    expect(requests.map((r) => [r.method, r.headers.get("X-CSRFToken")])).toEqual([
      ["GET", null],
      ["POST", "tok"],
    ]);
    expect(requests[0]?.credentials).toBe("same-origin");
    expect(requests[0]?.url).toBe("https://iki.test/api/v1/projects");
  });

  it("sends an access token, and no cookies, for programs", async () => {
    const { requests, fetch } = recorder({});
    const iki = createIkiClient({
      baseUrl: BASE,
      accessToken: () => Promise.resolve("at-123"),
      fetch,
    });
    await iki.GET("/api/v1/me");
    expect(requests[0]?.headers.get("Authorization")).toBe("Bearer at-123");
    expect(requests[0]?.credentials).toBe("omit");
  });

  it("lets the browser enforce its page origin on a signed write", async () => {
    vi.stubGlobal("location", new URL(BASE));
    try {
      const { requests, fetch } = recorder({});
      const iki = createIkiClient({ baseUrl: BASE, csrfToken: () => "test-csrf", fetch });
      await iki.POST("/api/v1/projects", { body: { name: "Atlas", description: "", team: "t" } });
      expect(requests[0]?.headers.get("X-CSRFToken")).toBe("test-csrf");
      expect(requests[0]?.redirect).toBe("follow");
      expect(requests[0]?.mode).toBe("same-origin");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("retains the bearer for one same-origin read redirect", async () => {
    const requests: Request[] = [];
    const fetch = (request: Request) => {
      requests.push(request);
      return Promise.resolve(
        requests.length === 1
          ? Response.redirect("https://IKI.test:443/canonical")
          : Response.json({}),
      );
    };
    const iki = createIkiClient({
      baseUrl: BASE,
      accessToken: () => "test-token",
      fetch: fetch as typeof globalThis.fetch,
    });
    await iki.GET("/api/v1/me");
    expect(requests.map((r) => r.redirect)).toEqual(["manual", "error"]);
    expect(requests[1]?.headers.get("Authorization")).toBe("Bearer test-token");
  });

  it.each(["https://store.test/me", "https://iki.test:8443/me", "http://iki.test/me"])(
    "refuses a program's API redirect to %s",
    async (location) => {
      const fetch = vi.fn(() => Promise.resolve(Response.redirect(location)));
      const iki = createIkiClient({ baseUrl: BASE, accessToken: () => "test-token", fetch });
      await expect(iki.GET("/api/v1/me")).rejects.toThrow("unsafe redirect");
      expect(fetch).toHaveBeenCalledTimes(1);
    },
  );

  it("follows a signed download without Iki headers or cookies", async () => {
    const requests: Request[] = [];
    const fetch = (request: Request) => {
      requests.push(request);
      return Promise.resolve(
        requests.length === 1
          ? Response.redirect("https://store.test/file?sig=test")
          : new Response("contents"),
      );
    };
    const iki = createIkiClient({
      baseUrl: BASE,
      accessToken: () => "test-token",
      fetch: fetch as typeof globalThis.fetch,
    });
    await iki.GET("/api/v1/files/{file_id}/content", {
      params: { path: { file_id: "file" } },
      parseAs: "text",
    });
    expect(requests[1]?.headers.has("Authorization")).toBe(false);
    expect(requests[1]?.credentials).toBe("omit");
    expect(requests[1]?.redirect).toBe("error");
  });

  it("refuses an insecure signed download and honors an explicitly manual redirect", async () => {
    const fetch = vi.fn(() =>
      Promise.resolve(Response.redirect("http://store.test/file?sig=test")),
    );
    const iki = createIkiClient({ baseUrl: BASE, accessToken: () => "test-token", fetch });
    const params = { path: { file_id: "file" } };
    await expect(iki.GET("/api/v1/files/{file_id}/content", { params })).rejects.toThrow(
      "unsafe redirect",
    );
    const { response } = await iki.GET("/api/v1/files/{file_id}/content", {
      params,
      redirect: "manual",
    });
    expect(response.status).toBe(302);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("keeps the / of a name's namespace in its path, and escapes everything else", async () => {
    const { requests, fetch } = recorder({});
    const iki = createIkiClient({ baseUrl: BASE, fetch });
    await iki.GET("/api/v1/entity-types/{name}", {
      params: { path: { name: "iki/protein.Protein" } },
    });
    await iki.GET("/api/v1/actions/{name}", { params: { path: { name: "../runs" } } });
    await iki.GET("/api/v1/entities/{ref}", { params: { path: { ref: "a/b" } } });
    expect(requests.map((r) => r.url)).toEqual([
      `${BASE}/api/v1/entity-types/iki/protein.Protein`,
      `${BASE}/api/v1/actions/..%2Fruns`,
      `${BASE}/api/v1/entities/a%2Fb`,
    ]);
  });

  it("lists your work by project, type and state, each repeated", async () => {
    const { requests, fetch } = recorder({ items: [], next_cursor: null });
    const iki = createIkiClient({ baseUrl: BASE, fetch });
    const project = "01a1c33f-ee39-74dc-a04f-4b57bb940194";
    await iki.GET("/api/v1/me/work-items", {
      params: { query: { project: [project], type: ["a/b.S"], state: ["x", "y"], sort: "due" } },
    });
    expect(requests[0]?.url).toBe(
      `${BASE}/api/v1/me/work-items?project=${project}&type=a%2Fb.S&state=x&state=y&sort=due`,
    );
  });

  it("reads a record's signatures and verifies one (ADR 0126)", async () => {
    const { requests, fetch } = recorder({ valid: true, checks: [] });
    const iki = createIkiClient({ baseUrl: BASE, fetch });
    await iki.GET("/api/v1/entities/{ref}/signatures", {
      params: { path: { ref: "LOT-000001" }, query: { verify: true } },
    });
    const checked = unwrap(
      await iki.GET("/api/v1/signatures/{signature_id}/verification", {
        params: { path: { signature_id: "01a1ee10-0000-7000-8000-000000000001" } },
      }),
    );
    expect(checked.valid).toBe(true);
    expect(requests.map((r) => r.url)).toEqual([
      `${BASE}/api/v1/entities/LOT-000001/signatures?verify=true`,
      `${BASE}/api/v1/signatures/01a1ee10-0000-7000-8000-000000000001/verification`,
    ]);
  });
});

describe("encodeName", () => {
  it("keeps one / between non-empty segments", () => {
    expect(encodeName("iki/protein.Protein")).toBe("iki/protein.Protein");
    expect(encodeName("acme/lab.p q")).toBe("acme/lab.p%20q");
    expect(encodeName("a/b/c")).toBe("a%2Fb%2Fc");
    expect(encodeName("/x")).toBe("%2Fx");
    expect(encodeName("../x")).toBe("..%2Fx");
  });
});

describe("unwrap", () => {
  it("returns the data of a successful response", async () => {
    const { fetch } = recorder({ id: "x" });
    const iki = createIkiClient({ baseUrl: BASE, fetch });
    const me = unwrap(await iki.GET("/api/v1/me"));
    expect(me).toEqual({ id: "x" });
  });

  it("throws the problem as an ApiError", async () => {
    const { fetch } = recorder(PROBLEM, 409);
    const iki = createIkiClient({ baseUrl: BASE, fetch });
    const call = iki.GET("/api/v1/me").then(unwrap);
    await expect(call).rejects.toBeInstanceOf(ApiError);
    await expect(call).rejects.toMatchObject({ status: 409, code: "refused" });
  });

  it("gives what a launch sends outside when it needs consent (ADR 0130)", async () => {
    const consent = {
      api: "acme/hosted_models.foldcloud",
      label: "FoldCloud",
      host: "fold.example.com",
      purpose: "Predicts protein structures.",
      inputs: { protein: ["sequence"] },
      params: [],
      statement: "This sends your data to FoldCloud (fold.example.com): each Protein's sequence.",
    };
    const { requests, fetch } = recorder(
      { ...PROBLEM, code: "consent_required", detail: consent.statement, consent: [consent] },
      409,
    );
    const iki = createIkiClient({ baseUrl: BASE, fetch });
    const body = {
      project: "01a1ee10-0000-7000-8000-000000000001",
      add_to_project: false,
      reason: "",
      reuse: true,
      consent: [],
    };
    const call = iki
      .POST("/api/v1/actions/{name}/runs", {
        params: { path: { name: "acme/hosted_models.predict_structure" } },
        body,
      })
      .then(unwrap);
    await expect(call).rejects.toMatchObject({
      code: "consent_required",
      problem: { consent: [consent] },
    });
    expect(await requests[0]?.json()).toEqual(body);
  });

  it("describes responses that aren't problems", () => {
    const response = new Response("<html>", { status: 502, statusText: "Bad Gateway" });
    expect(() => unwrap({ error: "<html>", response })).toThrow("HTTP 502");
  });
});

describe("isProblem", () => {
  it("narrows the remedy for a broad search", () => {
    const error: unknown = { ...PROBLEM, code: "search_too_broad", narrow_by: "term" };
    if (!isProblem(error, "search_too_broad")) throw new Error("unexpected problem");
    const hint: "project" | "term" = error.narrow_by;
    expect(hint).toBe("term");
  });

  it("recognises problems", () => {
    expect(isProblem(PROBLEM)).toBe(true);
    expect(isProblem({ status: 500 })).toBe(false);
    expect(isProblem(null)).toBe(false);
  });

  it("narrows a problem by its code to the members that code carries (ADR 0290)", () => {
    const ambiguous: unknown = {
      ...PROBLEM,
      code: "scan_ambiguous",
      detail: "Two tubes have this label.",
      candidates: [],
    };
    expect(isProblem(ambiguous, "scan_ambiguous")).toBe(true);
    expect(isProblem(ambiguous, "refused")).toBe(false);
    if (isProblem(ambiguous, "scan_ambiguous")) {
      // Typed: `candidates` is there because the code says so.
      expect(ambiguous.candidates).toEqual([]);
    }
  });

  it("narrows an API error by its problem's code", () => {
    const error: unknown = new ApiError({
      ...PROBLEM,
      code: "guard_refused",
      guard: "release_needs_qc",
    } as Problem);
    expect(isApiError(error)).toBe(true);
    expect(isApiError(error, "refused")).toBe(false);
    expect(isApiError(new Error("409"), "guard_refused")).toBe(false);
    if (isApiError(error, "guard_refused")) expect(error.problem.guard).toBe("release_needs_qc");
  });
});

describe("preconditions", () => {
  it("requires a non-null ETag to change a record", () => {
    type Params = operations["patch_entity"]["parameters"];
    expectTypeOf<Params["header"]>().toEqualTypeOf<{ "If-Match": string }>();
    expectTypeOf<{ path: { ref: string } }>().not.toExtend<Params>();
  });

  it("names the revision a change replaces as a strong ETag", async () => {
    expect(ifMatch(7)).toEqual({ "If-Match": '"7"' });
    expect(ifNoneMatchAny()).toEqual({ "If-None-Match": "*" });
    const { requests, fetch } = recorder({});
    const iki = createIkiClient({ baseUrl: BASE, fetch });
    await iki.PATCH("/api/v1/entities/{ref}", {
      params: { path: { ref: "PLS-1" }, header: ifMatch(3) },
      body: { values: {}, reason: "" },
    });
    expect(requests[0]?.headers.get("If-Match")).toBe('"3"');
  });

  it("refuses a revision that isn't one", () => {
    for (const wrong of [0, -1, 1.5, Number.NaN]) expect(() => ifMatch(wrong)).toThrow(RangeError);
  });

  it("tells a stale change (412) from one that named no revision (428)", () => {
    const of = (status: number, code: "stale" | "precondition_required" | "refused") =>
      new ApiError({ type: "about:blank", title: "", status, detail: "", code } as Problem);
    expect(isStale(of(412, "stale"))).toBe(true);
    expect(isStale(of(428, "precondition_required"))).toBe(false);
    expect(isStale(of(409, "refused"))).toBe(false);
    expect(isPreconditionRequired(of(428, "precondition_required"))).toBe(true);
    expect(isPreconditionRequired(of(412, "stale"))).toBe(false);
    expect(isStale(new Error("412"))).toBe(false);
  });
});

describe("service accounts", () => {
  const account = { issuer: BASE, clientId: "service", clientSecret: "secret" };
  const grant = (token: string) => Response.json({ access_token: token, expires_in: 100 });

  it("shares a grant from the environment and renews before expiry", async () => {
    vi.stubEnv("IKI_CLIENT_ID", account.clientId);
    vi.stubEnv("IKI_CLIENT_SECRET", account.clientSecret);
    vi.stubEnv("IKI_ISSUER", BASE);
    const now = vi.spyOn(performance, "now").mockReturnValue(0);
    try {
      const grants: Request[] = [];
      const sent: Request[] = [];
      const fetch = vi.fn<typeof globalThis.fetch>(async (input) => {
        const request = new Request(input);
        if (request.url === `${BASE}/oauth/token/`) {
          grants.push(request);
          expect(request.headers.get("Authorization")).toBe("Basic c2VydmljZTpzZWNyZXQ=");
          expect(request.redirect).toBe("error");
          expect(request.credentials).toBe("omit");
          expect(await request.text()).toBe("grant_type=client_credentials&scope=read+run");
          return grant(String(grants.length));
        }
        sent.push(request);
        return Response.json({});
      });
      const client = createIkiClient({ fetch, scopes: ["read", "run"] });
      await Promise.all([client.GET("/api/v1/me"), client.GET("/api/v1/me")]);
      now.mockReturnValue(91_000);
      await client.GET("/api/v1/me");
      expect(grants).toHaveLength(2);
      expect(sent.map((request) => request.headers.get("Authorization"))).toEqual([
        "Bearer 1",
        "Bearer 1",
        "Bearer 2",
      ]);
    } finally {
      now.mockRestore();
      vi.unstubAllEnvs();
    }
  });

  it("renews once after a 401 and resends the same submission", async () => {
    const requests: Request[] = [];
    const bodies: string[] = [];
    const fetch = vi.fn<typeof globalThis.fetch>(async (input) => {
      const request = new Request(input);
      if (request.url.endsWith("/oauth/token/")) return grant(requests.length ? "second" : "first");
      requests.push(request);
      bodies.push(await request.text());
      return Response.json({}, { status: 401 });
    });
    const client = createIkiClient({ ...account, fetch });
    const body = { name: "Lab", description: "" };
    const { response } = await client.POST("/api/v1/teams", { body });
    expect(response.status).toBe(401);
    expect(fetch).toHaveBeenCalledTimes(4);
    expect(bodies).toEqual([JSON.stringify(body), JSON.stringify(body)]);
    expect(requests.map((r) => r.headers.get("Authorization"))).toEqual([
      "Bearer first",
      "Bearer second",
    ]);
    const keys = requests.map((r) => r.headers.get("Idempotency-Key"));
    expect(keys[0]).toBeTruthy();
    expect(keys[1]).toBe(keys[0]);
  });

  it("keeps credentials on the issuer and off storage redirects", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(grant("service"))
      .mockResolvedValueOnce(Response.redirect("https://store.test/download"))
      .mockResolvedValueOnce(new Response("contents"));
    const client = createIkiClient({ ...account, fetch });
    await expect(client.GET("/api/v1/me", { baseUrl: "https://other.test" })).rejects.toThrow(
      "issuer",
    );
    expect(fetch).not.toHaveBeenCalled();
    await client.GET("/api/v1/files/{file_id}/content", {
      params: { path: { file_id: "file" } },
      parseAs: "text",
    });
    const storage = fetch.mock.calls[2]?.[0] as Request;
    expect(storage.headers.has("Authorization")).toBe(false);
  });

  it("refuses insecure, incomplete and browser credentials", () => {
    expect(() => createIkiClient({ ...account, issuer: "http://other.test" })).toThrow("HTTPS");
    expect(() => createIkiClient({ ...account, scopes: [] })).toThrow("scope");
    expect(() => createIkiClient({ ...account, clientSecret: "" })).toThrow("secret");
    vi.stubGlobal("location", new URL(BASE));
    try {
      expect(() => createIkiClient(account)).toThrow("server program");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps refused credentials private and can obtain a fresh grant", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ error: "secret" }, { status: 401 }))
      .mockResolvedValueOnce(grant("new"))
      .mockResolvedValueOnce(Response.json({ name: "Pipeline" }));
    const client = createIkiClient({ ...account, fetch });
    await expect(client.GET("/api/v1/me")).rejects.toThrow(
      "Iki refused the client credentials (401). Check the credential and its scopes.",
    );
    expect(unwrap(await client.GET("/api/v1/me"))).toEqual({ name: "Pipeline" });
  });
});

it("keeps the server's retry delay on ApiError", () => {
  const response = Response.json(PROBLEM, { status: 409, headers: { "Retry-After": "37" } });
  expect(() => unwrap({ response, error: PROBLEM })).toThrow(
    expect.objectContaining({ retryAfter: 37, code: "refused" }),
  );
});
