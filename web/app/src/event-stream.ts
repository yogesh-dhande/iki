import { useEffect, useRef } from "react";

import { isSignedOut, markSignedOut } from "./api";
import { isLeaving, whileHere } from "./page-reads";

/** How long a hidden tab keeps its stream. */
const HIDDEN_GRACE_MS = 5 * 60_000;
/** Before opening the stream again after the server refused it. */
const REFUSED_RETRY_MS = 30_000;

type EventData = Record<string, unknown>;
type StreamEvents = Readonly<Record<string, (data: EventData) => void>>;

function parse(event: MessageEvent<string>): EventData {
  try {
    const data: unknown = JSON.parse(event.data);
    return data && typeof data === "object" ? (data as EventData) : {};
  } catch {
    return {};
  }
}

/**
 * Keeps a signed-in stream open while the app or one of its pages needs it. Leaving
 * or hiding the page releases its connection; a server refusal retries after a
 * delay. The app stream can check the session before retrying.
 */
export function useEventStream(
  url: string,
  enabled: boolean,
  events: StreamEvents,
  checkSession?: () => Promise<void>,
): void {
  const handlers = useRef({ events, checkSession });
  useEffect(() => {
    handlers.current = { events, checkSession };
  });
  // A string, so a new set of callbacks each render doesn't open the stream again.
  const names = Object.keys(events).sort().join(" ");
  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") return;
    let source: EventSource | undefined;
    let refused: EventSource | undefined;
    let hiddenTimer: ReturnType<typeof setTimeout> | undefined;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;

    const close = () => {
      source?.close();
      source = undefined;
    };

    const open = () => {
      if (source || isSignedOut() || isLeaving()) return;
      clearTimeout(retryTimer);
      refused = undefined;
      const stream = new EventSource(url, { withCredentials: true });
      source = stream;
      for (const name of names.split(" ")) {
        stream.addEventListener(name, (event: MessageEvent<string>) => {
          if (source === stream) handlers.current.events[name]?.(parse(event));
        });
      }
      stream.addEventListener("signed_out", () => {
        if (source !== stream) return;
        close();
        markSignedOut();
      });
      stream.addEventListener("error", () => {
        // CONNECTING: the browser is reconnecting by itself. CLOSED: it gave up.
        if (stream.readyState !== EventSource.CLOSED || source !== stream) return;
        close();
        refused = stream;
        const retry = () => {
          if (refused === stream && !isSignedOut()) {
            retryTimer = setTimeout(open, REFUSED_RETRY_MS * (1 + Math.random() / 2));
          }
        };
        const check = handlers.current.checkSession;
        if (check) void check().then(retry, retry);
        else retry();
      });
    };

    const onVisibility = () => {
      clearTimeout(hiddenTimer);
      if (document.visibilityState === "hidden") {
        hiddenTimer = setTimeout(close, HIDDEN_GRACE_MS);
      } else {
        open();
      }
    };

    const leave = () => {
      refused = undefined;
      clearTimeout(hiddenTimer);
      clearTimeout(retryTimer);
      close();
    };
    const back = () => {
      if (document.visibilityState !== "hidden") open();
    };

    open();
    document.addEventListener("visibilitychange", onVisibility);
    const stopWatching = whileHere(leave, back);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      stopWatching();
      leave();
    };
  }, [url, enabled, names]);
}
