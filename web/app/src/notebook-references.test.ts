/**
 * Records in what's written (ADR 0335): how an entry's references read for its reader, and
 * the order a search's records, runs and files are offered to mention.
 */

import { describe, expect, it } from "vitest";

import {
  hasReferences,
  mentionText,
  rankChoices,
  referencesOf,
  searchable,
  targetLink,
  type Reference,
} from "./notebook-references";
import type { SearchAnswer, SearchResult } from "./search";

const HERE = { id: "00000000-0000-7000-8000-0000000000c1", name: "Kinase Atlas", slug: "kinase" };
const THERE = { id: "00000000-0000-7000-8000-0000000000c2", name: "Enzymes", slug: "enzymes" };

function result(id: string, title: string, overrides: Partial<SearchResult> = {}): SearchResult {
  return {
    kind: "entity",
    id,
    hrid: `SMP-${id.slice(-3)}`,
    title,
    detail: "Sample",
    type: "acme/lims.Sample",
    projects: [THERE],
    href: `/entities/SMP-${id.slice(-3)}/`,
    query: null,
    ...overrides,
  };
}

function answer(q: string, results: SearchResult[], recent: SearchResult[] = []): SearchAnswer {
  return {
    q,
    groups: q
      ? [
          {
            kind: "entities",
            label: "Entities",
            total: results.length,
            more_than_total: false,
            href: null,
            results,
          },
        ]
      : [],
    searched_entities: true,
    recent,
    projects_readable: 2,
  };
}

const LYSATE = result("00000000-0000-7000-8000-000000000001", "HEK293 lysate");
const PLASMID = result("00000000-0000-7000-8000-000000000002", "pIKI-12 plasmid", {
  projects: [HERE],
});
const LADDER = result("00000000-0000-7000-8000-000000000003", "Protein ladder");
const PROJECT = result("00000000-0000-7000-8000-000000000004", "Kinase Atlas", {
  kind: "project",
});
const RUN = result("00000000-0000-7000-8000-000000000005", "Align reads", {
  kind: "run",
  hrid: "RUN-000005",
  detail: "Succeeded",
  type: null,
});

describe("offering what to mention", () => {
  it("puts what was used lately first, then the project's, then the rest as Iki ranked them", () => {
    const recent = answer("", [], [LADDER]);
    const found = answer("pro", [LYSATE, PROJECT, PLASMID, LADDER, RUN]);
    expect(rankChoices(found, recent, HERE.id).map((c) => c.title)).toEqual([
      "Protein ladder",
      "pIKI-12 plasmid",
      "HEK293 lysate",
      "Align reads",
    ]);
    // Projects aren't mentioned: records, runs and files are.
    expect(rankChoices(found, recent, HERE.id, 2)).toMatchObject([
      { title: "Protein ladder", recent: true, here: false },
      { title: "pIKI-12 plasmid", recent: false, here: true },
    ]);
  });

  it("puts the record whose ID or whole name is typed first, ahead of what was used lately", () => {
    const ENTRY = result("00000000-0000-7000-8000-000000000006", "Protein expression", {
      hrid: "PRT-000018",
    });
    const ADDENDUM = result("00000000-0000-7000-8000-000000000007", "Addendum citing PRT-000018", {
      hrid: "NBK-000006",
      projects: [HERE],
    });
    const recent = answer("", [], [ADDENDUM]);
    // Iki found the addendum first, and it was used lately and is in the project.
    const found = answer("PRT-000018", [ADDENDUM, ENTRY]);
    expect(rankChoices(found, recent, HERE.id).map((c) => c.hrid)).toEqual([
      "PRT-000018",
      "NBK-000006",
    ]);
    // A whole name too, in any case.
    const named = answer("protein ladder", [LYSATE, LADDER]);
    expect(rankChoices(named, answer("", [], [LYSATE]), HERE.id)[0]?.title).toBe("Protein ladder");
    // Part of an ID: what was used lately orders them.
    const part = answer("PRT-0000", [ENTRY, ADDENDUM]);
    expect(rankChoices(part, recent, HERE.id).map((c) => c.hrid)).toEqual([
      "NBK-000006",
      "PRT-000018",
    ]);
  });

  it("never offers the entry it's typed in", () => {
    const SELF = result("00000000-0000-7000-8000-000000000008", "HEK293 lysis, day 2", {
      hrid: "NBK-000011",
      projects: [HERE],
    });
    const recent = answer("", [], [SELF, LADDER]);
    expect(rankChoices(recent, recent, HERE.id, 8, SELF.id).map((c) => c.title)).toEqual([
      "Protein ladder",
    ]);
    const found = answer("NBK-000011", [SELF, LYSATE]);
    expect(rankChoices(found, recent, HERE.id, 8, SELF.id).map((c) => c.title)).toEqual([
      "HEK293 lysate",
    ]);
  });

  it("offers what was used lately, the project's first, before anything's typed", () => {
    const recent = answer("", [], [LYSATE, PLASMID]);
    expect(rankChoices(recent, recent, HERE.id).map((c) => c.title)).toEqual([
      "pIKI-12 plasmid",
      "HEK293 lysate",
    ]);
  });

  it("searches from three letters, or the start of an ID", () => {
    expect(searchable("ly")).toBe(false);
    expect(searchable(" lys ")).toBe(true);
    expect(searchable("SM-")).toBe(true);
    expect(searchable("SMP-12")).toBe(true);
    expect(searchable("S-")).toBe(false);
  });
});

