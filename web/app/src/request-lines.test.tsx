/**
 * Each sample a request sent, on a line of its own (ADR 0335), against a fake API: the
 * project that asked follows each sample to its results; the service marks what it's chosen
 * as started, or failed with a reason; and a sample's own page lists the requests it went on.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { entity, field, KINASE, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import { answer, calls, ME, page, problem, project } from "./test-server";

/** Each time a line says when it last changed, which it does each time it's drawn. */
const linesDrawn = vi.hoisted(() => [] as string[]);
vi.mock("./ui", async (original) => {
  const ui = await original<typeof import("./ui")>();
  return {
    ...ui,
    RelativeTime: (props: { value: string }) => {
      linesDrawn.push(props.value);
      return ui.RelativeTime(props);
    },
  };
});
beforeEach(() => {
  linesDrawn.length = 0;
});

const CORE = project({
  id: "00000000-0000-7000-8000-0000000000p2",
  name: "Protein Core",
  slug: "protein-core",
  description: "Assays",
});
const ref = (p: Schemas["ProjectOut"]) => ({ id: p.id, name: p.name, slug: p.slug });

const REQ_ID = "00000000-0000-7000-8000-00000000c001";
const ALONE = "00000000-0000-7000-8000-00000000c011";
const CLONE7 = "00000000-0000-7000-8000-00000000c012";
const CLONE9 = "00000000-0000-7000-8000-00000000c013";
const BOX = "00000000-0000-7000-8000-00000000c021";
const RESULT = "00000000-0000-7000-8000-00000000c031";

const TUBE: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "iki/inventory.Tube",
  plugin: "iki/inventory",
  label: "Tube",
  label_plural: "Tubes",
  description: null,
  hrid_prefix: "TUBE",
  identity: [],
  fields: [field({ name: "name", label: "Name", type: "string", plugin: "iki/inventory" })],
};

const REQUEST: Schemas["EntityTypeOut"] = {
  ...TUBE,
  name: "iki/requests.Request",
  plugin: "iki/requests",
  label: "Request",
  label_plural: "Requests",
  hrid_prefix: "REQ",
  request: {
    service_fields: ["status"],
    sends: ["tubes"],
    receives: "tubes",
    materials: ["tubes"],
  },
  fields: [
    field({ name: "title", label: "Title", type: "string", required: true }),
    field({ name: "tubes", label: "Tubes and boxes", type: "list", items: "ref", to: [TUBE.name] }),
  ],
};

const REFS: Record<string, Schemas["RefOut"]> = {
  [ALONE]: {
    hrid: "TUBE-000001",
    title: "ABL1 lysate, clone 4",
    type: TUBE.name,
    archived: false,
    purged: false,
  },
  [CLONE7]: {
    hrid: "TUBE-000002",
    title: "ABL1 lysate, clone 7",
    type: TUBE.name,
    archived: false,
    purged: false,
  },
  [CLONE9]: {
    hrid: "TUBE-000003",
    title: "ABL1 lysate, clone 9",
    type: TUBE.name,
    archived: false,
    purged: false,
  },
  [BOX]: {
    hrid: "BOX-000001",
    title: "Shipment 12",
    type: "iki/inventory.Box",
    archived: false,
    purged: false,
  },
  [RESULT]: {
    hrid: "DLV-000001",
    title: "Intact mass, clone 7",
    type: "iki/requests.Deliverable",
    archived: false,
    purged: false,
  },
};

function line(
  n: number,
  sample: string,
  more: Partial<Schemas["RequestLineOut"]> = {},
): Schemas["RequestLineOut"] {
  return {
    id: `00000000-0000-7000-8000-0000000d000${String(n)}`,
    number: n,
    sample,
    item: sample,
    container: null,
    container_revision: null,
    position: "",
    by_receipt: true,
    state: "expected",
    reason: "",
    revision: 1,
    updated_at: "2026-12-10T09:00:00Z",
    results: [],
    ...more,
  };
}

const LINES = [
  line(1, ALONE, { state: "rejected", reason: "Lid cracked in transit", revision: 2 }),
  line(2, CLONE7, {
    item: BOX,
    container: BOX,
    container_revision: 3,
    position: "A1",
    state: "released",
    revision: 4,
    results: [{ result: RESULT, revision: 2 }],
  }),
  line(3, CLONE9, {
    item: BOX,
    container: BOX,
    container_revision: 3,
    position: "A2",
    state: "received",
    revision: 2,
  }),
];

function counts(lines: readonly Schemas["RequestLineOut"][]): Record<string, number> {
  const out: Record<string, number> = {};
  for (const l of lines) out[l.state] = (out[l.state] ?? 0) + 1;
  return out;
}

