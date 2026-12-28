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

The SDK waits up to four times in total on HTTP 429 and, for GET and
HEAD, on HTTP 503 or a failed connection. It follows `Retry-After` in
seconds with a minimum wait of half a second. Without a delay, the waits
are 1, 2, 4 and 8 seconds. A delay over 60 seconds returns the refusal
immediately. `ApiError.retryAfter` keeps the requested delay. A 401 can
renew a service token once, even after all four waits. Resending a
submission preserves its body and `Idempotency-Key`. To manage the waits
yourself, pass `retry: false` to `createIkiClient`.
