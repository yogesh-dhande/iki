import { act, render, screen } from "@testing-library/react";
import { Suspense } from "react";
import { describe, expect, it, vi } from "vitest";

import { lazyPart } from "./lazy-part";

function Panel({ title }: { title: string }) {
  return <h2>{title}</h2>;
}

describe("a part of a page loaded apart from it", () => {
  it("is drawn with the page, without its fallback, once it's loaded beforehand", async () => {
    const load = vi.fn(() => Promise.resolve(Panel));
    const Part = lazyPart(load, "The panel couldn’t load.");
    await Part.preload();
    render(
      <Suspense fallback={<p>Loading…</p>}>
        <Part title="Batch 12" />
      </Suspense>,
    );
    // Drawn in the same render: React holds a fallback it has shown for at least 300 ms.
    expect(screen.getByRole("heading", { name: "Batch 12" })).toBeInTheDocument();
    expect(screen.queryByText("Loading…")).not.toBeInTheDocument();
    await Part.preload();
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("suspends until it's loaded when it isn't yet", async () => {
    const Part = lazyPart(() => Promise.resolve(Panel), "The panel couldn’t load.");
    render(
      <Suspense fallback={<p>Loading…</p>}>
        <Part title="Batch 12" />
      </Suspense>,
    );
    expect(screen.getByText("Loading…")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Batch 12" })).toBeInTheDocument();
  });

  it("says it couldn't load, with a way to reload, if its file is gone", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const Part = lazyPart<{ title: string }>(
      () => Promise.reject(new Error("Failed to fetch dynamically imported module")),
      "The panel couldn’t load.",
    );
    await act(() => Part.preload());
    render(
      <Suspense fallback={<p>Loading…</p>}>
        <Part title="Batch 12" />
      </Suspense>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("The panel couldn’t load.");
    expect(screen.getByRole("button", { name: "Reload the page" })).toBeInTheDocument();
    warn.mockRestore();
  });
});
