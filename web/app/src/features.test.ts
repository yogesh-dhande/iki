/** The feature editor's logic: what a feature's fields are checked against, and the list
 * a change sends. */

import { describe, expect, it } from "vitest";

import {
  checkFeature,
  draftOf,
  featureShape,
  findFeature,
  newDraft,
  placedByParts,
  withFeature,
  withoutFeature,
  type Bounds,
  type FeatureDraft,
  type FeatureShape,
} from "./features";

const SHAPE: FeatureShape = {
  typeMax: 64,
  nameMax: 200,
  strands: ["forward", "reverse", "none"],
  maxItems: 10000,
};
const CIRCLE: Bounds = { length: 2686, circular: true, noun: "bases" };
const LINE: Bounds = { ...CIRCLE, circular: false };

function draft(overrides: Partial<FeatureDraft> = {}): FeatureDraft {
  return { type: "CDS", name: "lacZα", start: "146", end: "469", strand: "reverse", ...overrides };
}

describe("checking a feature", () => {
  it("takes one inside the sequence, and a position with thousands separators", () => {
    expect(checkFeature(draft(), SHAPE, LINE)).toEqual({});
    expect(checkFeature(draft({ start: "1,000", end: "2,686" }), SHAPE, LINE)).toEqual({});
  });

  it("runs across the origin of a circular sequence only", () => {
    const across = draft({ start: "2600", end: "40" });
    expect(checkFeature(across, SHAPE, CIRCLE)).toEqual({});
    expect(checkFeature(across, SHAPE, LINE)).toEqual({
      end: "The end can’t come before the start: only a circular sequence’s features run across its origin.",
    });
    // One base is a feature of its own, on either.
    expect(checkFeature(draft({ start: "7", end: "7" }), SHAPE, LINE)).toEqual({});
  });

  it("says what's wrong with each field", () => {
    expect(
      checkFeature(
        draft({ type: " ", name: "x".repeat(201), start: "0", end: "2687", strand: "none" }),
        SHAPE,
        CIRCLE,
      ),
    ).toEqual({
      type: "Enter its type, such as CDS or promoter.",
      name: "Use at most 200 characters.",
      start: "Its bases count from 1.",
      end: "It has 2,686 bases: enter 2,686 or less.",
    });
    expect(
      checkFeature(draft({ type: "t".repeat(65), start: "", end: "4.5" }), SHAPE, CIRCLE),
    ).toEqual({
      type: "Use at most 64 characters.",
      start: "Enter the first of its bases, counting from 1.",
      end: "Enter a whole number, such as 146.",
    });
  });

  it("checks only the type and name of one placed by its parts", () => {
    expect(checkFeature(draft({ start: "", end: "" }), SHAPE, LINE, { placed: true })).toEqual({});
  });

  it("checks against the length once there's a sequence to check against", () => {
    const unknown: Bounds = { length: null, circular: false, noun: "bases" };
    expect(checkFeature(draft({ end: "99999" }), SHAPE, unknown)).toEqual({});
  });

  it("refuses one more than the list holds", () => {
    const small = { ...SHAPE, maxItems: 2 };
    expect(checkFeature(draft(), small, LINE, { adding: true, listed: 2 })).toEqual({
      list: "It has 2 features, the most it can hold.",
    });
  });

  it("asks for a strand its field allows", () => {
    const stranded = { ...SHAPE, strands: ["forward", "reverse"] as FeatureShape["strands"] };
    expect(checkFeature(draft({ strand: "none" }), stranded, LINE)).toEqual({
      strand: "Choose a strand.",
    });
  });
});

describe("what its field's schema allows", () => {
  const typed = (items: unknown, maxItems?: number) => ({
    values_schema: {
      properties: {
        features: { anyOf: [{ type: "array", maxItems, items }, { type: "null" }] },
      },
    },
  });

  it("reads the DNA plugin's limits and strands", () => {
    const shape = featureShape(
      typed(
        {
          additionalProperties: false,
          properties: {
            type: { maxLength: 64 },
            name: { maxLength: 200 },
            strand: { enum: ["forward", "reverse", "mixed", "none"] },
          },
        },
        10000,
      ),
      "features",
    );
    expect(shape).toEqual({
      typeMax: 64,
      nameMax: 200,
      strands: ["forward", "reverse", "none"],
      maxItems: 10000,
    });
  });

  it("offers no name or strand where its features have none", () => {
    const shape = featureShape(
      typed({ additionalProperties: false, properties: { type: {}, start: {}, end: {} } }),
      "features",
    );
    expect(shape.nameMax).toBeNull();
    expect(shape.strands).toEqual([]);
    expect(shape.maxItems).toBeNull();
  });
});

