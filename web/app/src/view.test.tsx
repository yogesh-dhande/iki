/** Saved views (iki/core.View): saving what a viewer shows, and opening it on its revisions. */

import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { entity, field, PROTEIN, PROTEIN_ID, renderApp, withTypes } from "./entity-fixtures";
import { answer, calls, page, problem } from "./test-server";

const PLASMID = {
  ...PROTEIN,
  name: "iki/dna.DNASequence",
  plugin: "iki/dna",
  label: "DNA sequence",
  label_plural: "DNA sequences",
  hrid_prefix: "DNA",
  fields: [
    field({ name: "bases", label: "Bases", type: "string" }),
    field({ name: "features", label: "Features", type: "json" }),
  ],
  viewers: [
    {
      viewer: "sequence" as const,
      label: "Sequence",
      sequence: "bases",
      alphabet: "dna" as const,
      features: "features",
      tracks: [],
    },
  ],
};

const SEQUENCED = {
  ...PROTEIN,
  viewers: [
    {
      viewer: "sequence" as const,
      label: "Sequence",
      sequence: "sequence",
      alphabet: "protein" as const,
      features: null,
      tracks: [],
    },
  ],
};

const VIEW = {
  ...PROTEIN,
  name: "iki/core.View",
  plugin: "iki/core",
  label: "View",
  label_plural: "Views",
  hrid_prefix: "VIEW",
  fields: [
    field({ name: "name", label: "Name", type: "string", plugin: "iki/core" }),
    field({ name: "targets", label: "Entities", type: "list", plugin: "iki/core", items: "ref" }),
    field({ name: "target_revisions", label: "Revisions", type: "list", plugin: "iki/core" }),
    field({ name: "viewers", label: "Viewers", type: "list", plugin: "iki/core" }),
    field({ name: "state", label: "State", type: "json", plugin: "iki/core" }),
  ],
  viewers: [],
};

const PLASMID_ID = "0190f5c2-0000-7000-8000-00000000d0a1";
const VIEW_ID = "0190f5c2-0000-7000-8000-00000000f1e1";
const TET = { type: "CDS", name: "tet", start: 5, end: 130, strand: "forward" };
const BLA = { type: "CDS", name: "bla", start: 140, end: 160, strand: "reverse" };

function plasmid(revision: number, features: unknown[]) {
  return entity({
    id: PLASMID_ID,
    hrid: "DNA-000001",
    type: "iki/dna.DNASequence",
    revision,
    values: { name: "pTest", bases: "ACGT".repeat(40), features },
  });
}

const PLASMID_REF = {
  hrid: "DNA-000001",
  title: "pTest",
  type: "iki/dna.DNASequence",
  archived: false,
  purged: false,
};
const PROTEIN_REF = {
  hrid: "PRT-000001",
  title: "ABL1 kinase",
  type: "iki/protein.Protein",
  archived: false,
  purged: false,
};

/** A digest whose recorded fragments its type shows on a virtual gel, as Assembly's does. */
const DIGEST = {
  ...PROTEIN,
  name: "acme/cloning.Digest",
  plugin: "acme/cloning",
  label: "Digest",
  label_plural: "Digests",
  hrid_prefix: "DIG",
  fields: [
    field({ name: "name", label: "Name", type: "string" }),
    field({ name: "fragments", label: "Virtual digest", type: "list" }),
  ],
  viewers: [{ viewer: "gel" as const, label: "Gel", fragments: "fragments" }],
};
const DIGEST_ID = "0190f5c2-0000-7000-8000-00000000d0b1";
const BACKBONE = { part: "Synthetic backbone", length: 2250 };
const INSERT = { part: "Synthetic insert", length: 750 };

function digest(revision: number, fragments: unknown[]) {
  return entity({
    id: DIGEST_ID,
    hrid: "DIG-000001",
    type: DIGEST.name,
    revision,
    values: { name: "Synthetic digest", fragments },
  });
}

function onTypes() {
  withTypes();
  answer("GET /api/v1/entity-types", page([SEQUENCED, PLASMID, DIGEST, VIEW]));
}

/** The lanes a virtual gel draws for parts, by their labels. */
function gelLanes(): string[] {
  return [...document.querySelectorAll("iki-virtual-gel .virtual-gel__lane-label")]
    .map((l) => l.textContent)
    .filter((l) => l.startsWith("Synthetic"));
}

