/**
 * A new record from a file, against a fake API: the form runs the type's importer in place,
 * follows the run, and opens, lists or picks what it made; and a new plasmid imports the
 * DNA sequence it is, from its form.
 */

import type { Schemas } from "@ikisci/sdk";
import { act, screen, waitFor, within } from "@testing-library/react";
import type userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { entity, field, KINASE, NO_FACTS, PROTEIN, renderApp } from "./entity-fixtures";
import { ACTION, run } from "./run-fixtures";
import {
  answer,
  calls,
  CLEAN_SCAN,
  FakeEventSource,
  page,
  project,
  respond,
  signedIn,
} from "./test-server";

type User = ReturnType<typeof userEvent.setup>;

const FILE_ID = "00000000-0000-7000-8000-00000000f001";
const DNA_ID = "00000000-0000-7000-8000-00000000d001";
const OTHER_ID = "00000000-0000-7000-8000-00000000d002";
const EVENTS = "/api/v1/runs/RUN-000001/events";

const DNA: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "iki/dna.DNASequence",
  plugin: "iki/dna",
  label: "DNA sequence",
  label_plural: "DNA sequences",
  hrid_prefix: "DNA",
  identity: ["bases"],
  fields: [
    field({ name: "name", label: "Name", type: "string" }),
    field({ name: "description", label: "Description", type: "text" }),
    field({
      name: "bases",
      label: "Bases",
      type: "string",
      required: true,
      immutable: true,
      registry: "identity",
    }),
  ],
};

const PLASMID: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "iki/plasmid.Plasmid",
  plugin: "iki/plasmid",
  label: "Plasmid",
  label_plural: "Plasmids",
  hrid_prefix: "PLS",
  identity: ["sequence"],
  fields: [
    field({
      name: "sequence",
      label: "Sequence",
      type: "ref",
      to: ["iki/dna.DNASequence"],
      required: true,
      immutable: true,
      registry: "identity",
    }),
    field({ name: "name", label: "Name", type: "string" }),
    field({ name: "description", label: "Description", type: "text" }),
  ],
};

function param(
  overrides: Partial<Schemas["ParamOut"]> & Pick<Schemas["ParamOut"], "name" | "label" | "type">,
): Schemas["ParamOut"] {
  return {
    ...field(overrides),
    default: null,
    min: null,
    max: null,
    min_length: null,
    max_length: null,
    pattern: null,
    ...overrides,
  };
}

const IMPORT: Schemas["ActionOut"] = {
  ...ACTION,
  name: "iki/dna.import_sequences",
  plugin: "iki/dna",
  label: "Import DNA sequences from a file",
  description: "Reads a FASTA, GenBank or SnapGene file and registers each record.",
  inputs: [],
  params: [
    param({ name: "file", label: "FASTA, GenBank or SnapGene file", type: "file", required: true }),
    param({
      name: "topology",
      label: "Topology of FASTA records",
      type: "enum",
      values: ["linear", "circular"],
      required: true,
      default: "linear",
    }),
  ],
  params_schema: {
    type: "object",
    properties: {
      file: {
        type: "string",
        format: "uuid",
        title: "FASTA, GenBank or SnapGene file",
        "x-iki-media-types": ["chemical/seq-na-genbank"],
      },
      topology: { type: "string", enum: ["linear", "circular"], default: "linear" },
    },
    required: ["file"],
    additionalProperties: false,
  },
  creates: [
    { type: "iki/dna.DNASequence", cardinality: "many", derived_from: [], receive_into: null },
    { type: "iki/dna.Primer", cardinality: "many", derived_from: [], receive_into: null },
  ],
};

const GENBANK = {
  id: FILE_ID,
  name: "L09137.2.gb",
  media_type: "chemical/seq-na-genbank",
  size: 6044,
  sha256: "x".repeat(64),
  project: null,
  created_by: null,
  created_at: "2026-11-11T09:00:00Z",
  external: false,
  agent: null,
  acquired: null,
  facts: NO_FACTS,
  scan: CLEAN_SCAN,
  used_by: { entities: 0, runs: 0 },
};

const PUC19 = entity({
  id: DNA_ID,
  hrid: "DNA-000001",
  type: DNA.name,
  title: "pUC19",
  values: { name: "pUC19", description: "Cloning vector pUC19c.", bases: "TCGCGCGTTT" },
});
const PBR322 = entity({
  id: OTHER_ID,
  hrid: "DNA-000002",
  type: DNA.name,
  title: "pBR322",
  values: { name: "pBR322", description: "", bases: "TTCTCATGTT" },
});

