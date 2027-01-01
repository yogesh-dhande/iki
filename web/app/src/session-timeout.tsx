/**
 * Warns before the session's idle timeout signs the person out, so they can stay signed
 * in (ADR 0153).
 *
 * `GET /me` says how long the session has left, counted from its answer, so the warning
 * comes on time whatever the browser's clock says. Two minutes before the idle timeout
 * (halfway through a shorter one) the page asks again: something the person did meanwhile,
 * here or in another tab, has moved it. If it hasn't, a dialog takes focus and says when
 * they'll be signed out. "Stay signed in" is a request the person makes, so it counts as
 * activity and moves the idle timeout. Nothing moves the session's absolute lifetime: its
 * end is only said, in a notice above the page.
 */

import { ApiError, unwrap, type Schemas } from "@ikisci/sdk";
import { buttonClass } from "@ikisci/ui/button";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useState, useSyncExternalStore } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";

import { noticeInput } from "./activity";
import { iki, isSignedOut, markSignedOut, meQuery, onSignedOutChange, queryClient } from "./api";

/** How long before the idle timeout the warning shows: two minutes, or half of a shorter
 * timeout, which the server moves once a quarter of it has passed. */
export function warningLead(idleTimeoutSeconds: number): number {
  return Math.min(120_000, idleTimeoutSeconds * 500);
}

/** An answer counts as saying the warning's due this much early: timers fire a little
 * early or late, and the server counts in whole seconds. */
const SLACK_MS = 5_000;

/** How long to wait before asking again when Iki didn't answer. */
const RETRY_MS = 30_000;

/** setTimeout's longest delay; a longer wait asks again then. */
const LONGEST_DELAY_MS = 2 ** 31 - 1;

const CLOCK = new Intl.DateTimeFormat("en-GB", { timeStyle: "short" });

interface Plan {
  /** When the session ends, by this browser's clock. */
  at: number;
  /** What's said about it now: nothing yet, the idle warning, or the lifetime's notice. */
  say: "nothing" | "idle" | "limit";
  /** When to ask again. */
  next: number;
}

/** What an answer `received` at that time means for the page. */
export function plan(session: Schemas["MeSessionOut"], received: number): Plan {
  const lead = warningLead(session.idle_timeout_seconds);
  // The absolute lifetime ends first: nothing moves it, so only it matters.
  const limit = session.ends_in_seconds <= session.idle_ends_in_seconds;
  const left = 1000 * (limit ? session.ends_in_seconds : session.idle_ends_in_seconds);
  const at = received + left;
  if (left > lead + SLACK_MS) return { at, say: "nothing", next: at - lead };
  return { at, say: limit ? "limit" : "idle", next: at };
}

/** Asks how long the session has left, and keeps the answer where the app keeps `/me`. A
 * request made while the person uses the page counts as activity, as any does. */
async function ask(): Promise<void> {
  const answer = unwrap(await iki.GET("/api/v1/me"));
  queryClient.setQueryData(meQuery.queryKey, answer);
}

/** Beside the signed-out notice, in both frames: the lifetime's notice there, and the idle
 * warning in a dialog over the page. */
export function SessionTimeout() {
  const me = useQuery(meQuery);
  const signedOut = useSyncExternalStore(onSignedOutChange, isSignedOut);
  const when = useId();
  // How many times in a row Iki didn't answer the page asking: it asks again a little later.
  const [unanswered, setUnanswered] = useState(0);
  const [staying, setStaying] = useState(false);
  const [stayFailed, setStayFailed] = useState(false);
  const session = me.data?.session;
  const shown = session ? plan(session, me.dataUpdatedAt) : null;
  const next = shown?.next;

  useEffect(() => {
    if (next === undefined || signedOut) return;
    const wait = unanswered ? RETRY_MS : Math.max(1_000, next - Date.now());
    const timer = setTimeout(
      () => {
        ask().then(
          () => {
            setUnanswered(0);
          },
          (error: unknown) => {
            if (error instanceof ApiError && error.status === 401) markSignedOut();
            else setUnanswered((n) => n + 1);
          },
        );
      },
      Math.min(wait, LONGEST_DELAY_MS),
    );
    return () => {
      clearTimeout(timer);
    };
  }, [next, unanswered, signedOut]);

  if (!shown || signedOut) return null;
  const time = CLOCK.format(shown.at);

  if (shown.say === "limit") {
    return (
      <div className="alert alert-warning" role="status">
        <p>
          You’ll be signed out at {time}, when this session reaches its time limit. Save what you’re
          working on, then sign in again.
        </p>
      </div>
    );
  }

  const stay = () => {
    // However it was pressed: a screen reader can press a button without a key or pointer
    // event reaching the page.
    noticeInput();
    setStaying(true);
    setStayFailed(false);
    ask().then(
      () => {
        setStaying(false);
      },
      (error: unknown) => {
        setStaying(false);
        if (error instanceof ApiError && error.status === 401) markSignedOut();
        else setStayFailed(true);
      },
    );
  };

  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen={shown.say === "idle"}
      // Escape is the person answering too: they're there, so they stay.
      isDismissable={false}
      onOpenChange={(open) => {
        if (!open && !staying) stay();
      }}
    >
      <Modal className="dialog">
        <Dialog role="alertdialog" className="dialog-body" aria-describedby={when}>
          <Heading slot="title" className="section-title">
            You’re about to be signed out
          </Heading>
          <p id={when}>You’ll be signed out at {time} unless you stay signed in.</p>
          {stayFailed ? (
            <p className="field-error" role="alert">
              Iki didn’t answer. Try again.
            </p>
          ) : null}
          <div className="actions">
            <button
              type="button"
              className={buttonClass("primary")}
              // The one thing to do: focus starts on it, and the dialog's words are read.
              // eslint-disable-next-line jsx-a11y/no-autofocus
              autoFocus
              aria-disabled={staying || undefined}
              onClick={() => {
                if (!staying) stay();
              }}
            >
              Stay signed in
            </button>
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
