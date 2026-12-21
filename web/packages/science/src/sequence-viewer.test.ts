import { afterEach, assert, expect, it, vi } from "vitest";
import "./sequence-viewer.js";
import * as sequence from "./sequence.js";
import * as translation from "./translation.js";

afterEach(() => {
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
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

it("shows each overlay in order, with its source, and reports a feature selected from one", async () => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
  const view = document.createElement("iki-sequence-viewer");
  const data = { title: "Example", alphabet: "dna" as const, sequence: "ACGTACGT" };
  const library = { id: "library_features", label: "Library" };
  const predicted = { id: "predicted", label: "Predicted sites" };
  view.data = { ...data, overlays: [library, { ...predicted, features: null }] };
  document.body.append(view);
  const tables = () =>
    [...view.querySelectorAll<HTMLElement>("section[data-overlay]")].map((section) => ({
      heading: section.querySelector("h2")?.textContent,
      labelled: section.getAttribute("aria-labelledby") === section.querySelector("h2")?.id,
      text: section.textContent,
    }));
  await vi.waitFor(() => {
    expect(tables()).toEqual([
      { heading: "Library", labelled: true, text: "LibraryNone recorded yet." },
      { heading: "Predicted sites", labelled: true, text: "Predicted sitesNone recorded yet." },
    ]);
  });

  view.data = { ...data, overlays: [{ ...library, features: [] }, predicted] };
  await vi.waitFor(() => {
    expect(tables().map((t) => t.text)).toEqual([
      "LibraryNone along this sequence.",
      "Predicted sitesNone recorded yet.",
    ]);
  });

  const feature = { type: "misc_feature", name: "Segment", start: 2, end: 3 };
  view.data = {
    ...data,
    features: [{ ...feature, name: "Recorded", start: 1 }],
    overlays: [
      {
        ...library,
        source: { label: "Library annotated with", value: "Demo 1" },
        features: [{ ...feature, qualifiers: { source: "Example catalogue" } }],
      },
      { ...predicted, features: [{ type: "promoter", name: "Site", start: 5, end: 7 }] },
    ],
  };
  await vi.waitFor(() => {
    expect(view.textContent).toContain("Example catalogue");
  });
  expect(view.textContent).toContain("8 bp · 3 features");
  const [found, sites] = view.querySelectorAll<HTMLElement>("section[data-overlay]");
  assert(found && sites);
  expect(found.textContent).toContain("Library annotated with: Demo 1");
  expect(found.textContent).not.toContain("Recorded");
  expect(found.querySelector("table")?.getAttribute("aria-labelledby")).toBe(
    found.querySelector("h2")?.id,
  );
  // Only a layer whose features say where each came from has a Source column.
  expect(found.querySelector("thead")?.textContent).toContain("Source");
  expect(sites.querySelector("thead")?.textContent).not.toContain("Source");
  expect(sites.textContent).toContain("Site");
  expect(sites.textContent).not.toContain("Segment");
  // Drawn along the rows with the recorded features, each named with its layer.
  expect(
    [...view.querySelectorAll(".sequence-track .feature")].map((f) => f.getAttribute("title")),
  ).toEqual(
    expect.arrayContaining([
      "Recorded (misc_feature, 1..3)",
      "Segment (misc_feature, 2..3) · Library",
      "Site (promoter, 5..7) · Predicted sites",
    ]),
  );
  const show = found.querySelector<HTMLButtonElement>('button[aria-label="Show Segment"]');
  assert(show);
  show.click();
  await vi.waitFor(() => {
    expect(view.shownFeature).toEqual(feature);
  });
  expect(view.querySelector('[aria-label="Shown feature: Segment"]')?.textContent).toContain(
    "· Library",
  );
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
    overlays: [
      {
        id: "library_features",
        label: "Library",
        features: [{ type: "promoter", name: "Found", start: 7, end: 9 }],
      },
    ],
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
  // An overlay's features aren't the sequence's own: nothing to edit.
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

it("reuses selected DNA properties and CDS translations across renders of a revision", async () => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
  const tm = vi.spyOn(sequence, "meltingTemperature");
  const cds = vi.spyOn(translation, "translateFeature");
  const view = document.createElement("iki-sequence-viewer");
  const data = {
    title: "Assay control",
    alphabet: "dna" as const,
    sequence: "ATG" + "GCC".repeat(300) + "TAA",
    features: [{ type: "CDS", start: 1, end: 906, strand: "forward" as const }],
  };
  view.data = data;
  document.body.append(view);

  const right = new KeyboardEvent("keydown", { key: "ArrowRight", shiftKey: true, bubbles: true });
  async function selectBases() {
    await vi.waitFor(() => {
      expect(view.querySelector('[role="application"]')).not.toBeNull();
    });
    const bases = view.querySelector('[role="application"]');
    assert(bases);
    bases.dispatchEvent(right);
    await vi.waitFor(() => {
      expect(view.textContent).toContain("Bases 1–1");
    });
    bases.dispatchEvent(right);
    await vi.waitFor(() => {
      expect(view.textContent).toContain("Bases 1–2");
    });
  }

  function count(spy: typeof tm | typeof cds, name: string, budget: number) {
    expect(
      spy.mock.calls.length,
      `${name} budget ${String(budget)} compute calls; measured ${String(spy.mock.calls.length)}`,
    ).toBe(budget);
  }

  await selectBases();
  count(tm, "DNA melting temperature", 1);
  count(cds, "CDS translation", 1);

  // Switch editor controls while leaving the same live record and selection mounted.
  for (const editable of [true, false, true]) {
    view.data = { ...data, editable };
    await vi.waitFor(() => {
      expect(Boolean(view.querySelector("[data-add-feature]"))).toBe(editable);
    });
  }
  count(tm, "DNA melting temperature", 1);
  count(cds, "CDS translation", 1);

  view.data = { ...data, sequence: "CT" + data.sequence.slice(2) };
  await vi.waitFor(() => {
    expect(view.textContent).not.toContain("Bases 1–2");
  });
  await selectBases();
  count(tm, "DNA melting temperature", 2);
  count(cds, "CDS translation", 2);
});

it("draws its rows once the page around them is laid out, and lays nothing out before", async () => {
  const told: (() => void)[] = [];
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(private readonly tell: () => void) {}
      observe(target: Element) {
        if (target === document.body) told.push(this.tell);
      }
      unobserve() {
        return undefined;
      }
      disconnect() {
        return undefined;
      }
    },
  );
  const measured = vi.spyOn(Element.prototype, "getBoundingClientRect");
  const view = document.createElement("iki-sequence-viewer");
  view.data = { title: "Example", alphabet: "dna", sequence: "ACGT".repeat(60) };
  document.body.append(view);
  await vi.waitFor(() => {
    expect(told).toHaveLength(1);
  });
  expect(view.querySelector('[role="application"]')).not.toBeNull();
  expect(view.querySelectorAll(".sequence-row")).toHaveLength(0);
  expect(measured).not.toHaveBeenCalled();

  told[0]?.();
  await vi.waitFor(() => {
    expect(view.querySelectorAll(".sequence-row").length).toBeGreaterThan(0);
  });
});
