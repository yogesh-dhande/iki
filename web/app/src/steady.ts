/**
 * What holds still under a press.
 *
 * A press that begins on one control and is let go on another clicks neither: the browser
 * sends the click to what both are in, a card, say. So a page that moves while a press is
 * on loses the press, or gives it to a neighbour. What a page draws late (a confirmation, a
 * form's problems, a count refetched) is drawn as it was when the press began, and
 * afresh in the task after it's let go, so the press's click lands first, on what it was
 * pressed on. The tabs (TabStrip) began this; every late change above a control goes
 * through it.
 *
 * Holding is for a press, not a pause between presses: a confirmation goes where it moves
 * nothing (MessagesProvider), and a form's problems change only when it's sent (useForm).
 */

import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";

const listeners = new Set<() => void>();
const pointers = new Set<number>();
let pressing = false;
let release: ReturnType<typeof setTimeout> | undefined;
let installed = false;

function set(next: boolean) {
  if (pressing === next) return;
  pressing = next;
  for (const listener of listeners) listener();
}

function down(event: PointerEvent) {
  pointers.add(event.pointerId);
  clearTimeout(release);
  set(true);
}

function letGo() {
  clearTimeout(release);
  // In the task after: the click the release makes is sent first, to what was pressed.
  release = setTimeout(() => {
    set(false);
  });
}

function up(event: PointerEvent) {
  pointers.delete(event.pointerId);
  if (!pointers.size) letGo();
}

/** The window lost the pointer (another window, a dialog of the browser's): let go. */
function lost() {
  pointers.clear();
  letGo();
}

function install() {
  if (installed) return;
  installed = true;
  // Captured at the window, so a press is seen before anything it's on handles it.
  window.addEventListener("pointerdown", down, true);
  window.addEventListener("pointerup", up, true);
  window.addEventListener("pointercancel", up, true);
  window.addEventListener("blur", lost);
}

function subscribe(listener: () => void): () => void {
  install();
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Whether a pointer is down now: between a press and its release, not the task after. What
 * a press focuses is focused here, before the release that makes its click. Watched from the
 * first call (or `usePressing`) on.
 */
export function isPointerDown(): boolean {
  install();
  return pointers.size > 0;
}

/** Whether a press is on, anywhere on the page, till the task after it's let go. */
export function usePressing(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => pressing,
    () => false,
  );
}

/**
 * `value` as it was before a press began, while it's on; and while `waiting` (a form being
 * sent, say), as it was before that began. Otherwise `value`.
 *
 * `value` is a prop, a state, a query's data or a memo: one the component holding it doesn't
 * make afresh each time it draws (a filter's result, an object literal), which would never be
 * the one before.
 */
export function useSteady<T>(value: T, waiting = false): T {
  return useKept(value, usePressing() || waiting);
}

/** `value` as it was before `holding` began, while it's on; otherwise `value`. (`value` as
 * for `useSteady`.) */
export function useKept<T>(value: T, holding: boolean): T {
  const [shown, setShown] = useState({ value });
  if (!holding && shown.value !== value) setShown({ value });
  return holding ? shown.value : value;
}

/**
 * A block of the page, `drawn` as it was when a press began on what `onPointerDown` is
 * given to, while that press is on; otherwise `drawn`.
 *
 * For what's drawn afresh each time (elements, which `useSteady` can't keep): it's kept as
 * the press begins, not as it's drawn, and only for a press on what it's given to, so a
 * press elsewhere on the page draws it as it comes. It's let go as `useSteady` is, in the
 * task after the press ends, is cancelled or the window loses it. State a component inside
 * it keeps for itself (a note being typed) still changes as it would.
 */
export function useSteadyBlock(drawn: ReactNode): [shown: ReactNode, onPointerDown: () => void] {
  const pressing = usePressing();
  const [held, hold] = useState<{ drawn: ReactNode } | null>(null);
  if (held && !pressing) hold(null);
  const onPointerDown = () => {
    // The window has heard the press already (it listens first): it's on till it's let go.
    hold((now) => now ?? { drawn });
  };
  return [held && pressing ? held.drawn : drawn, onPointerDown];
}

/**
 * `value` once it has held still for `ms`: what a server is asked about as someone types,
 * once they pause. Till then, the value it last held still at.
 *
 * `value` as for `useSteady`: a string or a state, not an object made afresh each draw,
 * which never holds still.
 */
export function useSettled<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSettled(value);
    }, ms);
    return () => {
      window.clearTimeout(timer);
    };
  }, [value, ms]);
  return settled;
}