describe("the list a change sends", () => {
  const joined = {
    type: "CDS",
    name: "gp41",
    start: 10,
    end: 90,
    strand: "forward",
    operator: "join",
    parts: [
      { start: 10, end: 40, strand: "forward" },
      { start: 60, end: 90, strand: "forward" },
    ],
    qualifiers: { gene: "env", translation: "MRV" },
  };
  const promoter = { type: "promoter", start: 500, end: 530, strand: "forward" };
  const list = [joined, promoter];

  it("keeps the parts, operator and qualifiers of one whose name is changed", () => {
    expect(placedByParts(joined)).toBe(true);
    const edited = draftOf(joined);
    expect(edited).toEqual({
      type: "CDS",
      name: "gp41",
      start: "10",
      end: "90",
      strand: "forward",
    });
    // Its place can't change here, whatever the fields say.
    const { list: next, index } = withFeature(
      list,
      0,
      { ...edited, name: "gp41 (env)", start: "1", strand: "reverse" },
      SHAPE,
    );
    expect(index).toBe(0);
    expect(next[0]).toEqual({ ...joined, name: "gp41 (env)" });
    // Every other feature goes back as it came.
    expect(next[1]).toBe(promoter);
  });

  it("changes where a single-stretch feature lies, keeping its qualifiers", () => {
    const tagged = { ...promoter, name: "P1", qualifiers: { note: "lac" } };
    expect(placedByParts(tagged)).toBe(false);
    const { list: next } = withFeature(
      [tagged],
      0,
      { ...draftOf(tagged), name: "", start: "480", strand: "reverse" },
      SHAPE,
    );
    // A blank name is no name.
    expect(next).toEqual([
      { type: "promoter", start: 480, end: 530, strand: "reverse", qualifiers: { note: "lac" } },
    ]);
  });

  it("adds a new one where it lies along the sequence, as GenBank lists them", () => {
    const added = withFeature(
      list,
      null,
      draft({ start: "200", end: "300", strand: "none" }),
      SHAPE,
    );
    expect(added.index).toBe(1);
    expect(added.list[1]).toEqual({
      type: "CDS",
      name: "lacZα",
      start: 200,
      end: 300,
      strand: "none",
    });
    expect(Object.keys(added.list[1] as object)).toEqual([
      "type",
      "name",
      "start",
      "end",
      "strand",
    ]);
    expect(withFeature(list, null, draft({ start: "900", end: "950" }), SHAPE).index).toBe(2);
    expect(withFeature([], null, draft({ name: " " }), SHAPE).list).toEqual([
      { type: "CDS", start: 146, end: 469, strand: "reverse" },
    ]);
  });

  it("writes no name or strand where its field has none", () => {
    const bare = { ...SHAPE, nameMax: null, strands: [] };
    expect(withFeature([], null, draft(), bare).list).toEqual([
      { type: "CDS", start: 146, end: 469 },
    ]);
  });

  it("removes one", () => {
    expect(withoutFeature(list, 0)).toEqual([promoter]);
  });

  it("starts a new one over the bases selected", () => {
    expect(newDraft({ start: 2600, end: 40 })).toEqual({
      type: "",
      name: "",
      start: "2600",
      end: "40",
      strand: "none",
    });
    expect(newDraft({ start: null, end: null }).start).toBe("");
  });
});

describe("finding the feature edited in what someone else saved", () => {
  const a = { type: "CDS", start: 1, end: 9, qualifiers: { gene: "a", note: "x" } };
  const b = { type: "gene", start: 20, end: 40 };

  it("finds it where it was, or where it moved, however its keys are ordered", () => {
    expect(findFeature([a, b], 1, b)).toBe(1);
    expect(findFeature([b], 1, b)).toBe(0);
    const reordered = { qualifiers: { note: "x", gene: "a" }, end: 9, start: 1, type: "CDS" };
    expect(findFeature([b, reordered], 0, a)).toBe(1);
  });

  it("finds nothing if it was changed or removed", () => {
    expect(findFeature([b], 0, a)).toBeNull();
    expect(findFeature([{ ...a, start: 2 }], 0, a)).toBeNull();
  });
});
