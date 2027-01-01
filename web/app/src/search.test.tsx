/**
 * Search everything (ADR 0176) against a fake API: the ⌘K palette opens on `iki:search`
 * and the shortcut, asks as typing pauses, shows each kind's results with their projects
 * and links to the full lists, and is driven from the keyboard as a combobox.
 */

import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { queryClient } from "./api";
import { renderApp } from "./entity-fixtures";
import { swatchOf } from "./project-color";
import {
  bindSearchShortcut,
  isSearchShortcut,
  isAppPath,
  openSearch,
  SEARCH_EVENT,
  type SearchAnswer,
  type SearchGroup,
  type SearchResult,
} from "./search";
import { SearchPalette } from "./search-palette";
import { ACTION } from "./run-fixtures";
import { answer, calls, page, project, signedIn } from "./test-server";
import { typeSwatch } from "./type-color";

const KINASE = {
  id: "00000000-0000-7000-8000-0000000000p1",
  name: "Kinase Atlas",
  slug: "kinase-atlas",
};
const ENZYMES = { id: "00000000-0000-7000-8000-0000000000p2", name: "Enzymes", slug: "enzymes" };

function result(overrides: Partial<SearchResult>): SearchResult {
  return {
    kind: "entity",
    id: "00000000-0000-7000-8000-00000000e001",
    hrid: "PRT-000013",
    title: "Lysozyme C",
    detail: "Protein",
    type: "acme/protein.Protein",
    projects: [KINASE],
    href: "/entities/PRT-000013/?project=kinase-atlas",
    query: null,
    ...overrides,
  };
}

function group(
  kind: SearchGroup["kind"],
  results: SearchResult[],
  extra: Partial<SearchGroup> = {},
) {
  const labels = {
    actions: "Actions",
    entities: "Entities",
    requests: "Requests",
    runs: "Runs",
    files: "Files",
    comments: "Comments",
    projects: "Projects",
    saved_views: "Saved views",
    people: "People",
  };
  return {
    kind,
    label: labels[kind],
    total: results.length,
    more_than_total: false,
    href: null,
    results,
    ...extra,
  } satisfies SearchGroup;
}

const LYSOZYME = result({});
const LYSOZYME_B = result({
  id: "00000000-0000-7000-8000-00000000e002",
  hrid: "PRT-000014",
  title: "Lysozyme B",
  projects: [ENZYMES, KINASE],
  href: "/entities/PRT-000014/?project=enzymes",
});
const REQUEST = result({
  kind: "request",
  id: "00000000-0000-7000-8000-00000000e003",
  hrid: "ARQ-000004",
  title: "Lysozyme purity",
  detail: "Assay request",
  href: "/entities/ARQ-000004/",
});
const SAVED = result({
  kind: "saved_view",
  id: "00000000-0000-7000-8000-00000000e004",
  hrid: null,
  title: "Lysozyme work",
  detail: "Shared with the project",
  type: null,
  href: "/saved-searches/00000000-0000-7000-8000-00000000e004/",
  query: { type: "acme/protein.Protein", q: "lysozyme" },
});

function found(q: string, groups: SearchGroup[], extra: Partial<SearchAnswer> = {}): SearchAnswer {
  return { q, groups, searched_entities: true, recent: [], projects_readable: 2, ...extra };
}

const LYS = found("lys", [
  group("entities", [LYSOZYME_B, LYSOZYME], { total: 23, href: "/entities/?q=lys" }),
  group("requests", [REQUEST], { href: "/requests/?q=lys" }),
  group("runs", [], { href: "/runs/?q=lys" }),
  group("projects", [], { href: "/projects/" }),
  group("saved_views", [SAVED]),
  group("people", []),
]);

const RECENT = found("", [], {
  searched_entities: false,
  recent: [
    result({ kind: "run", hrid: "RUN-000031", title: "Compute properties", detail: "Succeeded" }),
  ],
});

