/** Finding a type's importers from what actions declare, and what an imported record fills. */

import type { Schemas } from "@ikisci/sdk";
import { describe, expect, it } from "vitest";

import { entity, field, KINASE, nth, PROTEIN } from "./entity-fixtures";
import { cantRun, fileParam, filledFrom, imported, importersOf } from "./importers";
import { ACTION, run } from "./run-fixtures";
import { project } from "./test-server";

type Action = Schemas["ActionOut"];
type Param = Action["params"][number];

function param(overrides: Partial<Param> & Pick<Param, "name" | "label" | "type">): Param {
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

const FILE = param({ name: "file", label: "FASTA or GenBank file", type: "file", required: true });
const TOPOLOGY = param({
  name: "topology",
  label: "Topology of FASTA records",
  type: "enum",
  values: ["linear", "circular"],
  required: true,
  default: "linear",
});

function action(overrides: Partial<Action>): Action {
  return { ...ACTION, inputs: [], params: [FILE, TOPOLOGY], creates: [], ...overrides };
}

const DNA: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "iki/dna.DNASequence",
  plugin: "iki/dna",
  label: "DNA sequence",
  label_plural: "DNA sequences",
  hrid_prefix: "DNA",
  subtypes: ["acme/dna.Construct"],
  identity: ["bases"],
  fields: [
    field({ name: "name", label: "Name", type: "string" }),
    field({ name: "description", label: "Description", type: "text" }),
    field({ name: "bases", label: "Bases", type: "string", required: true }),
    field({ name: "topology", label: "Topology", type: "enum", values: ["linear", "circular"] }),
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
    }),
    field({ name: "name", label: "Name", type: "string" }),
    field({ name: "description", label: "Description", type: "text" }),
    // Named as the sequence's, but a different kind of value: not filled from it.
    field({ name: "topology", label: "Topology", type: "string" }),
    field({ name: "notes", label: "Notes", type: "text" }),
  ],
};

const TYPES = [DNA, PLASMID, PROTEIN];

const SEQUENCES = action({
  name: "iki/dna.import_sequences",
  label: "Import DNA sequences from a file",
  creates: [
    { type: "iki/dna.DNASequence", cardinality: "many", derived_from: [], receive_into: null },
    { type: "iki/dna.Primer", cardinality: "many", derived_from: [], receive_into: null },
  ],
});
const PRIMERS = action({
  name: "iki/dna.import_primers",
  label: "Import primers from a CSV file",
  creates: [{ type: "iki/dna.Primer", cardinality: "many", derived_from: [], receive_into: null }],
});

describe("a type's importers", () => {
  it("are the actions that read one file, take no records, and make the type", () => {
    const takesRecords = action({
      ...SEQUENCES,
      name: "iki/dna.annotate",
      inputs: ACTION.inputs,
    });
    const twoFiles = action({
      ...SEQUENCES,
      name: "iki/dna.merge",
      params: [FILE, { ...FILE, name: "other", label: "Other file" }],
    });
    const asksMore = action({
      ...SEQUENCES,
      name: "iki/dna.fetch",
      params: [FILE, { ...TOPOLOGY, default: null }],
    });
    const noFile = action({ ...SEQUENCES, name: "iki/dna.design", params: [TOPOLOGY] });
    expect(
      importersOf([takesRecords, twoFiles, asksMore, noFile, SEQUENCES, ACTION], TYPES, [
        "iki/dna.DNASequence",
      ]).map((a) => a.name),
    ).toEqual(["iki/dna.import_sequences"]);
    expect(fileParam(SEQUENCES)).toBe(FILE);
    expect(fileParam(asksMore)).toBeUndefined();
  });

  it("are its own where it has them, and otherwise those that make it beside others", () => {
    expect(importersOf([SEQUENCES, PRIMERS], TYPES, ["iki/dna.Primer"]).map((a) => a.name)).toEqual(
      ["iki/dna.import_primers"],
    );
    expect(importersOf([SEQUENCES], TYPES, ["iki/dna.Primer"]).map((a) => a.name)).toEqual([
      "iki/dna.import_sequences",
    ]);
  });

  it("include those that make one of its subtypes", () => {
    const constructs = action({
      ...SEQUENCES,
      name: "acme/dna.import_constructs",
      label: "Import constructs",
      creates: [
        { type: "acme/dna.Construct", cardinality: "many", derived_from: [], receive_into: null },
      ],
    });
    expect(
      importersOf([SEQUENCES, constructs], TYPES, ["iki/dna.DNASequence"]).map((a) => a.label),
    ).toEqual(["Import constructs", "Import DNA sequences from a file"]);
  });

  it("say why the person can't run one here", () => {
    expect(cantRun(SEQUENCES, KINASE)).toBeNull();
    expect(
      cantRun(
        { ...SEQUENCES, available: false, unavailable_reason: "No backend workers run it." },
        KINASE,
      ),
    ).toBe("No backend workers run it.");
    expect(
      cantRun(
        { ...SEQUENCES, tier: "container", needs: "runner" },
        project({ can: { ...KINASE.can, run: ["backend"] } }),
      ),
    ).toBe("It needs the runner role in Kinase Atlas.");
    expect(cantRun(SEQUENCES, project({ archived: true }))).toBe(
      "Kinase Atlas is archived, so nothing new can run in it.",
    );
  });
});

describe("what an import made", () => {
  it("is what it created or found of the type, not what it updated or made beside it", () => {
    const done = run({
      status: "succeeded",
      effects: [
        {
          entity: "e1",
          hrid: "DNA-000001",
          type: "iki/dna.DNASequence",
          kind: "created",
          revision: 1,
        },
        {
          entity: "e2",
          hrid: "DNA-000002",
          type: "acme/dna.Construct",
          kind: "reused",
          revision: null,
        },
        { entity: "e3", hrid: "PRM-000001", type: "iki/dna.Primer", kind: "created", revision: 1 },
        {
          entity: "e4",
          hrid: "DNA-000003",
          type: "iki/dna.DNASequence",
          kind: "updated",
          revision: 2,
        },
      ],
    });
    expect(imported(done, TYPES, ["iki/dna.DNASequence"]).map((e) => e.hrid)).toEqual([
      "DNA-000001",
      "DNA-000002",
    ]);
  });

  it("is picked, and fills the form's blank fields it has the same kind of value for", () => {
    const sequence = entity({
      id: "00000000-0000-7000-8000-00000000d001",
      hrid: "DNA-000001",
      type: "iki/dna.DNASequence",
      title: "pUC19",
      values: {
        name: "pUC19",
        description: "Cloning vector pUC19c, complete sequence.",
        topology: "circular",
        bases: "TCGCGCGTTT",
      },
    });
    const fields = PLASMID.fields;
    const sequenceField = nth(fields, 0);
    const { drafts, filled } = filledFrom(
      PLASMID,
      fields,
      { sequence: null, name: "", description: "My own words", topology: "", notes: "" },
      sequenceField,
      sequence,
      DNA,
    );
    expect(drafts).toEqual({
      sequence: { id: sequence.id, hrid: "DNA-000001", title: "pUC19" },
      name: "pUC19",
      // Typed already: kept.
      description: "My own words",
      topology: "",
      notes: "",
    });
    expect(filled).toEqual(["Name"]);
  });
});
