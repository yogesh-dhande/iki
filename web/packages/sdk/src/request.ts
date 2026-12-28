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

/** What a proxy or Iki answers while Iki, or its database, can't be reached. */
const UNAVAILABLE = new Set([502, 503, 504]);

/** The `Idempotency-Key` each answer's submission was sent with (ADR 0432). */
const submissions = new WeakMap<Response, string>();

/** The `Idempotency-Key` the submission `response` answers was sent with, if it had one. */
export function submissionKey(response: Response): string | undefined {
  return submissions.get(response);
}

/** The connection failed, so there's no answer. A change may have reached Iki even so:
 * send it again with its `idempotencyKey` to learn what it made, without making it
 * twice (ADR 0432). The connection's own error is its `cause`. */
export class Unreachable extends Error {
  /** The `Idempotency-Key` the submission was sent with, if it had one. */
  readonly idempotencyKey: string | undefined;

  constructor(request: Request, cause: unknown) {
    const key = request.headers.get("Idempotency-Key") ?? undefined;
    const again = key
      ? ` Send it again with Idempotency-Key ${key} to learn whether Iki made it.`
      : "";
    super(`Could not reach Iki for ${request.method}.${again}`, { cause });
    this.name = "Unreachable";
    this.idempotencyKey = key;
  }
}

async function code(response: Response): Promise<unknown> {
  try {
    return ((await response.clone().json()) as { code?: unknown } | null)?.code;
  } catch {
    return undefined;
  }
}

/** All transient failures spend the same four waits. A single credential
 * renewal can still succeed after the last wait (ADR 0417). A read, and a submission
 * under its `Idempotency-Key`, come to the same however often they're sent, so they also
 * wait out a failed connection, a 502, 503 or 504, and a submission its own
 * `in_progress` (ADR 0432). */
export async function send(
  request: Request,
  transport: typeof globalThis.fetch,
  service: ReturnType<typeof serviceAccount>,
  retry = true,
): Promise<Response> {
  const read = request.method === "GET" || request.method === "HEAD";
  const key = request.headers.get("Idempotency-Key");
  const repeatable = read || key !== null;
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
      // Fetch rejects with a TypeError, and only then, when the network fails.
      if (!(error instanceof TypeError)) throw error;
      if (!repeatable || waits >= budget) throw new Unreachable(request, error);
      await wait(2 ** waits++, request.signal);
      continue;
    }
    if (response.status === 401 && canRenew) {
      await response.body?.cancel();
      rejected = grant;
      renewed = true;
      continue;
    }
    const transient =
      response.status === 429 ||
      (repeatable && UNAVAILABLE.has(response.status)) ||
      // The same submission, still running: its answer comes to the same key.
      (key !== null && response.status === 409 && (await code(response)) === "in_progress");
    const delay = retryAfter(response) ?? 2 ** waits;
    if (!transient || waits >= budget || delay > 60) {
      if (key !== null) submissions.set(response, key);
      return response;
    }
    await response.body?.cancel();
    await wait(Math.max(0.5, delay), request.signal);
    waits++;
  }
}
