/**
 * What's typed, taken at its word: the record whose ID or whole name it is comes first in
 * every list that finds records as people type, whatever else orders the rest.
 */

import { describe, expect, it } from "vitest";

import { exactFirst, exactness } from "./exact-first";

interface Row {
  hrid: string;
  title: string;
}

const ADDENDUM = { hrid: "NBK-000006", title: "Addendum to NBK-000004: corrected yield" };
const ENTRY = { hrid: "NBK-000004", title: "His6-PRK expression, 2 L culture" };
const BUFFER = { hrid: "BUF-000012", title: "Lysis buffer" };
const BUFFER_B = { hrid: "BUF-000013", title: "Lysis buffer B" };

const first = (rows: Row[], typed: string) =>
  exactFirst(
    rows,
    typed,
    (r) => r.hrid,
    (r) => r.title,
  ).map((r) => r.hrid);

describe("taking what's typed at its word", () => {
  it("puts the record whose ID is typed first, in any case or spacing", () => {
    expect(first([ADDENDUM, ENTRY], "NBK-000004")).toEqual(["NBK-000004", "NBK-000006"]);
    expect(first([ADDENDUM, ENTRY], "  nbk-000004 ")).toEqual(["NBK-000004", "NBK-000006"]);
  });

  it("puts a whole name next, and keeps the rest in the order they came", () => {
    expect(first([BUFFER_B, ADDENDUM, BUFFER], "lysis  buffer")).toEqual([
      "BUF-000012",
      "BUF-000013",
      "NBK-000006",
    ]);
    // An ID typed beats a record named for it.
    const named = { hrid: "NBK-000020", title: "NBK-000004" };
    expect(first([named, ENTRY], "NBK-000004")).toEqual(["NBK-000004", "NBK-000020"]);
  });

  it("leaves the order alone for part of an ID or name, or nothing typed", () => {
    expect(first([ADDENDUM, ENTRY], "NBK-00000")).toEqual(["NBK-000006", "NBK-000004"]);
    expect(first([BUFFER_B, BUFFER], "lysis")).toEqual(["BUF-000013", "BUF-000012"]);
    expect(first([BUFFER_B, BUFFER], "  ")).toEqual(["BUF-000013", "BUF-000012"]);
  });

  it("ranks an ID 0, a name 1 and anything else 2", () => {
    expect(exactness("BUF-000012", BUFFER.hrid, BUFFER.title)).toBe(0);
    expect(exactness("LYSIS BUFFER", BUFFER.hrid, BUFFER.title)).toBe(1);
    expect(exactness("Lysis", BUFFER.hrid, BUFFER.title)).toBe(2);
    expect(exactness("", BUFFER.hrid, BUFFER.title)).toBe(2);
    // Composed and decomposed accents are the same letters.
    expect(exactness("Tampon de lyse é", null, "Tampon de lyse é")).toBe(1);
  });
});
