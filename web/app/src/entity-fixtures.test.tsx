/** How the tests open the app at an address (`renderApp`). */

import { configure, getConfig, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { entity, field, PROTEIN, renderApp, withTypes } from "./entity-fixtures";
import { answer, page } from "./test-server";

describe("opening the app at an address", () => {
  // No time to wait: a page is found only if it's there as soon as the app is rendered.
  const { asyncUtilTimeout } = getConfig();
  beforeEach(() => {
    configure({ asyncUtilTimeout: 0 });
  });
  afterEach(() => {
    configure({ asyncUtilTimeout });
  });

  it("has loaded the page's code before findBy starts to wait for it", async () => {
    withTypes();
    await renderApp("/types/");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Entity types");
  });

  it("has loaded the parts its route's loader brings in, as a notebook entry's are", async () => {
    withTypes();
    const title = "ABL1 thermal shift, plate 2";
    answer(
      "GET /api/v1/entity-types",
      page([
        {
          ...PROTEIN,
          id: "00000000-0000-7000-8000-0000000000f4",
          name: "iki/core.NotebookEntry",
          plugin: "iki/core",
          fields: [field({ name: "title", label: "Title", type: "string", required: true })],
        },
      ]),
    );
    answer(
      "GET /api/v1/entities/NBK-000010",
      entity({ hrid: "NBK-000010", title, type: "iki/core.NotebookEntry", values: { title } }),
    );
    answer("GET /api/v1/entities/NBK-000010/signatures", { signatures: [], missing: [] });
    await renderApp("/entities/NBK-000010/");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(title);
  });
});
