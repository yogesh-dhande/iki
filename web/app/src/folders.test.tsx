/**
 * A project's folders (ADR 0337) against a fake API: the Folders tab's tree and table,
 * making, filing, moving, removing and deleting; the folders a record's page says it's in,
 * and moving it from one or from all of them; its folder changes on its audit trail, apart
 * from its revisions; and filing records picked in a list.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { entity, KINASE, nth, PROTEIN, PROTEIN_ID, renderApp, withTypes } from "./entity-fixtures";
import { pathText, validateFolderSearch } from "./folders";
import { eventText } from "./pages/record-folder-trail";
import { answer, calls, page, project, type Sent } from "./test-server";

const BASE = `/api/v1/projects/${KINASE.id}`;
const CLONING = "00000000-0000-7000-8000-0000000f0001";
const ROUND_2 = "00000000-0000-7000-8000-0000000f0002";
const MAPS = "00000000-0000-7000-8000-0000000f0003";
const ENTRY_ID = "00000000-0000-7000-8000-00000000e0e1";

function folder(id: string, name: string, parent: string | null, subfolders = false) {
  return {
    kind: "folder" as const,
    id,
    name,
    parent_id: parent,
    position: 0,
    has_subfolders: subfolders,
  };
}

function record(overrides: Partial<Schemas["FolderEntity"]> = {}): Schemas["FolderEntity"] {
  return {
    kind: "entity",
    id: ENTRY_ID,
    hrid: "NBE-000004",
    title: "Gibson assembly of pUC19-GFP",
    type: "iki/protein.Protein",
    archived: false,
    locked: true,
    updated_at: "2026-11-30T10:00:00Z",
    ...overrides,
  };
}

const PATHS: Record<string, Schemas["FolderCrumb"][]> = {
  [CLONING]: [{ id: CLONING, name: "Cloning" }],
  [ROUND_2]: [
    { id: CLONING, name: "Cloning" },
    { id: ROUND_2, name: "Round 2 minipreps" },
  ],
  [MAPS]: [{ id: MAPS, name: "Plasmid maps" }],
};

/** The project's folders whose names have what's typed in them, as the API finds them. */
function foldersNamedLike(query: URLSearchParams) {
  const q = (query.get("q") ?? "").toLowerCase();
  const all = [
    { ...folder(CLONING, "Cloning", null), path: PATHS[CLONING] },
    { ...folder(MAPS, "Plasmid maps", null), path: PATHS[MAPS] },
    { ...folder(ROUND_2, "Round 2 minipreps", CLONING), path: PATHS[ROUND_2] },
  ];
  return page(all.filter((f) => f.name.toLowerCase().includes(q)));
}

/** The project, its folders and what's in them: the top level holds Cloning, Plasmid maps
 * and an unfiled notebook entry; Cloning holds Round 2 minipreps. */
function onFolders(can: Partial<Schemas["ProjectCan"]> = {}) {
  withTypes();
  answer("GET /api/v1/projects", page([project({ can: { ...KINASE.can, ...can } })]));
  answer(`GET ${BASE}/members`, page([]));
  answer("GET /api/v1/entities/counts", {
    total: 1,
    types: [{ type: "iki/protein.Protein", label: "Protein", count: 1 }],
  });
  answer(`GET ${BASE}/folder-contents`, ({ query }: Sent) => {
    const at = query.get("folder");
    const onlyFolders = query.get("kind") === "folder";
    const items =
      at === CLONING
        ? [folder(ROUND_2, "Round 2 minipreps", CLONING)]
        : at === ROUND_2
          ? onlyFolders
            ? []
            : [record({ id: PROTEIN_ID, hrid: "PRT-000001", title: "ABL1 kinase", locked: false })]
          : at === MAPS
            ? []
            : [
                folder(CLONING, "Cloning", null, true),
                folder(MAPS, "Plasmid maps", null),
                ...(onlyFolders ? [] : [record()]),
              ];
    return { items, next_cursor: null, breadcrumb: at ? (PATHS[at] ?? []) : [] };
  });
  answer(`GET ${BASE}/folders`, ({ query }: Sent) => foldersNamedLike(query));
  answer(`POST ${BASE}/folder-placements`, ({ body }: Sent) => ({
    records: (body as { entities: string[] }).entities,
  }));
  answer(`POST ${BASE}/folder-moves`, { folders: [] });
  answer(`POST ${BASE}/folders`, ({ body }: Sent) => ({
    ...folder("00000000-0000-7000-8000-0000000f0009", (body as { name: string }).name, null),
  }));
  answer(`DELETE ${BASE}/folders/${CLONING}`, new Response(null, { status: 204 }));
}

