import { afterEach, assert, expect, it, vi } from "vitest";
import "./sequence-viewer.js";

afterEach(() => {
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

it("reports the displayed feature and keyboard range independently of any host app", async () => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
  const view = document.createElement("iki-sequence-viewer");
  view.data = {
    title: "Example",
    alphabet: "protein",
    sequence: "MAGK",
    features: [{ type: "misc_feature", name: "Segment", start: 1, end: 3 }],
  };
  let selection: unknown;
  view.addEventListener("selection-change", (e) => {
    selection = (e as CustomEvent<unknown>).detail;
  });
  document.body.append(view);
  await vi.waitFor(() => {
    expect(view.querySelector('[role="application"]')).not.toBeNull();
  });
  const show = view.querySelector<HTMLButtonElement>('button[aria-label="Show Segment"]');
  assert(show);
  show.click();
  await vi.waitFor(() => {
    expect(view.shownFeature?.name).toBe("Segment");
  });
  const bases = view.querySelector('[role="application"]');
  assert(bases);
  bases.dispatchEvent(
    new KeyboardEvent("keydown", { key: "ArrowRight", shiftKey: true, bubbles: true }),
  );
  await vi.waitFor(() => {
    expect(selection).toEqual({ caret: 1, range: [1, 1] });
  });
});

it("shows supplied library results with their provenance and reports the selected feature", async () => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
  const view = document.createElement("iki-sequence-viewer");
  const data = { title: "Example", alphabet: "dna" as const, sequence: "ACGT" };
  view.data = { ...data, library: {} };
  document.body.append(view);
  await vi.waitFor(() => {
    expect(view.textContent).toContain("No library search has run.");
  });

  view.data = { ...data, library: { features: [] } };
  await vi.waitFor(() => {
    expect(view.textContent).toContain("No library features matched.");
  });

  const feature = { type: "misc_feature", name: "Segment", start: 2, end: 3 };
  view.data = {
    ...data,
    features: [{ ...feature, name: "Recorded", start: 1 }],
    library: {
      version: "Demo 1",
      features: [{ ...feature, qualifiers: { source: "Example catalogue" } }],
    },
  };
  await vi.waitFor(() => {
    expect(view.textContent).toContain("Example catalogue");
  });
  const section = [...view.querySelectorAll("section")].find(
    (item) => item.querySelector("h2")?.textContent === "Library features",
  );
  assert(section);
  expect(section.textContent).toContain("Demo 1");
  expect(section.textContent).not.toContain("Recorded");
  const show = section.querySelector<HTMLButtonElement>('button[aria-label="Show Segment"]');
  assert(show);
  show.click();
  await vi.waitFor(() => {
    expect(view.shownFeature).toEqual(feature);
  });
});

it("asks its host to add, edit and remove recorded features, and keeps its place as they change", async () => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
  const view = document.createElement("iki-sequence-viewer");
  const orf = { type: "CDS", name: "orf", start: 2, end: 6, strand: "forward" as const };
  const data = {
    title: "Example",
    alphabet: "dna" as const,
    sequence: "ACGTACGTAC",
    topology: "circular" as const,
    features: [orf],
    library: { features: [{ type: "promoter", name: "Found", start: 7, end: 9 }] },
  };
  view.data = data;
  const asked: unknown[] = [];
  view.addEventListener("feature-edit", (e) => {
    asked.push((e as CustomEvent<unknown>).detail);
  });
  document.body.append(view);
  await vi.waitFor(() => {
    expect(view.querySelector('[role="application"]')).not.toBeNull();
  });
  // Not offered unless its host says the features may be changed.
  expect(view.querySelector("button[data-add-feature]")).toBeNull();
  view.data = { ...data, editable: true };
  const add = await vi.waitFor(() => {
    const found = view.querySelector<HTMLButtonElement>("button[data-add-feature]");
    assert(found);
    return found;
  });

  // Over what's selected.
  const rows = view.querySelector('[role="application"]');
  assert(rows);
  rows.dispatchEvent(
    new KeyboardEvent("keydown", { key: "ArrowRight", shiftKey: true, bubbles: true }),
  );
  await vi.waitFor(() => {
    expect(view.textContent).toContain("Bases 1–1 selected");
  });
  const tools = [...view.querySelectorAll<HTMLButtonElement>(".sequence-copy button")].find(
    (b) => b.textContent === "Add feature",
  );
  assert(tools);
  tools.click();
  add.click();
  view.querySelector<HTMLButtonElement>('button[aria-label="Edit orf"]')?.click();
  view.querySelector<HTMLButtonElement>('button[aria-label="Remove orf"]')?.click();
  expect(asked).toEqual([
    { action: "add", start: 1, end: 1 },
    { action: "add", start: null, end: null },
    { action: "edit", index: 0 },
    { action: "remove", index: 0 },
  ]);
  // Library features are found, not recorded: nothing to edit.
  expect(view.querySelector('button[aria-label="Edit Found"]')).toBeNull();

  // Shown, it's said in words with its editing; renamed by the host, it's still shown, and
  // what was selected stays selected.
  view.querySelector<HTMLButtonElement>('button[aria-label="Show orf"]')?.click();
  await vi.waitFor(() => {
    expect(view.querySelector('[aria-label="Shown feature: orf"]')?.textContent).toContain(
      "orf: CDS, 2..6, forward strand, 5 bp",
    );
  });
  view.data = { ...data, editable: true, features: [{ ...orf, name: "orf1" }] };
  await vi.waitFor(() => {
    expect(view.querySelector('[aria-label="Shown feature: orf1"]')).not.toBeNull();
  });
  expect(view.textContent).toContain("Bases 1–1 selected");
  // Removed, it isn't.
  view.data = { ...data, editable: true, features: [] };
  await vi.waitFor(() => {
    expect(view.querySelector('[aria-label^="Shown feature"]')).toBeNull();
  });
  expect(view.textContent).toContain("It has no features yet.");
});
