/**
 * A row of tabs that holds still once it can be pressed: a project's and a record's.
 *
 * Which tabs there are, and how wide each is, can wait on reads: a count, the installed
 * types, a plugin's components. Drawn before those answer, a tab moves under the finger as
 * they arrive, and a press ends on its neighbour, or on nothing. So the tabs aren't drawn
 * until `settled`; till then a quiet bar for each tab there's sure to be holds their place.
 */

import type { ReactNode } from "react";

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
  children: ReactNode;
}

/** The tabs wrap onto more lines where they don't fit on one (iki.css), so every tab is in
 * view on a phone. */
export function TabStrip({ label, className, settled, sure, children }: Props) {
  // While a press is on, they're drawn as they were when it began: what changes meanwhile
  // (a count, refetched) is drawn once it's let go, so the press ends on the tab it began on.
  const tabs = useSteady(children);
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
      <nav className={`tabs ${className}`} aria-label={label} hidden={!settled}>
        {tabs}
      </nav>
    </>
  );
}
