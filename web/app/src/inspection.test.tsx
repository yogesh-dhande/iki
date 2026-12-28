/** Inspection exports (ADR 0343): asking for a readable copy from a record, packing chosen
 * records on the project's Inspection tab, and an export's own page, which says what it
 * holds and left out, downloads it and checks a downloaded file. */

import type { Schemas } from "@ikisci/sdk";
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { entity, KINASE, moreAction, PROTEIN_ID, renderApp, withTypes } from "./entity-fixtures";
import { revisionChoices } from "./pages/inspection-request";
import { answer, calls, page, project, signedIn } from "./test-server";
import { sha256Of } from "./uploads";

const EXPORT = "00000000-0000-7000-8000-0000000a0001";
const LOT = "00000000-0000-7000-8000-0000000a0002";
const PAGE = `/projects/${KINASE.slug}/inspection/${EXPORT}/`;

function inspection(overrides: Partial<Schemas["InspectionDetailOut"]> = {}) {
  return {
    id: EXPORT,
    project: KINASE.id,
    kind: "copy" as const,
    linked: false,
    state: "queued" as const,
    frozen_at: "2026-12-04T17:05:09Z",
    finished_at: null,
    expires_at: null,
    file_name: "kinase-atlas-20261204-170509-inspection-copy.pdf",
    media_type: "application/pdf",
    size: null,
    reason: "FDA inspection, request 4",
    sha256: "",
    error: "",
    result: null,
    selected: [
      {
        id: PROTEIN_ID,
        hrid: "PRT-000001",
        title: "ABL1 kinase",
        type: "iki/protein.Protein",
        revision: 2,
        entry_revision: null,
      },
    ],
    verify_with: null,
    contents: [],
    unreadable: 0,
    ...overrides,
  };
}

function onProject(canExport: boolean) {
  const found = project({ can: { ...project().can, export: canExport } });
  answer("GET /api/v1/projects", ({ query }: { query: URLSearchParams }) =>
    page(query.get("slug") === found.slug || !query.has("slug") ? [found] : []),
  );
  return found;
}

describe("asking for an inspection export from a record", () => {
  it("offers its current and signed revisions, newest first", () => {
    const signed = { revision: 1, label: "QA approval", signer_name: "Dana Lee" };
    expect(revisionChoices(3, [signed as Schemas["SignatureOut"]])).toEqual([
      { value: "3", label: "Revision 3 · current" },
      { value: "1", label: "Revision 1 · signed: QA approval by Dana Lee" },
    ]);
    expect(revisionChoices(3, [], 2).map((c) => c.value)).toEqual(["3", "2"]);
  });

  it("freezes a readable copy with a reason, then opens its page", async () => {
    withTypes();
    onProject(false);
    answer("GET /api/v1/entities/PRT-000001", entity());
    answer(`POST /api/v1/projects/${KINASE.id}/inspection-exports`, inspection());
    answer(`GET /api/v1/inspection-exports/${EXPORT}`, inspection({ state: "writing" }));
    const { user } = await renderApp("/entities/PRT-000001/");
    await moreAction(user, "PRT-000001", "Export for inspection…");
    const dialog = await screen.findByRole("dialog", { name: "Export PRT-000001 for inspection" });
    const copy = await within(dialog).findByRole("radio", { name: /^Readable copy/ });
    expect(copy).toBeChecked();
    // Packs are for the project's Admins, and it says so.
    expect(within(dialog).getByRole("radio", { name: /^Inspection pack/ })).toBeDisabled();
    expect(dialog).toHaveTextContent("Only the project’s Admins can export inspection packs.");
    expect(within(dialog).getByRole("combobox", { name: "Revision" })).toHaveValue("2");
    await user.click(within(dialog).getByRole("button", { name: "Export" }));
    expect(await within(dialog).findByText("Say why it’s needed.")).toBeVisible();
    expect(calls("POST")).toHaveLength(0);
    await user.type(
      within(dialog).getByRole("textbox", { name: /^Why/ }),
      "FDA inspection, request 4",
    );
    await user.click(within(dialog).getByRole("button", { name: "Export" }));
    await waitFor(() => {
      expect(calls("POST", `/api/v1/projects/${KINASE.id}/inspection-exports`)).toHaveLength(1);
    });
    expect(calls("POST")[0]?.body).toEqual({
      kind: "copy",
      linked: false,
      entities: [{ entity: PROTEIN_ID, revision: 2 }],
      reason: "FDA inspection, request 4",
    });
    expect(
      await screen.findByRole("heading", { name: /Readable copy: PRT-000001, revision 2/ }),
    ).toBeVisible();
    expect(await screen.findByText("Iki is writing it from the frozen revisions…")).toBeVisible();
    expect(screen.getByText("FDA inspection, request 4")).toBeVisible();
    expect(screen.queryByRole("link", { name: /^Download/ })).toBeNull();
  });
});