describe("the Folders tab's address", () => {
  it("keeps a folder's ID, a type and an order, and nothing else", () => {
    expect(
      validateFolderSearch({ folder: CLONING, type: "iki/dna.Plasmid", sort: "-updated_at", x: 1 }),
    ).toEqual({ folder: CLONING, type: "iki/dna.Plasmid", sort: "-updated_at" });
    expect(validateFolderSearch({ folder: "../etc", type: "Plasmid", sort: "name" })).toEqual({});
  });

  it("says a path as people read it, the top level as the project's", () => {
    expect(pathText(PATHS[ROUND_2] ?? [])).toBe("Cloning › Round 2 minipreps");
    expect(pathText([])).toBe("Top level");
  });
});

describe("a project's folders", () => {
  it("lists the top level's folders, then the records filed in none, in a tree and a table", async () => {
    onFolders();
    const { user } = await renderApp("/projects/kinase-atlas/folders/");
    const table = await screen.findByRole("table", { name: "Top level" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getByRole("rowheader").textContent)).toEqual([
      "Cloning",
      "Plasmid maps",
      "Gibson assembly of pUC19-GFPNBE-000004",
    ]);
    expect(within(nth(rows, 2)).getByText("Locked")).toBeInTheDocument();
    const tree = screen.getByRole("navigation", { name: "Folders" });
    expect(within(tree).getByRole("link", { name: "Top level" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    // Cloning has folders of its own, shown on asking.
    expect(within(tree).queryByRole("link", { name: "Round 2 minipreps" })).not.toBeInTheDocument();
    await user.click(within(tree).getByRole("button", { name: "Show folders in Cloning" }));
    expect(
      await within(tree).findByRole("link", { name: "Round 2 minipreps" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Filing never changes a record/)).toBeInTheDocument();
    // Going in and back out leaves it open, as a file browser does.
    await user.click(within(tree).getByRole("link", { name: "Round 2 minipreps" }));
    await screen.findByRole("table", { name: "Round 2 minipreps" });
    await user.click(within(tree).getByRole("link", { name: "Top level" }));
    await screen.findByRole("table", { name: "Top level" });
    expect(within(tree).getByRole("link", { name: "Round 2 minipreps" })).toBeInTheDocument();
    await user.click(within(tree).getByRole("button", { name: "Hide folders in Cloning" }));
    expect(within(tree).queryByRole("link", { name: "Round 2 minipreps" })).not.toBeInTheDocument();
  });

  it("files a record from the top level in a folder found by name", async () => {
    onFolders();
    const { user } = await renderApp("/projects/kinase-atlas/folders/");
    await screen.findByRole("table", { name: "Top level" });
    await user.click(
      screen.getByRole("checkbox", { name: "Select Gibson assembly of pUC19-GFP (NBE-000004)" }),
    );
    // At the top level it's in no folder: it's moved into one, not added beside where it is.
    expect(screen.queryByRole("button", { name: "Add to folder…" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Move to…" }));
    const picker = await screen.findByRole("dialog", { name: "Move NBE-000004 to" });
    const list = within(picker).getByRole("group", { name: "Folder" });
    await within(list).findByRole("radio", { name: "Plasmid maps" });
    const found = within(list).getByRole("list");
    expect(found).not.toHaveAttribute("aria-busy");
    // What was found before stays while what's typed is looked for, marked busy: what's
    // in it then may go.
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => {
      release = done;
    });
    answer(`GET ${BASE}/folders`, async ({ query }: Sent) => {
      await held;
      return foldersNamedLike(query);
    });
    await user.type(within(picker).getByRole("searchbox", { name: "Find a folder" }), "round");
    expect(found).toHaveAttribute("aria-busy", "true");
    expect(within(list).getByRole("radio", { name: "Plasmid maps" })).toBeInTheDocument();
    release();
    await waitFor(() => {
      expect(found).not.toHaveAttribute("aria-busy");
    });
    expect(within(list).queryByRole("radio", { name: "Plasmid maps" })).toBeNull();
    await user.click(await within(picker).findByRole("radio", { name: /Round 2 minipreps/ }));
    expect(within(picker).getByText("in Cloning")).toBeInTheDocument();
    await user.click(within(picker).getByRole("button", { name: "Move" }));
    await screen.findByText(/Moved NBE-000004 to Round 2 minipreps\./);
    expect(calls("POST", `${BASE}/folder-placements`).map((c) => c.body)).toEqual([
      { entities: [ENTRY_ID], from_folder: null, to_folder: ROUND_2, only: false },
    ]);
  });

  it("adds a record in a folder to another, keeping it where it is", async () => {
    onFolders();
    const { user } = await renderApp(`/projects/kinase-atlas/folders/?folder=${ROUND_2}`);
    await screen.findByRole("table", { name: "Round 2 minipreps" });
    await user.click(screen.getByRole("button", { name: "Actions for PRT-000001" }));
    await user.click(await screen.findByRole("menuitem", { name: "Add to folder…" }));
    const picker = await screen.findByRole("dialog", { name: "Add PRT-000001 to a folder" });
    expect(picker).toHaveTextContent("It stays in Round 2 minipreps too.");
    await user.click(await within(picker).findByRole("radio", { name: "Cloning" }));
    await user.click(within(picker).getByRole("button", { name: "Add to folder" }));
    await screen.findByText(/Added PRT-000001 to Cloning\. It’s still where it was too\./);
    expect(calls("POST", `${BASE}/folder-placements`).map((c) => c.body)).toEqual([
      { entities: [PROTEIN_ID], from_folder: null, to_folder: CLONING, only: false },
    ]);
  });

  it("moves a folder into another, but never into itself", async () => {
    onFolders();
    const { user } = await renderApp("/projects/kinase-atlas/folders/");
    await screen.findByRole("table", { name: "Top level" });
    await user.click(screen.getByRole("button", { name: "Actions for Plasmid maps" }));
    await user.click(await screen.findByRole("menuitem", { name: "Move to…" }));
    const picker = await screen.findByRole("dialog", { name: "Move 1 folder to" });
    await within(picker).findByRole("radio", { name: "Cloning" });
    expect(within(picker).queryByRole("radio", { name: /Plasmid maps/ })).not.toBeInTheDocument();
    await user.click(within(picker).getByRole("radio", { name: "Cloning" }));
    await user.click(within(picker).getByRole("button", { name: "Move" }));
    await screen.findByText("Moved 1 folder to Cloning.");
    expect(calls("POST", `${BASE}/folder-moves`).map((c) => c.body)).toEqual([
      { folders: [{ id: MAPS }], parent: CLONING },
    ]);
  });

  it("takes a record out of the folder you're in, saying nothing is deleted", async () => {
    onFolders();
    const { user } = await renderApp(`/projects/kinase-atlas/folders/?folder=${ROUND_2}`);
    await screen.findByRole("table", { name: "Round 2 minipreps" });
    const path = screen.getByRole("navigation", { name: "Folder path" });
    expect(
      within(path)
        .getAllByRole("listitem")
        .map((li) => li.textContent),
    ).toEqual(["Top level", "Cloning", "Round 2 minipreps"]);
    await user.click(screen.getByRole("button", { name: "Actions for PRT-000001" }));
    await user.click(await screen.findByRole("menuitem", { name: "Remove from this folder" }));
    await screen.findByText("Removed PRT-000001 from this folder. No records were deleted.");
    expect(calls("POST", `${BASE}/folder-placements`).map((c) => c.body)).toEqual([
      { entities: [PROTEIN_ID], from_folder: ROUND_2, to_folder: null, only: false },
    ]);
  });

  it("starts a notebook entry in the folder you're in, filed there as it's made", async () => {
    onFolders();
    answer(
      "GET /api/v1/entity-types",
      page([
        PROTEIN,
        {
          ...PROTEIN,
          name: "iki/core.NotebookEntry",
          plugin: "iki/core",
          label: "Notebook entry",
          label_plural: "Notebook entries",
          ancestors: ["iki/core.Entity"],
          hrid_prefix: "NBK",
          identity: [],
        },
      ]),
    );
    answer(
      "POST /api/v1/entities",
      entity({ id: ENTRY_ID, hrid: "NBK-000012", type: "iki/core.NotebookEntry" }),
    );
    const { user, router } = await renderApp(`/projects/kinase-atlas/folders/?folder=${ROUND_2}`);
    await screen.findByRole("table", { name: "Round 2 minipreps" });
    await user.click(await screen.findByRole("button", { name: "New entry" }));
    await user.click(await screen.findByRole("menuitem", { name: "Blank note" }));
    const dialog = await screen.findByRole("alertdialog", { name: "New note" });
    expect(dialog).toHaveTextContent("It’s filed in Round 2 minipreps.");
    await user.type(
      within(dialog).getByRole("textbox", { name: /Title/ }),
      "Colony PCR of pUC19-GFP clones",
    );
    await user.click(within(dialog).getByRole("button", { name: "Create and start writing" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/NBK-000012/");
    });
    expect(calls("POST", "/api/v1/entities")[0]?.body).toEqual({
      project: KINASE.id,
      type: "iki/core.NotebookEntry",
      values: { title: "Colony PCR of pUC19-GFP clones" },
      reason: "",
      folder: ROUND_2,
    });
  });

  it("makes a folder inside the one you're in", async () => {
    onFolders();
    const { user } = await renderApp(`/projects/kinase-atlas/folders/?folder=${CLONING}`);
    await screen.findByRole("table", { name: "Cloning" });
    await user.click(screen.getByRole("button", { name: "New folder" }));
    const dialog = await screen.findByRole("dialog", { name: "New folder" });
    await user.click(within(dialog).getByRole("button", { name: "Create folder" }));
    expect(await within(dialog).findByText("Give the folder a name.")).toBeInTheDocument();
    await user.type(within(dialog).getByRole("textbox", { name: "Name" }), "Round 3 colony PCR");
    await user.click(within(dialog).getByRole("button", { name: "Create folder" }));
    await screen.findByText("Created Round 3 colony PCR in Cloning.");
    expect(calls("POST", `${BASE}/folders`).map((c) => c.body)).toEqual([
      { name: "Round 3 colony PCR", parent: CLONING, position: 0 },
    ]);
  });

  it("deletes a folder with things in it the way chosen, and no record with it", async () => {
    onFolders();
    const { user } = await renderApp(`/projects/kinase-atlas/folders/?folder=${CLONING}`);
    await screen.findByRole("table", { name: "Cloning" });
    await user.click(screen.getByRole("button", { name: "Actions for Cloning" }));
    await user.click(await screen.findByRole("menuitem", { name: "Delete…" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Delete Cloning?" });
    expect(dialog).toHaveTextContent("Deleting a folder never deletes a record.");
    const mode = await within(dialog).findByRole("group", { name: "What happens to what’s in it" });
    expect(
      within(mode).getByRole("radio", { name: /Move its contents to the top level/ }),
    ).toBeChecked();
    await user.click(
      within(mode).getByRole("radio", { name: /Delete it and every folder inside it/ }),
    );
    await user.click(within(dialog).getByRole("button", { name: "Delete folder" }));
    await screen.findByText("Deleted Cloning. No records were deleted.");
    const [sent] = calls("DELETE", `${BASE}/folders/${CLONING}`);
    expect(sent?.query.get("mode")).toBe("remove_tree");
  });

  it("offers a Viewer no changes, only the folders and what they can open", async () => {
    onFolders({ edit: false });
    await renderApp("/projects/kinase-atlas/folders/");
    await screen.findByRole("table", { name: "Top level" });
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New folder" })).not.toBeInTheDocument();
    expect(screen.getByText(/Folders list only the records you can open/)).toBeInTheDocument();
  });
});

/** A record in two folders of its project: Round 2 minipreps and Plasmid maps. */
function onFiledRecord() {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN]));
  answer("GET /api/v1/projects", page([KINASE]));
  const ref = { id: KINASE.id, name: KINASE.name, slug: KINASE.slug };
  answer("GET /api/v1/entities/PRT-000001", entity({ projects: [ref], locked: true }));
  answer(
    "GET /api/v1/entities/PRT-000001/folders",
    page([
      { project: ref, breadcrumb: PATHS[ROUND_2] },
      { project: ref, breadcrumb: PATHS[MAPS] },
    ]),
  );
  answer(
    `GET ${BASE}/folders`,
    page([
      { ...folder(CLONING, "Cloning", null), path: PATHS[CLONING] },
      { ...folder(MAPS, "Plasmid maps", null), path: PATHS[MAPS] },
      { ...folder(ROUND_2, "Round 2 minipreps", CLONING), path: PATHS[ROUND_2] },
    ]),
  );
  answer(`POST ${BASE}/folder-placements`, { entities: [PROTEIN_ID] });
}

describe("a record's folders", () => {
  it("are under its title, each a link and removable, without deleting it", async () => {
    onFiledRecord();
    const { user } = await renderApp("/entities/PRT-000001/");
    const list = await screen.findByRole("list", { name: "In folders" });
    expect(within(list).getByRole("link", { name: "Cloning › Round 2 minipreps" })).toHaveAttribute(
      "href",
      `/projects/kinase-atlas/folders/?folder=${ROUND_2}`,
    );
    await user.click(within(list).getByRole("button", { name: "Remove from Plasmid maps" }));
    await screen.findByText("Removed PRT-000001 from Plasmid maps. It’s still in Kinase Atlas.");
    expect(calls("POST", `${BASE}/folder-placements`).map((c) => c.body)).toEqual([
      { entities: [PROTEIN_ID], from_folder: MAPS, to_folder: null, only: false },
    ]);
  });

  it("moves it from one folder it's in, or from every one", async () => {
    onFiledRecord();
    const { user } = await renderApp("/entities/PRT-000001/");
    await screen.findByRole("list", { name: "In folders" });
    await user.click(screen.getByRole("button", { name: "More actions for PRT-000001" }));
    await user.click(await screen.findByRole("menuitem", { name: "Move to folder…" }));
    const picker = await screen.findByRole("dialog", { name: "Move PRT-000001 to a folder" });
    expect(picker).toHaveTextContent("Filing never changes the record");
    const from = within(picker).getByRole("group", { name: "Move it from" });
    // Above the folders: those found, as they come and as people type, never move it.
    const find = within(picker).getByRole("searchbox", { name: "Find a folder" });
    expect(from.compareDocumentPosition(find) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await user.click(within(from).getByRole("radio", { name: /Every folder it’s in/ }));
    await user.click(await within(picker).findByRole("radio", { name: "Cloning" }));
    await user.click(within(picker).getByRole("button", { name: "Move" }));
    await screen.findByText("Moved PRT-000001 to Cloning.");
    expect(calls("POST", `${BASE}/folder-placements`).map((c) => c.body)).toEqual([
      { entities: [PROTEIN_ID], from_folder: null, to_folder: CLONING, only: true },
    ]);
  });

  it("are changed on its audit trail apart from its revisions", async () => {
    onFiledRecord();
    answer("GET /api/v1/entities/PRT-000001/revisions", page([]));
    answer("GET /api/v1/entities/PRT-000001/contributors", page([]));
    answer(
      "GET /api/v1/entities/PRT-000001/organization-events",
      page([
        {
          id: "00000000-0000-7000-8000-0000000ee001",
          occurred_at: "2026-11-30T10:00:00Z",
          action: "folder.entity_moved",
          project: { id: KINASE.id, name: KINASE.name, slug: KINASE.slug },
          actor_id: null,
          actor_name: "Ada Lovelace",
          actor_email: "ada@example.com",
          via: "web",
          before: PATHS[MAPS] ?? [],
          after: PATHS[ROUND_2] ?? [],
        },
      ]),
    );
    await renderApp("/entities/PRT-000001/audit/");
    const section = await screen.findByRole("region", { name: "Folder changes" });
    expect(section).toHaveTextContent("Filing isn’t a revision.");
    expect(section).toHaveTextContent("Moved from Plasmid maps to Cloning › Round 2 minipreps");
    expect(section).toHaveTextContent("By Ada Lovelace · 30 Nov 2026");
  });

  it("name each project as it was called then, beside today's name", async () => {
    onFiledRecord();
    answer("GET /api/v1/entities/PRT-000001/revisions", page([]));
    answer("GET /api/v1/entities/PRT-000001/contributors", page([]));
    const moved = {
      occurred_at: "2026-11-30T10:00:00Z",
      action: "folder.entity_moved" as const,
      actor_id: null,
      actor_name: "Ada Lovelace",
      actor_email: "ada@example.com",
      via: "web",
      before: PATHS[MAPS] ?? [],
      after: PATHS[ROUND_2] ?? [],
    };
    answer(
      "GET /api/v1/entities/PRT-000001/organization-events",
      page([
        {
          ...moved,
          id: "00000000-0000-7000-8000-0000000ee001",
          project: { id: KINASE.id, name: KINASE.name, slug: KINASE.slug },
          recorded_project_name: "ABL1 Atlas",
        },
        {
          ...moved,
          id: "00000000-0000-7000-8000-0000000ee002",
          project: {
            id: "00000000-0000-7000-8000-0000000000d9",
            name: "Cloning Core",
            slug: "core",
          },
          recorded_project_name: "Cloning Core",
        },
      ]),
    );
    await renderApp("/entities/PRT-000001/audit/");
    const section = await screen.findByRole("region", { name: "Folder changes" });
    const [renamed, same] = within(section).getAllByRole("listitem");
    expect(renamed).toHaveTextContent(
      `in the web app · in ABL1 Atlas (current name: ${KINASE.name})`,
    );
    expect(same).toHaveTextContent(/in the web app · in Cloning Core$/);
  });

  it("are said in words for each kind of change", () => {
    const base = {
      id: "e",
      occurred_at: "2026-11-30T10:00:00Z",
      project: { id: KINASE.id, name: KINASE.name, slug: KINASE.slug },
      actor_id: null,
      actor_name: "",
      actor_email: "",
      via: "web",
    };
    const maps = PATHS[MAPS] ?? [];
    expect(eventText({ ...base, action: "folder.entity_added", before: [], after: maps })).toBe(
      "Added to Plasmid maps",
    );
    expect(eventText({ ...base, action: "folder.entity_removed", before: maps, after: [] })).toBe(
      "Removed from Plasmid maps",
    );
    expect(
      eventText({
        ...base,
        action: "folder.path_changed",
        before: maps,
        after: [{ id: MAPS, name: "Vector maps" }],
      }),
    ).toBe("Folder Plasmid maps is now Vector maps");
  });
});

describe("records picked in a list", () => {
  // jsdom lays nothing out; the grid draws the rows that fit in its scrolling region.
  const sizes = { clientHeight: 600, clientWidth: 1000, offsetHeight: 600, offsetWidth: 1000 };
  const saved: Record<string, PropertyDescriptor | undefined> = {};
  beforeAll(() => {
    for (const [name, value] of Object.entries(sizes)) {
      saved[name] = Object.getOwnPropertyDescriptor(HTMLElement.prototype, name);
      Object.defineProperty(HTMLElement.prototype, name, { configurable: true, get: () => value });
    }
  });
  afterAll(() => {
    for (const [name, descriptor] of Object.entries(saved)) {
      if (descriptor) Object.defineProperty(HTMLElement.prototype, name, descriptor);
    }
  });

  it("are moved to one folder only, from wherever each was", async () => {
    withTypes();
    answer("GET /api/v1/projects", page([KINASE]));
    answer(`GET ${BASE}/members`, page([]));
    answer("GET /api/v1/entities/counts", {
      total: 1,
      types: [{ type: "iki/protein.Protein", label: "Protein", count: 1 }],
    });
    answer("POST /api/v1/entities/search", page([entity()]));
    answer(
      `GET ${BASE}/folders`,
      page([{ ...folder(MAPS, "Plasmid maps", null), path: PATHS[MAPS] }]),
    );
    answer(`POST ${BASE}/folder-placements`, { entities: [PROTEIN_ID] });
    const { user } = await renderApp("/projects/kinase-atlas/entities/?type=iki/protein.Protein");
    await screen.findByRole("table", { name: "1 protein" });
    await user.click(await screen.findByRole("checkbox", { name: "Select PRT-000001" }));
    await user.click(screen.getByRole("button", { name: "Move to folder…" }));
    const picker = await screen.findByRole("dialog", { name: "Move PRT-000001 to a folder" });
    expect(picker).toHaveTextContent("It leaves every other folder in Kinase Atlas");
    await user.click(await within(picker).findByRole("radio", { name: /Plasmid maps/ }));
    await user.click(within(picker).getByRole("button", { name: "Move" }));
    await waitFor(() => {
      expect(calls("POST", `${BASE}/folder-placements`).map((c) => c.body)).toEqual([
        { entities: [PROTEIN_ID], from_folder: null, to_folder: MAPS, only: true },
      ]);
    });
    await screen.findByText("Moved PRT-000001 to Plasmid maps.");
  });
});
