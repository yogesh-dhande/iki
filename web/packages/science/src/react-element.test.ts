import { createElement } from "react";
import { createRoot } from "react-dom/client";
import { flushSync } from "react-dom";
import { afterEach, expect, it, vi } from "vitest";

import { ReactElement } from "./react-element.js";

const drawings: string[] = [];

class Drawing extends ReactElement {
  private value = "";
  set data(value: string) {
    this.value = value;
    this.invalidate();
  }
  protected override renderView() {
    const Shown = ({ value }: { value: string }) => {
      drawings.push(value);
      return value;
    };
    return createElement(Shown, { value: this.value });
  }
}
customElements.define("iki-test-drawing", Drawing);

afterEach(() => {
  document.body.replaceChildren();
  drawings.length = 0;
});

it("is drawn after its host's page, not in the same task", async () => {
  const page = document.createElement("div");
  document.body.append(page);
  const root = createRoot(page);
  flushSync(() => {
    root.render(createElement("iki-test-drawing", { data: "first" }));
  });
  // React draws what's urgent in a microtask of the task that committed the host's page.
  await Promise.resolve();
  await Promise.resolve();
  expect(drawings).toEqual([]);
  await vi.waitFor(() => {
    expect(page.textContent).toBe("first");
  });

  // What it's given before it's first drawn is what it shows.
  const next = new Drawing();
  next.data = "old";
  page.append(next);
  next.data = "new";
  await vi.waitFor(() => {
    expect(next.textContent).toBe("new");
  });
  root.unmount();
});
