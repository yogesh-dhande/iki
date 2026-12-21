/** When a record's change needs a reason (ADR 0392), as the forms ask for one. */

import type { Problem } from "@ikisci/sdk";
import { describe, expect, it } from "vitest";

import {
  entryFlags,
  hasSavedValue,
  lapseText,
  reasonFor,
  refusedReason,
  valueReason,
  type ReasonCause,
} from "./change-reasons";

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
