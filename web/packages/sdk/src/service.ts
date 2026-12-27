import type { ClientOptions } from "./index.js";

interface Grant {
  bearer: string;
  renewAt: number;
}

function origin(address: string): string {
  const url = new URL(address.includes("://") ? address : `https://${address}`);
  const local =
    ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname) ||
    url.hostname.endsWith(".localhost");
  if (
    (url.protocol !== "https:" && !(local && url.protocol === "http:")) ||
    url.username ||
    url.password ||
    url.pathname !== "/" ||
    url.search ||
    url.hash
  ) {
    throw new Error("Use the HTTPS origin of the Iki deployment as issuer.");
  }
  return url.origin;
}

/** One in-memory grant per client, shared by requests that need it at the same time. */
export function serviceAccount(options: ClientOptions) {
  const runtime = globalThis as {
    location?: unknown;
    process?: { env: Record<string, string | undefined> };
  };
  const explicit = options.clientId !== undefined || options.clientSecret !== undefined;
  const env =
    explicit || runtime.location || options.accessToken || options.csrfToken
      ? undefined
      : runtime.process?.env;
  const id = options.clientId ?? env?.["IKI_CLIENT_ID"];
  const secret = options.clientSecret ?? env?.["IKI_CLIENT_SECRET"];
  if (id === undefined && secret === undefined && options.scopes === undefined && !options.issuer)
    return;
  if (runtime.location || options.accessToken || options.csrfToken || !id || !secret) {
    throw new Error(
      "Client credentials require a server program with both a client ID and secret.",
    );
  }
  const address =
    options.issuer ?? (explicit ? options.baseUrl : (env?.["IKI_ISSUER"] ?? env?.["IKI_URL"]));
  if (!address) throw new Error("Set IKI_ISSUER to the Iki deployment issuing the token.");
  const issuer = origin(address);
  const deployment = options.baseUrl ?? env?.["IKI_URL"];
  if (deployment && origin(deployment) !== issuer) {
    throw new Error("Client credentials can only be used at their issuer.");
  }
  const form = new URLSearchParams({ grant_type: "client_credentials" });
  if (options.scopes !== undefined) {
    if (!options.scopes.length || options.scopes.some((scope) => !scope.trim())) {
      throw new Error("Give one or more client credentials scopes.");
    }
    form.set("scope", options.scopes.join(" "));
  }
  const basic = `Basic ${btoa(`${id}:${secret}`)}`;
  const transport = options.fetch ?? globalThis.fetch;
  let current: Grant | undefined;
  let pending: Promise<Grant> | undefined;

  async function acquire(): Promise<Grant> {
    const start = performance.now();
    const response = await transport(
      new Request(`${issuer}/oauth/token/`, {
        method: "POST",
        headers: { Authorization: basic },
        body: form,
        credentials: "omit",
        redirect: "error",
      }),
    );
    if (response.status !== 200) {
      await response.body?.cancel();
      throw new Error(
        `Iki refused the client credentials (${String(response.status)}). Check the credential and its scopes.`,
      );
    }
    const body = (await response.json().catch(() => null)) as {
      access_token?: unknown;
      expires_in?: unknown;
    } | null;
    const lifetime = Number(body?.expires_in) * 1000;
    if (
      !Number.isFinite(lifetime) ||
      lifetime <= 0 ||
      typeof body?.access_token !== "string" ||
      !body.access_token
    ) {
      throw new Error("Iki returned an invalid client credentials grant.");
    }
    current = {
      bearer: `Bearer ${body.access_token}`,
      renewAt: start + lifetime - Math.min(60_000, lifetime / 10),
    };
    return current;
  }

  function grant(rejected?: Grant) {
    if (current && current !== rejected && performance.now() < current.renewAt) return current;
    current = undefined;
    pending ??= acquire().finally(() => {
      pending = undefined;
    });
    return pending;
  }

  async function send(request: Request) {
    if (new URL(request.url).origin !== issuer) {
      throw new Error("Client credentials can only be used at their issuer.");
    }
    const first = await grant();
    request.headers.set("Authorization", first.bearer);
    // Fetch consumes the body. Keep the same bytes and submission key for one renewal.
    const response = await transport(request.clone());
    if (response.status !== 401) return response;
    await response.body?.cancel();
    request.headers.set("Authorization", (await grant(first)).bearer);
    return transport(request);
  }

  return { issuer, send, transport };
}