describe("saving a view", () => {
  it("saves what the viewer shows, on the revision it shows", async () => {
    onTypes();
    answer("GET /api/v1/entities/DNA-000001", plasmid(3, [TET, BLA]));
    answer("POST /api/v1/entities/search", { items: [], next_cursor: null });
    answer("POST /api/v1/entities", { id: "v1", hrid: "VIEW-000001", revision: 1 });
    answer(
      "GET /api/v1/entities/VIEW-000001",
      entity({ hrid: "VIEW-000001", type: "iki/core.View" }),
    );
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    expect(await screen.findByText(/None yet\. A saved view keeps/)).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Show bla" }));
    await user.click(screen.getByRole("button", { name: "Save view" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Save this view" });
    expect(dialog).toHaveTextContent("on revision 3 of DNA-000001");
    expect(within(dialog).getByRole("textbox", { name: "Name" })).toHaveValue("Sequence of pTest");
    await user.click(within(dialog).getByRole("button", { name: "Save view" }));
    await waitFor(() => {
      expect(calls("POST", "/api/v1/entities")).toHaveLength(1);
    });
    const [saved] = calls("POST", "/api/v1/entities");
    expect(saved?.body).toMatchObject({
      type: "iki/core.View",
      values: {
        name: "Sequence of pTest",
        targets: [PLASMID_ID],
        target_revisions: [3],
        viewers: ["sequence"],
        state: {
          version: 2,
          targets: [{ feature: { type: "CDS", name: "bla", start: 140, end: 160 } }],
        },
      },
    });
  });

  it("saves a virtual gel on the revision it shows", async () => {
    onTypes();
    answer("GET /api/v1/entities/DIG-000001", digest(4, [BACKBONE, INSERT]));
    answer("POST /api/v1/entities/search", { items: [], next_cursor: null });
    answer("POST /api/v1/entities", { id: "v1", hrid: "VIEW-000001", revision: 1 });
    answer(
      "GET /api/v1/entities/VIEW-000001",
      entity({ hrid: "VIEW-000001", type: "iki/core.View" }),
    );
    const { user } = await renderApp("/entities/DIG-000001/viewers/gel/");
    await screen.findByRole("img", { name: "Virtual gel band pattern" });
    await user.click(screen.getByRole("button", { name: "Save view" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Save this view" });
    expect(dialog).toHaveTextContent("on revision 4 of DIG-000001");
    await user.click(within(dialog).getByRole("button", { name: "Save view" }));
    await waitFor(() => {
      expect(calls("POST", "/api/v1/entities")).toHaveLength(1);
    });
    expect(calls("POST", "/api/v1/entities")[0]?.body).toMatchObject({
      values: {
        name: "Gel of Synthetic digest",
        targets: [DIGEST_ID],
        target_revisions: [4],
        viewers: ["gel"],
        state: { version: 2, targets: [{}] },
      },
    });
  });

  it("adds other entities to it, with the picker references use, each at its latest revision", async () => {
    onTypes();
    answer("GET /api/v1/entities/DNA-000001", plasmid(3, [TET]));
    answer("POST /api/v1/entities/search", { items: [], next_cursor: null });
    answer("GET /api/v1/entities", {
      items: [entity({ hrid: "PRT-000001" })],
      next_cursor: null,
    });
    // Read by its ID: another project's record of a registry entry has its HRID too.
    answer(`GET /api/v1/entities/${PROTEIN_ID}`, entity({ hrid: "PRT-000001", revision: 4 }));
    answer("POST /api/v1/entities", { id: "v1", hrid: "VIEW-000001", revision: 1 });
    answer(
      "GET /api/v1/entities/VIEW-000001",
      entity({ hrid: "VIEW-000001", type: "iki/core.View" }),
    );
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await screen.findByText(/None yet\. A saved view keeps/);
    await user.click(screen.getByRole("button", { name: "Save view" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Save this view" });
    await user.click(within(dialog).getByRole("combobox", { name: /^Add another entity/ }));
    await user.click(await screen.findByRole("option", { name: /ABL1 kinase/ }));
    expect(await within(dialog).findByText(/at its latest revision, 4/)).toBeInTheDocument();
    expect(within(dialog).getByText(/in the sequence viewer$/)).toBeInTheDocument();
    await user.type(
      within(dialog).getByRole("textbox", { name: /Label for PRT-000001/ }),
      "kinase",
    );
    await user.click(within(dialog).getByRole("button", { name: "Save view" }));
    await waitFor(() => {
      expect(calls("POST", "/api/v1/entities")).toHaveLength(1);
    });
    const [saved] = calls("POST", "/api/v1/entities");
    expect(saved?.body).toMatchObject({
      values: {
        targets: [PLASMID_ID, PROTEIN_ID],
        target_revisions: [3, 4],
        viewers: ["sequence", "sequence"],
        state: { version: 2, targets: [{}, { label: "kinase" }] },
      },
    });
  });

  it("keeps its dialog open while Escape closes the picker's list and clears what it typed", async () => {
    onTypes();
    answer("GET /api/v1/entities/DNA-000001", plasmid(3, [TET]));
    answer("POST /api/v1/entities/search", { items: [], next_cursor: null });
    answer("GET /api/v1/entities", {
      items: [entity({ id: PROTEIN_ID, hrid: "PRT-000001" })],
      next_cursor: null,
    });
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Save view" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Save this view" });
    const add = within(dialog).getByRole("combobox", { name: /^Add another entity/ });
    await user.type(add, "abl");
    await user.keyboard("{Escape}");
    expect(add).toHaveAttribute("aria-expanded", "false");
    expect(add).toHaveValue("abl");
    expect(dialog).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(add).toHaveValue("");
    expect(dialog).toBeInTheDocument();
    // Nothing left to undo in the box: Escape closes the dialog.
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("lists every view it's in, saying what else a view shows", async () => {
    onTypes();
    answer("GET /api/v1/entities/DNA-000001", plasmid(3, [TET]));
    answer("POST /api/v1/entities/search", {
      items: [
        entity({
          hrid: "VIEW-000002",
          type: "iki/core.View",
          values: {
            name: "tet for the report",
            targets: [PLASMID_ID],
            target_revisions: [2],
            viewers: ["sequence"],
          },
        }),
        entity({
          hrid: "VIEW-000003",
          type: "iki/core.View",
          values: {
            name: "pTest with its protein",
            targets: [PROTEIN_ID, PLASMID_ID],
            target_revisions: [1, 3],
            viewers: ["sequence", "sequence"],
          },
          refs: { [PROTEIN_ID]: PROTEIN_REF, [PLASMID_ID]: PLASMID_REF },
        }),
        // It's in this one, but in another viewer: not a view of it here.
        entity({
          hrid: "VIEW-000004",
          type: "iki/core.View",
          values: {
            name: "Elsewhere",
            targets: [PLASMID_ID, PROTEIN_ID],
            target_revisions: [1, 1],
            viewers: ["alignment", "sequence"],
          },
        }),
      ],
      next_cursor: null,
    });
    await renderApp("/entities/DNA-000001/viewers/sequence/");
    expect(await screen.findByRole("link", { name: "tet for the report" })).toHaveAttribute(
      "href",
      "/entities/VIEW-000002/",
    );
    expect(screen.getByText(/revision 2/)).toBeInTheDocument();
    const both = screen.getByRole("link", { name: "pTest with its protein" }).closest("li");
    expect(both).toHaveTextContent("revision 3 · with PRT-000001");
    expect(screen.queryByRole("link", { name: "Elsewhere" })).not.toBeInTheDocument();
    const [search] = calls("POST", "/api/v1/entities/search");
    expect(search?.body).toMatchObject({
      type: "iki/core.View",
      where: {
        all: [
          { field: "targets", op: "has", value: PLASMID_ID },
          { field: "viewers", op: "has", value: "sequence" },
        ],
      },
    });
  });

  it("lists views of its registry entry, which a view of a registered record holds", async () => {
    onTypes();
    const ENTRY_ID = "0190f5c2-0000-7000-8000-00000000e0a1";
    answer(
      "GET /api/v1/entities/DNA-000001",
      entity({
        ...plasmid(3, [TET]),
        entry: {
          id: ENTRY_ID,
          hrid: "DNA-000001",
          registry: { id: "0190f5c2-0000-7000-8000-0000000000r1", name: "Main", slug: "main" },
          revision: 1,
          superseded: null,
        },
      }),
    );
    answer("POST /api/v1/entities/search", {
      items: [
        entity({
          hrid: "VIEW-000002",
          type: "iki/core.View",
          values: {
            name: "tet for the report",
            targets: [ENTRY_ID],
            target_revisions: [2],
            viewers: ["sequence"],
          },
        }),
        entity({
          hrid: "VIEW-000003",
          type: "iki/core.View",
          owner_project: {
            id: "0190f5c2-0000-7000-8000-0000000000p9",
            name: "Structural Biology",
            slug: "structural-biology",
          },
          values: {
            name: "Their figure",
            targets: [ENTRY_ID],
            target_revisions: [5],
            viewers: ["sequence"],
          },
        }),
      ],
      next_cursor: null,
    });
    await renderApp("/entities/DNA-000001/viewers/sequence/");
    const ours = (await screen.findByRole("link", { name: "tet for the report" })).closest("li");
    expect(ours).toHaveTextContent(/revision 2 · /);
    // Another project's view pins its own record of the entry, at that record's revision.
    const theirs = screen.getByRole("link", { name: "Their figure" }).closest("li");
    expect(theirs).toHaveTextContent("revision 5 in Structural Biology");
    const [search] = calls("POST", "/api/v1/entities/search");
    expect(search?.body).toMatchObject({
      where: { all: [{ field: "targets", op: "has", value: ENTRY_ID }, {}] },
    });
  });

  it("reads on past views of it in other viewers, and lists older views on asking", async () => {
    onTypes();
    answer("GET /api/v1/entities/DNA-000001", plasmid(3, [TET]));
    const view = (n: number, viewers: string[]) =>
      entity({
        id: `0190f5c2-0000-7000-8000-${String(n).padStart(12, "0")}`,
        hrid: `VIEW-${String(n).padStart(6, "0")}`,
        type: "iki/core.View",
        values: {
          name: `View ${String(n)}`,
          targets: [PLASMID_ID, PROTEIN_ID],
          target_revisions: [1, 1],
          viewers,
        },
      });
    // The newest 50 show it in the alignment viewer, and the protein in this one.
    const elsewhere = Array.from({ length: 50 }, (_, i) => view(i + 1, ["alignment", "sequence"]));
    const here = Array.from({ length: 51 }, (_, i) => view(i + 51, ["sequence", "sequence"]));
    answer("POST /api/v1/entities/search", ({ body }: { body: { cursor?: string } }) => {
      if (!body.cursor) return { items: elsewhere, next_cursor: "2" };
      if (body.cursor === "2") return { items: here.slice(0, 50), next_cursor: "3" };
      return { items: here.slice(50), next_cursor: null };
    });
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    expect(await screen.findByRole("link", { name: "View 51" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "View 1" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "View 101" })).not.toBeInTheDocument();
    expect(calls("POST", "/api/v1/entities/search")).toHaveLength(2);

    await user.click(screen.getByRole("button", { name: "Show older" }));
    expect(await screen.findByRole("link", { name: "View 101" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show older" })).not.toBeInTheDocument();
    expect(calls("POST", "/api/v1/entities/search").map((c) => c.body)).toMatchObject([
      {},
      { cursor: "2" },
      { cursor: "3" },
    ]);
  });
});

describe("a saved view's page", () => {
  function onView(
    state: unknown = { version: 1, feature: { type: "CDS", name: "tet", start: 5, end: 130 } },
    can: Partial<ReturnType<typeof entity>["can"]> = {},
  ) {
    onTypes();
    answer(
      "GET /api/v1/entities/VIEW-000001",
      entity({
        id: VIEW_ID,
        hrid: "VIEW-000001",
        type: "iki/core.View",
        revision: 1,
        values: {
          name: "tet",
          targets: [PLASMID_ID],
          target_revisions: [2],
          viewers: ["sequence"],
          state,
        },
        refs: { [PLASMID_ID]: PLASMID_REF },
        can: { ...entity().can, ...can },
      }),
    );
    // Revision 2 had only tet; now there's bla too.
    // By its ID, as the view holds it: a registry entry's names the view's project's record.
    answer(`GET /api/v1/entities/${PLASMID_ID}/revisions/2`, {
      number: 2,
      kind: "edited",
      title: "pTest",
      values: { name: "pTest", bases: "ACGT".repeat(40), features: [TET] },
      changes: {},
      refs: {},
      files: {},
    });
    answer(`GET /api/v1/entities/${PLASMID_ID}`, plasmid(5, [TET, BLA]));
    answer(`PATCH /api/v1/entities/${VIEW_ID}`, entity({ hrid: "VIEW-000001", revision: 2 }));
  }

  it("opens on its revision, showing what it saved, and says the entity has changed since", async () => {
    // Saved before views could show several entities: its state is version 1.
    onView();
    await renderApp("/entities/VIEW-000001/");
    expect(
      await screen.findByText("Revision 2 of DNA-000001, as the view saved it."),
    ).toBeVisible();
    expect(await screen.findByText("It’s changed since: it’s at revision 5 now.")).toBeVisible();
    expect(await screen.findByText("160 bp · 1 feature")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hide tet" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("shows the latest revision, and saves the view on it", async () => {
    onView({
      version: 2,
      targets: [{ feature: { type: "CDS", name: "tet", start: 5, end: 130 } }],
    });
    const { user } = await renderApp("/entities/VIEW-000001/");
    await screen.findByText("160 bp · 1 feature");
    await user.click(screen.getByRole("switch", { name: "Show the latest revision" }));
    expect(await screen.findByText("160 bp · 2 features")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hide tet" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await user.click(screen.getByRole("button", { name: "Save on the latest revision" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/entities/${VIEW_ID}`)).toHaveLength(1);
    });
    const [saved] = calls("PATCH", `/api/v1/entities/${VIEW_ID}`);
    expect(saved?.headers.get("If-Match")).toBe('"1"');
    expect(saved?.body).toMatchObject({
      values: {
        target_revisions: [5],
        state: {
          version: 2,
          targets: [{ feature: { type: "CDS", name: "tet", start: 5, end: 130 } }],
        },
      },
    });
  });

  it("opens a virtual gel on the revision it saved, and on the latest when asked", async () => {
    onTypes();
    answer(
      "GET /api/v1/entities/VIEW-000002",
      entity({
        id: VIEW_ID,
        hrid: "VIEW-000002",
        type: "iki/core.View",
        revision: 1,
        values: {
          name: "Digest gel",
          targets: [DIGEST_ID],
          target_revisions: [2],
          viewers: ["gel"],
          state: { version: 2, targets: [{}] },
        },
        refs: {
          [DIGEST_ID]: {
            hrid: "DIG-000001",
            title: "Synthetic digest",
            type: DIGEST.name,
            archived: false,
            purged: false,
          },
        },
      }),
    );
    // Revision 2 had only the backbone's fragment; now the insert's is recorded too.
    answer(`GET /api/v1/entities/${DIGEST_ID}/revisions/2`, {
      number: 2,
      kind: "edited",
      title: "Synthetic digest",
      values: { name: "Synthetic digest", fragments: [BACKBONE] },
      changes: {},
      refs: {},
      files: {},
    });
    answer(`GET /api/v1/entities/${DIGEST_ID}`, digest(3, [BACKBONE, INSERT]));
    const { user } = await renderApp("/entities/VIEW-000002/");
    expect(
      await screen.findByText("Revision 2 of DIG-000001, as the view saved it."),
    ).toBeVisible();
    await screen.findByRole("img", { name: "Virtual gel band pattern" });
    expect(gelLanes()).toEqual(["Synthetic backbone"]);
    await user.click(screen.getByRole("switch", { name: "Show the latest revision" }));
    await waitFor(() => {
      expect(gelLanes()).toEqual(["Synthetic backbone", "Synthetic insert"]);
    });
  });

  it("shows each of several entities in its viewer, at its revision, and saves them all", async () => {
    onTypes();
    answer(
      "GET /api/v1/entities/VIEW-000001",
      entity({
        id: VIEW_ID,
        hrid: "VIEW-000001",
        type: "iki/core.View",
        revision: 3,
        values: {
          name: "pTest and its protein",
          targets: [PLASMID_ID, PROTEIN_ID],
          target_revisions: [2, 2],
          viewers: ["sequence", "sequence"],
          state: {
            version: 2,
            targets: [
              { feature: { type: "CDS", name: "tet", start: 5, end: 130 } },
              { label: "kinase" },
            ],
          },
        },
        // The plasmid was renamed after the view saved its revision 2.
        refs: { [PLASMID_ID]: { ...PLASMID_REF, title: "pTest-bla" }, [PROTEIN_ID]: PROTEIN_REF },
      }),
    );
    answer(`GET /api/v1/entities/${PLASMID_ID}/revisions/2`, {
      number: 2,
      kind: "edited",
      title: "pTest",
      values: { name: "pTest", bases: "ACGT".repeat(40), features: [TET] },
      changes: {},
      refs: {},
      files: {},
    });
    answer(`GET /api/v1/entities/${PLASMID_ID}`, plasmid(5, [TET, BLA]));
    answer(`GET /api/v1/entities/${PROTEIN_ID}/revisions/2`, {
      number: 2,
      kind: "edited",
      title: "ABL1 kinase",
      values: { name: "ABL1 kinase", sequence: "MLEICLKLVG" },
      changes: {},
      refs: {},
      files: {},
    });
    answer(`GET /api/v1/entities/${PROTEIN_ID}`, entity({ hrid: "PRT-000001", revision: 2 }));
    answer(`PATCH /api/v1/entities/${VIEW_ID}`, entity({ hrid: "VIEW-000001", revision: 4 }));
    const { user } = await renderApp("/entities/VIEW-000001/");
    const shows = await screen.findByRole("list", { name: "What it shows" });
    const [first, second] = within(shows).getAllByRole("listitem");
    expect(first).toHaveTextContent(
      "pTest DNA-000001 in the sequence viewer · Revision 2 of DNA-000001, as the view saved it. It’s changed since: it’s at revision 5 now.",
    );
    expect(second).toHaveTextContent(
      "kinase PRT-000001 in the sequence viewer · Revision 2 of PRT-000001, as the view saved it.",
    );
    expect(await screen.findByRole("heading", { name: "Sequence of kinase" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "Sequence of pTest" })).toBeVisible();
    expect(await screen.findByText("10 residues")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save the view" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/entities/${VIEW_ID}`)).toHaveLength(1);
    });
    const [saved] = calls("PATCH", `/api/v1/entities/${VIEW_ID}`);
    expect(saved?.body).toMatchObject({
      values: {
        target_revisions: [2, 2],
        state: {
          version: 2,
          targets: [
            { feature: { type: "CDS", name: "tet", start: 5, end: 130 } },
            { label: "kinase" },
          ],
        },
      },
    });
  });

  it("asks for a reason to save it again in a regulated project", async () => {
    onView(undefined, { correction_reason_required: true });
    const { user } = await renderApp("/entities/VIEW-000001/");
    expect(await screen.findByText("160 bp · 1 feature")).toBeInTheDocument();
    const reason = screen.getByRole("textbox", { name: "Reason for saving it again" });
    await user.click(screen.getByRole("button", { name: "Save the view" }));
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAccessibleDescription(
      "Give a reason for changing a saved value. Changing a saved value on a regulated record needs a reason. It’s kept in its history.",
    );
    expect(calls("PATCH")).toHaveLength(0);
    await user.type(reason, "Show the tet CDS from its corrected start.");
    await user.click(screen.getByRole("button", { name: "Save the view" }));
    await waitFor(() => {
      expect(calls("PATCH", `/api/v1/entities/${VIEW_ID}`)).toHaveLength(1);
    });
    expect(calls("PATCH")[0]?.body).toMatchObject({
      reason: "Show the tet CDS from its corrected start.",
    });
  });

  it("asks for the reason Iki refuses it without, at the reason", async () => {
    onView();
    const refused = "Give a reason for changing a saved value on this record.";
    answer(
      `PATCH /api/v1/entities/${VIEW_ID}`,
      problem(422, "validation_failed", refused, [{ pointer: "#/reason", detail: refused }]),
    );
    const { user } = await renderApp("/entities/VIEW-000001/");
    expect(await screen.findByText("160 bp · 1 feature")).toBeInTheDocument();
    expect(
      screen.queryByRole("textbox", { name: "Reason for saving it again" }),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save the view" }));
    const reason = await screen.findByRole("textbox", { name: "Reason for saving it again" });
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAccessibleDescription(new RegExp(`^${refused}`));
    expect(screen.queryByText("Check the highlighted fields.")).not.toBeInTheDocument();
    answer(`PATCH /api/v1/entities/${VIEW_ID}`, entity({ hrid: "VIEW-000001", revision: 2 }));
    await user.type(reason, "Pinned to the resequenced plasmid.");
    await user.click(screen.getByRole("button", { name: "Save the view" }));
    expect(await screen.findByText("Saved VIEW-000001, revision 2.")).toBeInTheDocument();
    expect(calls("PATCH").map((c) => (c.body as { reason: string }).reason)).toEqual([
      "",
      "Pinned to the resequenced plasmid.",
    ]);
  });
});
