/**
 * The ⌘K palette's dialog when what it shows can't be loaded (a release replaced it, say): it
 * says so and offers a reload, rather than reloading by itself and losing what's being written.
 */

import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { openSearch } from "./search";

afterEach(() => {
  vi.doUnmock("./search-palette-body");
  vi.restoreAllMocks();
});

it("says search couldn't load, and reloads only when asked", async () => {
  vi.resetModules();
  vi.doMock("./search-palette-body", () => {
    throw new Error("Importing a module script failed.");
  });
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  const { SearchPalette } = await import("./search-palette");
  render(<SearchPalette navigate={vi.fn()} />);
  act(openSearch);
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Search couldn’t load.");
  expect(screen.getByRole("button", { name: "Reload the page" })).toBeInTheDocument();
  expect(screen.getByRole("dialog", { name: "Search everything" })).toBeInTheDocument();
  expect(warn).toHaveBeenCalledOnce();
});
