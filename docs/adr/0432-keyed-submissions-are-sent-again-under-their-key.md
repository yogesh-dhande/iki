# 0432. Keyed submissions are sent again under their key

- Status: Accepted
- Date: 2026-12-28
- Amends [0414](0414-a-retried-post-reads-the-resource-it-created.md)
  and [0417](0417-sign-ins-and-retries-for-api-clients.md)

## Context

A create or launch carries an `Idempotency-Key`. Iki records the key with
what the submission made, in the same transaction (ADR 0414). Sending the
same submission under the same key again makes nothing more, and answers
with what it made. So the submission is as safe to repeat as a read.

A submission meets the same transient failures as a read:

- a dropped connection, whether it drops before Iki commits or after;
- a proxy's 502 or 504 while Iki restarts;
- a 503 while the database is unreachable or out of disk space;
- `in_progress` while the first copy of the submission is still running.

Each of these leaves the program unsure whether the work was made. Only
sending it again under its key tells the program what happened.

A database that can't be reached raises the same error class as a
statement timeout or a deadlock. Iki should answer 503 only for an
outage, and that answer should say when to try again.

## Decision

Both SDKs treat a submission with an `Idempotency-Key` as repeatable,
just as they treat GET and HEAD. The key is either the one the SDK adds
to every create and launch, or one the caller sends. A repeatable request
waits and is sent again after any of these:

- a transport failure;
- a 502, 503 or 504.

A keyed submission is also sent again after a 409 `in_progress`. Every
attempt sends the same bytes under the same key.

These waits come from the same allowance as before: four waits of at most
a minute, shared with 429 (ADR 0417). A wait Iki asks for that's longer
than a minute returns the answer at once.

A request without a key is never sent again after anything but 429. This
covers a PATCH, a PUT, a DELETE, and a POST that creates nothing. Iki
refuses a 429 before doing any work, so repeating it is safe. No other
refusal is repeated, including every other 409 and 422
`idempotency_key_reused`.

The key a submission was sent with is part of the error that ends it:

- Python: `iki.Unreachable` and `iki.ApiError` carry `idempotency_key`.
- TypeScript: `ApiError` carries `idempotencyKey`. A failed connection
  throws `Unreachable`, which carries `idempotencyKey` and has the fetch
  error as its `cause`.

A program can send the submission again with that key, later or after a
restart. Iki then makes it at most once.

The API answers a database outage with 503 `unavailable` and
`Retry-After: 10`. Django handles the error across the whole request,
including taking and releasing the write lock. A connection can drop
while releasing that lock after the submission has committed.

These operational errors from the driver identify an outage.

- An error with no SQLSTATE, meaning the server was never reached or the
  connection was lost (including a pool with no connection free in time).
- A connection exception (class 08).
- A server shutting down or starting up (57P01 to 57P03).
- A server with no connections to spare (53300).
- A database out of disk space (53100). The answer tells the caller
  that an administrator can free space.

Any other database error is still a 500. In either case the request's
transaction rolls back along with the key's receipt, or it commits with
the receipt. So sending the request again under its key makes the work
exactly once.

## Consequences

A pipeline rides out a restart, a failover or a dropped connection
without its own retry loop. A lost answer to a create that committed
costs one replay, not a duplicate record or a second draw of stock.

A change without a key still raises at the first outage. Whether it
reached Iki is for the program to find out by reading.
