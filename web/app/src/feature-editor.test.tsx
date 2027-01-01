/** The feature editor: a sequence's features added, edited and removed where they're
 * drawn, each saved as an edit of the record from the revision read, and in its edit form. */

import type { Schemas } from "@ikisci/sdk";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { assert, describe, expect, it, vi } from "vitest";

import { entity, field, PROTEIN, PROTEIN_ID, renderApp, withTypes } from "./entity-fixtures";
import { answer, calls, page, problem, stale, type Sent } from "./test-server";

const DNA: Schemas["EntityTypeOut"] = {
  ...PROTEIN,
  name: "iki/dna.DNASequence",
  plugin: "iki/dna",
  label: "DNA sequence",
  label_plural: "DNA sequences",
  hrid_prefix: "DNA",
  identity: [],
  fields: [
    field({ name: "name", label: "Name", type: "string" }),
    field({ name: "bases", label: "Bases", type: "string", immutable: true }),
    field({ name: "topology", label: "Topology", type: "enum", values: ["linear", "circular"] }),
    field({ name: "features", label: "Features", type: "json" }),
  ],
  viewers: [
    {
      viewer: "sequence" as const,
      label: "Sequence",
      sequence: "bases",
      alphabet: "dna" as const,
      strands: null,
      topology: "topology",
      features: "features",
      tracks: [],
    },
  ],
};

const BASES = "ACGT".repeat(40); // 160 bp

const TET = {
  type: "CDS",
  name: "tet",
  start: 5,
  end: 130,
  strand: "forward",
  qualifiers: { gene: "tetA", translation: "MKSN" },
};
const JOINED = {
  type: "mRNA",
  name: "spliced",
  start: 60,
  end: 150,
  strand: "forward",
  operator: "join",
  parts: [
    { start: 60, end: 80, strand: "forward" },
    { start: 120, end: 150, strand: "forward" },
  ],
};

function dna(overrides: Partial<Schemas["EntityOut"]> = {}, features: unknown[] = [TET, JOINED]) {
  return entity({
    hrid: "DNA-000001",
    type: "iki/dna.DNASequence",
    values: { name: "pTest", bases: BASES, topology: "linear", features },
    ...overrides,
  });
}

/** A DNA sequence that answers a change by saving it, as revision 3. */
function onSequence(record = dna()) {
  withTypes();
  answer("GET /api/v1/entity-types", page([PROTEIN, DNA]));
  answer("GET /api/v1/entities/DNA-000001", record);
  answer(`PATCH /api/v1/entities/${PROTEIN_ID}`, (call: Sent) => {
    const body = call.body as { values: Record<string, unknown> };
    const saved = dna({ revision: record.revision + 1 }, body.values["features"] as unknown[]);
    answer("GET /api/v1/entities/DNA-000001", saved);
    return saved;
  });
}

const MISSING_LAPSE = "Give a reason for this change. A pending signature will lapse.";

/** A signed state whose first signature is given on the record's revision: pending. */
function signedFor(to: string, signer: string): Schemas["SignCan"] {
  const slot = (index: number, given: boolean): Schemas["SignatureCan"] => ({
    index,
    meaning: index ? "approval" : "review",
    meaning_label: index ? "Approval" : "Review",
    label: index ? "QA approval" : "Review",
    statement: index ? "I approve this record." : "I reviewed this record.",
    roles: [],
    role_labels: index ? ["QA"] : ["Reviewer"],
    given: given
      ? {
          id: "00000000-0000-7000-8000-00000000e001",
          signer: { id: "00000000-0000-7000-8000-00000000a201", name: signer },
          signed_at: "2026-12-18T15:20:00Z",
          manifestation: `${signer}, 2026-12-18 15:20 UTC, Review`,
        }
      : null,
    allowed: !given,
    why_not: null,
    lapsed: null,
  });
  return {
    field: "status",
    field_label: "Status",
    to: to.toLowerCase(),
    to_label: to,
    reason: null,
    allowed: true,
    why_not: null,
    reversal: false,
    signatures: [slot(0, true), slot(1, false)],
    evidence: [],
  };
}

function sentFeatures(call: Sent | undefined): unknown {
  return (call?.body as { values: { features: unknown } }).values.features;
}