function onRequest(yours: "asker" | "service", lines = LINES): void {
  withTypes();
  answer("GET /api/v1/entity-types", page([TUBE, REQUEST]));
  answer("GET /api/v1/projects", page([KINASE, CORE]));
  const found = entity({
    id: REQ_ID,
    hrid: "REQ-000001",
    type: REQUEST.name,
    title: "Intact mass of the ABL1 clones",
    values: { title: "Intact mass of the ABL1 clones", tubes: [ALONE, BOX] },
    request: {
      asking_project: ref(KINASE),
      service: ref(CORE),
      submitted: true,
      submission_info: { name: "sent", label: "Sent", description: "Sent." },
      submitted_at: "2026-12-09T09:00:00Z",
      submitted_by: null,
      service_fields: ["status"],
      sends: ["tubes"],
      yours: [yours],
    },
  });
  answer("GET /api/v1/entities/REQ-000001", found);
  answer(`GET /api/v1/entities/${REQ_ID}`, found);
  answer("GET /api/v1/entities/REQ-000001/provenance", {});
  answer("GET /api/v1/entities/REQ-000001/projects", page([]));
  answer(`GET /api/v1/entities/${REQ_ID}/request`, {
    request: found,
    asking_project: ref(KINASE),
    service: ref(CORE),
    submitted_at: "2026-12-09T09:00:00Z",
    submitted_by: null,
    sent: [],
    results: [],
    result_releases: [],
  });
  answer(`GET /api/v1/entities/${REQ_ID}/request/lines`, () => ({
    ...page(lines),
    refs: REFS,
    can_set: yours === "service" ? ["received", "rejected", "in_progress", "failed"] : [],
    counts: counts(lines),
  }));
}