type Effect = Schemas["RunOut"]["effects"][number];

function made(record: Schemas["EntityOut"], kind: Effect["kind"] = "created"): Effect {
  return { entity: record.id, hrid: record.hrid, type: record.type, kind, revision: 1 };
}

const QUEUED = run({
  action: IMPORT.name,
  inputs: [],
  params: { file: FILE_ID, topology: "linear" },
  status: "queued",
  status_info: {
    name: "queued",
    label: "Queued",
    description: "The run is waiting for compute.",
  },
});

/** The run as it ends: succeeded with `effects`, or as `overrides` say. */
function ended(overrides: Partial<Schemas["RunOut"]>): Schemas["RunOut"] {
  return {
    ...QUEUED,
    status: "succeeded",
    status_info: {
      name: "succeeded",
      label: "Succeeded",
      description: "The run finished and its results were accepted.",
    },
    ...overrides,
  };
}

let current: Schemas["RunOut"];

function onLab(actions: Schemas["ActionOut"][] = [IMPORT], atlas = KINASE): void {
  signedIn();
  answer("GET /api/v1/entity-types", page([DNA, PLASMID, PROTEIN]));
  answer("GET /api/v1/components", page([]));
  answer("GET /api/v1/projects", page([atlas]));
  answer("GET /api/v1/actions", page(actions));
  answer("GET /api/v1/files", page([GENBANK]));
  answer("GET /api/v1/files/count", { total: 1, more_than_total: false });
  answer(
    "GET /api/v1/files/formats",
    page([
      { id: "iki/core.genbank", label: "GenBank", media_type: "chemical/seq-na-genbank", count: 1 },
    ]),
  );
  current = QUEUED;
  answer(`POST /api/v1/actions/${IMPORT.name}/runs`, () => respond(201, QUEUED));
  answer("GET /api/v1/runs/RUN-000001", () => current);
  answer("POST /api/v1/entities/search", (r: { body: { where: { value: string[] } } }) =>
    page([PUC19, PBR322].filter((e) => r.body.where.value.includes(e.hrid))),
  );
}

/** Chooses the GenBank file from the project's files, as the run form's file input does. */
async function chooseFile(user: User, scope: HTMLElement): Promise<void> {
  const file = within(scope).getByRole("group", { name: /FASTA, GenBank or SnapGene file/ });
  await user.click(within(file).getByRole("button", { name: "Or choose one already here" }));
  const picker = await screen.findByRole("dialog", {
    name: "Choose a file for FASTA, GenBank or SnapGene file",
  });
  await user.click(await within(picker).findByRole("radio", { name: "L09137.2.gb" }));
  await waitFor(() => {
    expect(within(file).getByRole("status")).toHaveTextContent("Chosen: L09137.2.gb");
  });
}

/** The run ends as `next`, and its stream says so. */
async function runEnds(next: Schemas["RunOut"]): Promise<void> {
  current = next;
  const stream = FakeEventSource.opened.filter((s) => s.url === EVENTS).at(-1);
  if (!stream) throw new Error("The form isn't following the run");
  await act(async () => {
    stream.send("run", {});
    await Promise.resolve();
  });
}