describe("an inspection export's page", () => {
  it("says what an incomplete pack left out, downloads it and checks a downloaded file", async () => {
    signedIn();
    onProject(true);
    const bytes = "the pack Iki wrote";
    const sha256 = await sha256Of(new Blob([bytes]));
    answer(
      `GET /api/v1/inspection-exports/${EXPORT}`,
      inspection({
        kind: "pack",
        linked: true,
        state: "ready",
        file_name: "kinase-atlas-20261204-170509-inspection-pack.iki-bundle.tar.gz",
        media_type: "application/gzip",
        size: 48_213,
        sha256,
        finished_at: "2026-12-04T17:05:30Z",
        expires_at: "2026-12-11T17:05:30Z",
        result: {
          entities: 3,
          copies: 4,
          withheld: 2,
          omissions: {
            evidence_unavailable: 1,
            notebook_edits_withheld: 1,
            files_held: 1,
            not_yet_described: 1,
          },
        },
        verify_with: { deployment: "production", key: "ed25519:abc" },
        contents: [
          {
            id: LOT,
            hrid: "LOT-000042",
            title: "ABL1 lot 7",
            type: "acme/protein.Lot",
            revision: 3,
            entry_revision: null,
          },
        ],
        unreadable: 1,
      }),
    );
    const { user } = await renderApp(PAGE);
    expect(
      await screen.findByRole("heading", {
        name: /Inspection pack, with linked records: PRT-000001, revision 2/,
      }),
    ).toBeVisible();
    const completeness = screen.getByRole("region", { name: "Completeness" });
    expect(completeness).toHaveTextContent(
      "2 records or selections you couldn’t read are withheld. The export doesn’t say which.",
    );
    expect(completeness).toHaveTextContent(
      "Original files the scan policy holds are listed by checksum, without their bytes.",
    );
    expect(completeness).toHaveTextContent(
      "Some notebook reasons are shown without the edits that gave them, because the exporter can't read the entry's owning project.",
    );
    expect(completeness).toHaveTextContent(
      "Some history or signatures from when you asked for it are missing. They were deleted, or your access changed, before it was written.",
    );
    expect(completeness).toHaveTextContent("Left out: not yet described.");
    expect(completeness).toHaveTextContent("It holds 4 readable copies of 3 records.");
    expect(screen.getByRole("link", { name: "Download pack" })).toHaveAttribute(
      "href",
      `/api/v1/inspection-exports/${EXPORT}/content`,
    );
    const contents = screen.getByRole("region", { name: "What it holds" });
    expect(within(contents).getByRole("link", { name: "LOT-000042, revision 3" })).toHaveAttribute(
      "href",
      "/entities/LOT-000042/revisions/3/",
    );
    expect(contents).toHaveTextContent(
      "It also holds 1 revision of records you can no longer read.",
    );
    expect(
      screen.getByText(/iki bundle verify kinase-atlas-.*--trust production=ed25519:abc/),
    ).toBeVisible();

    const verify = screen.getByRole("region", { name: "Verify a download" });
    const input = within(verify).getByLabelText("Downloaded file");
    await user.upload(input, new File([bytes], "pack.tar.gz"));
    expect(
      await within(verify).findByText(/pack\.tar\.gz is the file Iki wrote, unchanged\./),
    ).toBeVisible();
    await user.upload(input, new File(["edited"], "edited.tar.gz"));
    expect(
      await within(verify).findByText(/edited\.tar\.gz isn’t the file Iki wrote/),
    ).toBeVisible();
    // Nothing was sent to check it.
    expect(calls("POST")).toHaveLength(0);
  });

  it("says when nothing was left out", async () => {
    signedIn();
    onProject(false);
    answer(
      `GET /api/v1/inspection-exports/${EXPORT}`,
      inspection({
        state: "ready",
        sha256: "a".repeat(64),
        size: 9_120,
        result: { entities: 1, copies: 1, withheld: 0, omissions: {} },
      }),
    );
    await renderApp(PAGE);
    expect(await screen.findByText("Nothing was withheld or left out.")).toBeVisible();
    expect(screen.getByRole("link", { name: "Download PDF" })).toBeVisible();
    expect(screen.queryByText(/iki bundle verify/)).toBeNull();
  });
});