describe("a request's samples", () => {
  it("shows the project that asked where each sample is, and what came back", async () => {
    onRequest("asker");
    await renderApp("/entities/REQ-000001/");
    const card = await screen.findByRole("region", { name: "Samples" });
    expect(card).toHaveTextContent("3 samples: 1 received, 1 rejected, 1 released.");
    const rows = await within(card).findAllByRole("row");
    expect(rows).toHaveLength(4);
    const [, alone, boxed] = rows as [HTMLElement, HTMLElement, HTMLElement, HTMLElement];
    expect(alone).toHaveTextContent(
      /TUBE-000001 · ABL1 lysate, clone 4On its ownRejectedLid cracked in transit/,
    );
    expect(boxed).toHaveTextContent(/BOX-000001, A1Released/);
    expect(within(boxed).getByRole("link", { name: "DLV-000001" })).toHaveAttribute(
      "href",
      "/entities/DLV-000001/",
    );
    // Theirs to follow, not to set.
    expect(within(card).queryByRole("checkbox")).toBeNull();
    expect(within(card).queryByRole("button", { name: "Start work" })).toBeNull();
  });

  it("draws only the line whose box is checked or unchecked", async () => {
    // A request can send a thousand: drawing every line shown for one box is slow.
    const at = (n: number) => `2026-12-1${String(n)}T09:00:00Z`;
    onRequest(
      "service",
      LINES.map((l) => ({ ...l, updated_at: at(l.number) })),
    );
    const { user } = await renderApp("/entities/REQ-000001/");
    const card = await screen.findByRole("region", { name: "Samples" });
    const box = await within(card).findByRole("checkbox", { name: "Choose TUBE-000003" });
    const drawn = () => new Set(linesDrawn.filter((v) => LINES.some((l) => at(l.number) === v)));
    expect(drawn().size).toBe(LINES.length);
    for (const checked of [true, false]) {
      linesDrawn.length = 0;
      // The press, the change and the release: each draws the table again.
      await user.click(box);
      await waitFor(() => {
        expect((box as HTMLInputElement).checked).toBe(checked);
      });
      expect([...drawn()]).toEqual([at(3)]);
    }
  });

  it("lets the service start work on what it chose, and fail it with a reason", async () => {
    onRequest("service");
    answer(`POST /api/v1/entities/${REQ_ID}/request/lines/state`, ({ body }: { body: unknown }) => {
      const sent = body as Schemas["LineStateIn"];
      return {
        lines: sent.lines.map((l) => ({
          ...LINES.find((x) => x.id === l.id),
          state: sent.state,
          reason: sent.reason,
        })),
        refs: REFS,
      };
    });
    const { user } = await renderApp("/entities/REQ-000001/");
    const card = await screen.findByRole("region", { name: "Samples" });
    const start = await within(card).findByRole("button", { name: "Start work" });
    // Nothing chosen yet: each action says why it waits.
    expect(start).toHaveAttribute("aria-disabled", "true");
    expect(start).toHaveAccessibleDescription("Choose samples first.");
    await user.click(within(card).getByRole("checkbox", { name: "Choose TUBE-000003" }));
    expect(start).not.toHaveAttribute("aria-disabled");
    // A tube that comes with a receipt isn't marked received by hand.
    const received = within(card).getByRole("button", { name: "Mark received" });
    expect(received).toHaveAttribute("aria-disabled", "true");
    expect(received).toHaveAccessibleDescription(
      "Only expected samples that don’t come with a receipt are marked received by hand.",
    );
    await user.click(start);
    await waitFor(() => {
      expect(calls("POST", `/api/v1/entities/${REQ_ID}/request/lines/state`)).toHaveLength(1);
    });
    expect(calls("POST", `/api/v1/entities/${REQ_ID}/request/lines/state`)[0]?.body).toEqual({
      state: "in_progress",
      reason: "",
      lines: [{ id: LINES[2]?.id, revision: 2 }],
    });

    // Done, it's said, and the choice is cleared.
    expect(await screen.findByText("In progress: 1 sample.")).toBeInTheDocument();
    const choose = within(card).getByRole("checkbox", { name: "Choose TUBE-000003" });
    expect(choose).not.toBeChecked();
    await user.click(choose);
    await user.click(within(card).getByRole("button", { name: "Mark failed…" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Mark 1 sample failed" });
    const confirm = within(dialog).getByRole("button", { name: "Mark failed" });
    expect(confirm).toHaveAttribute("aria-disabled", "true");
    await user.type(
      within(dialog).getByRole("textbox", { name: "Why" }),
      "No signal after two injections",
    );
    await user.click(confirm);
    await waitFor(() => {
      expect(calls("POST", `/api/v1/entities/${REQ_ID}/request/lines/state`)).toHaveLength(2);
    });
    expect(calls("POST", `/api/v1/entities/${REQ_ID}/request/lines/state`)[1]?.body).toMatchObject({
      state: "failed",
      reason: "No signal after two injections",
    });
  });
});

/** A response held back until the test lets it go. */
function held(value: unknown): { answer: () => Promise<unknown>; release: () => void } {
  let release: () => void = () => undefined;
  const until = new Promise<void>((resolve) => {
    release = resolve;
  });
  return {
    answer: async () => {
      await until;
      return typeof value === "function" ? (value as () => unknown)() : value;
    },
    release: () => {
      release();
    },
  };
}

const LINES_PATH = `/api/v1/entities/${REQ_ID}/request/lines`;
const SIDES_PATH = `/api/v1/entities/${REQ_ID}/request`;

/** What a request sent, as `GET …/request` lists it: `n` tubes. */
function sentTubes(n: number): Schemas["RequestOut"]["sent"] {
  return Array.from({ length: n }, (_, i) => ({
    id: `00000000-0000-7000-8000-0000000e${String(i).padStart(4, "0")}`,
    hrid: `TUBE-${String(i + 1).padStart(6, "0")}`,
    title: `ABL1 lysate, clone ${String(i + 1)}`,
    type: TUBE.name,
    archived: false,
    owner_project: ref(KINASE),
  }));
}

function sides(sent: Schemas["RequestOut"]["sent"]): () => unknown {
  return () => ({
    request: null,
    asking_project: ref(KINASE),
    service: ref(CORE),
    submitted_at: "2026-12-09T09:00:00Z",
    submitted_by: null,
    sent,
    results: [],
    result_releases: [],
  });
}

describe("a sent request's page, as it loads", () => {
  it("reads the first samples as soon as the record has come, before the page is drawn", async () => {
    onRequest("service");
    // The page is drawn only once who's signed in is known: held, the record still comes.
    const me = held(ME);
    answer("GET /api/v1/me", me.answer);
    const app = renderApp("/entities/REQ-000001/");
    await waitFor(() => {
      expect(calls("GET", LINES_PATH)).toHaveLength(1);
    });
    expect(calls("GET", LINES_PATH)[0]?.query.get("limit")).toBe("100");
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    me.release();
    await app;
    const card = await screen.findByRole("region", { name: "Samples" });
    expect(await within(card).findAllByRole("row")).toHaveLength(4);
    // The page draws the lines it read: it doesn't read them again.
    expect(calls("GET", LINES_PATH)).toHaveLength(1);
  });

  it("reads what it sent once its first samples have come, in the space it will take", async () => {
    const many = Array.from({ length: 12 }, (_, i) =>
      line(i + 1, ALONE, { id: `00000000-0000-7000-8000-0000000d01${String(i).padStart(2, "0")}` }),
    );
    onRequest("service", many);
    const lines = held(() => ({
      ...page(many),
      refs: REFS,
      can_set: ["received", "rejected", "in_progress", "failed"],
      counts: counts(many),
    }));
    answer(`GET ${LINES_PATH}`, lines.answer);
    const what = held(sides(sentTubes(12)));
    answer(`GET ${SIDES_PATH}`, what.answer);
    await renderApp("/entities/REQ-000001/");
    expect(await screen.findByText("Finding its samples…")).toBeInTheDocument();
    expect(screen.getByText("Finding what it sent…")).toBeInTheDocument();
    // Not while the samples are on the wire.
    expect(calls("GET", SIDES_PATH)).toHaveLength(0);

    lines.release();
    const card = await screen.findByRole("region", { name: "Samples" });
    expect(await within(card).findAllByRole("row")).toHaveLength(13);
    await waitFor(() => {
      expect(calls("GET", SIDES_PATH)).toHaveLength(1);
    });
    // Twelve samples: what it sent will scroll in its own box, which holds its place now.
    const reading = screen.getByText("Finding what it sent…");
    expect(reading.parentElement).toHaveClass("record-scroll");

    what.release();
    const list = await screen.findByRole("list", { name: "What it sent" });
    expect(list).toHaveClass("record-scroll");
    expect(within(list).getAllByRole("link")).toHaveLength(12);
    expect(within(list).getByRole("link", { name: "ABL1 lysate, clone 12" })).toHaveAttribute(
      "href",
      "/entities/TUBE-000012/",
    );
    expect(screen.queryByText("Finding what it sent…")).toBeNull();
  });

  it("lists a few records it sent as they are, with no box", async () => {
    onRequest("asker");
    answer(`GET ${SIDES_PATH}`, sides(sentTubes(3)));
    await renderApp("/entities/REQ-000001/");
    const list = await screen.findByRole("list", { name: "What it sent" });
    expect(list).not.toHaveClass("record-scroll");
    expect(within(list).getAllByRole("link")).toHaveLength(3);
    expect(screen.getByText("None released yet")).toBeInTheDocument();
  });

  it("still reads what it sent when its samples can't be read", async () => {
    onRequest("asker");
    answer(`GET ${LINES_PATH}`, () =>
      problem(404, "not_found", "REQ-000001 isn’t sent to a service yet: it has no lines."),
    );
    answer(`GET ${SIDES_PATH}`, sides(sentTubes(2)));
    await renderApp("/entities/REQ-000001/");
    const card = await screen.findByRole("region", { name: "Samples" });
    expect(await within(card).findByRole("alert")).toHaveTextContent(
      "REQ-000001 isn’t sent to a service yet: it has no lines.",
    );
    const list = await screen.findByRole("list", { name: "What it sent" });
    expect(within(list).getAllByRole("link")).toHaveLength(2);
  });

  it("says why what it sent can't be read, and still shows its samples", async () => {
    onRequest("asker");
    answer(`GET ${SIDES_PATH}`, () =>
      problem(403, "forbidden", "You can’t read what this request sent."),
    );
    await renderApp("/entities/REQ-000001/");
    const card = await screen.findByRole("region", { name: "Samples" });
    expect(await within(card).findAllByRole("row")).toHaveLength(4);
    expect(await screen.findByText("You can’t read what this request sent.")).toBeInTheDocument();
  });
});

describe("a sample's page", () => {
  it("lists the requests it went on, where it is in each, and its results", async () => {
    withTypes();
    answer("GET /api/v1/entity-types", page([TUBE, REQUEST]));
    answer(
      "GET /api/v1/entities/TUBE-000002",
      entity({
        id: CLONE7,
        hrid: "TUBE-000002",
        type: TUBE.name,
        title: "ABL1 lysate, clone 7",
        values: { name: "ABL1 lysate, clone 7" },
      }),
    );
    answer("GET /api/v1/entities/TUBE-000002/request-lines", {
      ...page([{ ...LINES[1], request: REQ_ID, service: ref(CORE) }]),
      refs: {
        ...REFS,
        [REQ_ID]: {
          hrid: "REQ-000001",
          title: "Intact mass of the ABL1 clones",
          type: REQUEST.name,
          archived: false,
          purged: false,
        },
      },
    });
    await renderApp("/entities/TUBE-000002/");
    const card = await screen.findByRole("region", { name: "Sent to services" });
    expect(card).toHaveTextContent(
      /REQ-000001 · Intact mass of the ABL1 clonesTo Protein Core, at A1: Released/,
    );
    expect(within(card).getByRole("link", { name: "DLV-000001" })).toHaveAttribute(
      "href",
      "/entities/DLV-000001/",
    );
  });
});
