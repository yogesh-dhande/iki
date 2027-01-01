# 0153. Only what a person does keeps their session open

- Status: Accepted
- Date: 2026-11-19
- Refines: [0030](0030-tasks-live-updates-and-notifications.md)

## Context

A session ends after a stretch of inactivity, 8 hours by default and often
much less in regulated labs: 21 CFR Part 11 §11.10(d) and EU Annex 11 expect
an unattended workstation to stop being usable. Iki moved the idle timeout
forward on every signed-in request except the notifications stream.

Pages make requests by themselves. They follow runs, batches, workflow runs
and setup builds over event streams that reconnect on their own, poll the
compute dashboard and lists of webhooks, imports and exports, and read again
whatever a live event says changed. A visible page left open, the Compute
page say, kept its session alive until its absolute lifetime, however long
nobody touched it.

## Decision

**Only what the person does is activity.**

- **Event streams are passive.** Every stream view is marked so, and
  opening or reconnecting one never moves the idle timeout.
- **The web app says when it asks by itself.** It notes the person's input
  (pointer, keyboard, wheel and touch) and sends `Iki-Background: 1` on any
  API request made more than a minute after the last. The server leaves
  the idle timeout where it was for those. This covers polls, the reads
  that follow live events, and retries alike, without marking each one.
- **Work the person waits on counts while it runs.** An upload, or a
  bundle being sent for import, keeps them active until it ends, however
  long it takes.
- **Iki's own frames tell the page.** Turning and zooming a structure
  happens in the structure viewer's frame, which the page can't see; the
  frame says so over its message port, at most every 15 seconds.

A request without the header counts as activity, as before: forms and page
loads are always the person's doing, and a client that doesn't know the
header can only keep a session as it would have.

## Consequences

- An unattended tab signs out on time, whatever it polls or follows.
- Someone who reads a long page without touching it for the whole idle
  timeout is signed out. That is what the timeout is for.
- Input inside plugins' component frames isn't seen: they're sandboxed,
  and an untrusted frame mustn't be able to keep a session open. A person
  working only in one for the whole idle timeout is signed out.

## Alternatives considered

- **Marking each automatic request** (polling queries, live-event reads):
  every new poll would need remembering, and one forgotten keeps sessions
  open. Input recency covers them all.
- **A client-side countdown that signs the person out:** the server must
  decide, since a stopped or hidden page wouldn't count down.

## Amendment, 2027-01-01: a warning before the idle timeout

A form someone is filling in makes no request until it's sent, so a person
reading or typing slowly can reach the idle timeout with work unsaved. The web
app now warns them first, and lets them stay.

- **`GET /me` says when the session ends.** Its `session` says how long the
  idle timeout is, and how long until it and the absolute lifetime end, in
  seconds from the answer, so a browser whose clock is wrong still warns on
  time. It's null for a token.
- **The page asks before it warns.** Two minutes before the idle timeout, or
  halfway through one shorter than four minutes, the page asks `GET /me`
  again. Something the person did meanwhile, on this page or in another tab,
  has moved it. The rule above decides whether asking counts: it does only if
  they used the page in the last minute.
- **A deliberate "Stay signed in" is activity.** If the timeout hasn't moved,
  a dialog takes focus and says when they'll be signed out: "You'll be signed
  out at 15:42 unless you stay signed in." Pressing "Stay signed in", or
  Escape, is the person answering, so the one request it makes counts as
  activity however the press was made (a screen reader can press a button
  without a key or pointer event reaching the page). The server moves the idle
  timeout at most once a minute, or once a quarter of a shorter timeout has
  passed, so the press always moves it.
- **Nothing moves the absolute lifetime.** When it comes before the idle
  timeout, a notice above the page says when the session ends, with nothing
  to press.
- An unattended tab still signs out on time: nobody answers the dialog, and
  what the page asks by itself doesn't count.
