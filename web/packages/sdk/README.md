# @ikisci/sdk

Use the TypeScript SDK with the matching Iki release. The release number
is `info.version` in `/api/v1/openapi.json`. A client can keep using that
contract on later releases through the end of the first LTS line that
includes a deprecation of a feature it uses.

```sh
npm install @ikisci/sdk
```

For a server program, set `IKI_ISSUER`, `IKI_CLIENT_ID` and
`IKI_CLIENT_SECRET` in the environment. The SDK obtains and renews the
access token. Keep the secret on the server.
[Automate Iki with a service account](../../../docs/guides/automate-iki.md)
shows the scopes, retries, streams and webhook checks a pipeline needs,
with Python programs that use the same endpoints.

```ts
import { createIkiClient, pages, unwrap } from "@ikisci/sdk";

const iki = createIkiClient();
const me = unwrap(await iki.GET("/api/v1/me"));
console.log(me);

for await (const page of pages((cursor) =>
  iki.GET("/api/v1/projects", { params: { query: { member: true, cursor } } }),
)) {
  for (const project of page.items) console.log(project.name);
}
```

`pages` gives the callback `null` for the first page and the exact
`next_cursor` for each later one. Keep the same filters in every call.
Stop the loop at any time to leave the remaining pages unread. Both
`pages` and `unwrap` throw `ApiError` for a refusal.

The SDK waits up to four times in total on HTTP 429. It also waits on
HTTP 502, 503, 504 or a failed connection for GET, HEAD and a submission
with its `Idempotency-Key`. The SDK adds a key to every create and launch,
and Iki makes the work once per key. A keyed submission also waits on 409
`in_progress` while its first copy runs. Resending a submission preserves
its body and key. It follows `Retry-After` in seconds with a minimum wait
of half a second. Without a delay, the waits are 1, 2, 4 and 8 seconds. A
delay over 60 seconds returns the refusal immediately.
`ApiError.retryAfter` keeps the requested delay. A 401 can renew a service
token once, even after all four waits. To manage the waits yourself, pass
`retry: false` to `createIkiClient`.

A change without a key, such as a PATCH, is sent once. Any other refusal,
including every other 409, comes back the first time. A failed connection
throws `Unreachable`, with the fetch error as its `cause`. That error and
`ApiError` both carry `idempotencyKey`, the key the submission was sent
with. To get what it made, or make it, send the same request again within
24 hours under that key:

```ts
const key = error.idempotencyKey; // kept from the ApiError or Unreachable
if (key)
  unwrap(await iki.POST("/api/v1/teams", { body, params: { header: { "Idempotency-Key": key } } }));
```

## Waiting for runs

Pass the runs returned by a batch launch, or a subset, to `waitForRuns`.
Each poll reads up to 100 runs per page per batch. Bare IDs and HRIDs
take individual reads. Results keep the order and duplicates you passed.

```ts
import { waitForRuns, type IkiClient, type Schemas } from "@ikisci/sdk";

async function results(iki: IkiClient, runs: Schemas["RunOut"][]) {
  return waitForRuns(iki, runs, { signal: AbortSignal.timeout(60_000) });
}
```

An unsuccessful run throws `RunFailed` with the result in `error.run`.
Pass `check: false` to inspect every outcome. Aborting stops the wait
and leaves the runs going. The delay between polls grows from one second
to two by default. Set `poll` to choose the maximum delay in seconds.