describe("the Inspection tab", () => {
  it("lets an Admin pack one record with everything linked to it, or several without", async () => {
    signedIn();
    onProject(true);
    answer(`GET /api/v1/projects/${KINASE.id}/inspection-exports`, page([]));
    answer(
      "POST /api/v1/entities/search",
      page([entity(), entity({ id: LOT, hrid: "LOT-000042", values: { name: "ABL1 lot 7" } })]),
    );
    answer(
      `POST /api/v1/projects/${KINASE.id}/inspection-exports`,
      inspection({ kind: "pack", linked: true }),
    );
    answer(`GET /api/v1/inspection-exports/${EXPORT}`, inspection({ kind: "pack", linked: true }));
    const { user } = await renderApp(`/projects/${KINASE.slug}/inspection/`);
    expect(await screen.findByText("You haven’t asked for any here yet.")).toBeVisible();
    const picker = screen.getByRole("combobox", { name: /^Record/ });
    const add = screen.getByRole("button", { name: "Add to the pack" });
    expect(add).toHaveAttribute("aria-disabled", "true");
    await user.click(picker);
    await user.click(await screen.findByRole("option", { name: /ABL1 lot 7/ }));
    await user.click(add);
    expect(picker).toHaveValue("");
    const picked = screen.getByRole("list", { name: "Records to pack" });
    expect(picked).toHaveTextContent("ABL1 lot 7 (LOT-000042)");
    const linked = screen.getByRole("checkbox", { name: /^Include everything linked to it/ });
    expect(linked).toBeChecked();
    await user.click(picker);
    await user.click(await screen.findByRole("option", { name: /ABL1 kinase/ }));
    await user.click(add);
    // Links are followed from one record only.
    expect(screen.queryByRole("checkbox", { name: /^Include everything linked/ })).toBeNull();
    await user.click(within(picked).getByRole("button", { name: "Remove PRT-000001" }));
    await user.type(screen.getByRole("textbox", { name: /^Why/ }), "Lot release evidence");
    await user.click(screen.getByRole("button", { name: "Export pack" }));
    await waitFor(() => {
      expect(calls("POST", `/api/v1/projects/${KINASE.id}/inspection-exports`)).toHaveLength(1);
    });
    expect(calls("POST", `/api/v1/projects/${KINASE.id}/inspection-exports`)[0]?.body).toEqual({
      kind: "pack",
      linked: true,
      entities: [{ entity: LOT }],
      reason: "Lot release evidence",
    });
    expect(
      await screen.findByRole("heading", { name: /Inspection pack, with linked records/ }),
    ).toBeVisible();
  });

  it("lists your exports to a reader, without the pack form", async () => {
    signedIn();
    onProject(false);
    answer(
      `GET /api/v1/projects/${KINASE.id}/inspection-exports`,
      page([
        inspection({
          state: "ready",
          sha256: "b".repeat(64),
          result: { entities: 1, copies: 1, withheld: 0, omissions: { mentions_unreadable: 1 } },
        }),
      ]),
    );
    await renderApp(`/projects/${KINASE.slug}/inspection/`);
    const table = await screen.findByRole("table", {
      name: "Your inspection exports, newest first",
    });
    expect(
      within(table).getByRole("link", { name: "Readable copy: PRT-000001, revision 2" }),
    ).toHaveAttribute("href", PAGE);
    expect(within(table).getByText("Incomplete")).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Pack records for an inspection" })).toBeNull();
    const tabs = screen.getByRole("navigation", { name: "Project" });
    expect(within(tabs).getByRole("link", { name: "Inspection" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });
});
