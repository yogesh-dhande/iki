/** When a record's change needs a reason (ADR 0392), as the forms ask for one. */

import type { Problem } from "@ikisci/sdk";
import { describe, expect, it } from "vitest";

import {
  entryFlags,
  hasSavedValue,
  keepsItems,
  lapseText,
  onlyAdds,
  reasonFor,
  recordsNeeding,
  recordsReasonText,
  refusedReason,
  updatedRecords,
  valueReason,
  type ReasonCause,
} from "./change-reasons";
import { field } from "./entity-fixtures";
import { NO_RULES } from "./entity-values";

describe("a change's reason", () => {
  it("counts zero and false as saved values, and nothing, blanks and empties as none", () => {
    expect([0, false, "0", 98.2, ["a"], { unit: "mL" }].map(hasSavedValue)).toEqual([
      true,
      true,
      true,
      true,
      true,
      true,
    ]);
    expect([null, undefined, "", [], {}].map(hasSavedValue)).toEqual([
      false,
      false,
      false,
      false,
      false,
    ]);
  });

  it("is needed to change a regulated record's saved value, not to fill an empty one", () => {
    const flags = { savedFields: ["purity"] };
    expect(reasonFor(flags, ["purity"])).toBe("correction");
    expect(reasonFor(flags, ["column"])).toBeNull();
    expect(reasonFor(flags, [])).toBeNull();
  });

  it("is needed for any change that lapses a pending signature, first fills too", () => {
    const flags = { editReasonRequired: true, lapsesSignature: true, savedFields: [] };
    expect(reasonFor(flags, ["yield_mg"])).toBe("lapse");
    expect(reasonFor({ editReasonRequired: true }, ["yield_mg"])).toBe("reopened");
  });

  it("isn't needed to add to a saved list, unless a signature lapses or it was reopened", () => {
    const saved = { savedFields: ["attempts", "preview"] };
    expect(reasonFor(saved, [], ["attempts"])).toBeNull();
    expect(reasonFor(saved, ["preview"], ["attempts"])).toBe("correction");
    expect(reasonFor(saved, ["notes"], ["attempts"])).toBeNull();
    expect(reasonFor({ ...saved, editReasonRequired: true }, [], ["attempts"])).toBe("reopened");
    expect(
      reasonFor({ ...saved, editReasonRequired: true, lapsesSignature: true }, [], ["attempts"]),
    ).toBe("lapse");
    expect(reasonFor({ ...saved, editReasonRequired: true }, [], [])).toBeNull();
  });

  // The server's cases (server/tests/test_review_pins.py) and the ones its rule implies.
  it.each<[string, unknown[], unknown[], boolean]>([
    ["added at the end", ["A1", "A2"], ["A1", "A2", "A3"], true],
    ["added at the start", ["A1", "A2"], ["A0", "A1", "A2"], true],
    ["added in the middle", ["A1", "A3"], ["A1", "A2", "A3"], true],
    ["filled for the first time", [], ["A1"], true],
    ["unchanged", ["A1", "A2"], ["A1", "A2"], true],
    ["removed", ["A1", "A2"], ["A1"], false],
    ["cleared", ["A1"], [], false],
    ["changed", ["A1", "A2"], ["A1", "B2"], false],
    ["changed, with another added", ["A1", "A2"], ["A1", "B2", "A3"], false],
    ["reordered", ["A1", "A2"], ["A2", "A1"], false],
    ["moved past an added item", ["A1", "A2"], ["A2", "A3", "A1"], false],
    ["a duplicate added", ["A1"], ["A1", "A1"], true],
    ["a duplicate removed", ["A1", "A1"], ["A1"], false],
    ["a duplicate replaced", ["A1", "A1"], ["A1", "A2"], false],
    ["duplicates kept apart by a new item", ["A1", "A1"], ["A1", "A2", "A1"], true],
    ["a number for its text", [1], ["1"], false],
    ["false for nothing", [false], [null], false],
    [
      "rows with one added, their fields in another order",
      [{ sequence: 1, outcome: "pass" }],
      [
        { outcome: "pass", sequence: 1 },
        { sequence: 2, outcome: "oos" },
      ],
      true,
    ],
    [
      "a row's field changed",
      [{ sequence: 1, outcome: "pass" }],
      [{ sequence: 1, outcome: "oos" }],
      false,
    ],
    [
      "a value deep in a row changed",
      [{ id: "b1", prose: [{ text: "Thaw on ice" }] }],
      [{ id: "b1", prose: [{ text: "Thaw at 37 °C" }] }, { id: "b2" }],
      false,
    ],
    ["an item that can't be saved yet", ["A1"], ["A1", undefined], true],
    ["a saved item that can't be saved any more", ["A1"], [undefined], false],
  ])("compares a list as the server does: %s", (_, saved, next, kept) => {
    expect(keepsItems(saved, next)).toBe(kept);
  });

  it("reads an array in a JSON field as one value, however it changes", () => {
    const json = field({ name: "features", label: "Features", type: "json" });
    const read = { draft: '["ori"]', value: ["ori"] };
    expect(onlyAdds(json, '["ori", "ampR"]', NO_RULES, read)).toBe(false);
    const list = field({ name: "tags", label: "Tags", type: "list", items: "string" });
    expect(onlyAdds(list, ["ori", "ampR"], NO_RULES, { draft: ["ori"], value: ["ori"] })).toBe(
      true,
    );
    // Nothing saved yet: whatever's typed is added.
    expect(onlyAdds(list, ["ori"], NO_RULES, { draft: [], value: null })).toBe(true);
  });

  it("names the records an action's updates change, once each, by why", () => {
    const lots = [
      { hrid: "LOT-1", savedFields: ["versions"] },
      { hrid: "LOT-2", savedFields: ["versions"], editReasonRequired: true },
      { hrid: "LOT-3", editReasonRequired: true, lapsesSignature: true },
    ];
    const needing = (update: { fields: string[]; appends: string[] }) =>
      recordsNeeding(updatedRecords([{ input: "lot", ...update }], () => lots));
    expect(recordsReasonText(needing({ fields: [], appends: ["versions"] }), "This workflow")).toBe(
      "Changing LOT-3 lapses its pending signature. Changes to LOT-2 need a reason.",
    );
    expect(recordsReasonText(needing({ fields: ["versions"], appends: [] }), "This workflow")).toBe(
      "Changing LOT-3 lapses its pending signature. This workflow changes saved values on LOT-1 and LOT-2, which are regulated.",
    );
  });

  it("names whose signatures lapse, and for which states", () => {
    expect(lapseText([{ signer: "Dana Okafor", to: "Approved" }])).toBe(
      "Saving lapses Dana Okafor’s signature for Approved. It was given on this revision, so it must be given again. Say why you’re making this change.",
    );
    expect(
      lapseText(
        [
          { signer: "Dana Okafor", to: "Approved" },
          { signer: "Mia Hartmann", to: "Approved" },
        ],
        "Archiving it",
      ),
    ).toBe(
      "Archiving it lapses the 2 signatures given for Approved. They were given on this revision, so each must be given again. Say why you’re making this change.",
    );
  });

  it("reads a notebook entry's needs from Iki's flags, a returned entry apart from a lapse", () => {
    expect(valueReason(entryFlags({ edit_reason_required: true }, false), false)).toBe("lapse");
    expect(valueReason(entryFlags({ edit_reason_required: true }, true), false)).toBe("reopened");
    expect(valueReason(entryFlags({}, true), false)).toBe("reopened");
    expect(valueReason(entryFlags(undefined, false), true)).toBeNull();
  });

  it("reads why Iki refused a change from the causes it gave, a lapse before the rest", () => {
    const refusal = (...causes: ReasonCause["cause"][]): Problem => ({
      type: "about:blank",
      title: "Unprocessable Content",
      status: 422,
      code: "notebook_reason_required",
      detail: "Some values are invalid.",
      causes: causes.map((cause) => ({ cause, block_ids: ["b1"] })),
    });
    expect(refusedReason(refusal("recorded_content"))).toBe("correction");
    expect(refusedReason(refusal("recorded_content", "other_author"))).toBe("correction");
    expect(refusedReason(refusal("reopened", "recorded_content"))).toBe("reopened");
    expect(refusedReason(refusal("recorded_content", "pending_signature"))).toBe("lapse");
    expect(refusedReason({ ...refusal(), code: "validation_failed" } as Problem)).toBe("unknown");
  });
});