beforeEach(() => {
  FakeEventSource.opened = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function importing(): Promise<{
  user: User;
  router: Awaited<ReturnType<typeof renderApp>>["router"];
}> {
  const { user, router } = await renderApp(
    "/projects/kinase-atlas/entities/new/?type=iki/dna.DNASequence",
  );
  await user.click(await screen.findByRole("radio", { name: "Import from a file" }));
  return { user, router };
}

describe("a new record, imported from a file", () => {
  it("runs the type's importer, follows it, and opens the record it made", async () => {
    onLab();
    answer("GET /api/v1/entities/DNA-000001", PUC19);
    answer("GET /api/v1/entities/DNA-000001/provenance", {});
    answer("GET /api/v1/entities/DNA-000001/projects", page([]));
    const { user, router } = await renderApp(
      "/projects/kinase-atlas/entities/new/?type=iki/dna.DNASequence",
    );
    // Typed in, to begin with.
    expect(await screen.findByRole("radio", { name: "Type it in" })).toBeChecked();
    expect(screen.getByRole("textbox", { name: /Bases/ })).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Import from a file" }));
    expect(screen.queryByRole("textbox", { name: /Bases/ })).toBeNull();
    expect(screen.getByText(/^Reads a FASTA, GenBank or SnapGene file/)).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Topology of FASTA records" })).toHaveValue(
      "linear",
    );
    const form = screen.getByRole("button", { name: "Import file" }).closest("form") as HTMLElement;
    await user.click(screen.getByRole("button", { name: "Import file" }));
    expect(
      await screen.findByText("Choose a FASTA, GenBank or SnapGene file."),
    ).toBeInTheDocument();
    await chooseFile(user, form);
    await user.type(screen.getByRole("textbox", { name: /Reason/ }), "pUC19 from NCBI");
    await user.click(screen.getByRole("button", { name: "Import file" }));

    // It follows the run, saying why it waits, with a link to it.
    const status = await screen.findByText(/The run is waiting for compute\./);
    expect(status).toHaveTextContent("RUN-000001 · Queued: The run is waiting for compute.");
    expect(within(status).getByRole("link", { name: "RUN-000001" })).toHaveAttribute(
      "href",
      "/runs/RUN-000001/",
    );
    expect(calls("POST", `/api/v1/actions/${IMPORT.name}/runs`).at(-1)?.body).toEqual({
      project: KINASE.id,
      inputs: {},
      params: { file: FILE_ID, topology: "linear" },
      reason: "pUC19 from NCBI",
      reuse: true,
      add_to_project: false,
      labels: [],
      consent: [],
    });
    // What it chose stays, but can't change while it runs.
    expect(screen.getByRole("combobox", { name: "Topology of FASTA records" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Import file" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );

    // Its primers aren't what was asked for: the one DNA sequence opens.
    const primer: Effect = {
      entity: "p1",
      hrid: "PRM-000001",
      type: "iki/dna.Primer",
      kind: "created",
      revision: 1,
    };
    await runEnds(ended({ effects: [made(PUC19), primer] }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/DNA-000001/");
    });
    expect(await screen.findByText("Imported DNA-000001 with RUN-000001.")).toBeInTheDocument();
  });

  it("says a record it found was registered already", async () => {
    onLab();
    answer("GET /api/v1/entities/DNA-000001", PUC19);
    answer("GET /api/v1/entities/DNA-000001/provenance", {});
    answer("GET /api/v1/entities/DNA-000001/projects", page([]));
    const { user, router } = await importing();
    await chooseFile(user, document.body);
    await user.click(screen.getByRole("button", { name: "Import file" }));
    await screen.findByText(/The run is waiting for compute\./);
    await runEnds(ended({ effects: [made(PUC19, "reused")] }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/entities/DNA-000001/");
    });
    expect(
      await screen.findByText(
        "DNA-000001 was registered already: RUN-000001 found it, and it’s opened as it is.",
      ),
    ).toBeInTheDocument();
  });

  it("waits for a file it's uploading before it imports it", async () => {
    onLab();
    // Storage never answers: the file is still on its way.
    answer("POST /api/v1/uploads", () => new Promise<never>(() => undefined));
    const { user } = await importing();
    const file = screen.getByRole("group", { name: /FASTA, GenBank or SnapGene file/ });
    await user.upload(
      within(file).getByLabelText("Upload a file"),
      new File(["LOCUS       SYNPUC19CV"], "L09137.2.gb"),
    );
    const start = screen.getByRole("button", { name: "Import file" });
    await waitFor(() => {
      expect(start).toHaveAttribute("aria-disabled", "true");
    });
    expect(start).toHaveAccessibleDescription("Waiting for L09137.2.gb to finish uploading.");
    await user.click(start);
    expect(calls("POST", `/api/v1/actions/${IMPORT.name}/runs`)).toHaveLength(0);
  });

  it("lists the records of a file that held several", async () => {
    onLab();
    const { user } = await importing();
    await chooseFile(user, document.body);
    await user.click(screen.getByRole("button", { name: "Import file" }));
    await screen.findByText(/The run is waiting for compute\./);
    await runEnds(ended({ effects: [made(PUC19), made(PBR322, "reused")] }));
    const list = await screen.findByRole("list", { name: "What it imported" });
    expect(screen.getByText(/imported 2 DNA sequences/)).toHaveTextContent(
      "RUN-000001 imported 2 DNA sequences.",
    );
    const items = within(list).getAllByRole("listitem");
    expect(items.map((i) => i.textContent)).toEqual([
      "Created DNA-000001 pUC19",
      "Already existed DNA-000002 pBR322",
    ]);
    expect(within(list).getByRole("link", { name: "DNA-000002" })).toHaveAttribute(
      "href",
      "/entities/DNA-000002/",
    );
    // Another file starts over.
    await user.click(screen.getByRole("button", { name: "Import another file" }));
    const file = screen.getByRole("group", { name: /FASTA, GenBank or SnapGene file/ });
    expect(within(file).getByRole("status")).toHaveTextContent("");
  });

  it("says why a run failed, keeping what was chosen to import again", async () => {
    onLab();
    const { user } = await importing();
    await chooseFile(user, document.body);
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Topology of FASTA records" }),
      "circular",
    );
    await user.click(screen.getByRole("button", { name: "Import file" }));
    await screen.findByText(/The run is waiting for compute\./);
    await runEnds(
      ended({
        status: "failed",
        status_info: {
          name: "failed",
          label: "Failed",
          description: "The run ended with an error.",
        },
        error: { code: "command_failed", message: "Line 3 isn't GenBank: LOCUS is missing." },
      }),
    );
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("RUN-000001 · Failed");
    expect(alert).toHaveTextContent("Line 3 isn't GenBank: LOCUS is missing.");
    expect(alert).toHaveTextContent("It imported nothing.");
    const file = screen.getByRole("group", { name: /FASTA, GenBank or SnapGene file/ });
    expect(within(file).getByRole("status")).toHaveTextContent("Chosen: L09137.2.gb");
    expect(screen.getByRole("combobox", { name: "Topology of FASTA records" })).toHaveValue(
      "circular",
    );
    expect(screen.getByRole("button", { name: "Import file" })).not.toHaveAttribute(
      "aria-disabled",
    );
  });

  it("says when a file held none of the type", async () => {
    onLab();
    const { user } = await importing();
    await chooseFile(user, document.body);
    await user.click(screen.getByRole("button", { name: "Import file" }));
    await screen.findByText(/The run is waiting for compute\./);
    await runEnds(
      ended({ messages: [{ level: "warning", text: "Record 1 has no sequence.", entity: null }] }),
    );
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("RUN-000001 finished, but found no DNA sequences in the file.");
    expect(alert).toHaveTextContent("Record 1 has no sequence.");
  });

  it("says why the person can't import one here", async () => {
    onLab([IMPORT], project({ can: { ...KINASE.can, run: ["self_hosted"] } }));
    await renderApp("/projects/kinase-atlas/entities/new/?type=iki/dna.DNASequence");
    const choice = await screen.findByRole("radio", { name: /Import from a file/ });
    expect(choice).toBeDisabled();
    expect(choice.closest("label")).toHaveTextContent(
      "Import from a file: It needs the editor role in Kinase Atlas.",
    );
  });

  it("says when its importer can't run on this deployment", async () => {
    onLab([{ ...IMPORT, available: false, unavailable_reason: "No backend workers run it." }]);
    await renderApp("/projects/kinase-atlas/entities/new/?type=iki/dna.DNASequence");
    const choice = await screen.findByRole("radio", { name: /Import from a file/ });
    expect(choice).toBeDisabled();
    expect(choice.closest("label")).toHaveTextContent(
      "Import from a file: No backend workers run it.",
    );
  });

  it("isn't offered for a type nothing imports", async () => {
    onLab([ACTION]);
    await renderApp("/projects/kinase-atlas/entities/new/?type=iki/dna.DNASequence");
    expect(await screen.findByRole("textbox", { name: /Bases/ })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: /Import from a file/ })).toBeNull();
  });
});

describe("a new plasmid, its sequence imported from a file", () => {
  async function importSequence(user: User): Promise<HTMLElement> {
    await user.click(await screen.findByRole("button", { name: "Import from a file" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Import a DNA sequence from a file",
    });
    await chooseFile(user, dialog);
    await user.click(within(dialog).getByRole("button", { name: "Import file" }));
    await within(dialog).findByText(/The run is waiting for compute\./);
    return dialog;
  }

  it("picks the sequence the run made, fills what's blank from it, and creates the plasmid", async () => {
    onLab();
    answer(
      "POST /api/v1/entities",
      respond(201, {
        ...entity({ hrid: "PLS-000001", type: PLASMID.name }),
        reused: false,
        registered: true,
      }),
    );
    const { user } = await renderApp(
      "/projects/kinase-atlas/entities/new/?type=iki/plasmid.Plasmid",
    );
    // Typed before the import: kept.
    await user.type(
      await screen.findByRole("textbox", { name: /Description/ }),
      "Our stock of pUC19",
    );
    const dialog = await importSequence(user);
    // Pressing Import file in the dialog doesn't create the plasmid.
    expect(calls("POST", "/api/v1/entities")).toEqual([]);
    await runEnds(ended({ effects: [made(PUC19)] }));
    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
    });
    expect(screen.getByRole("combobox", { name: /Sequence/ })).toHaveValue("pUC19 (DNA-000001)");
    expect(screen.getByRole("textbox", { name: /^Name/ })).toHaveValue("pUC19");
    expect(screen.getByRole("textbox", { name: /Description/ })).toHaveValue("Our stock of pUC19");
    expect(
      screen.getByText(
        "Picked DNA-000001 (RUN-000001 imported it), and filled in Name from it. Check the form, then create the plasmid.",
      ),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Create plasmid" }));
    await waitFor(() => {
      expect(calls("POST", "/api/v1/entities").at(-1)?.body).toMatchObject({
        type: PLASMID.name,
        values: { sequence: DNA_ID, name: "pUC19", description: "Our stock of pUC19" },
      });
    });
  });

  it("asks which sequence of several the plasmid is", async () => {
    onLab();
    const { user } = await renderApp(
      "/projects/kinase-atlas/entities/new/?type=iki/plasmid.Plasmid",
    );
    const dialog = await importSequence(user);
    await runEnds(ended({ effects: [made(PUC19), made(PBR322, "reused")] }));
    const which = await within(dialog).findByRole("group", {
      name: "Which is this plasmid’s sequence?",
    });
    expect(within(dialog).getByRole("button", { name: "Pick it" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await user.click(within(which).getByRole("radio", { name: /pBR322 \(DNA-000002\)/ }));
    await user.click(within(dialog).getByRole("button", { name: "Pick it" }));
    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
    });
    expect(screen.getByRole("combobox", { name: /Sequence/ })).toHaveValue("pBR322 (DNA-000002)");
    expect(screen.getByRole("textbox", { name: /^Name/ })).toHaveValue("pBR322");
    expect(screen.getByText(/^Picked DNA-000002/)).toHaveTextContent(
      "Picked DNA-000002 (RUN-000001 found it registered already), and filled in Name from it.",
    );
  });

  it("keeps following the run when its dialog is closed, and picks the sequence when it ends", async () => {
    onLab();
    const { user } = await renderApp(
      "/projects/kinase-atlas/entities/new/?type=iki/plasmid.Plasmid",
    );
    const dialog = await importSequence(user);
    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
    });
    expect(
      screen.getByText("RUN-000001 is importing the file. Its sequence is picked when it ends."),
    ).toBeInTheDocument();
    await runEnds(ended({ effects: [made(PUC19)] }));
    await waitFor(() => {
      expect(screen.getByRole("combobox", { name: /Sequence/ })).toHaveValue("pUC19 (DNA-000001)");
    });
  });

  it("says in its dialog why an import failed, and beside the field once it's closed", async () => {
    onLab();
    const { user } = await renderApp(
      "/projects/kinase-atlas/entities/new/?type=iki/plasmid.Plasmid",
    );
    const dialog = await importSequence(user);
    await runEnds(
      ended({
        status: "failed",
        status_info: {
          name: "failed",
          label: "Failed",
          description: "The run ended with an error.",
        },
        error: { code: "command_failed", message: "Record 1 doesn't start with a LOCUS line." },
      }),
    );
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Record 1 doesn't start with a LOCUS line.",
    );
    const file = within(dialog).getByRole("group", { name: /FASTA, GenBank or SnapGene file/ });
    expect(within(file).getByRole("status")).toHaveTextContent("Chosen: L09137.2.gb");
    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
    });
    expect(
      screen.getByText("RUN-000001 imported no DNA sequence. Open the import to see why."),
    ).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: /Sequence/ })).toHaveValue("");
  });

  it("says why the person can't import a sequence here", async () => {
    onLab([{ ...IMPORT, available: false, unavailable_reason: "No backend workers run it." }]);
    await renderApp("/projects/kinase-atlas/entities/new/?type=iki/plasmid.Plasmid");
    expect(
      await screen.findByText(
        "Importing a DNA sequence from a file: you can’t here. No backend workers run it.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Import from a file" })).toBeNull();
  });
});
