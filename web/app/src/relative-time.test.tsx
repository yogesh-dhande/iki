/** Times as people read them, drawn a hundred to a page. */

import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { RelativeTime, Time } from "./ui";

afterEach(() => {
  vi.restoreAllMocks();
});

it("says how long ago, the date after a week, and the exact time on hover", () => {
  const ago = (ms: number) => new Date(Date.now() - ms).toISOString();
  const old = "2025-03-04T09:05:00Z";
  render(
    <>
      <RelativeTime value={ago(5_000)} />
      <RelativeTime value={ago(5 * 60_000)} />
      <RelativeTime value={old} />
      <Time value="2025-06-07T12:00:00Z" />
    </>,
  );
  expect(screen.getByText("just now")).toBeInTheDocument();
  expect(screen.getByText("5 minutes ago")).toBeInTheDocument();
  expect(screen.getByText("4 Mar 2025")).toHaveAttribute(
    "title",
    new Date(old).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" }),
  );
  expect(screen.getByText("7 Jun 2025")).toHaveAttribute("datetime", "2025-06-07T12:00:00Z");
});

it("makes no formatter of its own for each time", () => {
  // Each toLocale…String with options makes one, about 0.1 ms: most of what checking a box
  // took in a table of 100 rows.
  const made = [
    vi.spyOn(Date.prototype, "toLocaleString"),
    vi.spyOn(Date.prototype, "toLocaleDateString"),
    vi.spyOn(Intl, "DateTimeFormat"),
  ];
  render(
    <>
      <RelativeTime value={new Date().toISOString()} />
      <RelativeTime value="2025-03-04T09:05:00Z" />
      <Time value="2025-06-07T12:00:00Z" />
    </>,
  );
  for (const maker of made) expect(maker).not.toHaveBeenCalled();
});
