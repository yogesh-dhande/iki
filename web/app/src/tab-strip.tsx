/**
 * A row of tabs that holds still once it can be pressed: a project's and a record's.
 *
 * Which tabs there are, and how wide each is, can wait on reads: a count, the installed
 * types, a plugin's components. Drawn before those answer, a tab moves under the finger as
 * they arrive, and a press ends on its neighbour, or on nothing. So the tabs aren't drawn
 * until `settled`; till then a quiet bar for each tab there's sure to be holds their place.
 */

import { useRouterState } from "@tanstack/react-router";
import { useLayoutEffect, useRef, type ReactNode } from "react";

import { useSteady } from "./steady";

interface Props {
  /** The navigation's name: "Project", "Record". */
  label: string;
  /** Its own class, beside `tabs`: `project-tabs`, `record-tabs`. */
  className: string;
  /** Whether every read that decides which tabs there are and their widths has answered,
   * or failed. */
  settled: boolean;
  /** The tabs there's sure to be, for the bars in their place till then. */
  sure: readonly string[];
  /** What a tab's width changes with (its counts, say): when it does, the tab you're on is
   * brought into view again. */
  widths: string;
  children: ReactNode;
}

/** How far to scroll a strip across to bring `tab` into it, the least that does, as
 * scrollIntoView's "nearest" would: none if it's in view, else to the edge it's past. */
function acrossToShow(strip: DOMRect, tab: HTMLElement): number {
  const { left, right } = tab.getBoundingClientRect();
  if (left < strip.left) return left - strip.left;
  if (right > strip.right) return Math.min(right - strip.right, left - strip.left);
  return 0;
}

export function TabStrip({ label, className, settled, sure, widths, children }: Props) {
  const nav = useRef<HTMLElement>(null);
  const path = useRouterState({ select: (state) => state.location.pathname });
  // While a press is on, they're drawn as they were when it began: what changes meanwhile
  // (a count, refetched) is drawn once it's let go, so the press ends on the tab it began on.
  const tabs = useSteady(children);
  const drawnWidths = useSteady(widths);
  // On a phone the tabs scroll across: the one you're on is in view from when they're
  // drawn, and again when a width changes, once that's drawn: not under a press, as a count
  // comes. Before they're painted, so they don't move once they can be pressed. Only the
  // strip scrolls, never the page: the reads it waits on can answer after the reader has
  // scrolled down (to a feature they've shown, say), and scrollIntoView would take them
  // back up to the tabs.
  useLayoutEffect(() => {
    const strip = nav.current;
    const current = strip?.querySelector<HTMLElement>('[aria-current="page"]');
    if (settled && strip && current && strip.scrollWidth > strip.clientWidth) {
      strip.scrollLeft += acrossToShow(strip.getBoundingClientRect(), current);
    }
  }, [path, drawnWidths, settled]);
  return (
    <>
      {settled ? null : (
        <div className={`tabs ${className} tabs-settling`} aria-hidden="true">
          {sure.map((name) => (
            <span key={name} className="tab-settling">
              <span style={{ width: `${String(name.length * 0.6)}em` }} />
            </span>
          ))}
        </div>
      )}
      <nav ref={nav} className={`tabs ${className}`} aria-label={label} hidden={!settled}>
        {tabs}
      </nav>
    </>
  );
}