describe("on the sequence viewer", () => {
  it("adds a feature over the bases selected", async () => {
    onSequence();
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    const rows = await screen.findByRole("application", { name: "Bases of pTest" });
    rows.focus();
    await user.keyboard("{Shift>}{ArrowRight}{ArrowRight}{ArrowRight}{/Shift}");
    await screen.findByText(/^Bases 1–3/);
    await user.click(firstAdd());
    const dialog = await screen.findByRole("dialog", { name: "Add a feature to pTest" });
    expect(within(dialog).getByRole("textbox", { name: "Start" })).toHaveValue("1");
    expect(within(dialog).getByRole("textbox", { name: "End" })).toHaveValue("3");
    const type = within(dialog).getByRole("combobox", { name: "Type" });
    expect(type).toHaveFocus();
    await user.type(type, "promoter");
    await user.type(within(dialog).getByRole("textbox", { name: /^Name/ }), "P0");
    await user.click(within(dialog).getByRole("radio", { name: "Forward" }));
    await user.click(within(dialog).getByRole("button", { name: "Add feature" }));
    await screen.findByText("Added P0. Saved revision 3 of DNA-000001.");
    const sent = calls("PATCH")[0];
    expect(sent?.headers.get("If-Match")).toBe('"2"');
    expect(sent?.body).toEqual({
      values: {
        features: [
          { type: "promoter", name: "P0", start: 1, end: 3, strand: "forward" },
          TET,
          JOINED,
        ],
      },
      reason: "",
    });
    // The viewer draws it in place, keeping what's selected.
    expect(await screen.findByRole("button", { name: "Edit P0" })).toBeInTheDocument();
    expect(screen.getByText(/^Bases 1–3/)).toBeInTheDocument();
  });

  it("refuses a feature across the origin of a linear sequence, and one past its end", async () => {
    onSequence();
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await screen.findByRole("application", { name: "Bases of pTest" });
    await user.click(firstAdd());
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Its first base, from 1 to 160.");
    await user.type(within(dialog).getByRole("combobox", { name: "Type" }), "misc_feature");
    await user.type(within(dialog).getByRole("textbox", { name: "Start" }), "150");
    await user.type(within(dialog).getByRole("textbox", { name: "End" }), "10");
    await user.click(within(dialog).getByRole("button", { name: "Add feature" }));
    expect(
      await within(dialog).findByText(/^The end can’t come before the start/),
    ).toBeInTheDocument();
    const start = within(dialog).getByRole("textbox", { name: "Start" });
    await user.clear(start);
    await user.type(start, "161");
    await user.click(within(dialog).getByRole("button", { name: "Add feature" }));
    expect(
      await within(dialog).findByText("It has 160 bases: enter 160 or less."),
    ).toBeInTheDocument();
    expect(calls("PATCH")).toHaveLength(0);
  });

  it("edits a feature from its table, keeping its qualifiers and every other feature", async () => {
    onSequence();
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Edit tet" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit tet" });
    const name = within(dialog).getByRole("textbox", { name: /^Name/ });
    await user.clear(name);
    await user.type(name, "tetA");
    await user.click(within(dialog).getByRole("radio", { name: "Reverse" }));
    await user.type(within(dialog).getByRole("textbox", { name: /^Reason/ }), "Named by gene");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await screen.findByText("Saved tetA. Saved revision 3 of DNA-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({
      values: { features: [{ ...TET, name: "tetA", strand: "reverse" }, JOINED] },
      reason: "Named by gene",
    });
    // Focus is back where it was.
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Edit tetA" })).toHaveFocus();
    });
  });

  it("says a feature in parts can't be placed here, and keeps its parts", async () => {
    onSequence();
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Edit spliced" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit spliced" });
    expect(dialog).toHaveTextContent(
      "It lies at join(60..80,120..150), in parts with their own strands, so where it lies can’t be changed here.",
    );
    expect(within(dialog).queryByRole("textbox", { name: "Start" })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("radio", { name: "Reverse" })).not.toBeInTheDocument();
    const type = within(dialog).getByRole("combobox", { name: "Type" });
    await user.clear(type);
    await user.type(type, "CDS");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await screen.findByText("Saved spliced. Saved revision 3 of DNA-000001.");
    expect(sentFeatures(calls("PATCH")[0])).toEqual([TET, { ...JOINED, type: "CDS" }]);
  });

  it("shows a feature pressed on, and removes it with a reason", async () => {
    onSequence();
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Show tet" }));
    const shown = screen.getByRole("group", { name: "Shown feature: tet" });
    expect(shown).toHaveTextContent("tet: CDS, 5..130, forward strand, 126 bp");
    await user.click(within(shown).getByRole("button", { name: "Remove" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Remove tet?" });
    expect(dialog).toHaveTextContent(
      "tet (CDS, 5..130) is removed from DNA-000001’s features. Its earlier revisions keep it.",
    );
    await user.type(within(dialog).getByRole("textbox", { name: /^Reason/ }), "Not in this clone");
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));
    await screen.findByText("Removed tet. Saved revision 3 of DNA-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({
      values: { features: [JOINED] },
      reason: "Not in this clone",
    });
    expect(screen.queryByRole("group", { name: /^Shown feature/ })).not.toBeInTheDocument();
    // Focus goes to the row that took its place.
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Edit spliced" })).toHaveFocus();
    });
  });

  it("never overwrites a change someone else saved meanwhile", async () => {
    const theirs = { type: "rep_origin", name: "ori", start: 140, end: 160, strand: "none" };
    onSequence();
    answer(`PATCH /api/v1/entities/${PROTEIN_ID}`, (call: Sent) => {
      if (call.headers.get("If-Match") === '"2"') {
        // Someone else saved first: Iki refuses the old revision, and the page reads theirs.
        answer("GET /api/v1/entities/DNA-000001", dna({ revision: 3 }, [TET, JOINED, theirs]));
        return stale(3);
      }
      return dna({ revision: 4 }, sentFeatures(call) as unknown[]);
    });
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Edit tet" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit tet" });
    const name = within(dialog).getByRole("textbox", { name: /^Name/ });
    await user.clear(name);
    await user.type(name, "tetA");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(
      await within(dialog).findByText(/^Someone else saved it while this was open/),
    ).toBeInTheDocument();
    // Their feature is on the page; what was typed is still in the dialog.
    expect(
      await screen.findByRole("button", { name: "Edit ori", hidden: true }),
    ).toBeInTheDocument();
    expect(name).toHaveValue("tetA");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await screen.findByText("Saved tetA. Saved revision 4 of DNA-000001.");
    const last = calls("PATCH").at(-1);
    expect(last?.headers.get("If-Match")).toBe('"3"');
    expect(sentFeatures(last)).toEqual([{ ...TET, name: "tetA" }, JOINED, theirs]);
  });

  it("gives focus back to the feature saved, when someone else's change moved its row", async () => {
    const theirs = { type: "rep_origin", name: "ori", start: 1, end: 4, strand: "none" };
    onSequence();
    answer(`PATCH /api/v1/entities/${PROTEIN_ID}`, (call: Sent) => {
      if (call.headers.get("If-Match") === '"2"') {
        // Theirs comes first: tet's row is now the second, and ori has the first.
        answer("GET /api/v1/entities/DNA-000001", dna({ revision: 3 }, [theirs, TET, JOINED]));
        return stale(3);
      }
      const saved = dna({ revision: 4 }, sentFeatures(call) as unknown[]);
      answer("GET /api/v1/entities/DNA-000001", saved);
      return saved;
    });
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Edit tet" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit tet" });
    const name = within(dialog).getByRole("textbox", { name: /^Name/ });
    await user.clear(name);
    await user.type(name, "tetA");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await within(dialog).findByText(/^Someone else saved it while this was open/);
    await screen.findByRole("button", { name: "Edit ori", hidden: true });
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await screen.findByText("Saved tetA. Saved revision 4 of DNA-000001.");
    expect(sentFeatures(calls("PATCH").at(-1))).toEqual([theirs, { ...TET, name: "tetA" }, JOINED]);
    // On tetA's Edit, not on the row that was tet's when the dialog opened: Enter there
    // would edit ori.
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Edit tetA" })).toHaveFocus();
    });
  });

  it("won't save over a feature someone else removed meanwhile", async () => {
    onSequence();
    answer(`PATCH /api/v1/entities/${PROTEIN_ID}`, () => {
      answer("GET /api/v1/entities/DNA-000001", dna({ revision: 3 }, [JOINED]));
      return stale(3);
    });
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Edit tet" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit tet" });
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(
      await within(dialog).findByText(/^Someone else changed or removed this feature/),
    ).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Save" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(calls("PATCH")).toHaveLength(1);
  });

  it("asks for a reason where its record was reopened", async () => {
    onSequence(dna({ can: { ...dna().can, edit_reason_required: true } }));
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Edit tet" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit tet" });
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(
      await within(dialog).findByText("Give a reason for this correction."),
    ).toBeInTheDocument();
    expect(calls("PATCH")).toHaveLength(0);
  });

  it("asks for a reason to change a regulated record's saved features, and sends it", async () => {
    onSequence(dna({ can: { ...dna().can, correction_reason_required: true } }));
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Edit tet" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit tet" });
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    expect(reason).toBeRequired();
    expect(reason).toHaveAccessibleDescription(
      "Changing a saved value on a regulated record needs a reason. It’s kept in its history.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAttribute("aria-invalid", "true");
    expect(reason).toHaveAccessibleDescription(
      "Give a reason for changing a saved value. Changing a saved value on a regulated record needs a reason. It’s kept in its history.",
    );
    expect(calls("PATCH")).toHaveLength(0);
    await user.type(reason, "tetA ends at 130, as resequenced");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await screen.findByText("Saved tet. Saved revision 3 of DNA-000001.");
    expect(calls("PATCH")[0]?.body).toMatchObject({ reason: "tetA ends at 130, as resequenced" });
  });

  it("adds the first feature to a regulated record without asking why", async () => {
    onSequence(dna({ can: { ...dna().can, correction_reason_required: true } }, []));
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    const rows = await screen.findByRole("application", { name: "Bases of pTest" });
    rows.focus();
    await user.keyboard("{Shift>}{ArrowRight}{ArrowRight}{ArrowRight}{/Shift}");
    await screen.findByText(/^Bases 1–3/);
    await user.click(firstAdd());
    const dialog = await screen.findByRole("dialog", { name: "Add a feature to pTest" });
    expect(
      within(dialog).getByRole("textbox", { name: /^Reason\s*\(optional\)$/ }),
    ).not.toBeRequired();
    await user.type(within(dialog).getByRole("combobox", { name: "Type" }), "promoter");
    await user.type(within(dialog).getByRole("textbox", { name: /^Name/ }), "P0");
    await user.click(within(dialog).getByRole("button", { name: "Add feature" }));
    await screen.findByText("Added P0. Saved revision 3 of DNA-000001.");
    expect(calls("PATCH")[0]?.body).toMatchObject({ reason: "" });
  });

  it("asks why a feature is added to a regulated record's saved features", async () => {
    // A features field is JSON, one value to Iki: a feature added changes it (ADR 0392).
    onSequence(dna({ can: { ...dna().can, correction_reason_required: true } }));
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    const rows = await screen.findByRole("application", { name: "Bases of pTest" });
    rows.focus();
    await user.keyboard("{Shift>}{ArrowRight}{ArrowRight}{ArrowRight}{/Shift}");
    await screen.findByText(/^Bases 1–3/);
    await user.click(firstAdd());
    const dialog = await screen.findByRole("dialog", { name: "Add a feature to pTest" });
    expect(within(dialog).getByRole("textbox", { name: "Reason" })).toBeRequired();
  });

  it("says a change lapses the signature given on its revision", async () => {
    const pending = dna({
      can: {
        ...dna().can,
        edit_reason_required: true,
        sign: [signedFor("Approved", "Dana Okafor")],
      },
    });
    onSequence(pending);
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Show tet" }));
    const shown = screen.getByRole("group", { name: "Shown feature: tet" });
    await user.click(within(shown).getByRole("button", { name: "Remove" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Remove tet?" });
    expect(within(dialog).getByText(/^Saving lapses/)).toHaveTextContent(
      "Saving lapses Dana Okafor’s signature for Approved. It was given on this revision, so it must be given again. Say why you’re making this change.",
    );
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAttribute("aria-invalid", "true");
    expect(within(dialog).getByText(MISSING_LAPSE)).toBeInTheDocument();
    expect(calls("PATCH")).toHaveLength(0);
    await user.type(reason, "Not in this clone");
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));
    await screen.findByText("Removed tet. Saved revision 3 of DNA-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({
      values: { features: [JOINED] },
      reason: "Not in this clone",
    });
  });

  it("asks for a regulated record's reason on removing a feature", async () => {
    onSequence(dna({ can: { ...dna().can, correction_reason_required: true } }));
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Show tet" }));
    const shown = screen.getByRole("group", { name: "Shown feature: tet" });
    await user.click(within(shown).getByRole("button", { name: "Remove" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Remove tet?" });
    const reason = within(dialog).getByRole("textbox", { name: "Reason" });
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));
    expect(
      await within(dialog).findByText("Give a reason for changing a saved value."),
    ).toBeInTheDocument();
    expect(reason).toHaveAttribute("aria-invalid", "true");
    expect(calls("PATCH")).toHaveLength(0);
  });

  it("says Iki's refusal for want of a reason on the Reason field", async () => {
    // Someone signed after the dialog opened: Iki asks for the reason as it saves.
    onSequence();
    answer(
      `PATCH /api/v1/entities/${PROTEIN_ID}`,
      problem(422, "validation_failed", "Check the highlighted fields.", [
        { pointer: "#/reason", detail: MISSING_LAPSE },
      ]),
    );
    const { user } = await renderApp("/entities/DNA-000001/viewers/sequence/");
    await user.click(await screen.findByRole("button", { name: "Edit tet" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit tet" });
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    const reason = await within(dialog).findByRole("textbox", { name: "Reason" });
    await waitFor(() => {
      expect(reason).toHaveFocus();
    });
    expect(reason).toHaveAttribute("aria-invalid", "true");
    expect(reason).toHaveAccessibleDescription(
      `${MISSING_LAPSE} Why, for the record. It’s kept in its history.`,
    );
  });

  it.each([
    ["can't edit it", dna({ can: { ...dna().can, edit: false } })],
    ["it's archived", dna({ archived: true })],
    ["it's locked", dna({ locked: true, locked_by: ["status"] })],
  ])("isn't offered when its reader %s", async (_, record) => {
    onSequence(record);
    await renderApp("/entities/DNA-000001/viewers/sequence/");
    await screen.findByRole("button", { name: "Show tet" });
    expect(screen.queryByRole("button", { name: "Add feature" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit tet" })).not.toBeInTheDocument();
  });

  it("isn't offered for features its plugin computes", async () => {
    onSequence();
    answer(
      "GET /api/v1/entity-types",
      page([
        PROTEIN,
        {
          ...DNA,
          fields: DNA.fields.map((f) => (f.name === "features" ? { ...f, computed: true } : f)),
        },
      ]),
    );
    await renderApp("/entities/DNA-000001/viewers/sequence/");
    await screen.findByRole("button", { name: "Show tet" });
    expect(screen.queryByRole("button", { name: "Add feature" })).not.toBeInTheDocument();
  });
});

describe("in the edit form", () => {
  it("lists its features to add, edit and remove, saved with the form", async () => {
    onSequence();
    const { user } = await renderApp("/entities/DNA-000001/edit/");
    const features = await screen.findByRole("group", { name: /^Features\s*\(optional\)$/ });
    expect(
      within(features)
        .getAllByRole("row")
        .map((r) => r.textContent),
    ).toEqual([
      "FeatureTypeStartEndStrandChange",
      "tetCDS5130ForwardEditRemove",
      "splicedmRNA60150in partsEditRemove",
    ]);
    await user.click(within(features).getByRole("button", { name: "Remove spliced" }));
    expect(within(features).queryByText("spliced")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(within(features).getByRole("button", { name: "Edit tet" })).toHaveFocus();
    });
    await user.click(within(features).getByRole("button", { name: "Add feature" }));
    const dialog = await screen.findByRole("dialog", { name: "Add a feature" });
    expect(dialog).toHaveTextContent("It’s saved with the record’s other changes.");
    expect(within(dialog).queryByRole("textbox", { name: /^Reason/ })).not.toBeInTheDocument();
    await user.type(within(dialog).getByRole("combobox", { name: "Type" }), "terminator");
    await user.type(within(dialog).getByRole("textbox", { name: "Start" }), "140");
    await user.type(within(dialog).getByRole("textbox", { name: "End" }), "155");
    await user.click(within(dialog).getByRole("button", { name: "Add feature" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    // Nothing's saved until the form is.
    expect(calls("PATCH")).toHaveLength(0);
    const json = within(features).getByRole("textbox", { name: "Features, as JSON" });
    const added = { type: "terminator", start: 140, end: 155, strand: "none" };
    expect(JSON.parse((json as HTMLTextAreaElement).value)).toEqual([TET, added]);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved revision 3 of DNA-000001.");
    expect(calls("PATCH")[0]?.body).toEqual({ values: { features: [TET, added] }, reason: "" });
  });

  it("says when its JSON isn't a list of features", async () => {
    onSequence();
    const { user } = await renderApp("/entities/DNA-000001/edit/");
    const features = await screen.findByRole("group", { name: /^Features\s*\(optional\)$/ });
    await user.click(within(features).getByText("Edit as JSON"));
    const json = within(features).getByRole("textbox", { name: "Features, as JSON" });
    await user.clear(json);
    await user.type(json, "{{}");
    expect(
      within(features).getByText(/^Its JSON below isn’t a list of features/),
    ).toBeInTheDocument();
    expect(within(features).getByRole("button", { name: "Add feature" })).toBeDisabled();
  });
});

describe("on the record page", () => {
  it("edits features from their table, and marks the one pressed on the map", async () => {
    onSequence();
    const { user } = await renderApp("/entities/DNA-000001/");
    const card = await screen.findByRole("region", { name: "Features" });
    // A pointer can open the editor without giving the button focus in WebKit.
    fireEvent.click(within(card).getByRole("button", { name: "Edit spliced" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit spliced" });
    await user.type(within(dialog).getByRole("textbox", { name: /^Name/ }), " 2");
    await user.click(within(dialog).getByRole("button", { name: "Save" }));
    await screen.findByText("Saved spliced 2. Saved revision 3 of DNA-000001.");
    await waitFor(() => {
      expect(within(card).getByRole("button", { name: "Edit spliced 2" })).toHaveFocus();
    });
    expect(sentFeatures(calls("PATCH")[0])).toEqual([TET, { ...JOINED, name: "spliced 2" }]);
    // Pressing tet on the map marks its row, brought into view, and its name takes focus.
    const scrolled = vi.fn();
    Element.prototype.scrollIntoView = scrolled;
    const map = document.querySelector("iki-plasmid-thumbnail");
    map
      ?.querySelector('[data-feature="0"]')
      ?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await waitFor(() => {
      expect(within(card).getByRole("cell", { name: "tet" })).toHaveFocus();
    });
    expect(within(card).getByRole("cell", { name: "tet" }).closest("tr")).toHaveClass("is-target");
    expect(scrolled).toHaveBeenCalledWith({ block: "center" });
  });

  it("offers adding the first feature to a sequence with none", async () => {
    onSequence(dna({}, []));
    const { user } = await renderApp("/entities/DNA-000001/");
    const card = await screen.findByRole("region", { name: "Features" });
    expect(card).toHaveTextContent("It has no features yet.");
    await user.click(within(card).getByRole("button", { name: "Add feature" }));
    const dialog = await screen.findByRole("dialog", { name: "Add a feature to pTest" });
    await user.type(within(dialog).getByRole("combobox", { name: "Type" }), "gene");
    await user.type(within(dialog).getByRole("textbox", { name: "Start" }), "1");
    await user.type(within(dialog).getByRole("textbox", { name: "End" }), "160");
    await user.click(within(dialog).getByRole("button", { name: "Add feature" }));
    await screen.findByText("Added gene 1. Saved revision 3 of DNA-000001.");
    expect(sentFeatures(calls("PATCH")[0])).toEqual([
      { type: "gene", start: 1, end: 160, strand: "none" },
    ]);
  });

  it("has no table for a reader who can't add the first", async () => {
    onSequence(dna({ can: { ...dna().can, edit: false } }, []));
    await renderApp("/entities/DNA-000001/");
    await screen.findByRole("region", { name: "Values" });
    expect(screen.queryByRole("region", { name: "Features" })).not.toBeInTheDocument();
  });
});

/** The viewer's own Add feature, over its bases: the first of its two. */
function firstAdd(): HTMLElement {
  const [add] = screen.getAllByRole("button", { name: "Add feature" });
  assert(add);
  return add;
}
