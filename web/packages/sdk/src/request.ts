import type { Grant, serviceAccount } from "./service.js";

export function retryAfter(response: Response): number | undefined {
  const delay = response.headers.get("Retry-After")?.trim();
  return delay && /^\d{1,15}$/.test(delay) ? Number(delay) : undefined;
}

export function wait(seconds: number, signal: AbortSignal): Promise<void> {
  signal.throwIfAborted();
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, seconds * 1000);
    function abort() {
      clearTimeout(timer);
      resolve(); // The loop checks the signal before sending another request.
    }
    signal.addEventListener("abort", abort, { once: true });
  });
}

/** All transient failures spend the same four waits. A single credential
 * renewal can still succeed after the last wait (ADR 0417). */
export async function send(
  request: Request,
  transport: typeof globalThis.fetch,
  service: ReturnType<typeof serviceAccount>,
  retry = true,
): Promise<Response> {
  const read = request.method === "GET" || request.method === "HEAD";
  const budget = retry ? 4 : 0;
  let waits = 0;
  let renewed = false;
  let rejected: Grant | undefined;
  for (;;) {
    request.signal.throwIfAborted();
    const grant = await service?.authorize(request, rejected);
    rejected = undefined;
    if (grant) request.headers.set("Authorization", grant.bearer);

    // Fetch consumes a body. Keep its bytes and the same submission key for a resend.
    const canRenew = grant && !renewed;
    const attempt = request.body && (waits < budget || canRenew) ? request.clone() : request;
    let response: Response;
    try {
      response = await transport(attempt);
    } catch (error) {
      if (!read || waits >= budget || !(error instanceof TypeError)) throw error;
      await wait(2 ** waits++, request.signal);
      continue;
    }
    if (response.status === 401 && canRenew) {
      await response.body?.cancel();
      rejected = grant;
      renewed = true;
      continue;
    }
    const transient = response.status === 429 || (read && response.status === 503);
    const delay = retryAfter(response) ?? 2 ** waits;
    if (!transient || waits >= budget || delay > 60) return response;
    await response.body?.cancel();
    await wait(Math.max(0.5, delay), request.signal);
    waits++;
  }
}
