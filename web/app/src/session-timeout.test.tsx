/**
 * The warning before the idle timeout signs the person out (ADR 0153): on time, in a
 * dialog that takes focus, and "Stay signed in" a request that counts as activity. The
 * absolute lifetime, which nothing moves, is only said.
 */

import type { Schemas } from "@ikisci/sdk";
import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ACTIVE_WITHIN_MS, BACKGROUND_HEADER, resetActivity } from "./activity";
import { queryClient } from "./api";
import { SignedOut } from "./layout";
import { plan, SessionTimeout, warningLead } from "./session-timeout";
import { answer, calls, ME, problem, type Sent } from "./test-server";

const MINUTE = 60_000;

function session(idleLeft: number, left = 20 * 3600, idle = 15 * 60): Schemas["MeSessionOut"] {
  return { idle_timeout_seconds: idle, idle_ends_in_seconds: idleLeft, ends_in_seconds: left };
}

/** Answers `/me` with the session the server would have after each request: what the page
 * asks for by itself leaves the idle timeout where it was, and anything else moves it. */
function server(idle: number, { left = 20 * 3600 }: { left?: number } = {}) {
  let idleEndsAt = Date.now() + idle * 1000;
  const endsAt = Date.now() + left * 1000;
  answer("GET /api/v1/me", (call: Sent) => {
    if (call.headers.get(BACKGROUND_HEADER) !== "1") idleEndsAt = Date.now() + 15 * MINUTE;
    const secondsTo = (at: number) => Math.max(0, Math.floor((at - Date.now()) / 1000));
    return { ...ME, session: session(secondsTo(idleEndsAt), secondsTo(endsAt)) };
  });
}

function renderTimeout() {
  render(
    <QueryClientProvider client={queryClient}>
      <SignedOut />
      <SessionTimeout />
    </QueryClientProvider>,
  );
}

describe("the idle timeout's warning", () => {
  beforeEach(() => {
    // 15:30 where the browser is, so the times said are known, and nobody has touched the
    // page for a minute.
    vi.useFakeTimers({ shouldAdvanceTime: true, now: new Date(2027, 0, 4, 15, 29) });
    resetActivity();
    vi.advanceTimersByTime(ACTIVE_WITHIN_MS + 1);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows two minutes before, or halfway through a shorter timeout", () => {
    expect(warningLead(15 * 60)).toBe(2 * MINUTE);
    expect(warningLead(60)).toBe(30_000);
    const received = Date.now();
    expect(plan(session(10 * 60), received)).toEqual({
      at: received + 10 * MINUTE,
      say: "nothing",
      next: received + 8 * MINUTE,
    });
    expect(plan(session(100), received).say).toBe("idle");
    // The absolute lifetime comes first: it's said instead, and nothing moves it.
    expect(plan(session(10 * 60, 90), received).say).toBe("limit");
  });

  it("asks before it warns, and then takes focus", async () => {
    server(10 * 60);
    renderTimeout();
    await act(() => vi.advanceTimersByTimeAsync(MINUTE));
    // The person went away: the page asks by itself, and the timeout hasn't moved.
    await act(() => vi.advanceTimersByTimeAsync(7 * MINUTE));
    expect(calls("GET", "/api/v1/me").at(-1)?.headers.get(BACKGROUND_HEADER)).toBe("1");
    const dialog = await screen.findByRole("alertdialog", {
      name: "You’re about to be signed out",
    });
    expect(dialog).toHaveAccessibleDescription(
      "You’ll be signed out at 15:40 unless you stay signed in.",
    );
    expect(screen.getByRole("button", { name: "Stay signed in" })).toHaveFocus();
  });

  it("doesn't warn someone who's using the page", async () => {
    server(10 * 60);
    renderTimeout();
    await act(() => vi.advanceTimersByTimeAsync(7 * MINUTE + 59_000));
    // Typing into a form that's yet to be saved: the page asking then is the person's doing.
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).keyboard("a");
    await act(() => vi.advanceTimersByTimeAsync(2_000));
    expect(calls("GET", "/api/v1/me").at(-1)?.headers.get(BACKGROUND_HEADER)).toBeNull();
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it.each(["{Enter}", "{Escape}"])("stays signed in on %s", async (key) => {
    server(100);
    renderTimeout();
    const stay = await screen.findByRole("button", { name: "Stay signed in" });
    await act(() => vi.advanceTimersByTimeAsync(2 * MINUTE));
    expect(stay).toHaveFocus();
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).keyboard(key);
    // One request, as the person's, and the idle timeout moved.
    await vi.waitFor(() => {
      expect(screen.queryByRole("alertdialog")).toBeNull();
    });
    expect(calls("GET", "/api/v1/me").at(-1)?.headers.get(BACKGROUND_HEADER)).toBeNull();
    expect(queryClient.getQueryData<Schemas["MeOut"]>(["me"])?.session?.idle_ends_in_seconds).toBe(
      15 * 60,
    );
  });

  it("counts a press a screen reader makes without a key or pointer", async () => {
    server(100);
    renderTimeout();
    const stay = await screen.findByRole("button", { name: "Stay signed in" });
    await act(() => vi.advanceTimersByTimeAsync(2 * MINUTE));
    act(() => {
      stay.click();
    });
    await vi.waitFor(() => {
      expect(screen.queryByRole("alertdialog")).toBeNull();
    });
  });

  it("says when the session signs them out, once it has", async () => {
    server(100);
    renderTimeout();
    await screen.findByRole("alertdialog");
    answer("GET /api/v1/me", problem(401, "not_authenticated", "Sign in."));
    await act(() => vi.advanceTimersByTimeAsync(100_000));
    expect(await screen.findByRole("alert")).toHaveTextContent("You’ve been signed out.");
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("only says when the session reaches its time limit", async () => {
    server(15 * 60, { left: 100 });
    renderTimeout();
    expect(await screen.findByRole("status")).toHaveTextContent(
      "You’ll be signed out at 15:31, when this session reaches its time limit.",
    );
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "Stay signed in" })).toBeNull();
  });
});