function answerSearch() {
  answer("GET /api/v1/search", (sent: { query: URLSearchParams }) => {
    const q = sent.query.get("q") ?? "";
    if (q === "") return RECENT;
    if (sent.query.get("kind") === "requests") {
      return found(q, [group("requests", [REQUEST], { href: "/requests/?q=lys" })]);
    }
    if (q === "ly") {
      return found("ly", [group("projects", []), group("saved_views", [SAVED])], {
        searched_entities: false,
      });
    }
    if (q === "nothing")
      return found(
        q,
        LYS.groups.map((g) => ({ ...g, total: 0, results: [] })),
      );
    return { ...LYS, q };
  });
}

function renderPalette() {
  const navigate = vi.fn<(href: string) => void>();
  render(
    <QueryClientProvider client={queryClient}>
      <button type="button" onClick={openSearch}>
        Search everything
      </button>
      <SearchPalette navigate={navigate} />
    </QueryClientProvider>,
  );
  return { navigate, user: userEvent.setup() };
}

async function opened() {
  return screen.findByRole("combobox", { name: "Search everything you can read" });
}

beforeAll(async () => {
  // jsdom lays nothing out, so it has nothing to scroll into view.
  Element.prototype.scrollIntoView = () => undefined;
  // The palette loads what it shows when it's first opened: compiled here, not in a test's
  // wait for it.
  await import("./search-palette-body");
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("search everything", () => {
  it("opens on iki:search, focused, and shows what you changed or ran lately", async () => {
    answerSearch();
    const { user } = renderPalette();
    await user.click(screen.getByRole("button", { name: "Search everything" }));
    const box = await opened();
    expect(box).toHaveFocus();
    expect(screen.getByRole("dialog", { name: "Search everything" })).toBeInTheDocument();
    const recent = await screen.findByRole("group", { name: "Recently changed or run by you" });
    expect(within(recent).getByRole("option", { name: /RUN-000031/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByText(/never appear, not even as a count/)).toBeInTheDocument();
  });

  it("asks once typing pauses, and groups what it finds by kind with their projects", async () => {
    answerSearch();
    const { user } = renderPalette();
    act(openSearch);
    await user.type(await opened(), "lys");
    const entities = await screen.findByRole("group", { name: "Entities" });
    // One request for the word, not one a letter.
    expect(calls("GET", "/api/v1/search").map((c) => c.query.get("q"))).toEqual(["", "lys"]);
    const options = within(entities).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual([
      expect.stringContaining("PRT-000014Lysozyme BProteinEnzymes +1"),
      expect.stringContaining("PRT-000013Lysozyme CProteinKinase Atlas"),
      "All 23 in Entities →",
    ]);
    // A record in two projects names both, for those who can't see the "+1".
    expect(options[0]).toHaveTextContent(", and Kinase Atlas");
    // Each record's dot is its type's color.
    expect(options[0]?.querySelector(".type-dot")).toHaveAttribute(
      "data-swatch",
      String(typeSwatch("acme/protein.Protein")),
    );
    expect(options[2]).toHaveAttribute("href", "/entities/?q=lys");
    expect(screen.getByRole("group", { name: "Requests" })).toBeInTheDocument();
    // Kinds with nothing found aren't shown, nor their pills.
    expect(screen.queryByRole("group", { name: "Runs" })).not.toBeInTheDocument();
    const kinds = screen.getByRole("group", { name: "Kind" });
    expect(
      within(kinds)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["All25", "Entities23", "Requests1", "Saved views1"]);
    expect(screen.getByText("In all 2 projects you can read")).toBeInTheDocument();
  });

  it("marks each result's project with that project's own swatch", async () => {
    answerSearch();
    const { user } = renderPalette();
    act(openSearch);
    await user.type(await opened(), "lys");
    const entities = await screen.findByRole("group", { name: "Entities" });
    const marks = within(entities)
      .getAllByRole("option")
      .map((o) => o.querySelector(".palette-project-mark")?.getAttribute("data-swatch"));
    // The first project shown is the owner's: Enzymes, then Kinase Atlas.
    expect(marks.slice(0, 2)).toEqual([String(swatchOf(ENZYMES.id)), String(swatchOf(KINASE.id))]);
  });

  it("moves with ↑ and ↓ as a combobox, and opens with ↵", async () => {
    answerSearch();
    const { user, navigate } = renderPalette();
    act(openSearch);
    const box = await opened();
    await user.type(box, "lys");
    await screen.findByRole("group", { name: "Entities" });
    const listbox = screen.getByRole("listbox", { name: "Results for lys" });
    expect(box).toHaveAttribute("aria-controls", listbox.id);
    expect(box).toHaveAttribute("aria-expanded", "true");
    const first = within(listbox).getAllByRole("option")[0];
    expect(box).toHaveAttribute("aria-activedescendant", first?.id);
    await user.keyboard("{ArrowDown}{ArrowDown}");
    const all = within(listbox).getByRole("option", { name: "All 23 in Entities" });
    expect(box).toHaveAttribute("aria-activedescendant", all.id);
    expect(all).toHaveAttribute("aria-selected", "true");
    // Up from the first goes round to the last.
    await user.keyboard("{ArrowUp}{ArrowUp}{ArrowUp}");
    const last = within(listbox).getAllByRole("option").at(-1);
    expect(box).toHaveAttribute("aria-activedescendant", last?.id);
    await user.keyboard("{ArrowDown}{Enter}");
    expect(navigate).toHaveBeenCalledWith("/entities/PRT-000014/?project=enzymes");
    // Opening it closes the palette.
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
  });

  it("opens in a new tab with ⌘↵ or Ctrl+↵, and stays open", async () => {
    answerSearch();
    const opening = vi.spyOn(window, "open").mockReturnValue(null);
    const { user, navigate } = renderPalette();
    act(openSearch);
    await user.type(await opened(), "lys");
    await screen.findByRole("group", { name: "Entities" });
    await user.keyboard("{Meta>}{Enter}{/Meta}");
    await user.keyboard("{ArrowDown}{Control>}{Enter}{/Control}");
    expect(opening.mock.calls).toEqual([
      ["/entities/PRT-000014/?project=enzymes", "_blank", "noopener"],
      ["/entities/PRT-000013/?project=kinase-atlas", "_blank", "noopener"],
    ]);
    expect(navigate).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("narrows to one kind with its pill, asking for that kind alone", async () => {
    answerSearch();
    const { user } = renderPalette();
    act(openSearch);
    await user.type(await opened(), "lys");
    await screen.findByRole("group", { name: "Entities" });
    await user.click(screen.getByRole("button", { name: "Requests1" }));
    await waitFor(() => {
      expect(screen.queryByRole("group", { name: "Entities" })).not.toBeInTheDocument();
    });
    expect(calls("GET", "/api/v1/search").at(-1)?.query.get("kind")).toBe("requests");
    expect(screen.getByRole("button", { name: "Requests1" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    // The other kinds' counts stay, to go back to.
    expect(screen.getByRole("button", { name: "Entities23" })).toBeInTheDocument();
    expect(screen.getByRole("combobox")).toHaveFocus();
  });

  it("says a record with no name of its own by its ID once", async () => {
    const unnamed = result({
      hrid: "SMP-000003",
      title: "SMP-000003",
      detail: "Plain sample",
      type: "iki/samples.PlainSample",
      href: "/entities/SMP-000003/?project=kinase-atlas",
    });
    answer("GET /api/v1/search", (sent: { query: URLSearchParams }) =>
      sent.query.get("q") ? found("SMP-000003", [group("entities", [unnamed])]) : RECENT,
    );
    const { user } = renderPalette();
    act(openSearch);
    await user.type(await opened(), "SMP-000003");
    const entities = await screen.findByRole("group", { name: "Entities" });
    const [option] = within(entities).getAllByRole("option");
    expect(option?.textContent).toMatch(/^SMP-000003Plain sampleKinase Atlas/);
  });

  it("says what short text searches, and when nothing matches", async () => {
    answerSearch();
    const { user } = renderPalette();
    act(openSearch);
    const box = await opened();
    await user.type(box, "ly");
    expect(await screen.findByText(/Type 3 or more characters/)).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Saved views" })).toBeInTheDocument();
    await user.clear(box);
    await user.type(box, "nothing");
    expect(await screen.findByText(/^Nothing you can read matches “nothing”\./)).toHaveTextContent(
      "To find words in a record’s other fields, such as a sample’s notes, open its type’s list " +
        "and filter by that field.",
    );
    expect(box).toHaveAttribute("aria-expanded", "false");
    expect(box).not.toHaveAttribute("aria-activedescendant");
  });

  it("says a search that took too long did, never that nothing matches, and tries again", async () => {
    let asked = 0;
    answer("GET /api/v1/search", (sent: { query: URLSearchParams }) => {
      const q = sent.query.get("q") ?? "";
      if (q === "") return RECENT;
      asked += 1;
      // The first time, every kind ran out of time: no count, nothing found (ADR 0176).
      return asked === 1
        ? found(
            q,
            LYS.groups.map((g) => ({ ...g, total: null, results: [] })),
          )
        : { ...LYS, q };
    });
    const { user } = renderPalette();
    act(openSearch);
    const box = await opened();
    await user.type(box, "lys");
    const again = await screen.findByRole("button", { name: "Try again" });
    expect(again.parentElement).toHaveTextContent("The search took too long. Try again");
    expect(screen.queryByText(/Nothing you can read matches/)).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("The search took too long.");
    await user.click(again);
    expect(await screen.findByRole("option", { name: /PRT-000014/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(box).toHaveFocus();
  });

  it("says when what it shows may not be everything, as one kind ran out of time", async () => {
    answer("GET /api/v1/search", (sent: { query: URLSearchParams }) => {
      const q = sent.query.get("q") ?? "";
      if (q === "") return RECENT;
      return found(q, [
        group("entities", [], { total: null }),
        group("requests", [REQUEST], { href: "/requests/?q=lys" }),
      ]);
    });
    const { user } = renderPalette();
    act(openSearch);
    const box = await opened();
    await user.type(box, "lys");
    expect(await screen.findByRole("option", { name: /ARQ-000004/ })).toBeInTheDocument();
    const again = await screen.findByRole("button", { name: "Try again" });
    expect(again.parentElement).toHaveTextContent(
      "The search took too long, so this may not be everything. Try again",
    );
  });

  it("closes with Esc, putting focus back where it was", async () => {
    answerSearch();
    const { user } = renderPalette();
    const trigger = screen.getByRole("button", { name: "Search everything" });
    await user.click(trigger);
    await opened();
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(trigger).toHaveFocus();
    });
  });

  it("opens a result clicked, and leaves a modified click to the browser", async () => {
    answerSearch();
    const { user, navigate } = renderPalette();
    act(openSearch);
    await user.type(await opened(), "lys");
    const request = await screen.findByRole("option", { name: /ARQ-000004/ });
    expect(request).toHaveAttribute("href", "/entities/ARQ-000004/");
    await user.click(request);
    expect(navigate).toHaveBeenCalledWith("/entities/ARQ-000004/");
  });
});

describe("actions (ADR 0374)", () => {
  const FRAGMENTS = {
    id: "00000000-0000-7000-8000-0000000000p3",
    name: "Fragment Screens",
    slug: "fragment-screens",
  };
  /** A sequence alignment its person may run in Kinase Atlas alone. */
  const ALIGN = result({
    kind: "action",
    id: "acme/protein.align_pair",
    hrid: null,
    title: "Align two proteins",
    detail: "Protein",
    type: null,
    projects: [KINASE],
    href: "/projects/kinase-atlas/runs/new/?action=acme%2Fprotein.align_pair",
  });
  /** A plate analysis they may run in three projects: the palette asks which. */
  const PLATE = result({
    kind: "action",
    id: "iki/plate_assays.fit_dose_response",
    hrid: null,
    title: "Fit dose–response curves",
    detail: "Plate assays",
    type: null,
    projects: [ENZYMES, FRAGMENTS, KINASE],
    href: "",
  });

  function answerActions() {
    answer("GET /api/v1/search", (sent: { query: URLSearchParams }) => {
      const q = sent.query.get("q") ?? "";
      if (q === "") return RECENT;
      return found(q, [
        group("actions", [ALIGN, PLATE]),
        group("entities", [LYSOZYME], { href: `/entities/?q=${q}` }),
      ]);
    });
  }

  async function searched(text: string) {
    answerActions();
    const rendered = renderPalette();
    act(openSearch);
    const box = await opened();
    await rendered.user.type(box, text);
    const actions = await screen.findByRole("group", { name: "Actions" });
    return { ...rendered, box, actions };
  }

  it("lists each with its plugin, first, and where it runs", async () => {
    const { actions } = await searched("fit");
    const options = within(actions).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual([
      expect.stringContaining("Align two proteinsAction · ProteinKinase Atlas"),
      expect.stringContaining("Fit dose–response curvesAction · Plate assays3 projects"),
    ]);
    expect(options[0]).toHaveAttribute("href", ALIGN.href);
    // One that asks for its project first has nowhere to open yet.
    expect(options[1]).not.toHaveAttribute("href");
    // The palette's kinds lead with them.
    const groups = screen.getAllByRole("group").filter((g) => g.className === "palette-group");
    expect(groups.map((g) => g.getAttribute("aria-labelledby"))).toEqual([
      expect.stringMatching(/-actions-title$/),
      expect.stringMatching(/-entities-title$/),
    ]);
  });

  it("opens the run form in the one project it runs in", async () => {
    const { user, navigate } = await searched("align");
    await user.keyboard("{Enter}");
    expect(navigate).toHaveBeenCalledWith(
      "/projects/kinase-atlas/runs/new/?action=acme%2Fprotein.align_pair",
    );
  });

  it("asks which project when more than one would do, offering only those", async () => {
    const { user, box, navigate } = await searched("fit");
    await user.keyboard("{ArrowDown}{Enter}");
    expect(navigate).not.toHaveBeenCalled();
    const where = screen.getByRole("listbox", {
      name: "Projects to run Fit dose–response curves in",
    });
    expect(box).toHaveAccessibleName("Choose a project to run Fit dose–response curves in");
    expect(box).toHaveValue("");
    expect(box).toHaveFocus();
    const options = within(where).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual([
      "Enzymes↵",
      "Fragment Screens",
      "Kinase Atlas",
    ]);
    expect(box).toHaveAttribute("aria-activedescendant", options[0]?.id);
    expect(options[1]).toHaveAttribute(
      "href",
      "/projects/fragment-screens/runs/new/?action=iki%2Fplate_assays.fit_dose_response",
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Choose a project to run Fit dose–response curves in: 3 projects. Esc goes back.",
    );
    // The other results are gone while it asks, and nothing new was searched for.
    expect(screen.queryByRole("group", { name: "Entities" })).not.toBeInTheDocument();
    expect(calls("GET", "/api/v1/search").map((c) => c.query.get("q"))).toEqual(["", "fit"]);
    // Typing narrows the projects, and ↵ runs it in the one chosen.
    await user.type(box, "screen");
    expect(
      within(where)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Fragment Screens↵"]);
    expect(screen.getByRole("status")).toHaveTextContent("1 project match screen");
    await user.keyboard("{Enter}");
    expect(navigate).toHaveBeenCalledWith(
      "/projects/fragment-screens/runs/new/?action=iki%2Fplate_assays.fit_dose_response",
    );
  });

  it("says when no project it runs in matches", async () => {
    const { user, box } = await searched("fit");
    await user.keyboard("{ArrowDown}{Enter}");
    await user.type(box, "stability");
    expect(screen.getByText("No project you may run it in matches “stability”.")).toBeVisible();
    expect(box).toHaveAttribute("aria-expanded", "false");
    expect(box).not.toHaveAttribute("aria-activedescendant");
  });

  it("goes back to the results with Esc, keeping the palette open and the action active", async () => {
    const { user, box } = await searched("fit");
    await user.keyboard("{ArrowDown}{Enter}{ArrowDown}");
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { name: "Search everything" })).toBeInTheDocument();
    expect(box).toHaveAccessibleName("Search everything you can read");
    expect(box).toHaveValue("fit");
    expect(box).toHaveFocus();
    const plate = screen.getByRole("option", { name: /Fit dose–response curves/ });
    expect(box).toHaveAttribute("aria-activedescendant", plate.id);
    expect(screen.getByRole("group", { name: "Entities" })).toBeInTheDocument();
    // A second Esc closes the palette.
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
  });

  it("goes back with its back button, and with the Esc button, as with the key", async () => {
    const { user, box } = await searched("fit");
    await user.click(screen.getByRole("option", { name: /Fit dose–response curves/ }));
    await user.click(screen.getByRole("button", { name: "Back to the results" }));
    expect(box).toHaveValue("fit");
    expect(box).toHaveFocus();
    await user.click(screen.getByRole("option", { name: /Fit dose–response curves/ }));
    await user.click(screen.getByRole("button", { name: "Esc: back to the results" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Actions" })).toBeInTheDocument();
  });

  it("opens a project's run form in a new tab with ⌘↵, and stays open", async () => {
    const opening = vi.spyOn(window, "open").mockReturnValue(null);
    const { user, navigate } = await searched("fit");
    await user.keyboard("{ArrowDown}{Enter}{ArrowDown}{Meta>}{Enter}{/Meta}");
    expect(opening.mock.calls).toEqual([
      [
        "/projects/fragment-screens/runs/new/?action=iki%2Fplate_assays.fit_dose_response",
        "_blank",
        "noopener",
      ],
    ]);
    expect(navigate).not.toHaveBeenCalled();
    expect(screen.getByRole("listbox", { name: /Projects to run/ })).toBeInTheDocument();
  });
});

describe("↵ opens what was typed", () => {
  /** Answers "lys" at once and anything else when `release` is called: a slow search. */
  function answerSlowly() {
    const held: { q: string; kind: string | null; release: (body: SearchAnswer) => void }[] = [];
    answer("GET /api/v1/search", (sent: { query: URLSearchParams }) => {
      const q = sent.query.get("q") ?? "";
      const kind = sent.query.get("kind");
      if (q === "") return RECENT;
      if (q === "lys" && !kind) return LYS;
      return new Promise<SearchAnswer>((resolve) => {
        held.push({ q, kind, release: resolve });
      });
    });
    return {
      async release(q: string, body: SearchAnswer, kind: string | null = null) {
        let found: (typeof held)[number] | undefined;
        await waitFor(() => {
          found = held.find((h) => h.q === q && h.kind === kind);
          expect(found).toBeDefined();
        });
        act(() => {
          found?.release(body);
        });
      },
    };
  }

  async function searchedLys() {
    const session = renderPalette();
    act(openSearch);
    const box = await opened();
    await session.user.type(box, "lys");
    await screen.findByRole("option", { name: /PRT-000014/ });
    return { ...session, box };
  }

  it("waits for a pasted HRID's own answer, and opens its record", async () => {
    const slow = answerSlowly();
    const { user, navigate, box } = await searchedLys();
    await user.clear(box);
    await user.paste("PRT-000013");
    // Pressed at once, while the old text's records still show.
    await user.keyboard("{Enter}");
    expect(navigate).not.toHaveBeenCalled();
    await slow.release("PRT-000013", found("PRT-000013", [group("entities", [LYSOZYME])]));
    await waitFor(() => {
      expect(navigate).toHaveBeenCalledWith(LYSOZYME.href);
    });
    expect(navigate).toHaveBeenCalledTimes(1);
  });

  it("opens nothing when what was typed finds nothing", async () => {
    const slow = answerSlowly();
    const { user, navigate, box } = await searchedLys();
    await user.clear(box);
    await user.paste("nothing");
    // The request for it is on its way, and the old records still show.
    await waitFor(() => {
      expect(calls("GET", "/api/v1/search").map((c) => c.query.get("q"))).toContain("nothing");
    });
    expect(screen.getByRole("option", { name: /PRT-000014/ })).toBeInTheDocument();
    expect(screen.getByRole("listbox")).toHaveAttribute("aria-busy", "true");
    // None of them is active, nor becomes so: ↵ wouldn't open it.
    expect(box).not.toHaveAttribute("aria-activedescendant");
    await user.keyboard("{ArrowDown}");
    expect(box).not.toHaveAttribute("aria-activedescendant");
    expect(screen.getByRole("option", { name: /PRT-000014/ })).toHaveAttribute(
      "aria-selected",
      "false",
    );
    await user.keyboard("{Enter}");
    await user.keyboard("{Meta>}{Enter}{/Meta}");
    const opening = vi.spyOn(window, "open").mockReturnValue(null);
    await slow.release(
      "nothing",
      found(
        "nothing",
        LYS.groups.map((g) => ({ ...g, total: 0, results: [] })),
      ),
    );
    expect(
      await screen.findByText(/^Nothing you can read matches “nothing”\./),
    ).toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
    expect(opening).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("forgets a ↵ once the text changes again", async () => {
    const slow = answerSlowly();
    const { user, navigate, box } = await searchedLys();
    await user.clear(box);
    await user.paste("PRT-000013");
    await user.keyboard("{Enter}");
    await waitFor(() => {
      expect(calls("GET", "/api/v1/search").map((c) => c.query.get("q"))).toContain("PRT-000013");
    });
    await user.type(box, "9");
    await slow.release("PRT-000013", found("PRT-000013", [group("entities", [LYSOZYME])]));
    await slow.release("PRT-0000139", found("PRT-0000139", [group("entities", [LYSOZYME])]));
    const listbox = screen.getByRole("listbox", { name: "Results for PRT-0000139" });
    await waitFor(() => {
      expect(listbox).toHaveAttribute("aria-busy", "false");
    });
    expect(within(listbox).getByRole("option", { name: /PRT-000013/ })).toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("waits for a kind's own answer after its pill is pressed", async () => {
    const slow = answerSlowly();
    const { user, navigate } = await searchedLys();
    await user.click(screen.getByRole("button", { name: "Requests1" }));
    await user.keyboard("{Enter}");
    expect(navigate).not.toHaveBeenCalled();
    await slow.release(
      "lys",
      found("lys", [group("requests", [REQUEST], { href: "/requests/?q=lys" })]),
      "requests",
    );
    await waitFor(() => {
      expect(navigate).toHaveBeenCalledWith(REQUEST.href);
    });
    expect(navigate).toHaveBeenCalledTimes(1);
  });
});

describe("the shortcut", () => {
  it("is ⌘K or Ctrl+K, and only those", () => {
    const press = (init: KeyboardEventInit) => isSearchShortcut(new KeyboardEvent("keydown", init));
    expect(press({ key: "k", metaKey: true })).toBe(true);
    expect(press({ key: "K", ctrlKey: true })).toBe(true);
    expect(press({ key: "k" })).toBe(false);
    expect(press({ key: "k", metaKey: true, shiftKey: true })).toBe(false);
    expect(press({ key: "j", metaKey: true })).toBe(false);
  });

  it("is bound once, however often it's asked, and leaves a press already taken", () => {
    const heard = vi.fn();
    window.addEventListener(SEARCH_EVENT, heard);
    bindSearchShortcut();
    bindSearchShortcut();
    window.dispatchEvent(
      new KeyboardEvent("keydown", { key: "k", ctrlKey: true, cancelable: true }),
    );
    expect(heard).toHaveBeenCalledTimes(1);
    const taken = new KeyboardEvent("keydown", { key: "k", metaKey: true, cancelable: true });
    taken.preventDefault();
    window.dispatchEvent(taken);
    expect(heard).toHaveBeenCalledTimes(1);
    window.removeEventListener(SEARCH_EVENT, heard);
  });

  it("opens the palette from anywhere on the page", async () => {
    answerSearch();
    const { user } = renderPalette();
    await user.keyboard("{Control>}k{/Control}");
    expect(await opened()).toHaveFocus();
  });
});

describe("where results open", () => {
  /** The whole app on `path`, signed in, with a saved view the palette finds for "amp". */
  async function searchedFrom(path: string, query: Record<string, unknown>) {
    signedIn();
    const atlas = project();
    answer("GET /api/v1/projects", page([atlas]));
    answer(`GET /api/v1/projects/${atlas.id}`, atlas);
    answer("GET /api/v1/saved-searches", page([]));
    answer("GET /api/v1/entity-types", page([]));
    answer("POST /api/v1/entities/search", { items: [], next_cursor: null, total: 0 });
    const view = { ...SAVED, title: "Ampicillin plasmids", projects: [atlas], query };
    answer("GET /api/v1/search", (sent: { query: URLSearchParams }) => {
      const q = sent.query.get("q") ?? "";
      return q === "" ? RECENT : found(q, [group("saved_views", [view])]);
    });
    answer(`GET /api/v1/saved-searches/${SAVED.id}`, {
      id: SAVED.id,
      project: atlas.id,
      name: view.title,
      query,
      shared: true,
      created_by: { id: "00000000-0000-7000-8000-0000000000u1", name: "Ada Lovelace" },
      created_at: "2026-11-15T09:00:00Z",
      updated_at: "2026-11-15T09:00:00Z",
      can: { change: false, delete: false },
    });
    const { router, user } = await renderApp(path);
    act(openSearch);
    await user.type(await opened(), "amp");
    await screen.findByRole("option", { name: /Ampicillin plasmids/ });
    return { router, user };
  }

  it("opens a saved view from its own address, as the sidebar's do", async () => {
    const { router, user } = await searchedFrom("/projects/", { q: "ampicillin" });
    expect(screen.getByRole("option", { name: /Ampicillin plasmids/ })).toHaveAttribute(
      "href",
      SAVED.href,
    );
    expect(isAppPath(SAVED.href)).toBe(true);
    await user.keyboard("{Enter}");
    // Its address puts it in its project's grid, searching as it was saved.
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/projects/kinase-atlas/entities/");
    });
    expect(router.state.location.search).toEqual({ q: "ampicillin", show: "all" });
  });

  it("opens an action's run form in the app, with the action chosen", async () => {
    answer("GET /api/v1/actions", page([ACTION]));
    const { router, user } = await searchedFrom("/projects/", {});
    const compute = result({
      kind: "action",
      id: ACTION.name,
      hrid: null,
      title: ACTION.label,
      detail: "Protein",
      type: null,
      projects: [KINASE],
      href: "/projects/kinase-atlas/runs/new/?action=iki%2Fprotein.compute_properties",
    });
    answer("GET /api/v1/search", (sent: { query: URLSearchParams }) =>
      (sent.query.get("q") ?? "") === "" ? RECENT : found("compute", [group("actions", [compute])]),
    );
    await user.clear(screen.getByRole("combobox"));
    await user.type(screen.getByRole("combobox"), "compute");
    await screen.findByRole("option", { name: /Compute properties/ });
    await user.keyboard("{Enter}");
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/projects/kinase-atlas/runs/new/");
    });
    expect(router.state.location.search).toEqual({ action: ACTION.name });
    // The run form a project's page opens, with the action already chosen.
    expect(await screen.findByRole("heading", { name: "Run an action" })).toBeInTheDocument();
    expect(await screen.findByRole("combobox", { name: "Action" })).toHaveTextContent(
      "Compute properties",
    );
  });

  it("opens one the grid can't show on its own page, which says so, not on the bare grid", async () => {
    const { router, user } = await searchedFrom("/projects/", {
      exact_type: true,
      type: "acme/protein.Protein",
    });
    await user.keyboard("{Enter}");
    expect(
      await screen.findByText(/saved through Iki’s API, with conditions the grid can’t show/),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(`/saved-searches/${SAVED.id}/`);
    // The grid never ran it without its conditions.
    expect(calls("POST", "/api/v1/entities/search")).toEqual([]);
  });
});