describe("an entry's references", () => {
  const SAMPLE = "00000000-0000-7000-8000-00000000a001";
  const HIDDEN = "00000000-0000-7000-8000-00000000a002";
  const BLOCK = "00000000-0000-4000-8000-0000000000b1";
  const TEXT = "00000000-0000-4000-8000-0000000000b2";
  const pinned = {
    id: SAMPLE,
    title: "HEK293 lysate",
    hrid: "SMP-000001",
    type: "acme/lims.Sample",
    revision: 2,
    pinned: true,
    newer_version_available: true,
  };
  const found: Reference[] = [
    { block_id: BLOCK, kind: "entity", entity_id: SAMPLE, target: pinned },
    {
      block_id: TEXT,
      kind: "mention",
      entity_id: SAMPLE,
      target: { ...pinned, revision: 3, pinned: false, newer_version_available: false },
    },
    { block_id: TEXT, kind: "mention", entity_id: HIDDEN, target: null },
  ];

  it("keeps a record block's pin, and reads a mention as its target is now", () => {
    const refs = referencesOf(found);
    expect(refs.blocks.get(BLOCK)).toMatchObject({ revision: 2, pinned: true });
    expect(refs.targets.get(SAMPLE)).toMatchObject({ revision: 3, pinned: false });
    expect(mentionText(SAMPLE, refs)).toEqual({
      name: "HEK293 lysate",
      hrid: "SMP-000001",
      open: true,
    });
  });

  it("says nothing of a target the reader can't open", () => {
    expect(mentionText(HIDDEN, referencesOf(found))).toEqual({
      name: "A record you can’t open",
      hrid: null,
      open: false,
    });
  });

  it("names one just picked until a save resolves it", () => {
    const picked = new Map([
      [
        HIDDEN,
        {
          id: HIDDEN,
          kind: "entity" as const,
          title: "Lysis buffer",
          hrid: "BUF-000002",
          detail: "Buffer",
          here: true,
          recent: false,
        },
      ],
    ]);
    expect(mentionText(HIDDEN, referencesOf([], picked))).toMatchObject({ name: "Lysis buffer" });
  });

  it("reads references only for a document that has them", () => {
    expect(hasReferences([{ kind: "prose", prose: [{ text: "Plain" }] }])).toBe(false);
    expect(hasReferences([{ kind: "prose", prose: [{ text: "@", mention: SAMPLE }] }])).toBe(true);
    expect(hasReferences([{ kind: "entity" }])).toBe(true);
  });

  it("links a target to its page: a record, a run or a file", () => {
    expect(targetLink(pinned)).toEqual({ to: "/entities/$ref/", params: { ref: "SMP-000001" } });
    expect(targetLink({ id: "r", hrid: "RUN-000005", type: "run" })).toEqual({
      to: "/runs/$ref/",
      params: { ref: "RUN-000005" },
    });
    expect(targetLink({ id: "f", hrid: null, type: "file" })).toEqual({
      to: "/files/$id/",
      params: { id: "f" },
    });
  });
});
